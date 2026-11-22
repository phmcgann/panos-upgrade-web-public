"""User accounts: password hashing, the first admin account, and the audit log.

Command line, with the app's environment (inside the container):

    python -m app.users list
    python -m app.users reset-password <username>   # prints a temporary password
"""

import base64
import hashlib
import hmac
import re
import secrets
import sys

from sqlalchemy import func, select

from .models import USER_ROLES, AuditEvent, User

MIN_PASSWORD_LENGTH = 12
_USERNAME = re.compile(r"^[a-z0-9][a-z0-9._@-]{1,99}$")
_SCRYPT = {"n": 2**14, "r": 8, "p": 1}


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, dklen=32, **_SCRYPT)
    return "scrypt${n}${r}${p}${salt}${digest}".format(
        **_SCRYPT, salt=base64.b64encode(salt).decode(), digest=base64.b64encode(digest).decode())


def verify_password(password: str, stored: str | None) -> bool:
    try:
        scheme, n, r, p, salt, digest = (stored or "").split("$")
        if scheme != "scrypt":
            return False
        expected = base64.b64decode(digest)
        actual = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p),
                                dklen=len(expected))
    except ValueError:
        return False
    return hmac.compare_digest(actual, expected)


# Checked against when the username doesn't exist, so a wrong username takes as long as a wrong password
_DUMMY_HASH = hash_password(secrets.token_urlsafe(16))


def authenticate(db, username: str, password: str) -> User | None:
    user = db.scalar(select(User).where(User.username == normalize_username(username)))
    ok = verify_password(password, user.password_hash if user else _DUMMY_HASH)
    return user if user and ok and user.active else None


def normalize_username(username: str) -> str:
    return (username or "").strip().lower()


def username_problem(username: str) -> str | None:
    if not _USERNAME.match(username):
        return ("Usernames are 2 to 100 characters: lowercase letters, digits, and . _ @ -, "
                "starting with a letter or digit.")
    return None


def password_problem(password: str) -> str | None:
    if len(password) < MIN_PASSWORD_LENGTH:
        return f"Passwords need at least {MIN_PASSWORD_LENGTH} characters."
    return None


def role_problem(role: str) -> str | None:
    return None if role in USER_ROLES else "Unknown role."


def session_token(user: User) -> str:
    """Stored in the login session; changes when the password does, which signs out other sessions."""
    return hashlib.sha256(user.password_hash.encode()).hexdigest()[:16]


def active_admins(db) -> int:
    return db.scalar(select(func.count()).select_from(User).where(User.role == "admin", User.active.is_(True)))


def ensure_first_admin(db, username: str, password: str) -> User | None:
    """Create an admin account from ADMIN_USERNAME and ADMIN_PASSWORD if there are no users yet."""
    if db.scalar(select(func.count()).select_from(User)):
        return None
    user = User(username=normalize_username(username), password_hash=hash_password(password), role="admin")
    db.add(user)
    audit(db, None, "user.created", user.username, "First admin account, from ADMIN_USERNAME in .env")
    db.commit()
    return user


def audit(db, user: User | str | None, action: str, target: str = "", detail: str = "",
          address: str | None = None) -> None:
    """Add an audit event to the session; the caller commits."""
    username = user.username if isinstance(user, User) else user
    db.add(AuditEvent(username=username, action=action, target=target[:300], detail=detail, address=address))


ACTION_LABELS = {
    "login": "Logged in",
    "login.failed": "Failed login",
    "login.locked": "Login refused (too many failures)",
    "logout": "Logged out",
    "user.created": "Added user",
    "user.updated": "Changed user",
    "user.password_reset": "Reset password",
    "account.password_changed": "Changed own password",
    "client.created": "Added client",
    "client.updated": "Changed client",
    "client.deleted": "Deleted client",
    "device.created": "Added device",
    "device.updated": "Changed device",
    "device.deleted": "Deleted device",
    "panorama.import": "Imported firewalls",
    "job.readiness": "Started readiness check",
    "job.dry_run": "Started dry run",
    "job.upgrade": "Started upgrade",
    "backup.created": "Made backup",
    "backup.downloaded": "Downloaded backup",
}


# ---- command line -----------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    from .config import load_settings
    from .db import init_db, make_engine, make_sessionmaker

    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] not in ("list", "reset-password") or (argv[0] == "reset-password") != (len(argv) == 2):
        print(__doc__.split("Command line", 1)[1].split("\n", 2)[2].rstrip())
        return 2
    engine = make_engine(load_settings().database_url)
    init_db(engine)
    with make_sessionmaker(engine)() as db:
        if argv[0] == "list":
            for u in db.scalars(select(User).order_by(User.username)):
                print(f"{u.username:24} {u.role:9} {'active' if u.active else 'inactive':9} {u.full_name}")
            return 0
        user = db.scalar(select(User).where(User.username == normalize_username(argv[1])))
        if user is None:
            print(f"Error: no user named {argv[1]}.", file=sys.stderr)
            return 1
        temporary = secrets.token_urlsafe(12)
        user.password_hash = hash_password(temporary)
        user.must_change_password = True
        user.active = True
        audit(db, None, "user.password_reset", user.username, "From the command line; account re-activated")
        db.commit()
        print(f"Temporary password for {user.username}: {temporary}")
        print("They'll be asked to choose a new one when they log in.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
