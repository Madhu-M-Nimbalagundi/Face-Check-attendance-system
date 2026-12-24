"""Prospective automatic attendance after a successfully completed camera window."""
from datetime import datetime, timedelta
import math
import os
from zoneinfo import ZoneInfo

from . import database
from .recognition import FaceMatcher

IST = ZoneInfo("Asia/Kolkata")


def enabled():
    return os.getenv("CHECKPOINT_AUTO_FINALIZE", "true").lower() == "true"


def initialize(db):
    # Additive tables intentionally leave all pre-existing run rows unmarked.
    db.execute("""CREATE TABLE IF NOT EXISTS automatic_checkpoint_runs(
        run_id INTEGER PRIMARY KEY REFERENCES checkpoint_runs(id), distance_limit REAL NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS automatic_checkpoint_evidence(
        run_id INTEGER NOT NULL REFERENCES automatic_checkpoint_runs(run_id),
        class_session_id INTEGER NOT NULL REFERENCES class_sessions(id),
        student_id INTEGER NOT NULL REFERENCES students(id),
        observed_at TEXT NOT NULL, distance REAL NOT NULL,
        PRIMARY KEY(run_id,class_session_id,student_id))""")


def register(db, run_id):
    if enabled():
        try:
            configured=float(os.getenv("CHECKPOINT_FINALIZE_MAX_DISTANCE", str(FaceMatcher.MAX_DISTANCE)))
        except ValueError:
            return
        limit=min(FaceMatcher.MAX_DISTANCE,configured)
        if math.isfinite(configured) and math.isfinite(limit) and limit > 0:
            db.execute("INSERT OR IGNORE INTO automatic_checkpoint_runs VALUES(?,?)", (run_id, limit))


def policy(db, run_id):
    return db.execute("SELECT distance_limit FROM automatic_checkpoint_runs WHERE run_id=?", (run_id,)).fetchone()


def as_time(value):
    try:
        result = datetime.fromisoformat(value)
        return result if result.tzinfo else None
    except (TypeError, ValueError):
        return None


def class_window(session, observed):
    """Academic dates and period bounds are local; observations carry offsets."""
    local = observed.astimezone(IST)
    if local.date().isoformat() != session["session_date"]:
        return None
    if session["timetable_entry_id"] is not None:
        start = datetime.fromisoformat(session["session_date"]+"T"+session["scheduled_start_time"]).replace(tzinfo=IST)
        end = datetime.fromisoformat(session["session_date"]+"T"+session["scheduled_end_time"]).replace(tzinfo=IST)
        if session["actual_ended_at"]:
            actual_end = as_time(session["actual_ended_at"])
            if actual_end is not None:
                end = min(end, actual_end)
        actual_start = as_time(session["actual_started_at"])
        if actual_start is not None and observed < actual_start:
            return None
        return start if start <= observed < end else None
    # An ad hoc conducted class has a real start and optional actual end.
    start = as_time(session["actual_started_at"])
    end = as_time(session["actual_ended_at"])
    return start if session["session_status"] == "conducted" and start and start <= observed and (end is None or observed < end) else None


