"""Staff scheduling. Expand a finite calendar to independently editable dated windows."""
from datetime import date, datetime, timedelta, time
import os
from zoneinfo import ZoneInfo
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from . import configuration, database, checkpoint_routes as cp, checkpoint_worker as worker, timetable_routes as tt, live_camera
from .security import get_active_user
from .timeutil import now_kolkata

router=APIRouter(prefix="/api/staff/checkpoints")
staff=Depends(get_active_user)


class Lecture(BaseModel):
    subject_id:int=Field(gt=0)
    start:time
    end:time


class Schedule(BaseModel):
    lectures:list[Lecture]=Field(default_factory=list,max_length=30)
    type_id:int=Field(default=10,gt=0)
    name:str=Field(min_length=1,max_length=100,pattern=r"\S")
    dates:list[date]=Field(min_length=1,max_length=366)
    local_time:time
    window_minutes:int=Field(ge=1,le=120)
    classroom:str=Field(min_length=1,max_length=80,pattern=r"\S")
    camera_index:int=Field(ge=0,le=8)
    mappings:list[cp.Mapping]=Field(min_length=1,max_length=30)
    enabled:bool=True
    create_missing:bool=False
    replace_id:int|None=None


def assignments(db,user):
    return [dict(r) for r in db.execute("""SELECT a.subject_id,a.lecturer_user_id,a.class_id,c.semester,c.academic_year,c.code class_code,
        c.name class_name,d.name department,s.subject_code,s.name subject,l.full_name lecturer FROM lecturer_subject_assignments a
        JOIN subjects s ON s.id=a.subject_id JOIN classes c ON c.id=a.class_id JOIN departments d ON d.id=c.department_id
        JOIN lecturers l ON l.user_id=a.lecturer_user_id JOIN users u ON u.id=l.user_id
        WHERE c.is_active AND s.is_active AND u.is_active AND d.is_active AND (? OR u.id=?)
        ORDER BY c.code,s.subject_code""",(user["role"]=="admin",user["id"]))]


def key(m):
    return tuple(m[k] for k in ("subject_id","class_id","lecturer_user_id"))


def scope(db,user):
    available=assignments(db,user)
    keys={key(a) for a in available}
    groups={}
    for m in db.execute("""SELECT m.*,s.subject_code,s.name subject_name,c.code class_code FROM checkpoint_mappings m
        JOIN subjects s ON s.id=m.subject_id JOIN classes c ON c.id=m.class_id"""):
        groups.setdefault(m["rule_id"],[]).append(dict(m))
    return available,{rid:rows for rid,rows in groups.items() if user["role"]=="admin" or all(key(m) in keys for m in rows)}


def occurrence(row,now):
    zone=ZoneInfo(row["timezone"])
    local=now.astimezone(zone)
    day=max(date.fromisoformat(row["effective_from"]),local.date())
    day+=timedelta(days=(row["weekday"]-day.weekday())%7)
    start=datetime.combine(day,time.fromisoformat(row["local_time"]),zone)
    if start<=local:start+=timedelta(days=7)
    if row["effective_until"] and start.date()>date.fromisoformat(row["effective_until"]):return None
    return start


def check_free(db,start,duration,index,exclude=None):
    end=start+timedelta(minutes=duration)
    for r in db.execute("SELECT * FROM checkpoint_rules WHERE enabled AND camera_index=?",(index,)):
        if r["id"]==exclude:continue
        other=occurrence(r,start-timedelta(minutes=121))
        if other and other<end and other+timedelta(minutes=r["window_minutes"])>start:
            raise HTTPException(409,f"Camera {index} is reserved on {start.date()} at {other:%I:%M %p}. Choose another time.")
    if db.execute("""SELECT 1 FROM checkpoint_runs WHERE camera_index=? AND state='open'
        AND julianday(starts_at)<julianday(?) AND julianday(ends_at)>julianday(?)""",(index,end.isoformat(),start.isoformat())).fetchone():
        raise HTTPException(409,"This window overlaps a live capture.")


