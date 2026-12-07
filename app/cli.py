"""Local administrator setup and synthetic demonstration data commands."""

from __future__ import annotations

import argparse
import getpass
import secrets
import sys
from datetime import timedelta

from . import database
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
    database.initialize()
    with database.connection() as db:
        if not db.execute("SELECT 1 FROM users WHERE role='admin'").fetchone():
            raise ValueError("Create the first administrator before seeding demonstration data.")
        if db.execute("SELECT 1 FROM departments WHERE code='DEMO' OR code='D-SYN' ").fetchone():
            raise ValueError("Synthetic demonstration data already exists.")
        department_id = db.execute("INSERT INTO departments(code,name) VALUES('D-SYN','Sample Studies')").lastrowid
        class_id = db.execute("INSERT INTO classes(code,name,department_id,semester,academic_year) VALUES('SYN-1A','Sample Class A',?,1,'2026-27')", (department_id,)).lastrowid
        subject_id = db.execute("INSERT INTO subjects(subject_code,name,department_id,semester) VALUES('SYN101','Sample Foundations',?,1)", (department_id,)).lastrowid
        lecturer_password = "Demo-" + secrets.token_urlsafe(18)
        now = now_kolkata()
        lecturer_id = db.execute("INSERT INTO users(email,password_hash,role,created_at,password_change_required) VALUES(?,?, 'lecturer',?,1)",
                                 ("lecturer.sample@example.invalid",hash_password(lecturer_password),now.isoformat(timespec="seconds"))).lastrowid
        db.execute("INSERT INTO lecturers(user_id,staff_code,full_name) VALUES(?,?,?)", (lecturer_id,"SYN-T01","Taylor Example"))
        db.execute("INSERT INTO lecturer_subject_assignments(lecturer_user_id,subject_id,class_id) VALUES(?,?,?)", (lecturer_id,subject_id,class_id))
        roster = [("SYN-001","Alex Sample"),("SYN-002","Bailey Example"),("SYN-003","Casey Fiction"),("SYN-004","Drew Placeholder"),("SYN-005","Emery Sample"),("SYN-006","Finley Example")]
        student_ids = []
        for roll, name in roster:
            student_id = db.execute("INSERT INTO students(roll_number,full_name,department_id,class_id,created_at) VALUES(?,?,?,?,?)",
                                    (roll,name,department_id,class_id,now.isoformat(timespec="seconds"))).lastrowid
            student_ids.append(student_id)
            db.execute("INSERT INTO subject_enrollments(student_id,subject_id,enrolled_from) VALUES(?,?,?)",
                       (student_id,subject_id,(now.date()-timedelta(days=30)).isoformat()))
        for day_offset, present_indices in [(2,{0,1,2,4,5}),(1,{0,2,3,4})]:
            start = now - timedelta(days=day_offset)
            session_id = db.execute("INSERT INTO attendance_sessions(subject_id,class_id,started_at,status,created_by,created_at) VALUES(?,?,?,'conducted',?,?)",
                                    (subject_id,class_id,start.isoformat(timespec="seconds"),lecturer_id,now.isoformat(timespec="seconds"))).lastrowid
            for index, student_id in enumerate(student_ids):
                status = "present" if index in present_indices else "absent"
                db.execute("INSERT INTO attendance_records(session_id,student_id,status,method,checked_at,marked_by,updated_at) VALUES(?,?,?,'manual',?,?,?)",
                           (session_id,student_id,status,start.isoformat(timespec="seconds") if status=="present" else None,lecturer_id,now.isoformat(timespec="seconds")))
        database.audit(db, None, "seed_synthetic_demo", "department", department_id)
    print("Synthetic academic records added (fictional identities only).")
    print("Temporary lecturer sign-in: lecturer.sample@example.invalid")
    print(f"Temporary password (shown once): {lecturer_password}")
    print("The lecturer must change the password after signing in.")


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    admin = sub.add_parser("create-admin", help="Create the initial administrator")
    admin.add_argument("--email", required=True)
    reset = sub.add_parser("set-password", help="Reset an account password locally")
    reset.add_argument("--email", required=True)
    sub.add_parser("seed-demo", help="Add fictional academic records for screenshots and testing")
    sub.add_parser("new-face-key", help="Print a new biometric encryption key")
    args = parser.parse_args()
    try:
        if args.command == "create-admin": create_admin(args.email)
        elif args.command == "set-password": set_password(args.email)
        elif args.command == "seed-demo": seed_demo()
        elif args.command == "new-face-key": print(__import__("app.crypto",fromlist=["new_key"]).new_key())
    except (ValueError, RuntimeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc


if __name__ == "__main__":
    main()