def applicable(db, run, student, observed):
    """Only unique, still-authorized, linked subject/class/teacher occurrences."""
    if not observed or not as_time(run["starts_at"]) <= observed < as_time(run["ends_at"]):
        return []
    if db.execute("SELECT 1 FROM academic_holidays WHERE enabled AND holiday_date=?", (run["local_date"],)).fetchone():
        return []
    rows = db.execute("""SELECT cs.*,t.is_active timetable_active FROM checkpoint_run_sessions rs
        JOIN class_sessions cs ON cs.id=rs.class_session_id
        LEFT JOIN timetable_entries t ON t.id=cs.timetable_entry_id
        JOIN students st ON st.id=? AND st.is_active=1
        WHERE rs.run_id=? AND cs.session_date=? AND cs.session_status IN ('scheduled','conducted')
          AND cs.attendance_status='pending'
          AND (cs.timetable_entry_id IS NULL OR t.is_active=1)
          AND EXISTS(SELECT 1 FROM checkpoint_mappings m WHERE m.rule_id=?
           AND m.subject_id=cs.subject_id AND m.class_id=cs.class_id AND m.lecturer_user_id=cs.lecturer_user_id
           AND (m.timetable_entry_id IS NULL OR m.timetable_entry_id=cs.timetable_entry_id))
          AND EXISTS(SELECT 1 FROM lecturer_subject_assignments a JOIN users u ON u.id=a.lecturer_user_id
           WHERE a.subject_id=cs.subject_id AND a.class_id=cs.class_id AND a.lecturer_user_id=cs.lecturer_user_id AND u.is_active)
          AND EXISTS(SELECT 1 FROM classes c JOIN departments d ON d.id=c.department_id JOIN subjects su ON su.id=cs.subject_id
            WHERE c.id=cs.class_id AND c.is_active AND d.is_active AND su.is_active)
          AND ((cs.session_status='conducted' AND EXISTS(SELECT 1 FROM attendance_records ar
              JOIN attendance_sessions se ON se.id=ar.session_id WHERE ar.session_id=cs.attendance_session_id
              AND ar.student_id=st.id AND se.status='conducted' AND se.attendance_submitted_at IS NULL))
           OR (cs.session_status='scheduled' AND st.class_id=cs.class_id AND EXISTS(
             SELECT 1 FROM subject_enrollments en WHERE en.student_id=st.id AND en.subject_id=cs.subject_id
             AND en.enrolled_from<=cs.session_date AND (en.enrolled_until IS NULL OR en.enrolled_until>=cs.session_date))))""",
         (student,run["id"],run["local_date"],run["rule_id"])).fetchall()
    from .checkpoint_worker import laptop_rule
    portable = laptop_rule(db,run["rule_id"])
    counts = {}
    for row in rows:
        key = (row["subject_id"],row["class_id"],row["lecturer_user_id"])
        counts[key] = counts.get(key,0)+1
    eligible = []
    for row in rows:
        key = (row["subject_id"],row["class_id"],row["lecturer_user_id"])
        if counts[key] != 1:
            continue
        if row["timetable_entry_id"] is not None and not portable and (row["classroom_name"] or "").casefold()!=run["classroom"].casefold():
            continue
        start = class_window(row,observed)
        if start is not None:
            # Preserve the existing actual-start grace rule for manually
            # conducted classes. Auto-opened lessons use timetable start.
            if row["session_status"]=="conducted" and not db.execute(
                "SELECT 1 FROM audit_logs WHERE action='checkpoint_conducted' AND entity_type='class_session' AND entity_id=?",
                (str(row["id"]),)).fetchone():
                start=as_time(row["actual_started_at"]) or start
            eligible.append((row,start))
    return eligible


def observe(db,run,student,distance,observed_at):
    limit = policy(db,run["id"])
    if not limit or run["state"]!="open" or not math.isfinite(distance) or not 0<=distance<=limit[0]:
        return
    for session,_start in applicable(db,run,student,as_time(observed_at)):
        db.execute("""INSERT OR IGNORE INTO automatic_checkpoint_evidence
            VALUES(?,?,?,?,?)""",(run["id"],session["id"],student,observed_at,distance))


