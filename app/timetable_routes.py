"""Recurring academic timetables and role-scoped schedule APIs."""

from __future__ import annotations

from datetime import date, time, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, model_validator

from . import database
from .security import get_active_user, require_roles
from .timeutil import now_kolkata

admin_router = APIRouter(prefix="/api/admin/timetable", tags=["timetable-admin"])
lecturer_router = APIRouter(prefix="/api/lecturer/timetable", tags=["timetable-lecturer"])
conduct_router = APIRouter(prefix="/api/timetable", tags=["timetable-conduct"])
admin_sessions_router = APIRouter(prefix="/api/admin/class-sessions",tags=["class-sessions-admin"])
lecturer_sessions_router = APIRouter(prefix="/api/lecturer/class-sessions",tags=["class-sessions-lecturer"])
admin_only = Depends(require_roles("admin"))
lecturer_only = Depends(require_roles("lecturer"))


class TimetableIn(BaseModel):
    subject_id: int = Field(gt=0)
    class_id: int = Field(gt=0)
    lecturer_user_id: int = Field(gt=0)
    classroom: str = Field(min_length=1, max_length=80)
    day_of_week: int = Field(ge=0, le=6, description="Monday=0 through Sunday=6")
    start_time: time
    end_time: time
    effective_from: date
    effective_until: date | None = None

    @model_validator(mode="after")
    def validate_interval(self):
        if self.end_time <= self.start_time:
            raise ValueError("End time must be after start time.")
        if self.effective_until and self.effective_until < self.effective_from:
            raise ValueError("The end date must be on or after the start date.")
        if not self.classroom.strip():
            raise ValueError("A classroom is required.")
        return self


class CancelScheduledSessionIn(BaseModel):
    reason: str = Field(min_length=5, max_length=500)


def _materialize_entry_sessions(db, entry_id: int, today: date | None = None,
                                requested_from: date | None = None,requested_to: date | None = None) -> int:
    today=today or now_kolkata().date()
    entry=db.execute("""SELECT t.*,s.name subject_name,c.semester FROM timetable_entries t
      JOIN subjects s ON s.id=t.subject_id JOIN classes c ON c.id=t.class_id WHERE t.id=? AND t.is_active=1""",(entry_id,)).fetchone()
    if not entry:return 0
    # Store one row for every occurrence from the previous year through the coming year.
    # Startup extends the rolling horizon; a finite timetable end is honored when nearer.
    if requested_from or requested_to:
        requested_from=requested_from or requested_to
        requested_to=requested_to or requested_from
        start=max(date.fromisoformat(entry["effective_from"]),requested_from)
        end=min(date.fromisoformat(entry["effective_until"]) if entry["effective_until"] else requested_to,requested_to)
    else:
        start=max(date.fromisoformat(entry["effective_from"]),today-timedelta(days=365))
        horizon=today+timedelta(days=365)
        end=min(date.fromisoformat(entry["effective_until"]) if entry["effective_until"] else horizon,horizon)
    if start>end:return 0
    day=start+timedelta(days=(entry["day_of_week"]-start.weekday())%7)
    now=now_kolkata().isoformat(timespec="seconds");created=0
    # Existing occurrences are immutable here. Avoid redundant writes on each
    # dashboard request while still filling any new dates in the requested range.
    existing={r[0] for r in db.execute("SELECT session_date FROM class_sessions WHERE timetable_entry_id=? AND session_date BETWEEN ? AND ?",
                     (entry_id,start.isoformat(),end.isoformat()))}
    while day<=end:
        if day.isoformat() in existing:
            day+=timedelta(days=7)
            continue
        holiday=db.execute("SELECT reason FROM academic_holidays WHERE holiday_date=? AND enabled=1",(day.isoformat(),)).fetchone()
        state="cancelled" if holiday else "scheduled"
        reason="Holiday: "+holiday["reason"] if holiday else None
        cur=db.execute("""INSERT OR IGNORE INTO class_sessions(timetable_entry_id,lecturer_user_id,subject_id,subject_name,class_id,semester,
          session_date,scheduled_start_time,scheduled_end_time,classroom_name,session_status,attendance_status,created_at,updated_at,cancellation_reason)
          VALUES(?,?,?,?,?,?,?,?,?,?,?,'pending',?,?,?)""",
          (entry_id,entry["lecturer_user_id"],entry["subject_id"],entry["subject_name"],entry["class_id"],entry["semester"],day.isoformat(),
           entry["start_time"],entry["end_time"],entry["classroom"],state,now,now,reason))
        created+=cur.rowcount
        day+=timedelta(days=7)
    return created


