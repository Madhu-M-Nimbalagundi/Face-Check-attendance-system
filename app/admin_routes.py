"""Institution-wide administration APIs."""

from __future__ import annotations

import secrets
from datetime import date, timedelta
from io import BytesIO
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from fastapi.responses import Response

from . import database
from .security import hash_password, require_roles, token_digest
from .timeutil import now_kolkata


router = APIRouter(prefix="/api/admin", tags=["administrator"])
admin_only = Depends(require_roles("admin"))


class DepartmentIn(BaseModel):
    code: str = Field(min_length=2, max_length=20)
    name: str = Field(min_length=2, max_length=100)


class ClassIn(BaseModel):
    code: str = Field(min_length=2, max_length=24)
    name: str = Field(min_length=2, max_length=80)
    department_id: int = Field(gt=0)
    semester: int = Field(ge=1, le=16)
    academic_year: str = Field(min_length=4, max_length=12)


class SubjectIn(BaseModel):
    subject_code: str = Field(min_length=2, max_length=24)
    name: str = Field(min_length=2, max_length=100)
    department_id: int = Field(gt=0)
    semester: int = Field(ge=1, le=16)
    warning_threshold: float = Field(default=75, ge=0, le=100)


class StudentIn(BaseModel):
    roll_number: str = Field(min_length=1, max_length=32)
    full_name: str = Field(min_length=2, max_length=100)
    email: str | None = Field(default=None, max_length=254)
    department_id: int = Field(gt=0)
    class_id: int = Field(gt=0)