def open_lesson(db,session,run,observed,now):
    """Attendance capture supplies today's conduct evidence. Snapshot the roster."""
    if session["session_status"]=="conducted":
        return session["attendance_session_id"]
    students=db.execute("""SELECT st.id FROM students st JOIN subject_enrollments e ON e.student_id=st.id
        WHERE st.class_id=? AND st.is_active=1 AND e.subject_id=? AND e.enrolled_from<=?
        AND (e.enrolled_until IS NULL OR e.enrolled_until>=?) GROUP BY st.id""",
        (session["class_id"],session["subject_id"],session["session_date"],session["session_date"])).fetchall()
    if not students:return None
    # The dated timetable occurrence is unique. Preserve observed time and
    # retain the scheduled start separately for the late-arrival calculation.
    if db.execute("SELECT 1 FROM attendance_sessions WHERE timetable_entry_id=? AND substr(started_at,1,10)=?",
                  (session["timetable_entry_id"],session["session_date"])).fetchone():return None
    sid=db.execute("""INSERT INTO attendance_sessions(subject_id,class_id,started_at,timetable_entry_id,
        lecturer_user_id,status,created_by,created_at) VALUES(?,?,?,?,?,'conducted',?,?)""",
        (session["subject_id"],session["class_id"],observed.astimezone(IST).isoformat(timespec="seconds"),
         session["timetable_entry_id"],session["lecturer_user_id"],run["created_by"],now)).lastrowid
    db.executemany("""INSERT INTO attendance_records(session_id,student_id,status,method,marked_by,updated_at)
        VALUES(?,?,'pending','manual',?,?)""",[(sid,s[0],run["created_by"],now) for s in students])
    database.audit(db,None,"checkpoint_conducted","class_session",session["id"],
        {"run_id":run["id"],"attendance_session_id":sid,"observed_at":observed.isoformat(),"eligible_students":len(students)})
    return sid


def finalize(db,run_id,usable_ids):
    """Called in the same transaction that changes the run to completed."""
    run=db.execute("""SELECT r.*,q.created_by,q.enabled FROM checkpoint_runs r JOIN checkpoint_rules q
        ON q.id=r.rule_id WHERE r.id=?""",(run_id,)).fetchone()
    limit=policy(db,run_id)
    if not run or run["state"]!="completed" or not run["enabled"] or not limit:return
    if db.execute("SELECT 1 FROM recognition_events WHERE run_id=? AND outcome='ambiguous'",(run_id,)).fetchone():
        return
    now=datetime.now(IST).isoformat(timespec="seconds")
    grace=timedelta(minutes=int(os.getenv("ATTENDANCE_LATE_GRACE_MINUTES","15")))
    for entry in db.execute("""SELECT e.* FROM automatic_checkpoint_evidence e
        JOIN recognition_events r ON r.run_id=e.run_id AND r.student_id=e.student_id AND r.outcome='candidate'
        WHERE e.run_id=? ORDER BY julianday(e.observed_at),e.class_session_id,e.student_id""",(run_id,)).fetchall():
        student=entry["student_id"]
        observed=as_time(entry["observed_at"])
        if student not in usable_ids or not observed or not 0<=entry["distance"]<=limit[0]:continue
        for session,start in applicable(db,run,student,observed):
            if session["id"]!=entry["class_session_id"]:continue
            # Never overwrite a staff decision or an older unresolved review.
            sid=session["attendance_session_id"]
            if sid and db.execute("""SELECT 1 FROM review_cases WHERE session_id=? AND student_id=?
                    AND reason='Checkpoint face candidate' AND (state='open' OR run_id=?)""",(sid,student,run_id)).fetchone():continue
            sid=open_lesson(db,session,run,observed,now)
            if sid is None:continue
            late=observed>start+grace
            status="late_pending" if late else "present"
            cur=db.execute("""UPDATE attendance_records SET status=?,method='checkpoint',checked_at=?,
                updated_at=?,finalized_at=?,marked_by=?,reason=? WHERE session_id=? AND student_id=? AND status='pending'""",
                (status,entry["observed_at"],now,None if late else now,run["created_by"],
                 "Late checkpoint candidate awaiting review" if late else "Automatically credited completed checkpoint",
                 sid,student))
            if cur.rowcount:
                database.audit(db,None,"checkpoint_late_review" if late else "checkpoint_attendance",
                    "attendance_record",f"{sid}:{student}",{"run_id":run_id,"before":"pending","after":status,"distance":round(entry["distance"],2)})
                if late:
                    db.execute("""INSERT OR IGNORE INTO review_cases(run_id,session_id,student_id,reason,state,created_at)
                        VALUES(?,?,?,'Checkpoint face candidate','open',?)""",(run_id,sid,student,now))