def materialize_scheduled_sessions(from_date: date|None=None,to_date: date|None=None) -> int:
    total=0
    # Reserve the write transaction before reading. A deferred read-to-write
    # upgrade can fail immediately if the checkpoint scheduler writes in between.
    with database.connection(immediate=True) as db:
        ids=[r["id"] for r in db.execute("SELECT id FROM timetable_entries WHERE is_active=1").fetchall()]
        for entry_id in ids:total+=_materialize_entry_sessions(db,entry_id,requested_from=from_date,requested_to=to_date)
    return total


def _class_session_rows(db,from_date: date|None,to_date: date|None,status: str|None,semester: int|None,lecturer_id: int|None):
    sql="""SELECT cs.id session_id,cs.attendance_session_id,cs.timetable_entry_id,cs.lecturer_user_id,l.full_name lecturer_name,
      cs.subject_id,s.subject_code,cs.subject_name,cs.class_id,c.code class_code,c.name class_name,cs.semester,c.academic_year,
      cs.session_date,cs.scheduled_start_time,cs.scheduled_end_time,cs.actual_started_at,cs.actual_ended_at,
      cs.session_status,cs.attendance_status,cs.cancellation_reason,cs.classroom_name,cs.created_at,cs.updated_at
      FROM class_sessions cs JOIN lecturers l ON l.user_id=cs.lecturer_user_id JOIN subjects s ON s.id=cs.subject_id
      JOIN classes c ON c.id=cs.class_id WHERE 1=1"""
    args=[]
    if from_date:sql+=" AND cs.session_date>=?";args.append(from_date.isoformat())
    if to_date:sql+=" AND cs.session_date<=?";args.append(to_date.isoformat())
    if status:sql+=" AND cs.session_status=?";args.append(status)
    if semester:sql+=" AND cs.semester=?";args.append(semester)
    if lecturer_id is not None:sql+=" AND cs.lecturer_user_id=?";args.append(lecturer_id)
    sql+=" ORDER BY cs.session_date DESC,cs.scheduled_start_time DESC,cs.id DESC LIMIT 1000"
    return [dict(r) for r in db.execute(sql,args).fetchall()]


@admin_sessions_router.get("")
def admin_class_sessions(from_date: date|None=None,to_date: date|None=None,
                         status: str|None=Query(default=None,pattern="^(scheduled|conducted|cancelled)$"),
                         semester: int|None=Query(default=None,ge=1,le=16),user: dict=Depends(require_roles("admin"))):
    if from_date and to_date and from_date>to_date: raise HTTPException(422,"Start date must not be after end date.")
    materialize_scheduled_sessions(from_date,to_date)
    with database.connection() as db:return _class_session_rows(db,from_date,to_date,status,semester,None)


@lecturer_sessions_router.get("")
def lecturer_class_sessions(from_date: date|None=None,to_date: date|None=None,
                            status: str|None=Query(default=None,pattern="^(scheduled|conducted|cancelled)$"),
                            semester: int|None=Query(default=None,ge=1,le=16),user: dict=Depends(require_roles("lecturer"))):
    if from_date and to_date and from_date>to_date: raise HTTPException(422,"Start date must not be after end date.")
    materialize_scheduled_sessions(from_date,to_date)
    with database.connection() as db:return _class_session_rows(db,from_date,to_date,status,semester,user["id"])