def validate_scope(db,user,body):
    keys={key(a) for a in assignments(db,user)}
    if any(key(m.model_dump()) not in keys for m in body.mappings):
        raise HTTPException(403,"Choose only your assigned classes and subjects.")


@router.get("")
def overview(user=staff):
    now=now_kolkata()
    with database.connection() as db:
        available,groups=scope(db,user)
        upcoming=[]
        from .practice import enabled
        presets=set()
        bookings={r[0] for r in db.execute("SELECT rule_id FROM practice_rules WHERE kind='booking'")} if enabled() else set()
        if enabled():presets={r[0] for r in db.execute("SELECT rule_id FROM practice_rules WHERE kind='preset'")}
        for row in db.execute("SELECT * FROM checkpoint_rules"):
            if row["id"] in presets:continue
            if row["id"] not in groups:continue
            start=occurrence(row,now)
            if start:
                upcoming.append(dict(row,practice_booking=row["id"] in bookings,start=start,mappings=groups[row["id"]]))
        history=[dict(r,mappings=groups[r["rule_id"]]) for r in db.execute("""SELECT r.*,q.name,
            (SELECT COUNT(*) FROM checkpoint_run_sessions x WHERE x.run_id=r.id) sessions,
            (SELECT COUNT(*) FROM recognition_events x WHERE x.run_id=r.id AND outcome='candidate') candidates
            FROM checkpoint_runs r JOIN checkpoint_rules q ON q.id=r.rule_id ORDER BY r.id DESC""") if r["rule_id"] in groups]
        for row in history:
            row.pop("lease_owner",None)
        rooms=configuration.rooms_for(db,user)
        for room in rooms:room["readiness"]=configuration.readiness(room["camera_index"])
        usable=cp.usable_profiles()
        for a in available:
            a["faces"]=sum(row[0] in usable for row in db.execute("""SELECT DISTINCT st.id FROM students st
                JOIN subject_enrollments e ON e.student_id=st.id WHERE st.is_active AND st.class_id=? AND e.subject_id=?
                AND e.enrolled_from<=? AND (e.enrolled_until IS NULL OR e.enrolled_until>=?)""",
                (a["class_id"],a["subject_id"],now.date().isoformat(),now.date().isoformat())))
        types=[dict(r) for r in db.execute("SELECT * FROM checkpoint_types WHERE active ORDER BY custom,id")]
        for item in history:
            result=db.execute("""SELECT COUNT(*) total, SUM(cs.session_status='conducted' AND cs.attendance_status='submitted') submitted,
                SUM(cs.session_status='conducted') conducted,SUM(cs.session_status='cancelled') cancelled
                FROM checkpoint_run_sessions rs JOIN class_sessions cs ON cs.id=rs.class_session_id WHERE rs.run_id=?""",(item["id"],)).fetchone()
            total=result["total"]-(result["cancelled"] or 0)
            item["attendance"]=("Cancelled" if item["state"]=="cancelled" or result["total"] and not total else
                "No linked session" if not total else "Submitted" if result["submitted"]==total else
                "Pending review" if result["conducted"] else "Awaiting class confirmation")
        for item in upcoming:
            item["camera_status"]=configuration.readiness(item["camera_index"])
    return dict(global_faces=len(usable) if user["role"]=="admin" else None,assignments=available,rooms=rooms,types=types,upcoming=sorted(upcoming,key=lambda x:x["start"]),history=history,
        now=now,demo=os.getenv("ATTENDANCE_DEMO_MODE")=="true",enabled=worker.camera_enabled())


