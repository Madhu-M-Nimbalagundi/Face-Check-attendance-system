"""Versioned SQLite persistence for the academic attendance application."""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .timeutil import now_kolkata

DATA_DIR = Path(os.environ.get("ATTENDANCE_DATA_DIR", Path(__file__).resolve().parents[1] / "var"))
DB_PATH = DATA_DIR / "academic.sqlite3"
SCHEMA_VERSION = 5


def connect() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


@contextmanager
def connection() -> Iterator[sqlite3.Connection]:
    conn = connect()
    try:
        conn.execute("BEGIN")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def initialize() -> None:
    statements = [
        "CREATE TABLE IF NOT EXISTS schema_version(version INTEGER NOT NULL)",
        "CREATE TABLE IF NOT EXISTS roles(name TEXT PRIMARY KEY CHECK(name IN ('admin','lecturer')))",
        "CREATE TABLE IF NOT EXISTS departments(id INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE, name TEXT NOT NULL UNIQUE, is_active INTEGER NOT NULL DEFAULT 1)",
        "CREATE TABLE IF NOT EXISTS classes(id INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE, name TEXT NOT NULL, department_id INTEGER NOT NULL REFERENCES departments(id), semester INTEGER NOT NULL CHECK(semester BETWEEN 1 AND 16), academic_year TEXT NOT NULL, is_active INTEGER NOT NULL DEFAULT 1)",
        "CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, email TEXT NOT NULL UNIQUE COLLATE NOCASE, password_hash TEXT NOT NULL, role TEXT NOT NULL REFERENCES roles(name), is_active INTEGER NOT NULL DEFAULT 1, password_change_required INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL)",
        "CREATE TABLE IF NOT EXISTS lecturers(user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE, staff_code TEXT NOT NULL UNIQUE, full_name TEXT NOT NULL)",
        "CREATE TABLE IF NOT EXISTS students(id INTEGER PRIMARY KEY, roll_number TEXT NOT NULL UNIQUE, full_name TEXT NOT NULL, email TEXT, department_id INTEGER NOT NULL REFERENCES departments(id), class_id INTEGER NOT NULL REFERENCES classes(id), is_active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL)",
        "CREATE TABLE IF NOT EXISTS subjects(id INTEGER PRIMARY KEY, subject_code TEXT NOT NULL UNIQUE, name TEXT NOT NULL, department_id INTEGER NOT NULL REFERENCES departments(id), semester INTEGER NOT NULL CHECK(semester BETWEEN 1 AND 16), warning_threshold REAL NOT NULL DEFAULT 75 CHECK(warning_threshold BETWEEN 0 AND 100), is_active INTEGER NOT NULL DEFAULT 1)",
        "CREATE TABLE IF NOT EXISTS subject_enrollments(id INTEGER PRIMARY KEY, student_id INTEGER NOT NULL REFERENCES students(id), subject_id INTEGER NOT NULL REFERENCES subjects(id), enrolled_from TEXT NOT NULL, enrolled_until TEXT, CHECK(enrolled_until IS NULL OR enrolled_until >= enrolled_from), UNIQUE(student_id,subject_id,enrolled_from))",
        "CREATE TABLE IF NOT EXISTS lecturer_subject_assignments(id INTEGER PRIMARY KEY, lecturer_user_id INTEGER NOT NULL REFERENCES lecturers(user_id), subject_id INTEGER NOT NULL REFERENCES subjects(id), class_id INTEGER NOT NULL REFERENCES classes(id), UNIQUE(lecturer_user_id,subject_id,class_id))",
        "CREATE TABLE IF NOT EXISTS timetable_entries(id INTEGER PRIMARY KEY, subject_id INTEGER NOT NULL REFERENCES subjects(id), class_id INTEGER NOT NULL REFERENCES classes(id), lecturer_user_id INTEGER NOT NULL REFERENCES lecturers(user_id), classroom TEXT NOT NULL, day_of_week INTEGER NOT NULL CHECK(day_of_week BETWEEN 0 AND 6), start_time TEXT NOT NULL, end_time TEXT NOT NULL, effective_from TEXT NOT NULL, effective_until TEXT, is_active INTEGER NOT NULL DEFAULT 1, created_by INTEGER NOT NULL REFERENCES users(id), created_at TEXT NOT NULL, CHECK(end_time>start_time), CHECK(effective_until IS NULL OR effective_until>=effective_from))",
        "CREATE TABLE IF NOT EXISTS attendance_sessions(id INTEGER PRIMARY KEY, subject_id INTEGER NOT NULL REFERENCES subjects(id), class_id INTEGER NOT NULL REFERENCES classes(id), started_at TEXT NOT NULL, ended_at TEXT, attendance_submitted_at TEXT, timetable_entry_id INTEGER REFERENCES timetable_entries(id), lecturer_user_id INTEGER REFERENCES users(id), status TEXT NOT NULL CHECK(status IN ('conducted','cancelled')), created_by INTEGER NOT NULL REFERENCES users(id), created_at TEXT NOT NULL)",
        "CREATE TABLE IF NOT EXISTS class_sessions(id INTEGER PRIMARY KEY AUTOINCREMENT, timetable_entry_id INTEGER REFERENCES timetable_entries(id) ON DELETE SET NULL, attendance_session_id INTEGER UNIQUE REFERENCES attendance_sessions(id) ON DELETE SET NULL, lecturer_user_id INTEGER NOT NULL REFERENCES users(id), subject_id INTEGER NOT NULL REFERENCES subjects(id), subject_name TEXT NOT NULL, class_id INTEGER NOT NULL REFERENCES classes(id), semester INTEGER NOT NULL, session_date TEXT NOT NULL, scheduled_start_time TEXT NOT NULL, scheduled_end_time TEXT NOT NULL, actual_started_at TEXT, actual_ended_at TEXT, session_status TEXT NOT NULL CHECK(session_status IN ('scheduled','conducted','cancelled')), attendance_status TEXT NOT NULL CHECK(attendance_status IN ('pending','submitted')), cancellation_reason TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE(timetable_entry_id,session_date))",
        "CREATE TABLE IF NOT EXISTS attendance_records(session_id INTEGER NOT NULL REFERENCES attendance_sessions(id) ON DELETE CASCADE, student_id INTEGER NOT NULL REFERENCES students(id), status TEXT NOT NULL CHECK(status IN ('present','late','absent')), method TEXT NOT NULL CHECK(method IN ('face','manual')), checked_at TEXT, marked_by INTEGER NOT NULL REFERENCES users(id), updated_at TEXT NOT NULL, PRIMARY KEY(session_id,student_id))",
        "CREATE TABLE IF NOT EXISTS login_sessions(token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, created_at TEXT NOT NULL, expires_at TEXT NOT NULL, last_seen_at TEXT NOT NULL)",
        "CREATE TABLE IF NOT EXISTS login_activity(id INTEGER PRIMARY KEY, user_id INTEGER REFERENCES users(id) ON DELETE SET NULL, attempted_email TEXT NOT NULL, role TEXT, login_at TEXT NOT NULL, logout_at TEXT, session_hash TEXT, succeeded INTEGER NOT NULL, ip_fingerprint TEXT)",
        "CREATE TABLE IF NOT EXISTS login_attempts(fingerprint TEXT NOT NULL, attempted_at TEXT NOT NULL)",
        "CREATE INDEX IF NOT EXISTS idx_login_attempts ON login_attempts(fingerprint,attempted_at)",
        "CREATE TABLE IF NOT EXISTS audit_logs(id INTEGER PRIMARY KEY, actor_user_id INTEGER REFERENCES users(id) ON DELETE SET NULL, action TEXT NOT NULL, entity_type TEXT NOT NULL, entity_id TEXT, details_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL)",
        "CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_logs(created_at DESC)",
        "CREATE TABLE IF NOT EXISTS password_reset_tokens(token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, created_at TEXT NOT NULL, expires_at TEXT NOT NULL, used_at TEXT)",
        "CREATE TABLE IF NOT EXISTS face_profiles(student_id INTEGER PRIMARY KEY REFERENCES students(id) ON DELETE CASCADE, encrypted_image BLOB NOT NULL, consent_at TEXT NOT NULL, delete_after TEXT)",
        "CREATE INDEX IF NOT EXISTS idx_students_class ON students(class_id,is_active)",
        "CREATE INDEX IF NOT EXISTS idx_enrollment_period ON subject_enrollments(subject_id,enrolled_from,enrolled_until)",
        "CREATE INDEX IF NOT EXISTS idx_session_scope ON attendance_sessions(subject_id,class_id,started_at,status)",
        "CREATE INDEX IF NOT EXISTS idx_records_student ON attendance_records(student_id,session_id)",
    ]
    with connection() as db:
        for statement in statements:
            db.execute(statement)
        version = db.execute("SELECT version FROM schema_version LIMIT 1").fetchone()
        if version is None:
            db.execute("INSERT INTO schema_version(version) VALUES (?)", (SCHEMA_VERSION,))
        elif version["version"] in (1, 2, 3, 4):
            columns = {row["name"] for row in db.execute("PRAGMA table_info(attendance_sessions)").fetchall()}
            if "ended_at" not in columns:
                db.execute("ALTER TABLE attendance_sessions ADD COLUMN ended_at TEXT")
            if "attendance_submitted_at" not in columns:
                db.execute("ALTER TABLE attendance_sessions ADD COLUMN attendance_submitted_at TEXT")
            if "timetable_entry_id" not in columns:
                db.execute("ALTER TABLE attendance_sessions ADD COLUMN timetable_entry_id INTEGER REFERENCES timetable_entries(id)")
            if "lecturer_user_id" not in columns:
                db.execute("ALTER TABLE attendance_sessions ADD COLUMN lecturer_user_id INTEGER REFERENCES users(id)")
            db.execute("""INSERT OR IGNORE INTO class_sessions(attendance_session_id,lecturer_user_id,subject_id,subject_name,class_id,semester,
              session_date,scheduled_start_time,scheduled_end_time,actual_started_at,actual_ended_at,session_status,attendance_status,created_at,updated_at)
              SELECT se.id,COALESCE(se.lecturer_user_id,te.lecturer_user_id,se.created_by),se.subject_id,s.name,se.class_id,c.semester,
                substr(se.started_at,1,10),COALESCE(te.start_time,substr(se.started_at,12,5)),COALESCE(te.end_time,substr(COALESCE(se.ended_at,se.started_at),12,5)),
                se.started_at,se.ended_at,se.status,CASE WHEN se.attendance_submitted_at IS NOT NULL THEN 'submitted' ELSE 'pending' END,se.created_at,se.created_at
              FROM attendance_sessions se JOIN subjects s ON s.id=se.subject_id JOIN classes c ON c.id=se.class_id
              LEFT JOIN timetable_entries te ON te.id=se.timetable_entry_id""")
            db.execute("UPDATE class_sessions SET timetable_entry_id=(SELECT timetable_entry_id FROM attendance_sessions WHERE id=class_sessions.attendance_session_id) WHERE attendance_session_id IS NOT NULL")
            db.execute("UPDATE class_sessions SET attendance_status='submitted' WHERE attendance_session_id IN (SELECT id FROM attendance_sessions WHERE attendance_submitted_at IS NOT NULL)")
            db.execute("UPDATE schema_version SET version=?", (SCHEMA_VERSION,))
        elif version["version"] != SCHEMA_VERSION:
            raise RuntimeError(f"Database schema {version['version']} needs a migration to {SCHEMA_VERSION}.")
        db.execute("CREATE INDEX IF NOT EXISTS idx_timetable_scope ON timetable_entries(lecturer_user_id,day_of_week,is_active)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_timetable_class ON timetable_entries(class_id,day_of_week,is_active)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_class_session_date ON class_sessions(session_date,session_status,semester)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_class_session_lecturer ON class_sessions(lecturer_user_id,session_date,session_status)")
        # Session dates are local Asia/Kolkata dates. SQLite date() converts an
        # offset timestamp to UTC, which can move a just-after-midnight class
        # to the previous day; use the ISO date prefix consistently instead.
        db.execute("DROP INDEX IF EXISTS idx_scheduled_session_unique")
        db.execute("CREATE UNIQUE INDEX idx_scheduled_session_unique ON attendance_sessions(timetable_entry_id,substr(started_at,1,10)) WHERE timetable_entry_id IS NOT NULL")
        db.execute("""CREATE TRIGGER IF NOT EXISTS trg_attendance_session_class_session_insert AFTER INSERT ON attendance_sessions BEGIN
          INSERT INTO class_sessions(timetable_entry_id,attendance_session_id,lecturer_user_id,subject_id,subject_name,class_id,semester,session_date,
            scheduled_start_time,scheduled_end_time,actual_started_at,actual_ended_at,session_status,attendance_status,created_at,updated_at)
          SELECT NEW.timetable_entry_id,NEW.id,COALESCE(NEW.lecturer_user_id,te.lecturer_user_id,NEW.created_by),NEW.subject_id,s.name,NEW.class_id,c.semester,
            substr(NEW.started_at,1,10),COALESCE(te.start_time,substr(NEW.started_at,12,5)),COALESCE(te.end_time,substr(COALESCE(NEW.ended_at,NEW.started_at),12,5)),
            NEW.started_at,NEW.ended_at,NEW.status,CASE WHEN NEW.attendance_submitted_at IS NULL THEN 'pending' ELSE 'submitted' END,NEW.created_at,NEW.created_at
          FROM subjects s JOIN classes c ON c.id=NEW.class_id LEFT JOIN timetable_entries te ON te.id=NEW.timetable_entry_id WHERE s.id=NEW.subject_id
          ON CONFLICT(timetable_entry_id,session_date) DO UPDATE SET attendance_session_id=excluded.attendance_session_id,
            lecturer_user_id=excluded.lecturer_user_id,subject_id=excluded.subject_id,subject_name=excluded.subject_name,class_id=excluded.class_id,
            semester=excluded.semester,scheduled_start_time=excluded.scheduled_start_time,scheduled_end_time=excluded.scheduled_end_time,
            actual_started_at=excluded.actual_started_at,actual_ended_at=excluded.actual_ended_at,session_status=excluded.session_status,
            attendance_status=excluded.attendance_status,updated_at=excluded.updated_at;
        END""")
        db.execute("""CREATE TRIGGER IF NOT EXISTS trg_attendance_session_class_session_update AFTER UPDATE OF status,ended_at,attendance_submitted_at ON attendance_sessions BEGIN
          UPDATE class_sessions SET session_status=NEW.status,actual_ended_at=NEW.ended_at,
            attendance_status=CASE WHEN NEW.attendance_submitted_at IS NULL THEN 'pending' ELSE 'submitted' END,updated_at=NEW.created_at
          WHERE attendance_session_id=NEW.id;
        END""")
        db.executemany("INSERT OR IGNORE INTO roles(name) VALUES (?)", [("admin",), ("lecturer",)])


