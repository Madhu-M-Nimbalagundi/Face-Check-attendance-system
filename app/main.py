"""Local academic attendance service: secure API plus same-origin web UI."""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

load_dotenv()

from . import admin_routes, attendance_routes, auth_routes, database, lecturer_routes, performance_routes, timetable_routes
from .recognition import FaceMatcher


ROOT = Path(__file__).resolve().parent
matcher = FaceMatcher()


@asynccontextmanager
async def lifespan(_: FastAPI):
    database.initialize()
    timetable_routes.materialize_scheduled_sessions()
    database.purge_expired_faces()
    matcher.rebuild()
    attendance_routes.set_matcher(matcher)
    yield


app = FastAPI(title="Face Check Attendance System", docs_url=None, redoc_url=None, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
app.include_router(auth_routes.router)
app.include_router(admin_routes.router)
app.include_router(lecturer_routes.router)
app.include_router(performance_routes.admin_router)
app.include_router(performance_routes.lecturer_router)
app.include_router(attendance_routes.router)
app.include_router(timetable_routes.admin_router)
app.include_router(timetable_routes.lecturer_router)
app.include_router(timetable_routes.conduct_router)
app.include_router(timetable_routes.admin_sessions_router)
app.include_router(timetable_routes.lecturer_sessions_router)


@app.middleware("http")
async def security_headers_and_csrf(request: Request, call_next):
    if request.url.path.startswith("/api/") and request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        origin = request.headers.get("origin")
        expected = f"{request.url.scheme}://{request.headers.get('host', '')}"
        if origin is None or origin.rstrip("/").lower() != expected.rstrip("/").lower():
            return JSONResponse({"detail": "Request origin check failed."}, status_code=403)
        content_length = request.headers.get("content-length")
        if content_length and content_length.isdigit() and int(content_length) > 8_000_000:
            return JSONResponse({"detail": "Request body is too large."}, status_code=413)
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(self), microphone=(), geolocation=()")
    response.headers.setdefault("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; media-src 'self' blob:; frame-ancestors 'none'; base-uri 'self'; form-action 'self'")
    response.headers.setdefault("Cache-Control", "no-store" if request.url.path.startswith("/api/") else "no-cache")
    return response


@app.get("/")
def index():
    return FileResponse(ROOT / "static" / "index.html")


@app.get("/favicon.ico")
def favicon():
    return Response(status_code=204)


@app.get("/api/health")
def health():
    with database.connection() as db:
        users = db.execute("SELECT COUNT(*) n FROM users WHERE is_active=1").fetchone()["n"]
        students = db.execute("SELECT COUNT(*) n FROM students WHERE is_active=1").fetchone()["n"]
    return {"status": "ok", "admin_setup_required": users == 0, "active_students": students,
            "encryption_key_configured": bool(os.environ.get("FACE_ENCRYPTION_KEY", "").strip()),
            "face_model_ready": matcher.ready,"face_threshold":FaceMatcher.MAX_DISTANCE}