@router.post("/eligibility")
def eligibility(body:Schedule,user=staff):
    usable=cp.usable_profiles()
    with database.connection() as db:
        validate_scope(db,user,body)
        _,items=cp.selection(db,body,min(body.dates).isoformat(),usable)
        roster={s["id"] for item in items for s in item["students"]}
        warning=None
        for day in sorted(body.dates):
            start=datetime.combine(day,body.local_time,now_kolkata().tzinfo)
            if db.execute("SELECT 1 FROM academic_holidays WHERE holiday_date=? AND enabled",(day.isoformat(),)).fetchone():
                warning=f"{day} is a holiday. Series skip holidays."
                continue
            try:check_free(db,start,body.window_minutes,body.camera_index,body.replace_id)
            except HTTPException as exc:
                warning=exc.detail
                break
        for item in items:
            item.update(total=len(roster),profiles=len(roster & usable),warning=warning,students=len(item["students"]))
        return items


def disable(db,rid,user,now):
    if rid not in scope(db,user)[1]:raise HTTPException(403,"You cannot manage this checkpoint.")
    row=db.execute("SELECT * FROM checkpoint_rules WHERE id=?",(rid,)).fetchone()
    if not occurrence(row,now):raise HTTPException(409,"This window has already started or ended.")
    db.execute("UPDATE checkpoint_rules SET enabled=0 WHERE id=?",(rid,))
    database.audit(db,user["id"],"disable_checkpoint","checkpoint_rule",rid)


@router.post("/{rid}/disable")
def disable_rule(rid:int,user=staff):
    with database.connection(immediate=True) as db:disable(db,rid,user,now_kolkata())
    return {"ok":True}


