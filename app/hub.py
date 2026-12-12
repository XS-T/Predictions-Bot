"""The hub: one dashboard for the Predictions Bot, CPTB and PCBP.

CPTB and PCBP run headless on the private "bots" Docker network. The hub's server calls their APIs with a shared
secret (X-Internal-Token) and names the hub user acting (X-Acting-User), so each bot's own log says who did what.
The browser only ever talks to the hub; it never sees the bots' tokens.

  /api/bot/cptb/<path>  -> CPTB  /api/<path>       (any CPTB dashboard call; same paths as this bot's own)
  /api/bot/pcbp/<path>  -> PCBP  /api/<path>       (status, journal, validate, control/*)

A monitor thread watches all three bots and raises alerts: a bot going down or coming back, kill switches,
paper/live and pause changes, trades, errors, failing checks, and the daily backup.
"""
from __future__ import annotations

import json
import os
import shutil
import threading
import time
from pathlib import Path

import httpx
from sqlalchemy import func, select

from . import alerts, backups, config
from .db import Event, Trade, get_setting, get_settings, log, session, set_setting

LABELS = {"hub": "Predictions Bot", "cptb": "CPTB", "pcbp": "PCBP"}
# CPTB endpoints the hub must not forward: logins and passwords belong to the hub alone
CPTB_BLOCKED = {"login", "logout", "password"}
PCBP_ALLOWED_GET = {"status", "journal", "validate", "trades", "predictions", "learning", "settings", "checks", "equity"}
PCBP_ALLOWED_POST = {"control/pause", "control/kill", "control/close", "control/overrides", "settings"}


def bots() -> dict[str, dict]:
    return {"cptb": {"url": config.CPTB_URL, "token": config.CPTB_TOKEN},
            "pcbp": {"url": config.PCBP_URL, "token": config.PCBP_TOKEN}}


class BotError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status, self.detail = status, detail


_client: httpx.Client | None = None
_client_lock = threading.Lock()


def client() -> httpx.Client:
    global _client
    with _client_lock:
        if _client is None:
            _client = httpx.Client(timeout=httpx.Timeout(30.0, connect=4.0), follow_redirects=False)
        return _client


def connected(bot: str) -> bool:
    b = bots().get(bot)
    return bool(b and b["url"] and len(b["token"]) >= 16)


def call(bot: str, method: str, path: str, *, user: str = "system", body=None, params=None, timeout: float = 30.0):
    """Call a bot's API. Returns the decoded JSON. Raises BotError with the bot's own message on failure."""
    b = bots().get(bot)
    if not b or not b["url"]:
        raise BotError(503, f"{LABELS.get(bot, bot)} isn't connected to the hub (set {bot.upper()}_URL)")
    if len(b["token"]) < 16:
        raise BotError(503, f"{LABELS[bot]} has no internal key (set {bot.upper()}_TOKEN, 16+ characters)")
    headers = {"X-Internal-Token": b["token"], "X-Acting-User": "".join(c for c in user if c.isprintable())[:60],
               "Accept": "application/json"}
    try:
        r = client().request(method, f"{b['url']}/{path.lstrip('/')}", headers=headers, json=body, params=params,
                             timeout=timeout)
    except httpx.HTTPError as e:
        raise BotError(502, f"{LABELS[bot]} isn't reachable ({type(e).__name__}). Is its container running?")
    try:
        data = r.json()
    except ValueError:
        data = {"detail": r.text[:300]}
    if r.status_code >= 400:
        detail = data.get("detail") or data.get("error") if isinstance(data, dict) else None
        raise BotError(r.status_code, str(detail or f"{LABELS[bot]} answered {r.status_code}"))
    return json_safe(data)