def _refresh_entry_sessions(db, entry_id: int, actor_id: int) -> None:
    entry=db.execute("""SELECT t.*,s.name subject_name,c.semester FROM timetable_entries t
      JOIN subjects s ON s.id=t.subject_id JOIN classes c ON c.id=t.class_id WHERE t.id=?""",(entry_id,)).fetchone()
    if not entry:return
    now=now_kolkata().isoformat(timespec="seconds")
    rows=db.execute("SELECT * FROM class_sessions WHERE timetable_entry_id=? AND session_status IN ('scheduled','cancelled') AND session_date>=date(?)",(entry_id,now_kolkata().date().isoformat())).fetchall()
    for row in rows:
        day=date.fromisoformat(row["session_date"])
        if db.execute("SELECT 1 FROM academic_holidays WHERE holiday_date=? AND enabled=1",(day.isoformat(),)).fetchone():continue
        matches=(entry["is_active"] and day.weekday()==entry["day_of_week"] and day.isoformat()>=entry["effective_from"] and
                 (entry["effective_until"] is None or day.isoformat()<=entry["effective_until"]))
        if row["session_status"]=="cancelled" and row["cancellation_reason"]!="Schedule changed":continue
        if not matches and row["session_status"]=="scheduled":
            reason="Schedule changed" if entry["is_active"] else "Timetable entry deactivated"
            db.execute("UPDATE class_sessions SET session_status='cancelled',cancellation_reason=?,updated_at=? WHERE id=?",(reason,now,row["id"]))
            database.audit(db,actor_id,"cancel_scheduled_session","class_session",row["id"],{"reason":reason})
        elif matches:
            db.execute("""UPDATE class_sessions SET lecturer_user_id=?,subject_id=?,subject_name=?,class_id=?,semester=?,
              scheduled_start_time=?,scheduled_end_time=?,classroom_name=?,session_status='scheduled',cancellation_reason=NULL,updated_at=? WHERE id=?""",
              (entry["lecturer_user_id"],entry["subject_id"],entry["subject_name"],entry["class_id"],entry["semester"],entry["start_time"],entry["end_time"],entry["classroom"],now,row["id"]))
    if entry["is_active"]:_materialize_entry_sessions(db,entry_id)


def _validate_assignment(db, body: TimetableIn):
    subject = db.execute("SELECT department_id,semester FROM subjects WHERE id=? AND is_active=1", (body.subject_id,)).fetchone()
    cls = db.execute("SELECT department_id,semester FROM classes WHERE id=? AND is_active=1", (body.class_id,)).fetchone()
    lecturer = db.execute("SELECT 1 FROM lecturers l JOIN users u ON u.id=l.user_id WHERE l.user_id=? AND u.is_active=1", (body.lecturer_user_id,)).fetchone()
    assignment = db.execute("SELECT 1 FROM lecturer_subject_assignments WHERE lecturer_user_id=? AND subject_id=? AND class_id=?", (body.lecturer_user_id, body.subject_id, body.class_id)).fetchone()
    if not subject or not cls or not lecturer:
        raise HTTPException(422, "Choose an active subject, class, and lecturer.")
    if subject["department_id"] != cls["department_id"] or subject["semester"] != cls["semester"]:
        raise HTTPException(422, "Subject and class department/semester must match.")
    if not assignment:
        raise HTTPException(422, "Assign this lecturer to the subject and class before adding it to the timetable.")


def _check_conflict(db, body: TimetableIn, exclude_id: int | None = None):
    sql = """SELECT id,class_id,lecturer_user_id,classroom,start_time,end_time FROM timetable_entries
      WHERE is_active=1 AND day_of_week=?
      AND date(effective_from)<=date(COALESCE(?, '9999-12-31'))
      AND (effective_until IS NULL OR date(effective_until)>=date(?))
      AND time(start_time)<time(?) AND time(end_time)>time(?)"""
    args: list = [body.day_of_week, body.effective_until.isoformat() if body.effective_until else None,
                  body.effective_from.isoformat(), body.end_time.isoformat(), body.start_time.isoformat()]
    if exclude_id is not None:
        sql += " AND id<>?"; args.append(exclude_id)
    conflicts = db.execute(sql, args).fetchall()
    for row in conflicts:
        same_class = row["class_id"] == body.class_id
        same_lecturer = row["lecturer_user_id"] == body.lecturer_user_id
        same_room = row["classroom"].casefold() == body.classroom.strip().casefold()
        if same_class or same_lecturer or same_room:
            resource = "class" if same_class else "lecturer" if same_lecturer else "classroom"
            raise HTTPException(409, f"This time overlaps another timetable entry for the same {resource}.")