@router.post("/save",status_code=201)
def save(body:Schedule,user=staff):
    if body.local_time.microsecond:raise HTTPException(422,"Use whole seconds for checkpoint times.")
    if body.local_time.tzinfo or len(set(body.dates))!=len(body.dates):raise HTTPException(422,"Choose distinct dates in Indian Standard Time.")
    lectures={l.subject_id:l for l in body.lectures}
    if len(lectures)!=len(body.lectures) or set(lectures)-{m.subject_id for m in body.mappings} or (lectures and body.create_missing):
        raise HTTPException(422,"Choose one lecture interval per selected subject or use practice mode separately.")
    for lecture in body.lectures:
        if any(t.tzinfo or t.second or t.microsecond for t in (lecture.start,lecture.end)) or lecture.end<=lecture.start:
            raise HTTPException(422,"Choose lecture times in IST with the end after the start.")
    if body.create_missing and os.getenv("ATTENDANCE_DEMO_MODE")!="true":
        raise HTTPException(403,"Create dated classes in Timetable first.")
    usable=cp.usable_profiles()
    created=[]
    with database.connection(immediate=True) as db:
        validate_scope(db,user,body)
        now=now_kolkata()
        configuration.require_room(db,user,body.classroom,body.camera_index)
        label=db.execute("SELECT * FROM checkpoint_types WHERE id=? AND active",(body.type_id,)).fetchone()
        if not label:raise HTTPException(409,"Choose an active checkpoint type.")
        name=body.name.strip() if label["custom"] else label["name"]
        if body.replace_id:disable(db,body.replace_id,user,now)
        for day in sorted(body.dates):
            start=datetime.combine(day,body.local_time,now.tzinfo)
            if start<=now:raise HTTPException(422,"Choose a future start time in IST.")
            if db.execute("SELECT 1 FROM academic_holidays WHERE enabled AND holiday_date=?",(day.isoformat(),)).fetchone():
                if len(body.dates)>1:continue
                raise HTTPException(409,"This date is a holiday.")
            if body.enabled:check_free(db,start,body.window_minutes,body.camera_index)
            for m in body.mappings:
                for entry in db.execute("""SELECT id FROM timetable_entries WHERE is_active=1 AND day_of_week=?
                    AND class_id=? AND lecturer_user_id=? AND subject_id=? AND effective_from<=?
                    AND (effective_until IS NULL OR effective_until>=?)""",
                    (day.weekday(),m.class_id,m.lecturer_user_id,m.subject_id,day.isoformat(),day.isoformat())).fetchall():
                    tt._materialize_entry_sessions(db,entry[0],requested_from=day,requested_to=day)
            _,details=cp.selection(db,body,day.isoformat(),usable)
            mapped=[]
            slot=start.replace(second=0,microsecond=0)
            for m,item in zip(body.mappings,details):
                if not item["students"]:raise HTTPException(409,f"{day} · {item['code']} has no enrolled students.")
                rows=item["sessions"]
                if m.timetable_entry_id and len(body.dates)==1:
                    rows=[r for r in rows if r["timetable_entry_id"]==m.timetable_entry_id]
                    if not rows:raise HTTPException(409,"Selected class changed. Refresh and try again.")
                if len(rows)>1:
                    same=[r for r in rows if r["classroom_name"].casefold()==body.classroom.strip().casefold()]
                    current=[r for r in same if r["scheduled_start_time"]<=start.strftime("%H:%M")<r["scheduled_end_time"]]
                    if len(current)==1:rows=current
                    elif len(same)==1:rows=same
                if len(rows)>1:raise HTTPException(409,f"{day} · Choose a specific session for {item['code']} on this date.")
                if rows:
                    if rows[0]["attendance_status"]=="submitted":raise HTTPException(409,"Attendance already submitted.")
                    if (rows[0]["classroom_name"] or "").casefold()!=body.classroom.strip().casefold():
                        raise HTTPException(409,f"{day} · Select the scheduled classroom for {item['code']}: {rows[0]['classroom_name']}.")
                    entry=rows[0]["timetable_entry_id"]
                else:
                    lecture=lectures.get(m.subject_id)
                    if lecture:
                        slot=datetime.combine(day,lecture.start,now.tzinfo)
                        end=datetime.combine(day,lecture.end,now.tzinfo)
                        if end<=now:raise HTTPException(409,"Cannot schedule a lecture that has already ended.")
                    elif body.create_missing:end=slot+timedelta(minutes=5)
                    else:raise HTTPException(409,f"{day} · Set lecture times below for {item['code']} or select another date.")
                    if end.date()!=day:raise HTTPException(409,"Use an earlier class slot or an existing timetable.")
                    t=tt.TimetableIn(subject_id=m.subject_id,class_id=m.class_id,lecturer_user_id=m.lecturer_user_id,
                        classroom=body.classroom,day_of_week=day.weekday(),start_time=slot.time(),end_time=end.time(),
                        effective_from=day,effective_until=day)
                    entry=tt.insert_entry(db,t,user,now.isoformat(timespec="seconds"))["id"]
                    tt._materialize_entry_sessions(db,entry,requested_from=day,requested_to=day)
                    slot=end
                mapped.append(m.model_copy(update={"timetable_entry_id":entry}))
            rule=cp.Rule(name=name,local_time=body.local_time,weekday=day.weekday(),effective_from=day,effective_until=day,
                classroom=body.classroom,camera_index=body.camera_index,window_minutes=body.window_minutes,mappings=mapped)
            rid=cp.insert_rule(db,rule,user)["id"]
            db.execute("UPDATE checkpoint_rules SET type_id=? WHERE id=?",(body.type_id,rid))
            if not body.enabled:db.execute("UPDATE checkpoint_rules SET enabled=0 WHERE id=?",(rid,))
            created.append(rid)
        if not created:raise HTTPException(409,"All selected dates are holidays.")
    return {"ids":created}


@router.post("/runs/{rid}/cancel")
def cancel(rid:int,user=staff):
    with database.connection(immediate=True) as db:
        row=db.execute("SELECT rule_id FROM checkpoint_runs WHERE id=? AND state='open'",(rid,)).fetchone()
        if not row or row[0] not in scope(db,user)[1]:raise HTTPException(403,"This run is unavailable.")
        db.execute("UPDATE checkpoint_runs SET state='cancelled',finished_at=?,detail='Cancelled by staff' WHERE id=?",(worker.stamp(),rid))
        database.audit(db,user["id"],"cancel_checkpoint","checkpoint_run",rid)
    return {"ok":True}

