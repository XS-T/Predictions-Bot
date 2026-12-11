"""Advisors: what the other two bots think, turned into inputs this bot learns from.

* CPTB (github.com/XS-T/CPTB): every prediction it makes is stored in its database with the time it was made
  and, later, how it turned out. We read that database READ-ONLY. Its opinion at any moment is the latest
  prediction it had actually made by then, so history is honest: nothing CPTB "knows now" leaks into the past.
  If CPTB isn't predicting (stopped, or a coin it doesn't follow), its current champion model is loaded from its
  models folder and asked directly, for live decisions only.
* PCBP (github.com/XS-T/PCBP): its per-coin online models are loaded READ-ONLY and run on short candles
  (PCBP's own candle size, 1 minute by default) that this bot downloads from Alpaca, reproducing PCBP's
  predictions exactly. Each hour is summarised: its latest call, the average and direction of the last hour of
  calls, and how often it has been right over the past day.

Both bots' recent track records are inputs too, so this bot can learn when to trust each of them. Live signals are
recorded every hour (AdvisorSignal) and training prefers those recordings over replays.
"""
from __future__ import annotations

import hashlib
import os
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from . import config
from . import pcbp_compat as pc
from .db import AdvisorSignal, MinuteCandle, now, session
from .features import FEATURES

ADVISOR_FEATURES = [
    "cptb_p",        # CPTB's latest probability that a trade wins (its raw model output)
    "cptb_age_h",    # how old that prediction is, in hours
    "cptb_acc",      # how often CPTB's recent graded predictions were right
    "has_cptb",      # 1 when a CPTB opinion was available
    "pcbp_last",     # PCBP's latest predicted return (over its own short horizon)
    "pcbp_mean60",   # average of PCBP's predictions over the last hour
    "pcbp_up60",     # share of the last hour's PCBP predictions that were "up"
    "pcbp_hit24",    # how often PCBP's direction was right over the past 24 hours
    "has_pcbp",      # 1 when a PCBP opinion was available
    "agree",         # +1 both lean the same way, -1 they disagree, 0 unknown
]
ALL_FEATURES = FEATURES + ADVISOR_FEATURES
PCBP_SECONDS = {"1Min": 60, "5Min": 300, "15Min": 900, "1Hour": 3600}

status: dict = {"cptb": {}, "pcbp": {}, "minutes": {}}
_lock = threading.Lock()
_cache: dict = {}


def pcbp_bar_seconds() -> int:
    return PCBP_SECONDS.get(config.PCBP_BAR_INTERVAL, 60)


# ================================================================ CPTB (read-only database + models)

def _cptb_connect() -> sqlite3.Connection:
    """Open CPTB's SQLite database without ever writing to it. While CPTB runs (WAL files present) a plain
    read-only connection sees its live data; when CPTB is stopped cleanly the database is complete and
    unchanging, so it is opened immutable (no lock files needed on a read-only mount)."""
    p = config.CPTB_DATA_DIR / "bot.db"
    if not p.exists():
        raise FileNotFoundError(f"CPTB database not found at {p}")
    try:
        con = sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True, timeout=10)
        con.execute("select 1 from sqlite_master limit 1").fetchone()
        return con
    except sqlite3.OperationalError:
        if Path(str(p) + "-wal").exists():
            raise
        con = sqlite3.connect(f"file:{p.as_posix()}?mode=ro&immutable=1", uri=True, timeout=10)
        con.execute("select 1 from sqlite_master limit 1").fetchone()
        return con