def _entry_rows(db, on: date | None = None, lecturer_id: int | None = None, status_on: date | None = None):
    sql = """SELECT t.id,t.subject_id,s.subject_code,s.name subject_name,t.class_id,c.code class_code,c.name class_name,
      c.semester,c.academic_year,t.lecturer_user_id,l.full_name lecturer_name,t.classroom,t.day_of_week,
      t.start_time,t.end_time,t.effective_from,t.effective_until,t.is_active
      FROM timetable_entries t JOIN subjects s ON s.id=t.subject_id JOIN classes c ON c.id=t.class_id
      JOIN lecturers l ON l.user_id=t.lecturer_user_id WHERE t.is_active=1"""
    args: list = []
    if lecturer_id is not None:
        sql += " AND t.lecturer_user_id=?"; args.append(lecturer_id)
    if on is not None:
        sql += " AND t.day_of_week=? AND date(t.effective_from)<=date(?) AND (t.effective_until IS NULL OR date(t.effective_until)>=date(?))"
        args.extend([on.weekday(), on.isoformat(), on.isoformat()])
    sql += " ORDER BY t.day_of_week,t.start_time,c.code,s.subject_code"
    rows = [dict(row) for row in db.execute(sql, args).fetchall()]
    display_date=status_on or on
    if display_date is not None:
        for row in rows:
            scheduled=(row["day_of_week"]==display_date.weekday() and row["effective_from"]<=display_date.isoformat() and (row["effective_until"] is None or row["effective_until"]>=display_date.isoformat()))
            if scheduled and not db.execute("SELECT 1 FROM class_sessions WHERE timetable_entry_id=? AND session_date=?",(row["id"],display_date.isoformat())).fetchone():
                _materialize_entry_sessions(db,row["id"],requested_from=display_date,requested_to=display_date)
            session=db.execute("""SELECT cs.*,a.ended_at,a.attendance_submitted_at FROM class_sessions cs
              LEFT JOIN attendance_sessions a ON a.id=cs.attendance_session_id
              WHERE cs.timetable_entry_id=? AND cs.session_date=?""",(row["id"],display_date.isoformat())).fetchone() if scheduled else None
            row["scheduled_session_id"]=session["id"] if session else None
            row["session"]={"id":session["attendance_session_id"],"class_session_id":session["id"],"status":session["session_status"],
                "started_at":session["actual_started_at"],"ended_at":session["actual_ended_at"],
                "attendance_submitted_at":session["attendance_submitted_at"],"attendance_status":session["attendance_status"]} if session else None
            row["schedule_status"]=(session["session_status"] if session else "scheduled") if scheduled else "not scheduled"
            row["submission_status"]=(session["attendance_status"] if session and session["session_status"]=="conducted" else None)
    return rows


@admin_router.get("")
def admin_timetable(on: date | None = None, user: dict = admin_only):
    with database.connection() as db:
        return _entry_rows(db, None, status_on=on)


@admin_router.post("", status_code=201)
def create_timetable_entry(body: TimetableIn, user: dict = admin_only):
    now = now_kolkata().isoformat(timespec="seconds")
    with database.connection(immediate=True) as db:
        return insert_entry(db,body,user,now)


def insert_entry(db,body,user,now):
    _validate_assignment(db, body)
    _check_conflict(db, body)
    cur = db.execute("""INSERT INTO timetable_entries(subject_id,class_id,lecturer_user_id,classroom,day_of_week,start_time,end_time,effective_from,effective_until,created_by,created_at)
      VALUES(?,?,?,?,?,?,?,?,?,?,?)""", (body.subject_id,body.class_id,body.lecturer_user_id,body.classroom.strip(),body.day_of_week,
      body.start_time.isoformat(timespec="minutes"),body.end_time.isoformat(timespec="minutes"),body.effective_from.isoformat(),
      body.effective_until.isoformat() if body.effective_until else None,user["id"],now))
    from .migrations_v7 import ensure_room
    try:room_id=ensure_room(db,body.classroom)
    except ValueError as exc:raise HTTPException(422,str(exc)) from exc
    db.execute("UPDATE timetable_entries SET classroom_id=? WHERE id=?",(room_id,cur.lastrowid))
    _materialize_entry_sessions(db,cur.lastrowid)
    database.audit(db,user["id"],"create","timetable_entry",cur.lastrowid,{"subject_id":body.subject_id,"class_id":body.class_id,"lecturer_user_id":body.lecturer_user_id})
    return {"id":cur.lastrowid,"schedule_status":"scheduled"}