def purge_expired_faces() -> int:
    today=now_kolkata().date().isoformat()
    with connection() as db:
        expired=[r["student_id"] for r in db.execute("SELECT student_id FROM face_profiles WHERE delete_after IS NOT NULL AND delete_after<?",(today,)).fetchall()]
        for student_id in expired:
            db.execute("DELETE FROM face_profiles WHERE student_id=?",(student_id,))
            audit(db,None,"retention_delete_face","student",student_id)
    return len(expired)


def audit(db: sqlite3.Connection, actor_id: int | None, action: str, entity_type: str, entity_id=None, details=None) -> None:
    db.execute(
        "INSERT INTO audit_logs(actor_user_id,action,entity_type,entity_id,details_json,created_at) VALUES(?,?,?,?,?,?)",
        (actor_id, action, entity_type, str(entity_id) if entity_id is not None else None,
         json.dumps(details or {}, ensure_ascii=False, separators=(",", ":")), now_kolkata().isoformat(timespec="seconds")),
    )


def get_user_by_email(email: str):
    with connection() as db:
        row=db.execute("SELECT * FROM users WHERE email=? COLLATE NOCASE",(email.strip(),)).fetchone()
        return dict(row) if row else None


def list_students(scope_user_id: int | None = None, subject_id: int | None = None, class_id: int | None = None) -> list[dict]:
    sql = """SELECT s.id,s.roll_number,s.full_name,s.email,s.department_id,s.class_id,c.name AS class_name,
      d.name AS department_name,s.is_active FROM students s JOIN classes c ON c.id=s.class_id
      JOIN departments d ON d.id=s.department_id WHERE s.is_active=1"""
    args: list = []
    if scope_user_id is not None:
        sql += " AND EXISTS(SELECT 1 FROM lecturer_subject_assignments a WHERE a.lecturer_user_id=? AND a.class_id=s.class_id AND a.subject_id=?)"
        args.extend([scope_user_id, subject_id])
    if class_id is not None:
        sql += " AND s.class_id=?"
        args.append(class_id)
    sql += " ORDER BY s.roll_number"
    with connection() as db:
        return [dict(r) for r in db.execute(sql, args).fetchall()]