def cptb_snapshot(max_age: float = 60.0) -> dict | None:
    """CPTB's predictions and champion model, cached for a minute. None if CPTB can't be read."""
    hit = _cache.get("cptb")
    if hit and time.time() - hit["at"] < max_age:
        return hit["snap"]
    try:
        con = _cptb_connect()
        try:
            preds = pd.read_sql_query(
                "select id, symbol, timeframe, ts, created_at, price, prob_raw, prob, model_version, horizon, "
                "resolve_ts, resolved, outcome, net_return, abstain_reason, excluded from predictions", con)
            champ = con.execute("select id, path, timeframe, horizon, metrics, created_at from models "
                                "where status = 'champion' order by id desc limit 1").fetchone()
            settings = dict(con.execute("select key, value from settings").fetchall())
        finally:
            con.close()
        import json
        champion = None
        if champ:
            metrics = json.loads(champ[4]) if champ[4] else {}
            champion = {"version": champ[0], "path": champ[1], "timeframe": champ[2], "horizon": champ[3],
                        "created_at": champ[5], "trained_until": metrics.get("trained_until"),
                        "holdout_auc": (metrics.get("holdout") or {}).get("auc"), "model_type": metrics.get("model_type")}

        def setting(k, default=None):
            try:
                return json.loads(settings[k])
            except (KeyError, ValueError, TypeError):
                return default
        snap = {"preds": preds, "champion": champion, "timeframe": setting("timeframe", "4h"),
                "symbols": setting("symbols", []), "mode": setting("mode", "paper")}
        status["cptb"] = {"ok": True, "read_at": now(), "predictions": int(len(preds)),
                          "last_prediction": int(preds["ts"].max()) if len(preds) else None,
                          "champion": champion, "timeframe": snap["timeframe"], "symbols": snap["symbols"],
                          "path": str(config.CPTB_DATA_DIR)}
    except Exception as e:  # missing mount, permissions, schema change: this bot keeps working without CPTB
        snap = None
        status["cptb"] = {"ok": False, "error": f"{type(e).__name__}: {e}", "read_at": now(),
                          "path": str(config.CPTB_DATA_DIR)}
    _cache["cptb"] = {"at": time.time(), "snap": snap}
    return snap


def _tf_hours(tf: str) -> int:
    return 4 if tf == "4h" else 1


def cptb_features(sym: str, T: np.ndarray, snap: dict | None, lookback: int) -> pd.DataFrame:
    out = pd.DataFrame({"cptb_p": np.nan, "cptb_age_h": np.nan, "cptb_acc": np.nan, "has_cptb": 0.0}, index=range(len(T)))
    if snap is None or not len(snap["preds"]):
        return out
    P = snap["preds"]
    P = P[P["excluded"].fillna(0).astype(int) == 0]
    prob = P["prob_raw"].fillna(P["prob"])
    P = P.assign(p=prob, avail=np.maximum(P["ts"].fillna(0), P["created_at"].fillna(0))).dropna(subset=["p"])
    mine = P[P["symbol"] == sym].sort_values("avail")
    if len(mine):
        avail = mine["avail"].to_numpy(float)
        i = np.searchsorted(avail, T, side="right") - 1
        ok = i >= 0
        ii = np.clip(i, 0, None)
        age = (T - avail[ii]) / 3600.0
        stale = 2 * _tf_hours(str(mine["timeframe"].iloc[-1] or snap["timeframe"])) + 1
        ok &= age <= stale
        out.loc[ok, "cptb_p"] = mine["p"].to_numpy(float)[ii][ok]
        out.loc[ok, "cptb_age_h"] = age[ok]
        out.loc[ok, "has_cptb"] = 1.0
    # track record (all coins): was CPTB right about win / no win, counted once each outcome was known
    R = P[(P["resolved"].fillna(0).astype(int) == 1) & P["outcome"].notna()].copy()
    if len(R):
        tfh = R["timeframe"].map(lambda t: _tf_hours(str(t))).fillna(4)
        R["known"] = R["resolve_ts"].fillna(R["ts"] + R["horizon"].fillna(6) * tfh * 3600)
        R = R.sort_values("known")
        hit = ((R["p"] > 0.5) == (R["outcome"].astype(int) == 1)).to_numpy(float)
        cum = np.r_[0.0, np.cumsum(hit)]
        k = np.searchsorted(R["known"].to_numpy(float), T, side="right")
        lo = np.maximum(k - lookback, 0)
        n = k - lo
        acc = np.where(n >= 10, (cum[k] - cum[lo]) / np.maximum(n, 1), np.nan)
        out["cptb_acc"] = acc
    return out


