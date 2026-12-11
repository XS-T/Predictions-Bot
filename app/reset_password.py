"""Get back into the dashboard from the command line (run inside the hub's container):

  python -m app.reset_password NEW_PASSWORD               reset the first admin's password
  python -m app.reset_password NEW_PASSWORD --reset-2fa   ...and turn off its 2FA, so it's set up again at sign-in
  python -m app.reset_password NEW_PASSWORD --user NAME   another account (it's also re-enabled and made admin)
"""
import argparse
import sys

from sqlalchemy import select

from .auth import hash_pw
from .db import User, init_db, session

if __name__ == "__main__":
    ap = argparse.ArgumentParser(prog="python -m app.reset_password")
    ap.add_argument("password")
    ap.add_argument("--user", default=None)
    ap.add_argument("--reset-2fa", action="store_true")
    a = ap.parse_args()
    if len(a.password) < 10:
        sys.exit("Use at least 10 characters")
    init_db()
    with session() as s:
        if a.user:
            u = s.scalars(select(User).where(User.username == a.user)).first()
        else:
            u = s.scalars(select(User).where((User.role == "admin") | (User.role.is_(None))).order_by(User.id)).first()
        if not u:
            sys.exit("No such user" if a.user else "No admin yet — just start the bot; it creates one from the stack settings")
        u.password_hash = hash_pw(a.password)
        u.token_version = (u.token_version or 0) + 1
        u.disabled = False
        if a.user:
            u.role = "admin"
        if a.reset_2fa:
            u.totp_enabled, u.totp_secret, u.totp_last_step = False, None, None
        print(f"Password reset for '{u.username}'{' and 2FA turned off' if a.reset_2fa else ''}. All its sessions are signed out.")