@admin_router.patch("/{entry_id}")
def update_timetable_entry(entry_id: int, body: TimetableIn, user: dict = admin_only):
    with database.connection(immediate=True) as db:
        current=db.execute("SELECT id FROM timetable_entries WHERE id=? AND is_active=1",(entry_id,)).fetchone()
        if not current: raise HTTPException(404,"Active timetable entry not found.")
        _validate_assignment(db,body);_check_conflict(db,body,entry_id)
        db.execute("""UPDATE timetable_entries SET subject_id=?,class_id=?,lecturer_user_id=?,classroom=?,day_of_week=?,start_time=?,end_time=?,effective_from=?,effective_until=? WHERE id=?""",
          (body.subject_id,body.class_id,body.lecturer_user_id,body.classroom.strip(),body.day_of_week,body.start_time.isoformat(timespec="minutes"),body.end_time.isoformat(timespec="minutes"),body.effective_from.isoformat(),body.effective_until.isoformat() if body.effective_until else None,entry_id))
        from .migrations_v7 import ensure_room
        try:room_id=ensure_room(db,body.classroom)
        except ValueError as exc:raise HTTPException(422,str(exc)) from exc
        db.execute("UPDATE timetable_entries SET classroom_id=? WHERE id=?",(room_id,entry_id))
        _refresh_entry_sessions(db,entry_id,user["id"])
        database.audit(db,user["id"],"update","timetable_entry",entry_id)
    return {"ok":True}


@admin_router.delete("/{entry_id}")
def deactivate_timetable_entry(entry_id: int, user: dict = admin_only):
    with database.connection(immediate=True) as db:
        cur=db.execute("UPDATE timetable_entries SET is_active=0 WHERE id=? AND is_active=1",(entry_id,))
        if not cur.rowcount: raise HTTPException(404,"Active timetable entry not found.")
        _refresh_entry_sessions(db,entry_id,user["id"])
        database.audit(db,user["id"],"deactivate","timetable_entry",entry_id)
    return {"ok":True}


@lecturer_router.get("")
def lecturer_timetable(on: date | None = None, user: dict = lecturer_only):
    target = on or now_kolkata().date()
    with database.connection() as db:
        return _entry_rows(db,target,user["id"],target)


def _conduct_class_session(class_session_id: int,user: dict):
    now=now_kolkata();stamp=now.isoformat(timespec="seconds");today=now.date().isoformat()
    with database.connection(immediate=True) as db:
        session=db.execute("""SELECT cs.*,t.is_active FROM class_sessions cs LEFT JOIN timetable_entries t ON t.id=cs.timetable_entry_id WHERE cs.id=?""",(class_session_id,)).fetchone()
        if not session:raise HTTPException(404,"Scheduled class session not found.")
        if not database.owns_session(db,session,user):raise HTTPException(404,"Session not found in your schedule.")
        if session["session_status"]!="scheduled":raise HTTPException(409,"Only a scheduled session can be marked conducted.")
        if session["is_active"]!=1:raise HTTPException(409,"The recurring timetable entry is no longer active.")
        if session["session_date"]!=today:raise HTTPException(409,"Only today's scheduled class can be marked conducted. Historical sessions require an audited correction workflow.")
        entry=db.execute("SELECT * FROM timetable_entries WHERE id=?",(session["timetable_entry_id"],)).fetchone()
        duplicate=db.execute("SELECT id FROM attendance_sessions WHERE timetable_entry_id=? AND substr(started_at,1,10)=?",(session["timetable_entry_id"],session["session_date"])).fetchone()
        if duplicate:raise HTTPException(409,"A class session already exists for this timetable occurrence.")
        students=db.execute("""SELECT st.id FROM students st JOIN subject_enrollments e ON e.student_id=st.id
          WHERE st.class_id=? AND st.is_active=1 AND e.subject_id=? AND date(e.enrolled_from)<=date(?)
          AND (e.enrolled_until IS NULL OR date(e.enrolled_until)>=date(?))""",(session["class_id"],session["subject_id"],session["session_date"],session["session_date"])).fetchall()
        if not students:raise HTTPException(422,"No students are enrolled and eligible for this scheduled class.")
        cur=db.execute("""INSERT INTO attendance_sessions(subject_id,class_id,started_at,timetable_entry_id,lecturer_user_id,status,created_by,created_at)
          VALUES(?,?,?,?,?,'conducted',?,?)""",(session["subject_id"],session["class_id"],stamp,session["timetable_entry_id"],session["lecturer_user_id"],user["id"],stamp))
        session_id=cur.lastrowid
        db.executemany("INSERT INTO attendance_records(session_id,student_id,status,method,marked_by,updated_at) VALUES(?,?,'pending','manual',?,?)",[(session_id,row["id"],user["id"],stamp) for row in students])
        from .checkpoint_worker import reconcile_run
        for linked in db.execute("SELECT run_id FROM checkpoint_run_sessions WHERE class_session_id=?",(class_session_id,)).fetchall():
            reconcile_run(db,linked[0])
        database.audit(db,user["id"],"mark_scheduled_class_conducted","class_session",class_session_id,{"attendance_session_id":session_id,"timetable_entry_id":session["timetable_entry_id"],"eligible_students":len(students)})
    return {"id":session_id,"attendance_session_id":session_id,"class_session_id":class_session_id,"status":"conducted","submission_status":"pending","started_at":stamp,"eligible_students":len(students),"subject_id":session["subject_id"],"class_id":session["class_id"],"session_date":session["session_date"]}


