import secrets
import time
from collections import defaultdict, deque

import bcrypt
import jwt
from fastapi import HTTPException, Request
from sqlalchemy import select

from . import config
from .db import User, log, session

COOKIE = config.COOKIE_NAME


def _secret() -> str:
    if config.SECRET_KEY:
        return config.SECRET_KEY
    f = config.DATA_DIR / "secret.key"
    if not f.exists():
        f.write_text(secrets.token_urlsafe(48))
    return f.read_text().strip()


SECRET = _secret()


def hash_pw(pw: str) -> str:
    return bcrypt.hashpw(pw.encode(), bcrypt.gensalt(12)).decode()


def check_pw(pw: str, h: str) -> bool:
    try:
        return bcrypt.checkpw(pw.encode(), h.encode())
    except ValueError:
        return False


def ensure_admin():
    with session() as s:
        if s.scalars(select(User)).first():
            return
        pw = config.ADMIN_PASSWORD
        generated = not pw
        if generated:
            pw = secrets.token_urlsafe(12)
        s.add(User(username=config.ADMIN_USER, password_hash=hash_pw(pw)))
    if generated:
        msg = f"Created dashboard user '{config.ADMIN_USER}' with password: {pw}  (change it in Settings)"
        print("\n" + "=" * 70 + "\n" + msg + "\n" + "=" * 70 + "\n", flush=True)
        (config.DATA_DIR / "initial_password.txt").write_text(msg + "\n")
    log(f"Created dashboard user '{config.ADMIN_USER}'")


def make_token(user: User) -> str:
    return jwt.encode({"sub": user.username, "ver": user.token_version,
                       "exp": int(time.time()) + config.SESSION_HOURS * 3600}, SECRET, algorithm="HS256")


def session_user(request: Request) -> User:
    """The logged-in user from the session cookie (no CSRF check; see current_user)."""
    tok = request.cookies.get(COOKIE)
    if not tok:
        raise HTTPException(401, "Not logged in")
    try:
        data = jwt.decode(tok, SECRET, algorithms=["HS256"])
    except jwt.PyJWTError:
        raise HTTPException(401, "Session expired")
    with session() as s:
        u = s.scalars(select(User).where(User.username == data["sub"])).first()
    if not u or u.token_version != data.get("ver"):
        raise HTTPException(401, "Session revoked")
    return u


def current_user(request: Request) -> User:
    u = session_user(request)
    # CSRF guard: state-changing calls must come from our own JS (custom header can't be sent cross-site)
    if request.method not in ("GET", "HEAD") and request.headers.get("x-requested-with") != "dashboard":
        raise HTTPException(403, "Bad request origin")
    return u


# Simple brute-force protection: 8 failed attempts per IP per 15 minutes
_fails: dict[str, deque] = defaultdict(deque)


def rate_limited(ip: str) -> bool:
    q = _fails[ip]
    while q and time.time() - q[0] > 900:
        q.popleft()
    return len(q) >= 8


def record_fail(ip: str):
    _fails[ip].append(time.time())
