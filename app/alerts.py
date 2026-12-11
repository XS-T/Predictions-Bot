"""Alerts: stored in the hub's database (the dashboard shows them and the browser can pop them up), and sent to
Discord and/or email when they're at or above the chosen level.

Configuration comes from the dashboard (Alerts page) or, as defaults, from the environment:
  ALERT_DISCORD_WEBHOOK, ALERT_EMAIL_TO, SMTP_HOST, SMTP_PORT, SMTP_SECURITY (starttls|ssl|none), SMTP_USER,
  SMTP_PASSWORD, SMTP_FROM
Secrets (webhook URL, SMTP password) are never sent back to the browser.
"""
from __future__ import annotations

import os
import smtplib
import ssl
import threading
import time
from email.message import EmailMessage

import httpx
from sqlalchemy import select

from .db import Alert, get_setting, log, now, session

LEVELS = {"info": 0, "warn": 1, "error": 2}
COLORS = {"info": 0x4CC2FF, "warn": 0xF0B429, "error": 0xEF4444}
EVENT_KINDS = {
    "bot_down": "A bot stops answering, or comes back",
    "kill_switch": "A kill switch is turned on or reset",
    "trade": "A bot buys or sells",
    "error": "Errors in a bot's log",
    "backup": "Backup failed (or succeeded, at info level)",
    "validation": "A trading/learning check starts failing",
    "mode": "A bot switches between paper and live, or trading is paused/resumed",
    "login": "Failed logins and account changes",
}
_recent: dict[str, float] = {}
_lock = threading.Lock()


def config() -> dict:
    smtp = {"host": os.getenv("SMTP_HOST", ""), "port": int(os.getenv("SMTP_PORT", "587") or 587),
            "security": os.getenv("SMTP_SECURITY", "starttls"), "user": os.getenv("SMTP_USER", ""),
            "password": os.getenv("SMTP_PASSWORD", ""), "from": os.getenv("SMTP_FROM", "")}
    smtp.update({k: v for k, v in (get_setting("alerts_smtp", {}) or {}).items() if v not in ("", None)})
    return {"discord": get_setting("alerts_discord_webhook", "") or os.getenv("ALERT_DISCORD_WEBHOOK", ""),
            "email_to": get_setting("alerts_email_to", "") or os.getenv("ALERT_EMAIL_TO", ""),
            "smtp": smtp, "min_level": get_setting("alerts_min_level", "warn"),
            "events": get_setting("alerts_events", list(EVENT_KINDS))}


def public_config() -> dict:
    """What the Alerts page shows: everything except the secrets themselves."""
    c = config()
    smtp = dict(c["smtp"])
    smtp["password_set"] = bool(smtp.pop("password", ""))
    hook = c["discord"]
    return {"discord_set": bool(hook), "discord_hint": (hook[:38] + "…") if hook else "", "email_to": c["email_to"],
            "smtp": smtp, "min_level": c["min_level"], "events": c["events"], "kinds": EVENT_KINDS}


def _discord(url: str, level: str, bot: str, title: str, message: str) -> str:
    r = httpx.post(url, json={"username": "Predictions Bot Hub", "embeds": [{
        "title": title[:250], "description": message[:3900], "color": COLORS.get(level, 0x999999),
        "footer": {"text": f"{bot.upper()} · {level}"}, "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}]},
        timeout=10)
    if r.status_code >= 300:
        raise RuntimeError(f"Discord answered {r.status_code}: {r.text[:120]}")
    return "sent"


def _email(c: dict, level: str, bot: str, title: str, message: str) -> str:
    s = c["smtp"]
    if not (s.get("host") and c["email_to"]):
        raise RuntimeError("SMTP host or recipient not set")
    msg = EmailMessage()
    msg["Subject"] = f"[{bot.upper()} {level.upper()}] {title}"[:200]
    msg["From"] = s.get("from") or s.get("user") or "bots@localhost"
    msg["To"] = c["email_to"]
    msg.set_content(f"{title}\n\n{message}\n\n— Predictions Bot Hub")
    port, sec = int(s.get("port") or 587), (s.get("security") or "starttls").lower()
    ctx = ssl.create_default_context()
    if sec == "ssl":
        srv = smtplib.SMTP_SSL(s["host"], port, timeout=15, context=ctx)
    else:
        srv = smtplib.SMTP(s["host"], port, timeout=15)
    try:
        if sec == "starttls":
            srv.starttls(context=ctx)
        if s.get("user"):
            srv.login(s["user"], s.get("password", ""))
        srv.send_message(msg)
    finally:
        try:
            srv.quit()
        except Exception:
            pass
    return "sent"


def deliver(level: str, bot: str, kind: str, title: str, message: str, force: bool = False) -> dict:
    """Send to every configured channel. Returns {channel: 'sent' | 'skipped: …' | 'failed: …'}."""
    c = config()
    out = {}
    wanted = force or (LEVELS.get(level, 0) >= LEVELS.get(c["min_level"], 1) and kind in c["events"])
    for name, ok, fn in (("discord", bool(c["discord"]), lambda: _discord(c["discord"], level, bot, title, message)),
                         ("email", bool(c["email_to"] and c["smtp"].get("host")),
                          lambda: _email(c, level, bot, title, message))):
        if not ok:
            out[name] = "skipped: not configured"
        elif not wanted:
            out[name] = "skipped: below the alert level or event not selected"
        else:
            try:
                out[name] = fn()
            except Exception as e:  # a broken channel must never break the bots
                out[name] = f"failed: {type(e).__name__}: {e}"[:200]
    out["browser"] = "shown on the dashboard"
    return out


def raise_alert(level: str, bot: str, kind: str, title: str, message: str = "", key: str | None = None,
                cooldown: int = 1800) -> int | None:
    """Record an alert and send it in the background. The same `key` is sent at most once per `cooldown` seconds."""
    k = key or f"{bot}:{kind}:{title}"
    with _lock:
        if time.time() - _recent.get(k, 0) < cooldown:
            return None
        _recent[k] = time.time()
    with session() as s:
        a = Alert(ts=now(), level=level, bot=bot, kind=kind, title=title[:200], message=message[:4000], delivery={})
        s.add(a)
        s.flush()
        aid = a.id

    def send():
        res = deliver(level, bot, kind, title, message)
        with session() as s2:
            row = s2.get(Alert, aid)
            if row is not None:
                row.delivery = res
        failed = [ch for ch, r in res.items() if str(r).startswith("failed")]
        if failed:
            log(f"Alert '{title}' couldn't be sent to {', '.join(failed)}: {res}", "warn")
    threading.Thread(target=send, daemon=True).start()
    return aid


def recent(since_id: int = 0, limit: int = 100) -> list[dict]:
    with session() as s:
        rows = s.scalars(select(Alert).where(Alert.id > since_id).order_by(Alert.id.desc()).limit(limit)).all()
        return [{"id": a.id, "ts": a.ts, "level": a.level, "bot": a.bot, "kind": a.kind, "title": a.title,
                 "message": a.message, "delivery": a.delivery} for a in rows]


def last_seen(username: str) -> int:
    return int(get_setting(f"alerts_seen:{username}", 0) or 0)


def mark_seen(username: str, alert_id: int):
    from .db import set_setting
    set_setting(f"alerts_seen:{username}", max(int(alert_id), last_seen(username)))


def unseen_count(username: str) -> int:
    from sqlalchemy import func
    with session() as s:
        return s.scalar(select(func.count(Alert.id)).where(Alert.id > last_seen(username))) or 0