def attendance_summary(subject_id: int, class_id: int, scope_user_id: int | None = None) -> list[dict]:
    sql = """SELECT s.id,s.roll_number,s.full_name,
      COALESCE(SUM(CASE WHEN a.status IN ('present','late') THEN 1 ELSE 0 END),0) AS attended,
      COALESCE(SUM(CASE WHEN a.status='present' THEN 1 ELSE 0 END),0) AS present_count,
      COALESCE(SUM(CASE WHEN a.status='late' THEN 1 ELSE 0 END),0) AS late_count,
      COUNT(DISTINCT se.id) AS eligible_sessions,MAX(CASE WHEN a.status IN ('present','late') THEN se.started_at END) AS last_attendance_date,MAX(a.checked_at) AS last_checkin,
      CASE WHEN COUNT(DISTINCT se.id)=0 THEN 0.0 ELSE ROUND(100.0*SUM(CASE WHEN a.status IN ('present','late') THEN 1 ELSE 0 END)/COUNT(DISTINCT se.id),1) END AS percentage
      FROM students s JOIN subject_enrollments e ON e.student_id=s.id AND e.subject_id=?
      LEFT JOIN attendance_sessions se ON se.subject_id=e.subject_id AND se.class_id=s.class_id AND se.status='conducted'
       AND substr(se.started_at,1,10)>=date(e.enrolled_from) AND (e.enrolled_until IS NULL OR substr(se.started_at,1,10)<=date(e.enrolled_until))
      LEFT JOIN attendance_records a ON a.session_id=se.id AND a.student_id=s.id
      WHERE s.is_active=1 AND s.class_id=?"""
    args: list = [subject_id, class_id]
    if scope_user_id is not None:
        sql += " AND EXISTS(SELECT 1 FROM lecturer_subject_assignments x WHERE x.lecturer_user_id=? AND x.subject_id=? AND x.class_id=s.class_id)"
        args.extend([scope_user_id, subject_id])
    sql += " GROUP BY s.id ORDER BY s.roll_number"
    with connection() as db:
        return [dict(r) for r in db.execute(sql, args).fetchall()]