def json_safe(obj):
    """NaN/infinity from a bot become null, so relaying it to the browser never fails on strict JSON."""
    if isinstance(obj, dict):
        return {k: json_safe(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [json_safe(v) for v in obj]
    if isinstance(obj, float) and (obj != obj or obj in (float("inf"), float("-inf"))):
        return None
    return obj


def forward_allowed(bot: str, method: str, path: str) -> bool:
    path = path.strip("/")
    if ".." in path or path.startswith("/"):
        return False
    if bot == "cptb":
        return path.split("/")[0] not in CPTB_BLOCKED
    if bot == "pcbp":
        return path in (PCBP_ALLOWED_GET if method == "GET" else PCBP_ALLOWED_POST)
    return False


# ------------------------------------------------------------------ overview
def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def summarize_cptb_like(st: dict) -> dict:
    """Shared by the hub itself and CPTB (same code base, same /api/status)."""
    s, acct = st.get("settings") or {}, st.get("account") or {}
    eq, last = _num(acct.get("equity")), _num(acct.get("last_equity"))
    model = st.get("model") or {}
    hold = ((model.get("metrics") or {}).get("holdout") or {})
    eng = st.get("engine") or {}
    return {
        "up": True, "mode": s.get("mode"),
        "trading": bool(s.get("trading_enabled")) and not s.get("kill_switch") and not eng.get("trading_locked"),
        "locked": bool(eng.get("trading_locked")) and s.get("lock_trading_until_proven", True) is not False,
        "trading_enabled": bool(s.get("trading_enabled")), "kill_switch": bool(s.get("kill_switch")),
        "paused_by_check": bool(s.get("guard_pause")), "equity": eq, "day_pnl": (eq - last) if eq is not None and last else None,
        "account_error": acct.get("error"), "positions": len(st.get("positions") or []),
        "managed_positions": sum(1 for p in st.get("positions") or [] if p.get("managed")),
        "symbols": s.get("symbols") or [], "timeframe": s.get("timeframe"), "horizon_hours": s.get("horizon_hours"),
        "model": {"version": model.get("version"), "training": bool(model.get("training")),
                  "auc": _num(hold.get("auc")), "last_train_ts": model.get("last_train_ts"),
                  "edge_ok": model.get("edge_ok")},
        "last_tick": eng.get("last_tick"), "next_bar": eng.get("next_bar_close"), "data_source": st.get("data_source"),
        "activity": eng.get("phase"), "last_error": eng.get("last_error"),
    }


def summarize_pcbp(st: dict) -> dict:
    acct, ctl, kill = st.get("account") or {}, st.get("control") or {}, st.get("kill_switch") or {}
    models = st.get("models") or {}
    accs = [m.get("rolling_accuracy") for m in models.values() if (m.get("outcomes") or 0) >= 50]
    locked = bool(models) and not any(m.get("trading_unlocked", True) for m in models.values())
    return {
        "up": True, "mode": st.get("mode"), "trading": not ctl.get("paused") and not kill.get("on") and not locked,
        "locked": locked,
        "trading_enabled": not ctl.get("paused"), "kill_switch": bool(kill.get("on")),
        "equity": _num(acct.get("equity")), "day_pnl": None, "account_error": acct.get("error"),
        "positions": len(acct.get("positions") or {}), "symbols": st.get("symbols") or [],
        "timeframe": st.get("bar_interval"), "horizon_bars": st.get("horizon_bars"), "offline": st.get("offline"),
        "model": {"updates": sum(m.get("n_updates") or 0 for m in models.values()),
                  "rolling_accuracy": min(accs) if accs else None, "count": len(models)},
        "last_tick": (st.get("loop") or {}).get("last_iteration_at"), "version": st.get("version"),
    }


def overview(local_status, username: str = "") -> dict:
    """All three bots at a glance. local_status() returns this hub's own /api/status payload."""
    out = {}
    try:
        out["hub"] = {"name": "hub", "label": LABELS["hub"], **summarize_cptb_like(local_status())}
    except Exception as e:  # noqa: BLE001
        out["hub"] = {"name": "hub", "label": LABELS["hub"], "up": False, "error": f"{type(e).__name__}: {e}"[:200]}
    for bot, fn, path in (("cptb", summarize_cptb_like, "api/status"), ("pcbp", summarize_pcbp, "api/status")):
        row = {"name": bot, "label": LABELS[bot], "connected": connected(bot)}
        if row["connected"]:
            try:
                row.update(fn(call(bot, "GET", path, timeout=15)))
            except BotError as e:
                row.update(up=False, error=e.detail)
        else:
            row.update(up=False, error=f"not connected (set {bot.upper()}_URL and {bot.upper()}_TOKEN)")
        out[bot] = row
    eqs = [r.get("equity") for r in out.values() if r.get("up") and r.get("equity") is not None]
    return {"bots": out, "total_equity": sum(eqs) if eqs else None, "at": time.time(),
            "alerts_unseen": alerts.unseen_count(username)}


# ------------------------------------------------------------------ global controls
def pause_all(user: str, pause: bool = True) -> dict:
    res = {}
    set_setting("trading_enabled", not pause)
    log(f"Trading {'PAUSED' if pause else 'ENABLED'} by {user} (all bots)", "warn")
    res["hub"] = "ok"
    for bot, path, body in (("cptb", "api/trading", {"enabled": not pause}),
                            ("pcbp", "api/control/pause", {"paused": pause})):
        try:
            call(bot, "POST", path, user=user, body=body)
            res[bot] = "ok"
        except BotError as e:
            res[bot] = e.detail
    return res


def kill_all(user: str, close: bool) -> dict:
    from .engine import engine
    res = {}
    set_setting("kill_switch", True)
    set_setting("trading_enabled", False)
    if close:
        try:
            engine.close_all("kill switch (all bots)")
        except Exception as e:  # noqa: BLE001
            res["hub_close"] = str(e)[:200]
    log(f"Kill switch ON by {user} (all bots){' and positions closed' if close else ''}", "warn")
    res["hub"] = "ok"
    for bot, calls in (("cptb", [("api/kill", {"on": True, "close_all": close})]),
                       ("pcbp", [("api/control/kill", {"on": True, "reason": f"kill all by {user}"})] +
                        ([("api/control/close", {})] if close else []))):
        try:
            for path, body in calls:
                call(bot, "POST", path, user=user, body=body, timeout=60)
            res[bot] = "ok"
        except BotError as e:
            res[bot] = e.detail
    return res


# ------------------------------------------------------------------ validation
def _norm_checks(checks: list[dict]) -> list[dict]:
    out = []
    for c in checks or []:
        lvl = c.get("level") or ("ok" if c.get("ok") else "fail")
        out.append({"name": c.get("name"), "level": lvl, "ok": lvl != "fail", "detail": c.get("detail", "")})
    return out


def validate_all(local_validate) -> dict:
    res = {}
    try:
        v = local_validate()
        res["hub"] = {"label": LABELS["hub"], "up": True, "checks": _norm_checks(v.get("checks"))}
    except Exception as e:  # noqa: BLE001
        res["hub"] = {"label": LABELS["hub"], "up": False, "error": str(e)[:200], "checks": []}
    for bot in ("cptb", "pcbp"):
        try:
            v = call(bot, "GET", "api/validate", timeout=30)
            res[bot] = {"label": LABELS[bot], "up": True, "checks": _norm_checks(v.get("checks"))}
        except BotError as e:
            res[bot] = {"label": LABELS[bot], "up": False, "error": e.detail,
                        "checks": [{"name": "Reachable from the hub", "level": "fail", "ok": False, "detail": e.detail}]}
    for r in res.values():
        lv = [c["level"] for c in r["checks"]]
        r["status"] = "fail" if "fail" in lv or not r["up"] else ("warn" if "warn" in lv else "ok")
    return {"bots": res, "at": time.time()}


# ------------------------------------------------------------------ system page
def _dir_size(p: Path, cap: int = 20000) -> int | None:
    total, n = 0, 0
    try:
        for root, _d, files in os.walk(p):
            for f in files:
                try:
                    total += os.lstat(os.path.join(root, f)).st_size
                except OSError:
                    pass
                n += 1
                if n > cap:
                    return total
    except OSError:
        return None
    return total


def system_info() -> dict:
    mig = {}
    recs = config.DATA_DIR / ".migration"
    if recs.is_dir():
        for f in sorted(recs.glob("*.json")):
            try:
                mig[f.stem] = json.loads(f.read_text())
            except (OSError, ValueError):
                pass
    disks = {}
    for name, p in {"hub": config.DATA_DIR, "cptb": config.CPTB_DATA_DIR, "pcbp": config.PCBP_DATA_DIR,
                    "backups": backups.BACKUP_DIR}.items():
        p = Path(p)
        if p.is_dir():
            du = shutil.disk_usage(p)
            disks[name] = {"path": str(p), "used_by_folder": _dir_size(p), "free": du.free, "total": du.total}
        else:
            disks[name] = {"path": str(p), "missing": True}
    health = {}
    for bot in ("cptb", "pcbp"):
        b = bots()[bot]
        if not b["url"]:
            health[bot] = {"connected": False}
            continue
        t0 = time.time()
        try:
            r = client().get(f"{b['url']}/healthz", timeout=4)
            health[bot] = {"connected": True, "up": r.status_code == 200, "ms": round((time.time() - t0) * 1000)}
        except httpx.HTTPError as e:
            health[bot] = {"connected": True, "up": False, "error": type(e).__name__}
    ac = alerts.public_config()
    return {
        "version": os.getenv("APP_VERSION", "dev"), "migrations": mig, "disks": disks, "backups": backups.status(),
        "health": health, "monitor": monitor.state(),
        "security": {"require_2fa": config.REQUIRE_2FA, "cookie_secure": config.COOKIE_SECURE,
                     "forwarded_allow_ips": config.FORWARDED_ALLOW_IPS,
                     "cptb_token_set": len(config.CPTB_TOKEN) >= 16, "pcbp_token_set": len(config.PCBP_TOKEN) >= 16},
        "alerts": {"discord": ac["discord_set"], "email": bool(ac["email_to"] and ac["smtp"].get("host"))},
        "timezone": time.strftime("%Z"),
    }


# ------------------------------------------------------------------ monitor
class Monitor:
    """Background watcher. Every check is wrapped so one broken bot can never stop the others' alerts."""
    INTERVAL = 30

    def __init__(self):
        self._thread = None
        self._stop = threading.Event()
        self.last = {}          # per bot: last summary
        self.down_count = {}    # consecutive failed polls
        self.cursors = {}       # last seen trade / error ids per source
        self.failing = {}       # (bot, check name) -> level, for transition alerts
        self.last_validate = 0.0
        self.last_run = None
        self.errors = []

    def state(self) -> dict:
        return {"running": bool(self._thread and self._thread.is_alive()), "last_run": self.last_run,
                "errors": self.errors[-5:]}

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._loop, name="hub-monitor", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _loop(self):
        self._stop.wait(10)  # let the engine start first
        while not self._stop.is_set():
            self.tick()
            self._stop.wait(self.INTERVAL)

    def tick(self):
        for name, fn in (("bots", self.check_bots), ("hub", self.check_hub), ("validate", self.check_validation),
                         ("backup", self.check_backup)):
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                self.errors = (self.errors + [f"{name}: {type(e).__name__}: {e}"[:200]])[-20:]
        self.last_run = time.time()

    # ---- state changes shared by all three bots
    def _changes(self, bot: str, new: dict):
        old = self.last.get(bot)
        self.last[bot] = new
        if not old or not old.get("up"):
            return
        label = LABELS[bot]
        if new.get("kill_switch") != old.get("kill_switch"):
            alerts.raise_alert("error" if new["kill_switch"] else "warn", bot, "kill_switch",
                               f"{label}: kill switch {'ON' if new['kill_switch'] else 'reset'}",
                               "Trading is stopped until it's reset." if new["kill_switch"] else "Kill switch cleared.",
                               cooldown=0)
        if new.get("mode") != old.get("mode"):
            alerts.raise_alert("warn", bot, "mode", f"{label} switched to {str(new.get('mode')).upper()}",
                               f"Was {old.get('mode')}.", cooldown=0)
        if new.get("trading_enabled") != old.get("trading_enabled"):
            alerts.raise_alert("info", bot, "mode", f"{label}: trading {'resumed' if new['trading_enabled'] else 'paused'}",
                               "", cooldown=0)
        if "locked" in new and "locked" in old and new["locked"] != old["locked"]:
            alerts.raise_alert("info" if not new["locked"] else "warn", bot, "mode",
                               f"{label}: trading {'locked' if new['locked'] else 'UNLOCKED'}",
                               "Its predictions have proven accurate: it can buy now." if not new["locked"] else
                               "Its predictions no longer pass the checks: no new buys until they do.", cooldown=0)
        if new.get("paused_by_check") and not old.get("paused_by_check"):
            alerts.raise_alert("warn", bot, "validation", f"{label}: live entries paused by a reality check",
                               "Recent predictions were overconfident. See the bot's Checks tab.", cooldown=0)

    def check_bots(self):
        for bot in ("cptb", "pcbp"):
            if not bots()[bot]["url"]:
                continue
            label = LABELS[bot]
            try:
                st = call(bot, "GET", "api/status", timeout=15)
                summary = (summarize_cptb_like if bot == "cptb" else summarize_pcbp)(st)
                if self.down_count.get(bot, 0) >= 2:
                    alerts.raise_alert("info", bot, "bot_down", f"{label} is back", "Answering the hub again.", cooldown=0)
                self.down_count[bot] = 0
                self._changes(bot, summary)
                if bot == "cptb":
                    self._cptb_trades_and_errors(st)
                else:
                    self._pcbp_journal(st)
            except BotError as e:
                self.down_count[bot] = self.down_count.get(bot, 0) + 1
                if self.down_count[bot] == 2:  # two misses in a row (~1 minute), not one blip
                    alerts.raise_alert("error", bot, "bot_down", f"{label} is down", e.detail, cooldown=0)
                self.last[bot] = {"up": False}

    def check_hub(self):
        st = get_settings()
        acct_mode = st.get("mode")
        from .engine import engine as hub_engine
        self._changes("hub", {"up": True, "mode": acct_mode, "kill_switch": bool(st.get("kill_switch")),
                              "locked": bool(hub_engine.status.get("trading_locked")),
                              "trading_enabled": bool(st.get("trading_enabled")),
                              "paused_by_check": bool(st.get("guard_pause"))})
        from .db import Position
        with session() as s:
            max_trade = s.scalar(select(func.max(Trade.id))) or 0
            max_pos = s.scalar(select(func.max(Position.id))) or 0
            max_err = s.scalar(select(func.max(Event.id))) or 0
            if "hub_trade" not in self.cursors:
                self.cursors.update(hub_trade=max_trade, hub_pos=max_pos, hub_err=max_err)
                return
            closed = [_closed_row(t) for t in
                      s.scalars(select(Trade).where(Trade.id > self.cursors["hub_trade"]).order_by(Trade.id)).all()]
            opened = [(p.symbol, p.qty, p.entry_price, p.cost_usd, p.mode, p.prob) for p in
                      s.scalars(select(Position).where(Position.id > self.cursors["hub_pos"]).order_by(Position.id)).all()]
            errs = [(e.id, e.message) for e in
                    s.scalars(select(Event).where(Event.id > self.cursors["hub_err"], Event.level == "error")
                              .order_by(Event.id).limit(20)).all()]
        self.cursors.update(hub_trade=max_trade, hub_pos=max_pos, hub_err=max_err)
        for row in opened:
            alerts.raise_alert("info", "hub", "trade", f"Predictions Bot BUY {row[0]}", _open_text(*row[1:]), cooldown=0)
        for row in closed:
            alerts.raise_alert("info", "hub", "trade", f"Predictions Bot SELL {row['symbol']}", _closed_text(row), cooldown=0)
        for _id, msg in errs:
            alerts.raise_alert("error", "hub", "error", "Predictions Bot error", msg[:500], key=f"hub_err:{msg[:60]}")

    def _cptb_trades_and_errors(self, st: dict):
        # buys: new bot-managed positions; sells: new closed trades
        pos = {p["id"]: p for p in st.get("positions") or [] if p.get("managed") and p.get("id")}
        if "cptb_pos" in self.cursors:
            for pid in sorted(pos):
                if pid > self.cursors["cptb_pos"]:
                    p = pos[pid]
                    alerts.raise_alert("info", "cptb", "trade", f"CPTB BUY {p.get('symbol')}",
                                       _open_text(p.get("bot_qty") or p.get("qty"), p.get("avg_entry_price"),
                                                  p.get("cost_basis"), (st.get("settings") or {}).get("mode"),
                                                  p.get("prob")), cooldown=0)
        self.cursors["cptb_pos"] = max(list(pos) + [self.cursors.get("cptb_pos", 0)])
        trades = call("cptb", "GET", "api/trades", params={"limit": 20}, timeout=15)
        ids = [t.get("id") or 0 for t in trades]
        if "cptb_trade" not in self.cursors:
            self.cursors["cptb_trade"] = max(ids, default=0)
        else:
            for t in sorted(trades, key=lambda t: t.get("id") or 0):
                if (t.get("id") or 0) > self.cursors["cptb_trade"]:
                    alerts.raise_alert("info", "cptb", "trade", f"CPTB SELL {t.get('symbol')}", _closed_text(t), cooldown=0)
            self.cursors["cptb_trade"] = max(ids + [self.cursors["cptb_trade"]])
        evs = call("cptb", "GET", "api/events", params={"limit": 20, "level": "error"}, timeout=15)
        newest = max((e.get("ts") or 0 for e in evs), default=0)
        if "cptb_err" not in self.cursors:
            self.cursors["cptb_err"] = newest
            return
        for e in sorted(evs, key=lambda e: e.get("ts") or 0):
            if (e.get("ts") or 0) > self.cursors["cptb_err"]:
                alerts.raise_alert("error", "cptb", "error", "CPTB error", str(e.get("message"))[:500],
                                   key=f"cptb_err:{str(e.get('message'))[:60]}")
        self.cursors["cptb_err"] = max(newest, self.cursors["cptb_err"])

    def _pcbp_journal(self, st: dict):
        j = call("pcbp", "GET", "api/journal", params={"limit": 200}, timeout=15)
        newest = max((e.get("ts") or 0 for e in j), default=0)
        if "pcbp_j" not in self.cursors:
            self.cursors["pcbp_j"] = newest
        else:
            for e in sorted(j, key=lambda e: e.get("ts") or 0):
                if (e.get("ts") or 0) <= self.cursors["pcbp_j"]:
                    continue
                if e.get("type") == "trade":
                    alerts.raise_alert("info", "pcbp", "trade", f"PCBP {str(e.get('side', '')).upper()} {e.get('symbol')}",
                                       f"{e.get('qty')} @ {e.get('price')} ({e.get('mode', 'paper')}), predicted "
                                       f"{(_num(e.get('predicted_return')) or 0) * 100:+.2f}%", cooldown=0)
            self.cursors["pcbp_j"] = max(newest, self.cursors["pcbp_j"])
        errs = (st.get("loop") or {}).get("errors") or []
        seen = self.cursors.get("pcbp_errs", None)
        if seen is not None:
            for e in errs:
                txt = json.dumps(e, default=str) if not isinstance(e, str) else e
                if txt not in seen:
                    alerts.raise_alert("error", "pcbp", "error", "PCBP error", txt[:500], key=f"pcbp_err:{txt[:60]}")
        self.cursors["pcbp_errs"] = {json.dumps(e, default=str) if not isinstance(e, str) else e for e in errs}

    def check_validation(self):
        if time.time() - self.last_validate < 900:
            return
        self.last_validate = time.time()
        from .api import validate as local_validate
        from .auth import ServiceUser
        res = validate_all(lambda: local_validate(ServiceUser("hub:monitor")))
        for bot, r in res["bots"].items():
            for c in r["checks"]:
                k = (bot, c["name"])
                prev = self.failing.get(k, "ok")
                if c["level"] == "fail" and prev != "fail":
                    alerts.raise_alert("warn", bot, "validation", f"{LABELS[bot]}: check failing: {c['name']}",
                                       c.get("detail", ""), key=f"val:{bot}:{c['name']}", cooldown=6 * 3600)
                elif c["level"] != "fail" and prev == "fail":
                    alerts.raise_alert("info", bot, "validation", f"{LABELS[bot]}: check passing again: {c['name']}",
                                       c.get("detail", ""), cooldown=0)
                self.failing[k] = c["level"]

    def check_backup(self):
        hour = int(get_setting("backup_hour", 3))
        if hour < 0:  # -1 = automatic backups off
            return
        lt = time.localtime()
        today = time.strftime("%Y-%m-%d")
        latest = backups.status().get("latest") or {}
        done_today = str(latest.get("name", "")).startswith(today) and latest.get("reason") == "scheduled"
        if lt.tm_hour != hour or done_today or backups.status()["running"]:
            return
        m = backups.run_backup("scheduled")
        if m.get("ok"):
            size = sum((b.get("archive_bytes") or 0) for b in m["bots"].values())
            alerts.raise_alert("info", "hub", "backup", "Backup finished",
                               f"{m['name']}: {size / 1e6:.1f} MB in {m.get('seconds')}s", cooldown=0)
        else:
            alerts.raise_alert("error", "hub", "backup", "Backup FAILED",
                               m.get("error") or "; ".join(f"{k}: {', '.join(v.get('skipped') or [])}"
                                                           for k, v in m["bots"].items()), cooldown=0)


def _closed_row(t) -> dict:
    return {"symbol": t.symbol, "qty": t.qty, "entry_price": t.entry_price, "exit_price": t.exit_price,
            "pnl": t.pnl, "pnl_pct": t.pnl_pct, "mode": t.mode, "reason": t.reason}


def _open_text(qty, price, cost, mode, prob) -> str:
    bits = [f"{_num(qty) or 0:g} @ {_num(price) or 0:,.2f}"]
    if _num(cost):
        bits.append(f"${_num(cost):,.2f}")
    if mode:
        bits.append(str(mode))
    if _num(prob) is not None:
        bits.append(f"confidence {_num(prob):.0%}")
    return " · ".join(bits)


def _closed_text(t: dict) -> str:
    bits = [f"{_num(t.get('qty')) or 0:g}: {_num(t.get('entry_price')) or 0:,.2f} → {_num(t.get('exit_price')) or 0:,.2f}"]
    if t.get("pnl") is not None:
        pct = _num(t.get("pnl_pct"))
        bits.append(f"P&L {_num(t['pnl']):+,.2f}" + (f" ({pct * 100:+.2f}%)" if pct is not None else ""))
    if t.get("mode"):
        bits.append(str(t["mode"]))
    if t.get("reason"):
        bits.append(str(t["reason"])[:80])
    return " · ".join(bits)


monitor = Monitor()
