"""Lecturer-scoped dashboard and academic views."""

from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException

from . import database, timetable_routes
from .security import require_roles
from .timeutil import now_kolkata


router=APIRouter(prefix="/api/lecturer",tags=["lecturer"])
lecturer_only=Depends(require_roles("lecturer"))


@router.get("/dashboard")
def dashboard(user: dict=lecturer_only):
    timetable_routes.materialize_scheduled_sessions()
    current=now_kolkata().date();today=current.isoformat();week=(current-timedelta(days=current.weekday())).isoformat();month=current.replace(day=1).isoformat()
    week_end=(current+timedelta(days=6-current.weekday())).isoformat()
    import calendar
    month_end=current.replace(day=calendar.monthrange(current.year,current.month)[1]).isoformat()
    with database.connection() as db:
        assignments=[dict(r) for r in db.execute("""SELECT a.subject_id,s.subject_code,s.name subject_name,a.class_id,c.code class_code,c.name class_name,c.semester,
          (SELECT COUNT(DISTINCT st.id) FROM students st JOIN subject_enrollments e ON e.student_id=st.id WHERE st.class_id=c.id AND e.subject_id=s.id AND st.is_active=1 AND e.enrolled_from<=? AND (e.enrolled_until IS NULL OR e.enrolled_until>=?)) enrolled,
          (SELECT COUNT(*) FROM class_sessions x WHERE x.subject_id=s.id AND x.class_id=c.id AND x.lecturer_user_id=? AND x.session_status='conducted' AND x.session_date=?) sessions_today,
          (SELECT COUNT(*) FROM class_sessions x WHERE x.subject_id=s.id AND x.class_id=c.id AND x.lecturer_user_id=? AND x.session_status='conducted') sessions_conducted
          FROM lecturer_subject_assignments a JOIN subjects s ON s.id=a.subject_id JOIN classes c ON c.id=a.class_id
          WHERE a.lecturer_user_id=? AND s.is_active=1 AND c.is_active=1 ORDER BY s.name,c.name""",
          (today,today,user["id"],today,user["id"],user["id"])).fetchall()]
        present=db.execute("""SELECT COUNT(*) n FROM attendance_records r JOIN attendance_sessions x ON x.id=r.session_id
          WHERE x.status='conducted' AND substr(x.started_at,1,10)=? AND r.status IN ('present','late')
          AND EXISTS(SELECT 1 FROM class_sessions cs WHERE cs.attendance_session_id=x.id AND cs.lecturer_user_id=?)""",(today,user["id"])).fetchone()["n"]
        totals=db.execute("""SELECT COUNT(*) sessions_conducted,
          SUM(CASE WHEN session_date=? THEN 1 ELSE 0 END) today,
          SUM(CASE WHEN session_date BETWEEN ? AND ? THEN 1 ELSE 0 END) week,
          SUM(CASE WHEN session_date BETWEEN ? AND ? THEN 1 ELSE 0 END) month,
          SUM(CASE WHEN attendance_status='submitted' THEN 1 ELSE 0 END) submitted,
          SUM(CASE WHEN attendance_status='pending' THEN 1 ELSE 0 END) pending
          FROM class_sessions WHERE session_status='conducted' AND lecturer_user_id=?""",
          (today,week,week_end,month,month_end,user["id"])).fetchone()
        upcoming=[dict(r) for r in db.execute("""SELECT cs.id session_id,cs.session_date date,cs.subject_id,s.subject_code,cs.subject_name,
          cs.class_id,c.code class_code,c.name class_name,cs.semester,cs.scheduled_start_time start_time,cs.scheduled_end_time end_time,
          COALESCE(t.classroom,'') classroom FROM class_sessions cs JOIN subjects s ON s.id=cs.subject_id
          JOIN classes c ON c.id=cs.class_id LEFT JOIN timetable_entries t ON t.id=cs.timetable_entry_id
          WHERE cs.lecturer_user_id=? AND cs.session_status='scheduled' AND cs.session_date BETWEEN ? AND ?
          ORDER BY cs.session_date,cs.scheduled_start_time LIMIT 100""",(user["id"],today,(current+timedelta(days=7)).isoformat())).fetchall()]
        enrolled=db.execute("""SELECT COUNT(DISTINCT st.id) FROM students st JOIN subject_enrollments en ON en.student_id=st.id
          JOIN lecturer_subject_assignments a ON a.class_id=st.class_id AND a.subject_id=en.subject_id
          JOIN classes c ON c.id=a.class_id JOIN subjects su ON su.id=a.subject_id
          WHERE a.lecturer_user_id=? AND st.is_active AND c.is_active AND su.is_active
          AND en.enrolled_from<=? AND (en.enrolled_until IS NULL OR en.enrolled_until>=?)""",(user["id"],today,today)).fetchone()[0]
        pending=totals["pending"] or 0
    return {"subjects":assignments,"assigned_subject_count":len(assignments),"enrolled_students":enrolled,
            "sessions_today":totals["today"] or 0,"present_today":present,"pending_attendance_submissions":pending,
            "sessions_conducted":totals["sessions_conducted"] or 0,"sessions_this_week":totals["week"] or 0,
            "sessions_this_month":totals["month"] or 0,"attendance_submissions_completed":totals["submitted"] or 0,
            "upcoming_classes":upcoming}