@conduct_router.post("/sessions/{class_session_id}/conduct",status_code=201)
def conduct_dated_session(class_session_id: int,user: dict=Depends(get_active_user)):
    return _conduct_class_session(class_session_id,user)


@conduct_router.post("/{entry_id}/conduct",status_code=201)
def conduct_scheduled_class(entry_id: int,user: dict=Depends(get_active_user)):
    today=now_kolkata().date().isoformat()
    with database.connection() as db:
        scheduled=db.execute("SELECT id FROM class_sessions WHERE timetable_entry_id=? AND session_date=?",(entry_id,today)).fetchone()
    if not scheduled:raise HTTPException(409,"No dated scheduled session exists for this timetable entry today.")
    return _conduct_class_session(scheduled["id"],user)


@conduct_router.post("/sessions/{class_session_id}/cancel")
def cancel_scheduled_session(class_session_id: int,body: CancelScheduledSessionIn,user: dict=Depends(get_active_user)):
    reason=body.reason.strip()
    if len(reason)<5:raise HTTPException(422,"Provide a cancellation reason of at least five characters.")
    with database.connection(immediate=True) as db:
        session=db.execute("SELECT * FROM class_sessions WHERE id=?",(class_session_id,)).fetchone()
        if not session:raise HTTPException(404,"Class session not found.")
        if not database.owns_session(db,session,user):raise HTTPException(404,"Class session not found.")
        if session["session_status"]=="cancelled":raise HTTPException(409,"Session is already cancelled.")
        if session["session_status"]=="conducted" and user["role"]!="admin":raise HTTPException(403,"Only administrators can cancel a conducted session.")
        now=now_kolkata().isoformat(timespec="seconds")
        if session["attendance_session_id"]:
            db.execute("UPDATE attendance_sessions SET status='cancelled' WHERE id=?",(session["attendance_session_id"],))
            db.execute("""UPDATE review_cases SET state='resolved',resolved_by=?,resolved_at=?,resolution=?
              WHERE session_id=? AND state='open'""",(user["id"],now,"Cancelled class: "+reason,session["attendance_session_id"]))
        db.execute("UPDATE class_sessions SET session_status='cancelled',cancellation_reason=?,updated_at=? WHERE id=?",(reason,now,class_session_id))
        database.audit(db,user["id"],"cancel_scheduled_session","class_session",class_session_id,{"reason":reason,"session_date":session["session_date"]})
    return {"ok":True,"session_status":"cancelled"}


