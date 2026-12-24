"""Passwords, browser sessions, rate limits, and role dependencies."""

from __future__ import annotations

import hashlib
import secrets
from datetime import timedelta

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError, VerifyMismatchError
from fastapi import Depends, HTTPException, Request

from . import database
from .timeutil import now_kolkata


hasher = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=2)
_dummy_hash = hasher.hash(secrets.token_urlsafe(24))
SESSION_COOKIE = "fcas_session"
SHORT_SESSION = timedelta(hours=8)
REMEMBERED_SESSION = timedelta(days=14)
LOGIN_LIMIT = 5
LOGIN_WINDOW_MINUTES = 15


def hash_password(password: str) -> str:
    if len(password) < 12 or len(password) > 128:
        raise ValueError("Password must be between 12 and 128 characters.")
    return hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return hasher.verify(password_hash, password)
    except (VerificationError, VerifyMismatchError, ValueError):
        return False


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def ip_fingerprint(request: Request) -> str:
    address = request.client.host if request.client else "unknown"
    return hashlib.sha256(address.encode("utf-8")).hexdigest()


def attempt_fingerprint(email: str, request: Request) -> str:
    raw = f"{email.strip().casefold()}|{ip_fingerprint(request)}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def reserve_login_attempt(fingerprint: str) -> int | None:
    """Check and reserve a rate-limit slot atomically before expensive hashing."""
    now=now_kolkata()
    cutoff=(now-timedelta(minutes=LOGIN_WINDOW_MINUTES)).isoformat(timespec="seconds")
    with database.connection(immediate=True) as db:
        db.execute("DELETE FROM login_attempts WHERE attempted_at < ?",((now-timedelta(days=1)).isoformat(timespec="seconds"),))
        count=db.execute("SELECT COUNT(*) FROM login_attempts WHERE fingerprint=? AND attempted_at>=?",(fingerprint,cutoff)).fetchone()[0]
        if count>=LOGIN_LIMIT:return None
        return db.execute("INSERT INTO login_attempts(fingerprint,attempted_at) VALUES(?,?)",
          (fingerprint,now.isoformat(timespec="seconds"))).lastrowid


def release_successful_attempt(attempt_id:int,fingerprint:str):
    with database.connection(immediate=True) as db:
        db.execute("DELETE FROM login_attempts WHERE rowid=? AND fingerprint=?",(attempt_id,fingerprint))


def create_session(user_id: int, request: Request, remember: bool) -> tuple[str, str, str]:
    now = now_kolkata()
    expires = now + (REMEMBERED_SESSION if remember else SHORT_SESSION)
    raw_token = secrets.token_urlsafe(48)
    digest = token_digest(raw_token)
    with database.connection(immediate=True) as db:
        db.execute("DELETE FROM login_sessions WHERE expires_at<=?",(now.isoformat(timespec="seconds"),))
        db.execute("INSERT INTO login_sessions(token_hash,user_id,created_at,expires_at,last_seen_at) VALUES(?,?,?,?,?)",
                   (digest, user_id, now.isoformat(timespec="seconds"), expires.isoformat(timespec="seconds"), now.isoformat(timespec="seconds")))
        user = db.execute("SELECT role,email FROM users WHERE id=?", (user_id,)).fetchone()
        db.execute("INSERT INTO login_activity(user_id,attempted_email,role,login_at,session_hash,succeeded,ip_fingerprint) VALUES(?,?,?,?,?,1,?)",
                   (user_id, user["email"], user["role"], now.isoformat(timespec="seconds"), digest, ip_fingerprint(request)))
        database.audit(db, user_id, "login", "session", digest[:12], {"remembered": remember})
    return raw_token, digest, expires.isoformat(timespec="seconds")


def get_current_user(request: Request) -> dict:
    raw_token = request.cookies.get(SESSION_COOKIE)
    if not raw_token:
        raise HTTPException(401, "Sign in to continue.")
    digest = token_digest(raw_token)
    now = now_kolkata().isoformat(timespec="seconds")
    with database.connection() as db:
        row = db.execute("""SELECT u.id,u.email,u.role,u.is_active,u.password_change_required,s.token_hash,s.expires_at,l.full_name
          FROM login_sessions s JOIN users u ON u.id=s.user_id LEFT JOIN lecturers l ON l.user_id=u.id WHERE s.token_hash=?""", (digest,)).fetchone()
        if row is None or not row["is_active"] or row["expires_at"] <= now:
            raise HTTPException(401, "Your session has expired. Sign in again.")
        return {"id": row["id"], "email": row["email"], "role": row["role"],
                "password_change_required": bool(row["password_change_required"]), "full_name":row["full_name"], "session_hash": digest}


def require_roles(*roles: str):
    def dependency(user: dict = Depends(get_current_user)) -> dict:
        if user["role"] not in roles:
            raise HTTPException(403, "You do not have permission to access this resource.")
        if user.get("password_change_required"):
            raise HTTPException(428, "Change your temporary password before continuing.")
        return user
    return dependency


def get_active_user(user: dict = Depends(get_current_user)) -> dict:
    if user.get("password_change_required"):
        raise HTTPException(428, "Change your temporary password before continuing.")
    return user