@router.get("/subjects")
def subjects(user: dict=lecturer_only):
    with database.connection() as db:
        rows=db.execute("""SELECT a.subject_id,s.subject_code,s.name subject_name,s.warning_threshold,a.class_id,c.code class_code,c.name class_name,c.semester,c.academic_year,
          (SELECT COUNT(DISTINCT st.id) FROM students st JOIN subject_enrollments e ON e.student_id=st.id AND e.subject_id=s.id WHERE st.class_id=c.id AND st.is_active=1 AND e.enrolled_from<=? AND (e.enrolled_until IS NULL OR e.enrolled_until>=?)) AS enrolled
          FROM lecturer_subject_assignments a JOIN subjects s ON s.id=a.subject_id JOIN classes c ON c.id=a.class_id
          WHERE a.lecturer_user_id=? AND s.is_active=1 AND c.is_active=1 ORDER BY s.name,c.name""",(now_kolkata().date().isoformat(),now_kolkata().date().isoformat(),user["id"])).fetchall()
        return [dict(r) for r in rows]


@router.get("/subjects/{subject_id}/attendance")
def subject_attendance(subject_id: int,class_id: int,user: dict=lecturer_only):
    with database.connection() as db:
        allowed=db.execute("SELECT 1 FROM lecturer_subject_assignments WHERE lecturer_user_id=? AND subject_id=? AND class_id=?",(user["id"],subject_id,class_id)).fetchone()
        if not allowed: raise HTTPException(404,"Subject/class not found in your assignments.")
    rows=database.attendance_summary(subject_id,class_id,scope_user_id=user["id"])
    with database.connection() as db:
        for row in rows:
            row["missed"]=row["absent_count"]
            row["sessions_conducted"]=row.pop("eligible_sessions")
            row["threshold"] = db.execute("SELECT warning_threshold FROM subjects WHERE id=?",(subject_id,)).fetchone()["warning_threshold"]
            recent=db.execute("""SELECT a.status,a.checked_at FROM attendance_records a JOIN attendance_sessions s ON s.id=a.session_id
              WHERE a.student_id=? AND s.subject_id=? AND s.class_id=? AND s.status='conducted' AND s.lecturer_user_id=? ORDER BY s.started_at DESC LIMIT 1""",(row["id"],subject_id,class_id,user["id"])).fetchone()
            row["current_status"]=recent["status"] if recent else "not recorded"
            row["last_checkin"]=recent["checked_at"] if recent else None
    return rows


@router.get("/students/{student_id}/history")
def student_history(student_id: int,subject_id: int,class_id: int,user: dict=lecturer_only):
    with database.connection() as db:
        allowed=db.execute("SELECT 1 FROM lecturer_subject_assignments WHERE lecturer_user_id=? AND subject_id=? AND class_id=?",(user["id"],subject_id,class_id)).fetchone()
        if not allowed:raise HTTPException(404,"Student history is not in your assignments.")
        student=db.execute("SELECT 1 FROM students WHERE id=? AND class_id=?",(student_id,class_id)).fetchone()
        if not student:raise HTTPException(404,"Student not found.")
        return [dict(r) for r in db.execute("""SELECT se.started_at,se.status session_status,a.status attendance_status,a.method,a.checked_at
          FROM attendance_sessions se JOIN attendance_records a ON a.session_id=se.id AND a.student_id=?
          WHERE se.subject_id=? AND se.class_id=? AND se.status='conducted' AND se.lecturer_user_id=? ORDER BY se.started_at DESC""",(student_id,subject_id,class_id,user["id"])).fetchall()]