@conduct_router.get("/notifications")
def attendance_notifications(user: dict=Depends(get_active_user)):
    with database.connection() as db:
        sql="""SELECT se.id session_id,se.subject_id,s.subject_code,s.name subject_name,se.class_id,c.code class_code,
          c.name class_name,se.started_at,se.ended_at,se.attendance_submitted_at,COALESCE(l.full_name,u.email) lecturer_name
          FROM attendance_sessions se JOIN subjects s ON s.id=se.subject_id JOIN classes c ON c.id=se.class_id
          JOIN users u ON u.id=COALESCE(se.lecturer_user_id,se.created_by) LEFT JOIN lecturers l ON l.user_id=u.id
          WHERE se.status='conducted' AND se.attendance_submitted_at IS NULL"""
        args=[]
        if user["role"]=="lecturer":
            sql+=" AND (EXISTS(SELECT 1 FROM lecturer_subject_assignments a WHERE a.lecturer_user_id=se.lecturer_user_id AND a.lecturer_user_id=? AND a.subject_id=se.subject_id AND a.class_id=se.class_id))";args.append(user["id"])
        sql+=" ORDER BY se.started_at DESC LIMIT 100"
        pending=[dict(row) for row in db.execute(sql,args).fetchall()]
        warnings_sql="""SELECT st.id student_id,st.roll_number,st.full_name,s.id subject_id,s.subject_code,s.name subject_name,c.code class_code,
          COUNT(DISTINCT CASE WHEN a.status IN ('present','late','absent') THEN se.id END) classes_conducted,
          COUNT(DISTINCT CASE WHEN a.status IN ('present','late') THEN se.id END) attended,
          s.warning_threshold FROM attendance_sessions se JOIN subjects s ON s.id=se.subject_id JOIN classes c ON c.id=se.class_id
          JOIN attendance_records a ON a.session_id=se.id JOIN students st ON st.id=a.student_id
          WHERE se.status='conducted'"""
        warning_args=[]
        if user["role"]=="lecturer":warnings_sql+=" AND EXISTS(SELECT 1 FROM lecturer_subject_assignments x WHERE x.lecturer_user_id=se.lecturer_user_id AND x.lecturer_user_id=? AND x.subject_id=se.subject_id AND x.class_id=se.class_id)";warning_args.append(user["id"])
        warnings_sql+=" GROUP BY st.id,s.id,c.id HAVING COUNT(DISTINCT CASE WHEN a.status IN ('present','late','absent') THEN se.id END)>0 AND 100.0*COUNT(DISTINCT CASE WHEN a.status IN ('present','late') THEN se.id END)/COUNT(DISTINCT CASE WHEN a.status IN ('present','late','absent') THEN se.id END)<s.warning_threshold ORDER BY st.full_name,s.subject_code LIMIT 500"
        warnings=[dict(row) for row in db.execute(warnings_sql,warning_args).fetchall()]
        for row in warnings:row["percentage"]=round(row["attended"]*100/row["classes_conducted"],1)
        return {"pending_attendance":pending,"pending_count":len(pending),"low_attendance":warnings,"low_attendance_count":len(warnings)}


@conduct_router.post("/sessions/{session_id}/submit")
def submit_attendance(session_id: int,user: dict=Depends(get_active_user)):
    now=now_kolkata().isoformat(timespec="seconds")
    with database.connection(immediate=True) as db:
        session=db.execute("SELECT * FROM attendance_sessions WHERE id=?",(session_id,)).fetchone()
        if not session:raise HTTPException(404,"Attendance session not found.")
        if not database.owns_session(db,session,user):raise HTTPException(404,"Attendance session not found.")
        if session["status"]!="conducted":raise HTTPException(409,"Cancelled sessions cannot be submitted.")
        if session["attendance_submitted_at"]:raise HTTPException(409,"Attendance has already been submitted.")
        pending=db.execute("SELECT COUNT(*) FROM attendance_records WHERE session_id=? AND status IN ('pending','late_pending')",(session_id,)).fetchone()[0]
        if pending:raise HTTPException(409,"Resolve all pending attendance and late reviews before submitting.")
        db.execute("UPDATE attendance_sessions SET ended_at=?,attendance_submitted_at=? WHERE id=?",(now,now,session_id))
        database.audit(db,user["id"],"submit_attendance","attendance_session",session_id,{"started_at":session["started_at"],"ended_at":now,"timetable_entry_id":session["timetable_entry_id"]})
    return {"ok":True,"ended_at":now,"attendance_submitted_at":now}