class LecturerIn(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    full_name: str = Field(min_length=2, max_length=100)
    staff_code: str = Field(min_length=1, max_length=32)


class AssignmentIn(BaseModel):
    subject_id: int = Field(gt=0)
    class_id: int = Field(gt=0)


class EnrollmentIn(BaseModel):
    subject_id: int = Field(gt=0)
    enrolled_from: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    enrolled_until: str | None = Field(default=None,pattern=r"^\d{4}-\d{2}-\d{2}$")


class StudentAttendanceCorrectionIn(BaseModel):
    session_id: int = Field(gt=0)
    status: Literal["present", "late", "absent"]
    reason: str = Field(min_length=1, max_length=500)


def _integrity_error(exc: Exception) -> HTTPException:
    if "UNIQUE constraint failed" in str(exc):
        return HTTPException(409, "A record with that code or assignment already exists.")
    if "FOREIGN KEY constraint failed" in str(exc):
        return HTTPException(422, "The selected department, class, subject, or user is invalid.")
    return HTTPException(400, "The record could not be saved.")


@router.get("/overview")
def overview(user: dict = admin_only):
    today = now_kolkata().date().isoformat()
    with database.connection() as db:
        total_students = db.execute("SELECT COUNT(*) n FROM students WHERE is_active=1").fetchone()["n"]
        total_lecturers = db.execute("SELECT COUNT(*) n FROM lecturers l JOIN users u ON u.id=l.user_id WHERE u.is_active=1").fetchone()["n"]
        total_subjects = db.execute("SELECT COUNT(*) n FROM subjects WHERE is_active=1").fetchone()["n"]
        total_sessions = db.execute("SELECT COUNT(*) n FROM attendance_sessions WHERE status='conducted'").fetchone()["n"]
        present = db.execute("SELECT COUNT(*) n FROM attendance_records a JOIN attendance_sessions s ON s.id=a.session_id WHERE s.status='conducted' AND substr(s.started_at,1,10)=? AND a.status IN ('present','late')", (today,)).fetchone()["n"]
        absent = db.execute("SELECT COUNT(*) n FROM attendance_records a JOIN attendance_sessions s ON s.id=a.session_id WHERE s.status='conducted' AND substr(s.started_at,1,10)=? AND a.status='absent'", (today,)).fetchone()["n"]
        eligible = db.execute("SELECT COUNT(*) n FROM subject_enrollments e JOIN attendance_sessions s ON s.subject_id=e.subject_id AND s.status='conducted' JOIN students st ON st.id=e.student_id AND st.class_id=s.class_id WHERE substr(s.started_at,1,10)>=date(e.enrolled_from) AND (e.enrolled_until IS NULL OR substr(s.started_at,1,10)<=date(e.enrolled_until)) AND substr(s.started_at,1,10)=?", (today,)).fetchone()["n"]
        pending_submissions = db.execute("SELECT COUNT(*) n FROM attendance_sessions WHERE status='conducted' AND attendance_submitted_at IS NULL").fetchone()["n"]
    return {"students":total_students,"lecturers":total_lecturers,"subjects":total_subjects,"sessions":total_sessions,
            "present_today":present,"absent_today":absent,"attendance_today":round(100*present/eligible,1) if eligible else 0,
            "pending_attendance_submissions":pending_submissions}


@router.get("/activity/logins")
def login_activity(user: dict=admin_only,limit: int=Query(default=100,ge=1,le=500)):
    with database.connection() as db:
        return [dict(r) for r in db.execute("SELECT id,user_id,attempted_email,role,login_at,logout_at,succeeded FROM login_activity ORDER BY login_at DESC LIMIT ?",(limit,)).fetchall()]


@router.get("/activity/audit")
def audit_activity(user: dict=admin_only,limit: int=Query(default=100,ge=1,le=500)):
    with database.connection() as db:
        return [dict(r) for r in db.execute("""SELECT a.id,a.actor_user_id,u.email actor_email,a.action,a.entity_type,a.entity_id,a.details_json,a.created_at
          FROM audit_logs a LEFT JOIN users u ON u.id=a.actor_user_id ORDER BY a.created_at DESC,a.id DESC LIMIT ?""",(limit,)).fetchall()]


@router.get("/departments")
def departments(user: dict = admin_only):
    with database.connection() as db:
        return [dict(r) for r in db.execute("SELECT * FROM departments ORDER BY name").fetchall()]


@router.post("/departments", status_code=201)
def create_department(body: DepartmentIn, user: dict = admin_only):
    with database.connection() as db:
        try:
            cur = db.execute("INSERT INTO departments(code,name) VALUES(?,?)", (body.code.strip().upper(),body.name.strip()))
        except Exception as exc: raise _integrity_error(exc) from exc
        database.audit(db,user["id"],"create","department",cur.lastrowid,{"code":body.code})
    return {"id":cur.lastrowid,"code":body.code.strip().upper(),"name":body.name.strip()}


@router.patch("/departments/{department_id}")
def update_department(department_id:int,body:DepartmentIn,user:dict=admin_only):
    with database.connection() as db:
        try:cur=db.execute("UPDATE departments SET code=?,name=? WHERE id=?",(body.code.strip().upper(),body.name.strip(),department_id))
        except Exception as exc:raise _integrity_error(exc) from exc
        if not cur.rowcount:raise HTTPException(404,"Department not found.")
        database.audit(db,user["id"],"update","department",department_id)
    return {"ok":True}


@router.get("/classes")
def classes(user: dict = admin_only):
    with database.connection() as db:
        return [dict(r) for r in db.execute("SELECT c.*,d.name department_name FROM classes c JOIN departments d ON d.id=c.department_id ORDER BY d.name,c.semester,c.name").fetchall()]


@router.post("/classes", status_code=201)
def create_class(body: ClassIn, user: dict = admin_only):
    with database.connection() as db:
        try:
            cur=db.execute("INSERT INTO classes(code,name,department_id,semester,academic_year) VALUES(?,?,?,?,?)",(body.code.strip().upper(),body.name.strip(),body.department_id,body.semester,body.academic_year.strip()))
        except Exception as exc: raise _integrity_error(exc) from exc
        database.audit(db,user["id"],"create","class",cur.lastrowid)
    return {"id":cur.lastrowid}


@router.patch("/classes/{class_id}")
def update_class(class_id:int,body:ClassIn,user:dict=admin_only):
    with database.connection() as db:
        try:cur=db.execute("UPDATE classes SET code=?,name=?,department_id=?,semester=?,academic_year=? WHERE id=?",(body.code.strip().upper(),body.name.strip(),body.department_id,body.semester,body.academic_year.strip(),class_id))
        except Exception as exc:raise _integrity_error(exc) from exc
        if not cur.rowcount:raise HTTPException(404,"Class not found.")
        database.audit(db,user["id"],"update","class",class_id)
    return {"ok":True}


@router.get("/subjects")
def subjects(user: dict = admin_only):
    with database.connection() as db:
        return [dict(r) for r in db.execute("SELECT s.*,d.name department_name FROM subjects s JOIN departments d ON d.id=s.department_id ORDER BY s.name").fetchall()]


@router.post("/subjects", status_code=201)
def create_subject(body: SubjectIn, user: dict = admin_only):
    with database.connection() as db:
        try:
            cur=db.execute("INSERT INTO subjects(subject_code,name,department_id,semester,warning_threshold) VALUES(?,?,?,?,?)",(body.subject_code.strip().upper(),body.name.strip(),body.department_id,body.semester,body.warning_threshold))
        except Exception as exc: raise _integrity_error(exc) from exc
        database.audit(db,user["id"],"create","subject",cur.lastrowid)
    return {"id":cur.lastrowid}


@router.patch("/subjects/{subject_id}")
def update_subject(subject_id:int,body:SubjectIn,user:dict=admin_only):
    with database.connection() as db:
        try:cur=db.execute("UPDATE subjects SET subject_code=?,name=?,department_id=?,semester=?,warning_threshold=? WHERE id=?",(body.subject_code.strip().upper(),body.name.strip(),body.department_id,body.semester,body.warning_threshold,subject_id))
        except Exception as exc:raise _integrity_error(exc) from exc
        if not cur.rowcount:raise HTTPException(404,"Subject not found.")
        database.audit(db,user["id"],"update","subject",subject_id,{"warning_threshold":body.warning_threshold})
    return {"ok":True}


@router.delete("/subjects/{subject_id}")
def deactivate_subject(subject_id:int,user:dict=admin_only):
    with database.connection() as db:
        cur=db.execute("UPDATE subjects SET is_active=0 WHERE id=? AND is_active=1",(subject_id,))
        if not cur.rowcount:raise HTTPException(404,"Subject not found or already inactive.")
        database.audit(db,user["id"],"deactivate","subject",subject_id)
    return {"ok":True}


@router.get("/students")
def students(user: dict = admin_only, search: str = Query(default="",max_length=100), class_id: int | None = None):
    result=database.list_students(class_id=class_id)
    term=search.strip().casefold()
    return [r for r in result if not term or term in r["roll_number"].casefold() or term in r["full_name"].casefold()]


@router.post("/students", status_code=201)
def create_student(body: StudentIn, user: dict = admin_only):
    if body.email and "@" not in body.email: raise HTTPException(422,"Enter a valid student email.")
    if body.email and len(body.email)>254: raise HTTPException(422,"Email is too long.")
    now=now_kolkata().isoformat(timespec="seconds")
    with database.connection() as db:
        class_row=db.execute("SELECT department_id FROM classes WHERE id=? AND is_active=1",(body.class_id,)).fetchone()
        if class_row is None or class_row["department_id"]!=body.department_id: raise HTTPException(422,"Class must belong to the selected department.")
        try:
            cur=db.execute("INSERT INTO students(roll_number,full_name,email,department_id,class_id,created_at) VALUES(?,?,?,?,?,?)",(body.roll_number.strip().upper(),body.full_name.strip(),body.email.strip().lower() if body.email else None,body.department_id,body.class_id,now))
        except Exception as exc: raise _integrity_error(exc) from exc
        database.audit(db,user["id"],"create","student",cur.lastrowid,{"roll_number":body.roll_number})
    return {"id":cur.lastrowid}


@router.patch("/students/{student_id}")
def update_student(student_id: int, body: StudentIn, user: dict = admin_only):
    with database.connection() as db:
        current=db.execute("SELECT * FROM students WHERE id=?",(student_id,)).fetchone()
        if current is None: raise HTTPException(404,"Student not found.")
        cls=db.execute("SELECT department_id FROM classes WHERE id=?",(body.class_id,)).fetchone()
        if cls is None or cls["department_id"]!=body.department_id: raise HTTPException(422,"Class must belong to the selected department.")
        try:
            db.execute("UPDATE students SET roll_number=?,full_name=?,email=?,department_id=?,class_id=? WHERE id=?",(body.roll_number.strip().upper(),body.full_name.strip(),body.email,body.department_id,body.class_id,student_id))
        except Exception as exc: raise _integrity_error(exc) from exc
        database.audit(db,user["id"],"update","student",student_id,{"before_class":current["class_id"],"after_class":body.class_id})
    return {"ok":True}


@router.delete("/students/{student_id}")
def deactivate_student(student_id: int, user: dict = admin_only):
    with database.connection() as db:
        cur=db.execute("UPDATE students SET is_active=0 WHERE id=? AND is_active=1",(student_id,))
        if not cur.rowcount: raise HTTPException(404,"Student not found or already inactive.")
        database.audit(db,user["id"],"deactivate","student",student_id)
    return {"ok":True}


@router.get("/students/{student_id}/history")
def student_history(student_id: int, user: dict = admin_only):
    with database.connection() as db:
        if not db.execute("SELECT 1 FROM students WHERE id=?",(student_id,)).fetchone(): raise HTTPException(404,"Student not found.")
        return [dict(r) for r in db.execute("""SELECT se.started_at,se.status session_status,s.subject_code,s.name subject_name,a.status,a.method,a.checked_at
          FROM attendance_sessions se JOIN subjects s ON s.id=se.subject_id
          LEFT JOIN attendance_records a ON a.session_id=se.id AND a.student_id=?
          WHERE se.class_id=(SELECT class_id FROM students WHERE id=?) ORDER BY se.started_at DESC""",(student_id,student_id)).fetchall()]


def _validate_student_attendance_dates(from_date, to_date):
    if from_date and to_date and from_date > to_date:
        raise HTTPException(422, "Start date must not be after end date.")


def _student_attendance_data(db, student_id: int, semester: int | None, academic_year: str | None,
                             from_date, to_date):
    profile = db.execute("""SELECT st.id,st.roll_number,st.full_name,st.email,st.department_id,st.class_id,
        d.code department_code,d.name department_name,c.code class_code,c.name class_name,
        c.semester class_semester,c.academic_year,EXISTS(SELECT 1 FROM face_profiles fp WHERE fp.student_id=st.id) has_face_profile
        FROM students st JOIN departments d ON d.id=st.department_id JOIN classes c ON c.id=st.class_id
        WHERE st.id=?""", (student_id,)).fetchone()
    if profile is None:
        raise HTTPException(404, "Student not found.")

    semester_clause = " AND s.semester=?" if semester is not None else ""
    year_clause = " AND c.academic_year=?" if academic_year else ""
    date_clause = ""
    filters: list = [student_id]
    if semester is not None: filters.append(semester)
    if academic_year: filters.append(academic_year)
    if from_date:
        date_clause += " AND substr(sess.started_at,1,10)>=date(?)"
        filters.append(from_date.isoformat())
    if to_date:
        date_clause += " AND substr(sess.started_at,1,10)<=date(?)"
        filters.append(to_date.isoformat())

    rows = [dict(row) for row in db.execute(f"""WITH selected_subjects AS (
        SELECT DISTINCT s.id subject_id,s.subject_code,s.name subject_name,s.semester,s.warning_threshold,c.academic_year
        FROM subject_enrollments e JOIN subjects s ON s.id=e.subject_id
        JOIN students st ON st.id=e.student_id JOIN classes c ON c.id=st.class_id
        WHERE e.student_id=?{semester_clause}{year_clause}
      ), eligible_sessions AS (
        SELECT DISTINCT s.id subject_id,sess.id session_id,sess.started_at
        FROM subject_enrollments e JOIN subjects s ON s.id=e.subject_id
        JOIN students st ON st.id=e.student_id JOIN classes c ON c.id=st.class_id
        JOIN attendance_sessions sess ON sess.subject_id=s.id AND sess.class_id=st.class_id AND sess.status='conducted'
          AND substr(sess.started_at,1,10)>=date(e.enrolled_from)
          AND (e.enrolled_until IS NULL OR substr(sess.started_at,1,10)<=date(e.enrolled_until))
        WHERE e.student_id=?{semester_clause}{year_clause}{date_clause}
      )
      SELECT ss.subject_id,ss.subject_code,ss.subject_name,ss.semester,ss.academic_year,ss.warning_threshold,
        COUNT(DISTINCT es.session_id) classes_held,
        COUNT(DISTINCT CASE WHEN ar.status IN ('present','late') THEN es.session_id END) attended,
        COUNT(DISTINCT CASE WHEN ar.status='absent' OR (es.session_id IS NOT NULL AND ar.status IS NULL) THEN es.session_id END) absent,
        MAX(CASE WHEN ar.status IN ('present','late') THEN es.started_at END) last_attended_at,
        CASE WHEN COUNT(DISTINCT es.session_id)=0 THEN 0.0 ELSE ROUND(100.0*COUNT(DISTINCT CASE WHEN ar.status IN ('present','late') THEN es.session_id END)/COUNT(DISTINCT es.session_id),1) END percentage
      FROM selected_subjects ss LEFT JOIN eligible_sessions es ON es.subject_id=ss.subject_id
      LEFT JOIN attendance_records ar ON ar.session_id=es.session_id AND ar.student_id=?
      GROUP BY ss.subject_id ORDER BY ss.semester,ss.subject_code""",
      (*filters[:1], *filters[1:1+(semester is not None)+(bool(academic_year))],
       *filters[:1], *filters[1:1+(semester is not None)+(bool(academic_year))],
       *filters[1+(semester is not None)+(bool(academic_year)):], student_id)).fetchall()]

    subject_count = db.execute(f"""SELECT COUNT(DISTINCT s.id) n FROM subject_enrollments e
        JOIN subjects s ON s.id=e.subject_id JOIN students st ON st.id=e.student_id
        JOIN classes c ON c.id=st.class_id WHERE e.student_id=?{semester_clause}{year_clause}""",
        tuple(filters[:1 + (semester is not None) + bool(academic_year)])).fetchone()["n"]
    held = sum(row["classes_held"] for row in rows)
    attended = sum(row["attended"] for row in rows)
    profile_data = dict(profile)
    profile_data.update({"total_subjects": subject_count, "classes_conducted": held,
        "classes_attended": attended, "classes_missed": max(0, held-attended),
        "attendance_percentage": round(100.0*attended/held, 1) if held else 0.0,
        "semesters": [r["semester"] for r in db.execute("""SELECT DISTINCT s.semester FROM subject_enrollments e
          JOIN subjects s ON s.id=e.subject_id WHERE e.student_id=? ORDER BY s.semester""", (student_id,)).fetchall()],
        "academic_years": [r["academic_year"] for r in db.execute("""SELECT DISTINCT c.academic_year FROM subject_enrollments e
          JOIN students st ON st.id=e.student_id JOIN classes c ON c.id=st.class_id WHERE e.student_id=? ORDER BY c.academic_year""", (student_id,)).fetchall()]})
    return profile_data, rows


@router.get("/students/{student_id}/attendance-overview")
def student_attendance_overview(student_id: int, semester: int | None = Query(default=None, ge=1, le=16),
        academic_year: str | None = Query(default=None, min_length=4, max_length=12),
        from_date: date | None = None, to_date: date | None = None, user: dict = admin_only):
    _validate_student_attendance_dates(from_date, to_date)
    with database.connection() as db:
        profile, subjects = _student_attendance_data(db, student_id, semester, academic_year, from_date, to_date)
    return {"student": profile, "subjects": subjects,
        "warnings": [row for row in subjects if row["classes_held"] and row["percentage"] < row["warning_threshold"]],
        "filters": {"semester": semester, "academic_year": academic_year,
                    "from_date": from_date.isoformat() if from_date else None,
                    "to_date": to_date.isoformat() if to_date else None}}


@router.get("/students/{student_id}/attendance-history")
def student_subject_attendance_history(student_id: int, subject_id: int = Query(gt=0),
        semester: int | None = Query(default=None, ge=1, le=16), academic_year: str | None = Query(default=None, min_length=4, max_length=12),
        from_date: date | None = None, to_date: date | None = None, user: dict = admin_only):
    _validate_student_attendance_dates(from_date, to_date)
    with database.connection() as db:
        profile = db.execute("SELECT class_id FROM students WHERE id=?", (student_id,)).fetchone()
        if profile is None: raise HTTPException(404, "Student not found.")
        clauses = ["e.student_id=?", "e.subject_id=?", "sess.class_id=?", "sess.status='conducted'",
                   "substr(sess.started_at,1,10)>=date(e.enrolled_from)", "(e.enrolled_until IS NULL OR substr(sess.started_at,1,10)<=date(e.enrolled_until))"]
        args = [student_id, subject_id, profile["class_id"]]
        if semester is not None: clauses.append("s.semester=?"); args.append(semester)
        if academic_year: clauses.append("c.academic_year=?"); args.append(academic_year)
        if from_date: clauses.append("substr(sess.started_at,1,10)>=date(?)"); args.append(from_date.isoformat())
        if to_date: clauses.append("substr(sess.started_at,1,10)<=date(?)"); args.append(to_date.isoformat())
        rows = [dict(row) for row in db.execute(f"""SELECT DISTINCT sess.id session_id,sess.started_at,
          COALESCE(ar.status,'absent') attendance_status,COALESCE(ar.method,'unmarked') method,ar.checked_at,
          ar.marked_by,sess.created_by,ar.updated_at
          FROM subject_enrollments e JOIN subjects s ON s.id=e.subject_id
          JOIN students st ON st.id=e.student_id JOIN classes c ON c.id=st.class_id
          JOIN attendance_sessions sess ON sess.subject_id=e.subject_id AND sess.class_id=st.class_id
          LEFT JOIN attendance_records ar ON ar.session_id=sess.id AND ar.student_id=st.id
          WHERE {' AND '.join(clauses)} ORDER BY sess.started_at DESC""", args).fetchall()]
        allowed = db.execute("SELECT 1 FROM subject_enrollments WHERE student_id=? AND subject_id=?", (student_id, subject_id)).fetchone()
        if not allowed: raise HTTPException(404, "Subject enrollment not found for this student.")
        return rows


@router.post("/students/{student_id}/attendance-corrections")
def correct_student_attendance(student_id: int, body: StudentAttendanceCorrectionIn, user: dict = admin_only):
    reason = body.reason.strip()
    if len(reason) < 5: raise HTTPException(422, "Enter a correction reason of at least five characters.")
    now = now_kolkata().isoformat(timespec="seconds")
    with database.connection() as db:
        row = db.execute("""SELECT sess.subject_id,sess.class_id,sess.status session_status,
            ar.status old_status,e.student_id FROM attendance_sessions sess
            JOIN students st ON st.id=? AND st.class_id=sess.class_id
            JOIN subject_enrollments e ON e.student_id=st.id AND e.subject_id=sess.subject_id
              AND substr(sess.started_at,1,10)>=date(e.enrolled_from) AND (e.enrolled_until IS NULL OR substr(sess.started_at,1,10)<=date(e.enrolled_until))
            LEFT JOIN attendance_records ar ON ar.session_id=sess.id AND ar.student_id=st.id
            WHERE sess.id=?""", (student_id, body.session_id)).fetchone()
        if not row: raise HTTPException(404, "Eligible student session not found.")
        if row["session_status"] != "conducted": raise HTTPException(422, "Cancelled sessions cannot be corrected.")
        db.execute("""INSERT INTO attendance_records(session_id,student_id,status,method,checked_at,marked_by,updated_at)
            VALUES(?,?,?,'manual',?,?,?) ON CONFLICT(session_id,student_id) DO UPDATE SET
            status=excluded.status,method='manual',checked_at=excluded.checked_at,marked_by=excluded.marked_by,updated_at=excluded.updated_at""",
            (body.session_id, student_id, body.status, now if body.status in ("present", "late") else None, user["id"], now))
        database.audit(db, user["id"], "admin_correct_attendance", "attendance_record",
            f"{body.session_id}:{student_id}", {"before": row["old_status"], "after": body.status,
            "reason": reason, "session_id": body.session_id, "student_id": student_id})
    return {"ok": True, "status": body.status, "updated_at": now}


@router.get("/students/{student_id}/attendance-export")
def export_student_attendance(student_id: int, format: Literal["xlsx", "pdf"] = "xlsx",
        semester: int | None = Query(default=None, ge=1, le=16), academic_year: str | None = Query(default=None),
        from_date: date | None = None, to_date: date | None = None, user: dict = admin_only):
    _validate_student_attendance_dates(from_date, to_date)
    with database.connection() as db:
        student, subjects = _student_attendance_data(db, student_id, semester, academic_year, from_date, to_date)
        history = []
        for subject in subjects:
            filters = [student["class_id"], student_id, subject["subject_id"]]
            date_sql = ""
            if from_date:
                date_sql += " AND substr(sess.started_at,1,10)>=date(?)"; filters.append(from_date.isoformat())
            if to_date:
                date_sql += " AND substr(sess.started_at,1,10)<=date(?)"; filters.append(to_date.isoformat())
            rows = db.execute("""SELECT DISTINCT sess.started_at,COALESCE(ar.status,'absent') attendance_status,
                COALESCE(ar.method,'unmarked') method,ar.checked_at FROM subject_enrollments e
                JOIN attendance_sessions sess ON sess.subject_id=e.subject_id AND sess.class_id=? AND sess.status='conducted'
                  AND substr(sess.started_at,1,10)>=date(e.enrolled_from) AND (e.enrolled_until IS NULL OR substr(sess.started_at,1,10)<=date(e.enrolled_until))
                LEFT JOIN attendance_records ar ON ar.session_id=sess.id AND ar.student_id=e.student_id
                WHERE e.student_id=? AND e.subject_id=?""" + date_sql + " ORDER BY sess.started_at DESC", filters).fetchall()
            for row in rows:
                history.append({"subject_code": subject["subject_code"], "subject_name": subject["subject_name"], **dict(row)})
    summary_columns = ["Subject", "Semester", "Academic year", "Classes held", "Attended", "Absent", "Percentage", "Threshold"]
    detail_columns = ["Subject code", "Subject name", "Session time", "Status", "Method", "Check-in time"]
    safe = lambda value: ("'" + str(value) if str(value).lstrip().startswith(("=", "+", "-", "@")) else str(value))
    if format == "xlsx":
        from openpyxl import Workbook
        book=Workbook(); overview=book.active; overview.title="Overview"
        overview.append(["Student", safe(student["full_name"])]); overview.append(["Roll number", safe(student["roll_number"])])
        overview.append(["Department", safe(student["department_name"])]); overview.append(["Class", safe(student["class_name"])])
        overview.append(["Overall attendance", f"{student['attendance_percentage']}%"])
        overview.append(["Subjects enrolled", student["total_subjects"]]); overview.append(["Classes conducted", student["classes_conducted"]])
        overview.append(["Classes attended", student["classes_attended"]]); overview.append(["Classes missed", student["classes_missed"]]); overview.append([])
        overview.append(summary_columns)
        for row in subjects:
            overview.append([safe(f"{row['subject_code']} · {row['subject_name']}"),row["semester"],safe(row["academic_year"]),row["classes_held"],row["attended"],row["absent"],f"{row['percentage']}%",f"{row['warning_threshold']}%"])
        detail=book.create_sheet("Session history"); detail.append(detail_columns)
        for row in history:
            detail.append([safe(row["subject_code"]),safe(row["subject_name"]),safe(row["started_at"]),safe(row["attendance_status"]),safe(row["method"]),safe(row["checked_at"] or "")])
        stream=BytesIO(); book.save(stream)
        return Response(stream.getvalue(),media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition":f"attachment; filename=student-{student_id}-attendance.xlsx"})
    from html import escape
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import landscape, letter
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
    from reportlab.lib.styles import getSampleStyleSheet
    style=[("BACKGROUND",(0,0),(-1,0),colors.HexColor("#172a45")),("TEXTCOLOR",(0,0),(-1,0),colors.white),
        ("GRID",(0,0),(-1,-1),.25,colors.HexColor("#ccd4df")),("FONTSIZE",(0,0),(-1,-1),7),
        ("ROWBACKGROUNDS",(0,1),(-1,-1),[colors.white,colors.HexColor("#f1f4f8")])]
    stream=BytesIO(); doc=SimpleDocTemplate(stream,pagesize=landscape(letter),title=f"Attendance report - {student['roll_number']}")
    styles=getSampleStyleSheet()
    summary_data=[summary_columns]+[[f"{r['subject_code']} · {r['subject_name']}",str(r["semester"]),r["academic_year"],str(r["classes_held"]),str(r["attended"]),str(r["absent"]),f"{r['percentage']}%",f"{r['warning_threshold']}%"] for r in subjects]
    detail_data=[detail_columns]+[[row["subject_code"],row["subject_name"],row["started_at"],row["attendance_status"],row["method"],row["checked_at"] or "—"] for row in history]
    summary_table=Table(summary_data,repeatRows=1); summary_table.setStyle(TableStyle(style))
    detail_table=Table(detail_data,repeatRows=1); detail_table.setStyle(TableStyle(style))
    student_line=escape(f"{student['full_name']} · {student['roll_number']} · {student['department_name']} · {student['class_name']}")
    metrics=escape(f"Overall {student['attendance_percentage']}% · {student['classes_attended']} attended / {student['classes_conducted']} held · {student['classes_missed']} missed")
    doc.build([Paragraph(student_line,styles["Heading2"]),Paragraph(metrics,styles["Normal"]),Spacer(1,10),Paragraph("Subject summary",styles["Heading3"]),summary_table,Spacer(1,14),Paragraph("Session history",styles["Heading3"]),detail_table])
    return Response(stream.getvalue(),media_type="application/pdf",headers={"Content-Disposition":f"attachment; filename=student-{student_id}-attendance.pdf"})


@router.post("/students/{student_id}/enrollments", status_code=201)
def enroll_student(student_id: int, body: EnrollmentIn, user: dict = admin_only):
    with database.connection() as db:
        student=db.execute("SELECT department_id,class_id FROM students WHERE id=? AND is_active=1",(student_id,)).fetchone()
        subject=db.execute("SELECT department_id,semester FROM subjects WHERE id=? AND is_active=1",(body.subject_id,)).fetchone()
        cls=db.execute("SELECT semester FROM classes WHERE id=?",(student["class_id"],)).fetchone() if student else None
        if not student or not subject: raise HTTPException(404,"Active student and subject are required.")
        if student["department_id"]!=subject["department_id"] or cls["semester"]!=subject["semester"]: raise HTTPException(422,"Subject department and semester must match the student's class.")
        try:
            if body.enrolled_until and body.enrolled_until<body.enrolled_from:raise HTTPException(422,"Enrollment end date must be on or after its start date.")
            overlap=db.execute("SELECT 1 FROM subject_enrollments WHERE student_id=? AND subject_id=? AND date(enrolled_from)<=date(COALESCE(?, '9999-12-31')) AND (enrolled_until IS NULL OR date(enrolled_until)>=date(?))",(student_id,body.subject_id,body.enrolled_until,body.enrolled_from)).fetchone()
            if overlap:raise HTTPException(409,"This enrollment period overlaps an existing subject enrollment.")
            cur=db.execute("INSERT INTO subject_enrollments(student_id,subject_id,enrolled_from,enrolled_until) VALUES(?,?,?,?)",(student_id,body.subject_id,body.enrolled_from,body.enrolled_until))
        except Exception as exc: raise _integrity_error(exc) from exc
        database.audit(db,user["id"],"enroll_student","subject_enrollment",cur.lastrowid,{"student":student_id,"subject":body.subject_id,"from":body.enrolled_from})
    return {"id":cur.lastrowid}


@router.get("/enrollments")
def list_enrollments(user: dict = admin_only, subject_id: int | None = None):
    sql="""SELECT e.id,e.student_id,st.roll_number,st.full_name,e.subject_id,s.subject_code,s.name subject_name,e.enrolled_from,e.enrolled_until
      FROM subject_enrollments e JOIN students st ON st.id=e.student_id JOIN subjects s ON s.id=e.subject_id"""
    args=[]
    if subject_id is not None: sql+=" WHERE e.subject_id=?"; args.append(subject_id)
    sql+=" ORDER BY s.subject_code,st.roll_number"
    with database.connection() as db: return [dict(r) for r in db.execute(sql,args).fetchall()]


@router.patch("/enrollments/{enrollment_id}")
def update_enrollment(enrollment_id:int,body:EnrollmentIn,user:dict=admin_only):
    if body.enrolled_until and body.enrolled_until<body.enrolled_from:raise HTTPException(422,"Enrollment end date must be on or after its start date.")
    with database.connection() as db:
        current=db.execute("SELECT student_id,subject_id FROM subject_enrollments WHERE id=?",(enrollment_id,)).fetchone()
        if not current:raise HTTPException(404,"Subject enrollment not found.")
        overlap=db.execute("SELECT 1 FROM subject_enrollments WHERE student_id=? AND subject_id=? AND id<>? AND date(enrolled_from)<=date(COALESCE(?, '9999-12-31')) AND (enrolled_until IS NULL OR date(enrolled_until)>=date(?))",(current["student_id"],current["subject_id"],enrollment_id,body.enrolled_until,body.enrolled_from)).fetchone()
        if overlap:raise HTTPException(409,"This enrollment period overlaps another period.")
        db.execute("UPDATE subject_enrollments SET enrolled_from=?,enrolled_until=? WHERE id=?",(body.enrolled_from,body.enrolled_until,enrollment_id))
        database.audit(db,user["id"],"update","subject_enrollment",enrollment_id,{"enrolled_from":body.enrolled_from,"enrolled_until":body.enrolled_until})
    return {"ok":True}


@router.get("/lecturers")
def lecturers(user: dict = admin_only):
    with database.connection() as db:
        rows=db.execute("SELECT u.id,u.email,u.is_active,u.password_change_required,l.staff_code,l.full_name FROM users u JOIN lecturers l ON l.user_id=u.id ORDER BY l.full_name").fetchall()
        return [dict(r) for r in rows]


@router.post("/lecturers", status_code=201)
def create_lecturer(body: LecturerIn, user: dict = admin_only):
    email=body.email.strip().lower()
    if "@" not in email: raise HTTPException(422,"Enter a valid lecturer email.")
    temporary="Fcas-"+secrets.token_urlsafe(18)
    now=now_kolkata().isoformat(timespec="seconds")
    with database.connection() as db:
        try:
            cur=db.execute("INSERT INTO users(email,password_hash,role,password_change_required,created_at) VALUES(?,?,'lecturer',1,?)",(email,hash_password(temporary),now))
            lecturer_id=cur.lastrowid
            db.execute("INSERT INTO lecturers(user_id,staff_code,full_name) VALUES(?,?,?)",(lecturer_id,body.staff_code.strip().upper(),body.full_name.strip()))
        except Exception as exc: raise _integrity_error(exc) from exc
        database.audit(db,user["id"],"create","lecturer",lecturer_id,{"email":email})
    return {"user_id":lecturer_id,"email":email,"temporary_password":temporary,"must_change_password":True}


@router.patch("/lecturers/{lecturer_id}")
def update_lecturer(lecturer_id: int, body: LecturerIn, user: dict = admin_only):
    with database.connection() as db:
        try:
            cur=db.execute("UPDATE users SET email=? WHERE id=? AND role='lecturer'",(body.email.strip().lower(),lecturer_id))
            if not cur.rowcount: raise HTTPException(404,"Lecturer not found.")
            db.execute("UPDATE lecturers SET staff_code=?,full_name=? WHERE user_id=?",(body.staff_code.strip().upper(),body.full_name.strip(),lecturer_id))
        except HTTPException: raise
        except Exception as exc: raise _integrity_error(exc) from exc
        database.audit(db,user["id"],"update","lecturer",lecturer_id)
    return {"ok":True}


@router.delete("/lecturers/{lecturer_id}")
def deactivate_lecturer(lecturer_id: int, user: dict = admin_only):
    with database.connection() as db:
        cur=db.execute("UPDATE users SET is_active=0 WHERE id=? AND role='lecturer' AND is_active=1",(lecturer_id,))
        if not cur.rowcount: raise HTTPException(404,"Lecturer not found or already inactive.")
        db.execute("DELETE FROM login_sessions WHERE user_id=?",(lecturer_id,))
        database.audit(db,user["id"],"deactivate","lecturer",lecturer_id)
    return {"ok":True}


@router.post("/lecturers/{lecturer_id}/assignments", status_code=201)
def assign_subject(lecturer_id: int, body: AssignmentIn, user: dict = admin_only):
    with database.connection() as db:
        lecturer=db.execute("SELECT 1 FROM lecturers l JOIN users u ON u.id=l.user_id WHERE l.user_id=? AND u.is_active=1",(lecturer_id,)).fetchone()
        subject=db.execute("SELECT department_id,semester FROM subjects WHERE id=? AND is_active=1",(body.subject_id,)).fetchone()
        cls=db.execute("SELECT department_id,semester FROM classes WHERE id=? AND is_active=1",(body.class_id,)).fetchone()
        if not lecturer or not subject or not cls: raise HTTPException(404,"Select an active lecturer, subject, and class.")
        if subject["department_id"]!=cls["department_id"] or subject["semester"]!=cls["semester"]: raise HTTPException(422,"Subject and class department/semester must match.")
        try: cur=db.execute("INSERT INTO lecturer_subject_assignments(lecturer_user_id,subject_id,class_id) VALUES(?,?,?)",(lecturer_id,body.subject_id,body.class_id))
        except Exception as exc: raise _integrity_error(exc) from exc
        database.audit(db,user["id"],"assign_subject","lecturer_subject",cur.lastrowid,{"lecturer":lecturer_id,"subject":body.subject_id,"class":body.class_id})
    return {"id":cur.lastrowid}


@router.get("/assignments")
def assignments(user: dict = admin_only):
    with database.connection() as db:
        return [dict(r) for r in db.execute("""SELECT a.id,a.lecturer_user_id,l.full_name lecturer_name,a.subject_id,s.subject_code,s.name subject_name,a.class_id,c.code class_code,c.name class_name
          FROM lecturer_subject_assignments a JOIN lecturers l ON l.user_id=a.lecturer_user_id JOIN subjects s ON s.id=a.subject_id JOIN classes c ON c.id=a.class_id ORDER BY l.full_name,s.name""").fetchall()]


@router.delete("/assignments/{assignment_id}")
def remove_assignment(assignment_id: int,user: dict = admin_only):
    with database.connection() as db:
        cur=db.execute("DELETE FROM lecturer_subject_assignments WHERE id=?",(assignment_id,))
        if not cur.rowcount: raise HTTPException(404,"Assignment not found.")
        database.audit(db,user["id"],"remove_assignment","lecturer_subject",assignment_id)
    return {"ok":True}


@router.post("/users/{target_user_id}/reset-token")
def issue_reset_token(target_user_id: int,user: dict = admin_only):
    token=secrets.token_urlsafe(40)
    digest=token_digest(token)
    now=now_kolkata()
    expires=now+timedelta(minutes=30)
    with database.connection() as db:
        target=db.execute("SELECT email FROM users WHERE id=? AND is_active=1",(target_user_id,)).fetchone()
        if not target: raise HTTPException(404,"Active account not found.")
        db.execute("DELETE FROM password_reset_tokens WHERE user_id=?",(target_user_id,))
        db.execute("INSERT INTO password_reset_tokens(token_hash,user_id,created_at,expires_at) VALUES(?,?,?,?)",(digest,target_user_id,now.isoformat(timespec="seconds"),expires.isoformat(timespec="seconds")))
        database.audit(db,user["id"],"issue_reset_token","user",target_user_id,{"email":target["email"]})
    return {"email":target["email"],"token":token,"expires_at":expires.isoformat(timespec="seconds"),"one_time_display":True}
