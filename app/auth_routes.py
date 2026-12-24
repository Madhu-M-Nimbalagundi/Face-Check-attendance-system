"""Authentication endpoints and cookie/session lifecycle."""

from __future__ import annotations

import os
import re

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from . import database
from .security import (
    SESSION_COOKIE, _dummy_hash, attempt_fingerprint, create_session, get_current_user,
    hash_password, ip_fingerprint, reserve_login_attempt, release_successful_attempt, token_digest,
    verify_password,
)
from .timeutil import now_kolkata


router = APIRouter(prefix="/api/auth", tags=["authentication"])


class LoginBody(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=128)
    remember: bool = False


class PasswordBody(BaseModel):
    current_password: str | None = Field(default=None, max_length=128)
    new_password: str = Field(min_length=12, max_length=128)


class ResetBody(BaseModel):
    token: str = Field(min_length=24, max_length=200)
    new_password: str = Field(min_length=12, max_length=128)


def _set_session_cookie(response: Response, token: str, expires: str) -> None:
    remaining = max(60, int((__import__("datetime").datetime.fromisoformat(expires) - now_kolkata()).total_seconds()))
    response.set_cookie(SESSION_COOKIE, token, max_age=remaining, httponly=True, secure=os.getenv("SESSION_COOKIE_SECURE", "false").lower() == "true", samesite="strict", path="/")


@router.post("/login")
def login(body: LoginBody, request: Request, response: Response):
    email = body.email.strip().lower()
    fingerprint = attempt_fingerprint(email, request)
    attempt_id=reserve_login_attempt(fingerprint)
    if attempt_id is None:
        raise HTTPException(429, "Too many attempts. Wait 15 minutes and try again.")
    valid_email = bool(re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email))
    user = database.get_user_by_email(email) if valid_email else None
    matched = verify_password(user["password_hash"] if user else _dummy_hash, body.password)
    succeeded = bool(user and user["is_active"] and matched)
    now = now_kolkata().isoformat(timespec="seconds")
    if not succeeded:
        with database.connection() as db:
            db.execute("INSERT INTO login_activity(user_id,attempted_email,role,login_at,succeeded,ip_fingerprint) VALUES(?,?,?,?,0,?)",
                       (user["id"] if user else None, email[:254], user["role"] if user else None, now, ip_fingerprint(request)))
        raise HTTPException(401, "Email or password is incorrect.")
    release_successful_attempt(attempt_id,fingerprint)
    token, digest, expires = create_session(user["id"], request, body.remember)
    response_body = {"id": user["id"], "email": user["email"], "role": user["role"],
                     "password_change_required": bool(user["password_change_required"])}
    if user["role"]=="lecturer":
        with database.connection() as db:
            lecturer=db.execute("SELECT full_name FROM lecturers WHERE user_id=?",(user["id"],)).fetchone()
        response_body["full_name"]=lecturer[0] if lecturer else "Lecturer"
    _set_session_cookie(response, token, expires)
    response.headers["Cache-Control"] = "no-store"
    return response_body


@router.get("/me")
def who_am_i(user: dict = Depends(get_current_user)):
    return {key: value for key, value in user.items() if key != "session_hash"}


@router.post("/logout")
def logout(request: Request, response: Response, user: dict = Depends(get_current_user)):
    now = now_kolkata().isoformat(timespec="seconds")
    with database.connection() as db:
        db.execute("DELETE FROM login_sessions WHERE token_hash=?", (user["session_hash"],))
        db.execute("UPDATE login_activity SET logout_at=? WHERE session_hash=? AND logout_at IS NULL", (now, user["session_hash"]))
        database.audit(db, user["id"], "logout", "session", user["session_hash"][:12])
    response.delete_cookie(SESSION_COOKIE, path="/", httponly=True, samesite="strict", secure=os.getenv("SESSION_COOKIE_SECURE", "false").lower() == "true")
    return {"ok": True}


@router.post("/password")
def change_password(body: PasswordBody, response: Response, user: dict = Depends(get_current_user)):
    with database.connection() as db:
        row = db.execute("SELECT password_hash FROM users WHERE id=? AND is_active=1", (user["id"],)).fetchone()
        if row is None:
            raise HTTPException(401, "Account is unavailable.")
        if not user["password_change_required"] and (not body.current_password or not verify_password(row["password_hash"], body.current_password)):
            raise HTTPException(401, "Current password is incorrect.")
        new_hash = hash_password(body.new_password)
        db.execute("UPDATE users SET password_hash=?,password_change_required=0 WHERE id=?", (new_hash,user["id"]))
        db.execute("DELETE FROM login_sessions WHERE user_id=?", (user["id"],))
        database.audit(db, user["id"], "change_password", "user", user["id"])
    response.delete_cookie(SESSION_COOKIE, path="/", httponly=True, samesite="strict", secure=os.getenv("SESSION_COOKIE_SECURE", "false").lower() == "true")
    return {"ok": True, "message": "Password changed. Sign in again."}


@router.post("/reset-password")
def reset_password(body: ResetBody):
    digest = token_digest(body.token)
    now = now_kolkata().isoformat(timespec="seconds")
    with database.connection(immediate=True) as db:
        token = db.execute("SELECT user_id,expires_at,used_at FROM password_reset_tokens WHERE token_hash=?", (digest,)).fetchone()
        if token is None or token["used_at"] or token["expires_at"] <= now:
            raise HTTPException(400, "Reset token is invalid or expired.")
        db.execute("UPDATE users SET password_hash=?,password_change_required=0 WHERE id=?",
                   (hash_password(body.new_password),token["user_id"]))
        db.execute("UPDATE password_reset_tokens SET used_at=? WHERE token_hash=?", (now,digest))
        db.execute("DELETE FROM login_sessions WHERE user_id=?", (token["user_id"],))
        database.audit(db, token["user_id"], "password_reset", "user", token["user_id"])
    return {"ok": True, "message": "Password updated. You can now sign in."}