def receipts(db,rid):
    """Read committed evidence and one decision per applicable mapping."""
    people={}
    for row in db.execute("""SELECT e.student_id,s.full_name,s.roll_number,c.code,e.observed_at,
        m.id mapping,sub.name subject,
        CASE WHEN cs.session_status='conducted' AND se.status='conducted' THEN a.status
             WHEN cs.session_status='cancelled' THEN 'cancelled' ELSE 'pending' END decision,
        a.checked_at
      FROM recognition_events e JOIN checkpoint_runs r ON r.id=e.run_id
      JOIN students s ON s.id=e.student_id
      JOIN checkpoint_mappings m ON m.rule_id=r.rule_id
      JOIN classes c ON c.id=m.class_id JOIN subjects sub ON sub.id=m.subject_id
      LEFT JOIN class_sessions cs ON cs.id IN
          (SELECT class_session_id FROM checkpoint_run_sessions WHERE run_id=r.id)
          AND cs.subject_id=m.subject_id AND cs.class_id=m.class_id AND cs.lecturer_user_id=m.lecturer_user_id
          AND (m.timetable_entry_id IS NULL OR cs.timetable_entry_id=m.timetable_entry_id)
      LEFT JOIN attendance_sessions se ON se.id=cs.attendance_session_id
      LEFT JOIN attendance_records a ON a.session_id=se.id AND a.student_id=s.id
      WHERE r.id=? AND e.outcome='candidate' AND (a.student_id IS NOT NULL OR
        (s.class_id=m.class_id AND EXISTS(SELECT 1 FROM subject_enrollments en WHERE
          en.student_id=s.id AND en.subject_id=m.subject_id AND en.enrolled_from<=r.local_date
          AND (en.enrolled_until IS NULL OR en.enrolled_until>=r.local_date))))
      ORDER BY e.id DESC,m.id""",(rid,)):
        p=people.setdefault(row["student_id"],dict(name=row["full_name"],roll=row["roll_number"],
            classroom=row["code"],observed=row["observed_at"],subjects=[]))
        p["subjects"].append(dict(name=row["subject"],status=row["decision"] or "pending",time=row["checked_at"]))
    for p in people.values():
        p["recorded"]=all(x["status"] in ("present","late") for x in p["subjects"])
    return people


def linked_sessions(db,rid):
    """Report class-level submission separately from each student credit."""
    return [dict(row) for row in db.execute("""SELECT cs.id,cs.subject_name,cs.session_status,
        cs.attendance_status,cs.attendance_session_id,
        (SELECT COUNT(*) FROM attendance_records a WHERE a.session_id=cs.attendance_session_id) roster_size,
        CASE WHEN cs.session_status='conducted' THEN
          (SELECT COUNT(*) FROM attendance_records a WHERE a.session_id=cs.attendance_session_id
           AND a.status IN ('present','late')) ELSE 0 END credited,
        CASE WHEN cs.session_status='conducted' THEN
          (SELECT COUNT(*) FROM attendance_records a WHERE a.session_id=cs.attendance_session_id
           AND a.status IN ('pending','late_pending')) ELSE 0 END unresolved
        FROM checkpoint_run_sessions rs JOIN class_sessions cs ON cs.id=rs.class_session_id
        WHERE rs.run_id=? ORDER BY cs.subject_name,cs.id""",(rid,))]


@router.get("/results/{rid}")
def results(rid:int,user=staff):
    """Historical recognition and subject decisions, with the same scope as live display."""
    with database.connection() as db:
        run=db.execute("SELECT rule_id FROM checkpoint_runs WHERE id=?",(rid,)).fetchone()
        if not run or run["rule_id"] not in scope(db,user)[1]:
            raise HTTPException(403,"Unavailable checkpoint.")
        sessions=linked_sessions(db,rid)
        events=[dict(row) for row in db.execute("""SELECT outcome,observed_at FROM recognition_events
            WHERE run_id=? AND outcome<>'candidate' ORDER BY id DESC""",(rid,))]
        return dict(people=list(receipts(db,rid).values()),sessions=sessions,events=events)