def _cptb_model(snap: dict):
    """CPTB's champion model, loaded from its (read-only) models folder. Cached by file and modification time."""
    ch = snap.get("champion") if snap else None
    if not ch or not ch.get("path"):
        return None, None
    path = config.CPTB_DATA_DIR / "models" / Path(str(ch["path"]).replace("\\", "/")).name
    try:
        key = (str(path), os.path.getmtime(path))
    except OSError:
        return None, ch
    if _cache.get("cptb_model_key") != key:
        import joblib
        try:
            _cache["cptb_model"] = joblib.load(path)
            _cache["cptb_model_key"] = key
        except Exception as e:  # a CPTB model saved by a newer, incompatible version: fall back to its database
            status["cptb"]["model_error"] = f"{type(e).__name__}: {e}"
            _cache["cptb_model"], _cache["cptb_model_key"] = None, key
    return _cache.get("cptb_model"), ch


def cptb_live(sym: str, T: int, snap: dict | None) -> float | None:
    """Ask CPTB's champion model directly about the candle that just closed (live only, never for history)."""
    from .market_data import BENCH, load_candles, tf_seconds
    from .features import build_features
    model, ch = _cptb_model(snap)
    if model is None:
        return None
    if ch.get("trained_until") and T <= int(ch["trained_until"]):
        return None  # it has already trained on this period: its opinion here wouldn't be a real prediction
    tf = ch.get("timeframe") or "4h"
    try:
        df = load_candles(sym, tf, limit=400)
        if len(df) < 250:
            return None
        f = build_features(df, None if sym == BENCH else load_candles(BENCH, tf, limit=400))
        f = f[f["ts"] + tf_seconds(tf) <= T]
        if not len(f):
            return None
        return float(model.predict_proba(f.iloc[[-1]][FEATURES])[:, 1][0])
    except Exception as e:
        status["cptb"]["model_error"] = f"{type(e).__name__}: {e}"
        return None


# ================================================================ PCBP (read-only models + short candles)

def pcbp_models() -> dict[str, pc.PCBPModel]:
    try:
        models = pc.load_models(config.PCBP_DATA_DIR)
        status["pcbp"] = {"ok": bool(models), "read_at": now(), "path": str(config.PCBP_DATA_DIR),
                          "interval": config.PCBP_BAR_INTERVAL, "horizon_bars": config.PCBP_HORIZON_BARS,
                          "models": {s: m.info for s, m in models.items()},
                          **({} if models else {"error": f"no readable PCBP models in {config.PCBP_DATA_DIR / 'models'}"})}
        return models
    except Exception as e:
        status["pcbp"] = {"ok": False, "error": f"{type(e).__name__}: {e}", "read_at": now(),
                          "path": str(config.PCBP_DATA_DIR)}
        return {}


def _synthetic_minutes(sym: str, start: int, end: int, bar: int) -> list[dict]:
    """Demo mode: short candles that wander between the stored hourly closes (deterministic per hour)."""
    from .market_data import load_candles
    h = load_candles(sym, "1h")
    if not len(h):
        return []
    rows = []
    hts, hc = h["ts"].to_numpy(int), h["close"].to_numpy(float)
    per = 3600 // bar
    for k in range(1, len(hts)):
        t0 = hts[k]
        if t0 + 3600 <= start or t0 >= end:
            continue
        seed = int(hashlib.md5(f"{sym}{t0}".encode()).hexdigest()[:8], 16)
        rng = np.random.default_rng(seed)
        a, b = np.log(hc[k - 1]), np.log(hc[k])
        steps = rng.normal(0, 0.0012, per)
        path = np.cumsum(steps)
        path = a + path - np.linspace(0, 1, per) * (path[-1] - (b - a))  # bridge: ends at the hourly close
        closes = np.exp(path)
        opens = np.r_[np.exp(a), closes[:-1]]
        for m in range(per):
            ts = int(t0 + m * bar)
            if start <= ts < end:
                hi = max(opens[m], closes[m]) * (1 + abs(rng.normal(0, 0.0004)))
                lo = min(opens[m], closes[m]) * (1 - abs(rng.normal(0, 0.0004)))
                rows.append({"ts": ts, "open": opens[m], "high": hi, "low": lo, "close": closes[m],
                             "volume": float(rng.lognormal(0, 0.6))})
    return rows


