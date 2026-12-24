"""Local administrator setup and synthetic demonstration data commands."""

from __future__ import annotations

import argparse
import getpass
import sys

from . import database
from .crypto import new_key
from .security import hash_password
from .timeutil import now_kolkata


def prompt_password(confirm: bool = True) -> str:
    first = getpass.getpass("Password (minimum 12 characters): ")
    if confirm and first != getpass.getpass("Confirm password: "):
        raise ValueError("Passwords do not match.")
    return first


def create_admin(email: str) -> None:
    database.initialize()
    normalized = email.strip().lower()
    if "@" not in normalized or len(normalized) > 254:
        raise ValueError("Enter a valid email address.")
    password_hash = hash_password(prompt_password())
    now = now_kolkata().isoformat(timespec="seconds")
    with database.connection() as db:
        if db.execute("SELECT 1 FROM users WHERE role='admin'").fetchone():
            raise ValueError("An administrator already exists. Use set-password to recover access.")
        cursor = db.execute("INSERT INTO users(email,password_hash,role,created_at) VALUES(?,?,'admin',?)", (normalized,password_hash,now))
        database.audit(db, cursor.lastrowid, "create_admin", "user", cursor.lastrowid)
    print(f"Administrator account created: {normalized}")


def set_password(email: str) -> None:
    database.initialize()
    new_hash = hash_password(prompt_password())
    now = now_kolkata().isoformat(timespec="seconds")
    with database.connection() as db:
        user = db.execute("SELECT id FROM users WHERE email=? COLLATE NOCASE", (email.strip(),)).fetchone()
        if not user:
            raise ValueError("No account has that email address.")
        db.execute("UPDATE users SET password_hash=?,password_change_required=0 WHERE id=?", (new_hash,user["id"]))
        db.execute("DELETE FROM login_sessions WHERE user_id=?", (user["id"],))
        database.audit(db, user["id"], "password_reset_cli", "user", user["id"])
    print(f"Password updated for {email.strip()} at {now}.")


def seed_demo() -> None:
    from .college_fixture import install
    database.initialize()
    install()
    print("Fictional college added. Use set-password locally for a selected faculty account.")


def seed_sample() -> None:
    from .interview_demo import seed
    database.initialize()
    print(seed(require_empty=True))


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    admin = sub.add_parser("create-admin", help="Create the initial administrator")
    admin.add_argument("--email", required=True)
    reset = sub.add_parser("set-password", help="Reset an account password locally")
    reset.add_argument("--email", required=True)
    sub.add_parser("init-db", help="Initialize or migrate the selected database")
    sub.add_parser("seed-sample", help="Create a small fictional attendance dataset in an empty database")
    sub.add_parser("seed-demo", help="Add fictional academic records for screenshots and testing")
    sub.add_parser("new-face-key", help="Print a new biometric encryption key")
    args = parser.parse_args()
    try:
        if args.command == "create-admin":
            create_admin(args.email)
        elif args.command == "set-password":
            set_password(args.email)
        elif args.command == "init-db":
            database.initialize()
            print("Database initialized.")
        elif args.command == "seed-sample":
            seed_sample()
        elif args.command == "seed-demo":
            seed_demo()
        elif args.command == "new-face-key":
            print(new_key())
    except (ValueError, RuntimeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc


if __name__ == "__main__":
    main()