@router.get("/display/{rid}")
def display(rid:int,user=staff):
    with database.connection() as db:
        run=db.execute("SELECT * FROM checkpoint_runs WHERE id=?",(rid,)).fetchone()
        if not run or run["rule_id"] not in scope(db,user)[1]:raise HTTPException(403,"Unavailable checkpoint.")
        if run["state"]!="open":return dict(image=None,state=run["state"],detail=run["detail"])
        packet=live_camera.watch_run(rid)
        people=receipts(db,rid) if any(b["student"] for b in packet.get("boxes",[])) else {}
        packet["boxes"]=[dict(box=b["box"],label=b["status"],person=people.get(b["student"]))
                         for b in packet.get("boxes",[])]
        return dict(state="open",automatic=bool(worker.auto.policy(db,rid)),**packet)


@router.get("/live")
def live(user=staff):
    now=now_kolkata()
    data={"now":now,"enabled":worker.camera_enabled(),"runs":[],"next":None}
    with database.connection() as db:
        _,groups=scope(db,user)
        upcoming=[occurrence(r,now) for r in db.execute("SELECT * FROM checkpoint_rules WHERE enabled") if r["id"] in groups]
        data["next"]=min((x for x in upcoming if x),default=None)
        data["recent"]=[dict(r) for r in db.execute("""SELECT s.subject_code,c.code,a.status,a.updated_at FROM attendance_records a
          JOIN attendance_sessions se ON se.id=a.session_id JOIN subjects s ON s.id=se.subject_id JOIN classes c ON c.id=se.class_id
          WHERE se.status='conducted' AND a.status IN ('present','late','absent') AND (? OR (se.lecturer_user_id=? AND EXISTS
          (SELECT 1 FROM lecturer_subject_assignments m WHERE m.lecturer_user_id=? AND m.class_id=c.id AND m.subject_id=s.id)))
          ORDER BY a.updated_at DESC LIMIT 4""",(user["role"]=="admin",user["id"],user["id"]))]
        for r in db.execute("""SELECT r.*,q.name FROM checkpoint_runs r JOIN checkpoint_rules q ON q.id=r.rule_id WHERE r.state='open'"""):
            if r["rule_id"] not in groups:continue
            rid=r["id"]
            results=[dict(x) for x in db.execute("""SELECT s.full_name,s.roll_number,e.outcome,e.observed_at FROM recognition_events e
                LEFT JOIN students s ON s.id=e.student_id WHERE e.run_id=? ORDER BY e.id DESC""",(rid,))]
            pending=db.execute("SELECT COUNT(*) FROM review_cases WHERE run_id=? AND state='open'",(rid,)).fetchone()[0]
            data["runs"].append(dict(id=rid,name=r["name"],room=r["classroom"],subjects=groups[r["rule_id"]],start=r["starts_at"],end=r["ends_at"],
                eligible=len(worker.eligible_ids(db,rid)),pending=pending,results=results,people=list(receipts(db,rid).values()),
                capturing=live_camera.sources.get(r["camera_index"])==rid,error=worker.camera_health_snapshot().get(str(r["camera_index"]),{}).get("last_error")))
    return data


@router.get("/watch/{rid}")
def watch(rid:int,user=staff):
    with database.connection() as db:
        row=db.execute("SELECT rule_id FROM checkpoint_runs WHERE id=? AND state='open'",(rid,)).fetchone()
        if not row or row[0] not in scope(db,user)[1]:raise HTTPException(403,"This window is unavailable.")
    return live_camera.watch_run(rid)


@router.post("/disable-selected")
def disable_selected(ids:list[int],user=staff):
    with database.connection(immediate=True) as db:
        now=now_kolkata()
        for rid in set(ids):disable(db,rid,user,now)
    return {"ok":True}


@router.get("/readiness")
def readiness(user=staff):
    with database.connection() as db:
        return [{"room":r["name"],"status":configuration.readiness(r["camera_index"])} for r in configuration.rooms_for(db,user)]