def _fetch_minutes(sym: str, start: int, end: int) -> list[dict]:
    bar = pcbp_bar_seconds()
    if config.DATA_SOURCE == "synthetic":
        return _synthetic_minutes(sym, start, end, bar)
    from .market_data import data_client
    rows = data_client().bars([sym], start, end - 1, config.PCBP_BAR_INTERVAL).get(sym, [])
    out = []
    for b in rows:
        ts = int(datetime.fromisoformat(b["t"].replace("Z", "+00:00")).timestamp())
        if start <= ts < end:
            out.append({"ts": ts, "open": float(b["o"]), "high": float(b["h"]), "low": float(b["l"]),
                        "close": float(b["c"]), "volume": float(b["v"])})
    return out


def sync_minutes(symbols: list[str], days: int, min_interval: float = 55.0) -> int:
    """Keep `days` of short candles for each coin that has a PCBP model. Cheap to call often."""
    if time.time() - _cache.get("minutes_synced", 0) < min_interval:
        return 0
    _cache["minutes_synced"] = time.time()
    bar = pcbp_bar_seconds()
    end = (now() // bar) * bar  # only fully closed candles
    keep_from = end - days * 86400
    added = 0
    for sym in [s for s in symbols if s in pcbp_models()]:
        try:
            with session() as s:
                last = s.scalar(select(func.max(MinuteCandle.ts)).where(MinuteCandle.symbol == sym))
                first = s.scalar(select(func.min(MinuteCandle.ts)).where(MinuteCandle.symbol == sym))
            start = keep_from if last is None else max(keep_from, int(last) - 2 * bar)
            rows = _fetch_minutes(sym, start, end) if start < end else []
            if first is not None and first > keep_from + 86400:  # history setting was raised: fetch the older part once
                rows = _fetch_minutes(sym, keep_from, int(first)) + rows
            with session() as s:
                for i in range(0, len(rows), 500):
                    stmt = sqlite_insert(MinuteCandle).values([{"symbol": sym, **r} for r in rows[i:i + 500]])
                    s.execute(stmt.on_conflict_do_update(
                        index_elements=["symbol", "ts"],
                        set_={k: stmt.excluded[k] for k in ("open", "high", "low", "close", "volume")}))
                s.execute(delete(MinuteCandle).where(MinuteCandle.symbol == sym, MinuteCandle.ts < keep_from - 86400))
            added += len(rows)
            status["minutes"][sym] = {"ok": True, "synced_at": now(), "added": len(rows)}
        except Exception as e:
            status["minutes"][sym] = {"ok": False, "error": f"{type(e).__name__}: {e}", "synced_at": now()}
    return added


def load_minutes(sym: str) -> pd.DataFrame:
    with session() as s:
        rows = s.execute(select(MinuteCandle.ts, MinuteCandle.open, MinuteCandle.high, MinuteCandle.low,
                                MinuteCandle.close, MinuteCandle.volume)
                         .where(MinuteCandle.symbol == sym).order_by(MinuteCandle.ts)).all()
    return pd.DataFrame(rows, columns=["ts", "open", "high", "low", "close", "volume"])


def pcbp_replay(sym: str, model: pc.PCBPModel) -> pd.DataFrame:
    """PCBP's prediction at every stored short candle (cached until new candles or a new model file)."""
    bars = load_minutes(sym)
    key = (sym, model.info["mtime"], len(bars), int(bars["ts"].iloc[-1]) if len(bars) else 0)
    hit = _cache.get(("pcbp_replay", sym))
    if hit and hit[0] == key:
        return hit[1]
    rep = pc.replay(model, bars, config.PCBP_HORIZON_BARS, pcbp_bar_seconds()) if len(bars) else pd.DataFrame(
        columns=["ts", "pred", "actual", "known_at"])
    _cache[("pcbp_replay", sym)] = (key, rep)
    return rep


def pcbp_features(sym: str, T: np.ndarray, model: pc.PCBPModel | None) -> pd.DataFrame:
    out = pd.DataFrame({"pcbp_last": np.nan, "pcbp_mean60": np.nan, "pcbp_up60": np.nan, "pcbp_hit24": np.nan,
                        "has_pcbp": 0.0}, index=range(len(T)))
    if model is None:
        return out
    rep = pcbp_replay(sym, model)
    if not len(rep):
        return out
    bar = pcbp_bar_seconds()
    ts = rep["ts"].to_numpy(float)
    pred = rep["pred"].to_numpy(float)
    ok = np.isfinite(pred)
    p0 = np.where(ok, pred, 0.0)
    c_n, c_sum, c_up = (np.r_[0, np.cumsum(x)] for x in (ok.astype(float), p0, (ok & (pred > 0)).astype(float)))
    lo = np.searchsorted(ts, T - 3600, side="left")
    hi = np.searchsorted(ts, T - bar, side="right")  # candles fully closed by the decision time
    n = c_n[hi] - c_n[lo]
    has = n > 0
    out.loc[has, "pcbp_mean60"] = ((c_sum[hi] - c_sum[lo]) / np.maximum(n, 1))[has]
    out.loc[has, "pcbp_up60"] = ((c_up[hi] - c_up[lo]) / np.maximum(n, 1))[has]
    last_i = np.clip(hi - 1, 0, None)
    last_ok = has & (hi > 0) & ok[last_i]
    out.loc[last_ok, "pcbp_last"] = pred[last_i][last_ok]
    out.loc[has, "has_pcbp"] = 1.0
    # track record: predictions from the past day whose outcome was known (its maturity candle had closed)
    act = rep["actual"].to_numpy(float)
    known = rep["known_at"].to_numpy(float) + bar
    graded = ok & np.isfinite(act)
    hit = (graded & ((pred > 0) == (act > 0))).astype(float)
    g_n, g_hit = np.r_[0, np.cumsum(graded.astype(float))], np.r_[0, np.cumsum(hit)]
    lo24 = np.searchsorted(ts, T - 86400, side="left")
    hi_k = np.searchsorted(np.maximum.accumulate(np.where(np.isfinite(known), known, np.inf)), T, side="right")
    hi_k = np.maximum(hi_k, lo24)
    gn = g_n[hi_k] - g_n[lo24]
    out["pcbp_hit24"] = np.where(gn >= 30, (g_hit[hi_k] - g_hit[lo24]) / np.maximum(gn, 1), np.nan)
    return out


# ================================================================ putting it together

def attach(f: pd.DataFrame, sym: str, tfs: int, st: dict, live: bool = False) -> pd.DataFrame:
    """Add the advisor inputs to a feature frame for one coin (rows = candles, `ts` = candle open time)."""
    f = f.copy()
    T = (f["ts"].to_numpy(float) + tfs)
    with _lock:
        snap = cptb_snapshot() if st.get("use_cptb", True) else None
        c = cptb_features(sym, T, snap, int(st.get("advisor_lookback", 50)))
        models = pcbp_models() if st.get("use_pcbp", True) else {}
        p = pcbp_features(sym, T, models.get(sym))
    for col in c.columns:
        f[col] = c[col].to_numpy()
    for col in p.columns:
        f[col] = p[col].to_numpy()
    f["source_cptb"] = np.where(f["has_cptb"] > 0, "cptb_db", "")
    f["source_pcbp"] = np.where(f["has_pcbp"] > 0, "pcbp_replay", "")
    if live and len(f) and st.get("use_cptb", True) and not f["has_cptb"].iloc[-1]:
        v = cptb_live(sym, int(T[-1]), snap)
        if v is not None:
            f.loc[f.index[-1], ["cptb_p", "cptb_age_h", "has_cptb"]] = [v, 0.0, 1.0]
            f.loc[f.index[-1], "source_cptb"] = "cptb_model"
    if not live:  # prefer what was actually recorded live at the time over a replay
        with session() as s:
            rec = s.execute(select(AdvisorSignal.ts, AdvisorSignal.values, AdvisorSignal.sources)
                            .where(AdvisorSignal.symbol == sym)).all()
        if rec:
            by_ts = {int(r[0]): (r[1] or {}, r[2] or {}) for r in rec}
            idx = [i for i, t in zip(f.index, T.astype(int)) if t in by_ts]
            for i in idx:
                vals, srcs = by_ts[int(f.at[i, "ts"] + tfs)]
                for k in ADVISOR_FEATURES[:-1]:
                    if k in vals:
                        f.at[i, k] = np.nan if vals[k] is None else vals[k]
                f.at[i, "source_cptb"] = srcs.get("cptb", f.at[i, "source_cptb"])
                f.at[i, "source_pcbp"] = "pcbp_live" if f.at[i, "has_pcbp"] else ""
    sc = np.sign(f["cptb_p"].to_numpy(float) - 0.5)
    sp = np.sign(f["pcbp_mean60"].to_numpy(float))
    f["agree"] = np.nan_to_num(sc * sp, nan=0.0)
    return f


def record_live(sym: str, T: int, row: pd.Series):
    """Store what the advisors said at this decision, so later training uses the real live values."""
    vals = {k: (None if pd.isna(row.get(k)) else float(row.get(k))) for k in ADVISOR_FEATURES}
    srcs = {"cptb": row.get("source_cptb") or "", "pcbp": "pcbp_live" if row.get("has_pcbp") else ""}
    with session() as s:
        stmt = sqlite_insert(AdvisorSignal).values(symbol=sym, ts=int(T), values=vals, sources=srcs)
        s.execute(stmt.on_conflict_do_update(index_elements=["symbol", "ts"],
                                             set_={"values": stmt.excluded["values"], "sources": stmt.excluded["sources"]}))


def report(st: dict) -> dict:
    """Everything the dashboard's Advisors tab shows."""
    snap = cptb_snapshot() if st.get("use_cptb", True) else None
    models = pcbp_models() if st.get("use_pcbp", True) else {}
    coins = {}
    for sym in st["symbols"]:
        with session() as s:
            n_min = s.scalar(select(func.count()).select_from(MinuteCandle).where(MinuteCandle.symbol == sym)) or 0
            rng = s.execute(select(func.min(MinuteCandle.ts), func.max(MinuteCandle.ts))
                            .where(MinuteCandle.symbol == sym)).first()
            last = s.scalars(select(AdvisorSignal).where(AdvisorSignal.symbol == sym)
                             .order_by(AdvisorSignal.ts.desc()).limit(1)).first()
            n_live = s.scalar(select(func.count()).select_from(AdvisorSignal).where(AdvisorSignal.symbol == sym)) or 0
        coins[sym] = {"pcbp_model": sym in models, "cptb_follows": sym in ((snap or {}).get("symbols") or []),
                      "short_candles": n_min, "short_from": rng[0] if rng else None, "short_to": rng[1] if rng else None,
                      "live_signals": n_live, "latest": ({"ts": last.ts, **(last.values or {}), "sources": last.sources}
                                                         if last else None)}
    return {"cptb": {**status.get("cptb", {}), "enabled": bool(st.get("use_cptb", True))},
            "pcbp": {**status.get("pcbp", {}), "enabled": bool(st.get("use_pcbp", True))},
            "minutes": status.get("minutes", {}), "coins": coins, "features": ADVISOR_FEATURES}
