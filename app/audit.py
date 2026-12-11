"""Audit log: every login attempt and every change made from the dashboard, with secrets removed."""
from __future__ import annotations

import json
import re

import jwt
from sqlalchemy import select

from .db import AuditLog, User, now, session

REDACT = re.compile(r"pass|code|secret|token|webhook|smtp_password|key", re.I)


def _redact(v, depth=0):
    if depth > 4:
        return "…"
    if isinstance(v, dict):
        return {k: ("***" if REDACT.search(str(k)) and v[k] not in ("", None, False) else _redact(v[k], depth + 1))
                for k in list(v)[:40]}
    if isinstance(v, list):
        return [_redact(x, depth + 1) for x in v[:40]]
    if isinstance(v, str):
        return v[:300]
    return v


def write(username: str | None, role: str | None, ip: str, bot: str, action: str, status: str, details=None):
    with session() as s:
        s.add(AuditLog(ts=now(), username=(username or "?")[:64], role=role, ip=(ip or "?")[:64], bot=bot[:16],
                       action=action[:120], status=str(status)[:16], details=_redact(details) if details else None))


def _who(request) -> tuple[str | None, str | None]:
    from .auth import COOKIE, SECRET, role_of
    tok = request.cookies.get(COOKIE)
    if not tok:
        return None, None
    try:
        sub = jwt.decode(tok, SECRET, algorithms=["HS256"])["sub"]
    except jwt.PyJWTError:
        return None, None
    with session() as s:
        u = s.scalars(select(User).where(User.username == sub)).first()
    return (sub, role_of(u)) if u else (sub, None)


def record_request(request, body: bytes, status_code: int):
    path = request.url.path
    parts = path.split("/")
    if path.startswith("/api/bot/") and len(parts) > 3:
        bot, action = parts[3], "/".join(parts[4:])
    elif path.startswith("/api/hub/"):
        bot, action = "all", path[len("/api/hub/"):]
    else:
        bot, action = "hub", path[len("/api/"):]
    details = None
    if body:
        try:
            details = json.loads(body[:8192])
        except ValueError:
            details = {"body": f"{len(body)} bytes"}
    user, role = _who(request)
    ip = request.client.host if request.client else "?"
    result = "ok" if status_code < 400 else ("denied" if status_code in (401, 403) else f"error {status_code}")
    write(user, role, ip, bot, action, result, details)


def query(limit: int = 200, user: str | None = None, bot: str | None = None, before_id: int | None = None) -> list[dict]:
    with session() as s:
        q = select(AuditLog).order_by(AuditLog.id.desc()).limit(min(max(limit, 1), 1000))
        if user:
            q = q.where(AuditLog.username == user)
        if bot:
            q = q.where(AuditLog.bot == bot)
        if before_id:
            q = q.where(AuditLog.id < before_id)
        return [{"id": a.id, "ts": a.ts, "user": a.username, "role": a.role, "ip": a.ip, "bot": a.bot,
                 "action": a.action, "status": a.status, "details": a.details} for a in s.scalars(q).all()]
