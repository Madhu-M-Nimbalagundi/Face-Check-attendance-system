"""Admin checkpoint configuration and scoped review APIs."""
from datetime import date, time, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, model_validator
from . import configuration, database
from .checkpoint_worker import stamp, camera_enabled
from .security import require_roles, get_active_user
from .timeutil import now_kolkata

router=APIRouter(prefix="/api/checkpoints",tags=["checkpoints"])
admin=Depends(require_roles("admin"))

class Mapping(BaseModel):
    subject_id:int=Field(gt=0)
    class_id:int=Field(gt=0)
    lecturer_user_id:int=Field(gt=0)
    timetable_entry_id:int|None=Field(default=None,gt=0)

class Rule(BaseModel):
    name:str=Field(min_length=1,max_length=100)
    local_time:time
    timezone:str=Field(default="Asia/Kolkata",max_length=80)
    window_minutes:int=Field(default=5,ge=1,le=120)
    weekday:int=Field(ge=0,le=6)
    effective_from:date
    effective_until:date|None=None
    classroom:str=Field(min_length=1,max_length=80)
    camera_index:int=Field(default=0,ge=0,le=8)
    mappings:list[Mapping]=Field(min_length=1,max_length=30)
    @model_validator(mode="after")
    def validate(self):
        try:ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError,ValueError):raise ValueError("Unknown IANA timezone.")
        if self.effective_until and self.effective_until<self.effective_from:raise ValueError("Invalid effective date range.")
        if not self.name.strip() or not self.classroom.strip():raise ValueError("Name and classroom are required.")
        keys={(m.subject_id,m.class_id) for m in self.mappings}
        if len(keys)!=len(self.mappings):raise ValueError("Duplicate subject and class mapping.")
        return self

class Enabled(BaseModel):
    enabled:bool

class Resolution(BaseModel):
    status:str=Field(pattern="^(present|late|absent|dismiss)$")
    reason:str=Field(min_length=5,max_length=500)

def validate_mappings(db,body):
    for m in body.mappings:
        if not db.execute("""SELECT 1 FROM lecturer_subject_assignments a JOIN subjects s ON s.id=a.subject_id
          JOIN classes c ON c.id=a.class_id JOIN users u ON u.id=a.lecturer_user_id
          WHERE a.subject_id=? AND a.class_id=? AND a.lecturer_user_id=? AND s.is_active=1 AND c.is_active=1 AND u.is_active=1""",
          (m.subject_id,m.class_id,m.lecturer_user_id)).fetchone():
            raise HTTPException(422,"Each mapping must reference an active lecturer assignment.")
        if m.timetable_entry_id is not None and not db.execute("""SELECT 1 FROM timetable_entries WHERE id=?
          AND subject_id=? AND class_id=? AND lecturer_user_id=? AND is_active=1 AND day_of_week=?""",
          (m.timetable_entry_id,m.subject_id,m.class_id,m.lecturer_user_id,body.weekday)).fetchone():
            raise HTTPException(422,"Selected timetable occurrence must match the assignment and checkpoint weekday.")


@router.get("/rules")
def rules(user=admin):
    with database.connection() as db:
        rows=[dict(r) for r in db.execute("SELECT * FROM checkpoint_rules ORDER BY id DESC")]
        for r in rows:
            r["mappings"]=[dict(m) for m in db.execute("""SELECT m.*,s.name subject_name,c.name class_name,l.full_name lecturer_name
              FROM checkpoint_mappings m JOIN subjects s ON s.id=m.subject_id JOIN classes c ON c.id=m.class_id
              JOIN lecturers l ON l.user_id=m.lecturer_user_id WHERE m.rule_id=?""",(r["id"],))]
    return {"rules":rows,"camera_enabled":camera_enabled()}

@router.post("/rules",status_code=201)
def configured_rule(body:Rule,user=admin):
    with database.connection(immediate=True) as db:
        configuration.require_room(db,user,body.classroom,body.camera_index)
        check_existing_windows(db,body.model_dump(mode="json"))
        return insert_rule(db,body,user)


def create_rule(body:Rule,user=admin):
    with database.connection(immediate=True) as db:
        check_existing_windows(db,body.model_dump(mode="json"))
        return insert_rule(db,body,user)


def check_existing_windows(db,rule,exclude=None):
    # Compare weekly intervals at their first common calendar week. IST has no DST.
    if rule["timezone"]!="Asia/Kolkata":
        raise HTTPException(422,"Use Asia/Kolkata for campus checkpoints.")
    if time.fromisoformat(rule["local_time"]).tzinfo:
        raise HTTPException(422,"Choose a local campus time.")
    for row in db.execute("SELECT * FROM checkpoint_rules WHERE enabled AND camera_index=?",(rule["camera_index"],)):
        if row["id"]==exclude:continue
        first=max(date.fromisoformat(rule["effective_from"]),date.fromisoformat(row["effective_from"]))
        for item,other in ((rule,row),(row,rule)):
            day=first+timedelta(days=(item["weekday"]-first.weekday())%7)
            if item["effective_until"] and day.isoformat()>item["effective_until"]:continue
            for offset in (-1,0,1):
                neighbour=day+timedelta(days=offset)
                if neighbour.weekday()!=other["weekday"] or neighbour.isoformat()<other["effective_from"] or (other["effective_until"] and neighbour.isoformat()>other["effective_until"]):continue
                start=datetime.combine(day,time.fromisoformat(item["local_time"]),ZoneInfo(item["timezone"]))
                second=datetime.combine(neighbour,time.fromisoformat(other["local_time"]),ZoneInfo(other["timezone"]))
                if start<second+timedelta(minutes=other["window_minutes"]) and second<start+timedelta(minutes=item["window_minutes"]):
                    raise HTTPException(409,"An existing checkpoint already reserves this camera at that time.")


def insert_rule(db,body,user):
    validate_mappings(db,body)
    cur=db.execute("""INSERT INTO checkpoint_rules(name,local_time,timezone,window_minutes,weekday,effective_from,effective_until,
      classroom,camera_index,created_by,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
      (body.name.strip(),body.local_time.isoformat(timespec="seconds"),body.timezone,body.window_minutes,body.weekday,
       body.effective_from.isoformat(),body.effective_until.isoformat() if body.effective_until else None,
       body.classroom.strip(),body.camera_index,user["id"],stamp()))
    rid=cur.lastrowid
    from .migrations_v7 import ensure_room
    try:room_id=ensure_room(db,body.classroom)
    except ValueError as exc:raise HTTPException(422,str(exc)) from exc
    db.execute("UPDATE checkpoint_rules SET classroom_id=? WHERE id=?",(room_id,rid))
    db.executemany("INSERT INTO checkpoint_mappings(rule_id,subject_id,class_id,lecturer_user_id,timetable_entry_id) VALUES(?,?,?,?,?)",
      [(rid,m.subject_id,m.class_id,m.lecturer_user_id,m.timetable_entry_id) for m in body.mappings])
    database.audit(db,user["id"],"create_checkpoint_rule","checkpoint_rule",rid,{"mapping_count":len(body.mappings)})
    return {"id":rid}

@router.patch("/rules/{rule_id}")
def enable_rule(rule_id:int,body:Enabled,user=admin):
    with database.connection(immediate=True) as db:
        row=db.execute("SELECT * FROM checkpoint_rules WHERE id=?",(rule_id,)).fetchone()
        if row and body.enabled:
            configuration.require_room(db,user,row["classroom"],row["camera_index"])
            check_existing_windows(db,row,rule_id)
        cur=db.execute("UPDATE checkpoint_rules SET enabled=? WHERE id=?",(int(body.enabled),rule_id))
        if not cur.rowcount:raise HTTPException(404,"Checkpoint rule not found.")
        database.audit(db,user["id"],"toggle_checkpoint_rule","checkpoint_rule",rule_id,{"enabled":body.enabled})
    return {"ok":True}

@router.get("/runs")
def runs(user=admin):
    with database.connection() as db:
        return [dict(r) for r in db.execute("""SELECT r.id,r.rule_id,r.local_date,r.starts_at,r.ends_at,r.classroom,r.state,r.detail,
          q.name,(SELECT COUNT(*) FROM checkpoint_run_sessions x WHERE x.run_id=r.id) linked_sessions,
          (SELECT COUNT(*) FROM recognition_events e WHERE e.run_id=r.id AND e.outcome='candidate') candidates
          FROM checkpoint_runs r JOIN checkpoint_rules q ON q.id=r.rule_id ORDER BY r.starts_at DESC LIMIT 200""")]

@router.post("/runs/{run_id}/cancel")
def cancel_run(run_id:int,user=admin):
    with database.connection(immediate=True) as db:
        cur=db.execute("UPDATE checkpoint_runs SET state='cancelled',finished_at=?,detail='Cancelled by administrator' WHERE id=? AND state='open'",(stamp(),run_id))
        if not cur.rowcount:raise HTTPException(409,"Only open runs can be cancelled.")
        database.audit(db,user["id"],"cancel_checkpoint","checkpoint_run",run_id)
    return {"ok":True}

@router.get("/reviews")
def reviews(user:dict=Depends(get_active_user)):
    with database.connection() as db:
        sql="""SELECT r.id,r.run_id,r.session_id,r.student_id,r.reason,r.state,r.created_at,(SELECT status FROM attendance_records WHERE session_id=r.session_id AND student_id=r.student_id) attendance_state,st.full_name,st.roll_number,
          s.name subject_name,c.name class_name FROM review_cases r LEFT JOIN students st ON st.id=r.student_id
          LEFT JOIN attendance_sessions a ON a.id=r.session_id LEFT JOIN subjects s ON s.id=a.subject_id
          LEFT JOIN classes c ON c.id=a.class_id WHERE r.state='open'"""
        args=[]
        if user["role"]=="lecturer":
            sql+=" AND a.lecturer_user_id=? AND EXISTS(SELECT 1 FROM lecturer_subject_assignments x WHERE x.lecturer_user_id=? AND x.subject_id=a.subject_id AND x.class_id=a.class_id)"
            args=[user["id"],user["id"]]
        return [dict(r) for r in db.execute(sql+" ORDER BY r.created_at DESC LIMIT 500",args)]

@router.post("/reviews/{review_id}/resolve")
def resolve(review_id:int,body:Resolution,user:dict=Depends(get_active_user)):
    reason=body.reason.strip()
    if len(reason)<5:raise HTTPException(422,"Provide a reason of at least five characters.")
    with database.connection(immediate=True) as db:
        row=db.execute("""SELECT r.*,a.status session_status,a.attendance_submitted_at,a.subject_id,a.class_id,a.lecturer_user_id
          FROM review_cases r LEFT JOIN attendance_sessions a ON a.id=r.session_id WHERE r.id=?""",(review_id,)).fetchone()
        if not row:raise HTTPException(404,"Review not found.")
        if user["role"]=="lecturer" and (row["lecturer_user_id"]!=user["id"] or not db.execute(
          "SELECT 1 FROM lecturer_subject_assignments WHERE lecturer_user_id=? AND subject_id=? AND class_id=?",
          (user["id"],row["subject_id"],row["class_id"])).fetchone()):raise HTTPException(404,"Review not found.")
        if row["state"]!="open":raise HTTPException(409,"Review is already resolved.")
        before=None
        if body.status!="dismiss":
            if row["session_status"]!="conducted" or row["student_id"] is None:raise HTTPException(409,"This review has no eligible conducted session.")
            record=db.execute("SELECT status FROM attendance_records WHERE session_id=? AND student_id=?",(row["session_id"],row["student_id"])).fetchone()
            if not record:raise HTTPException(404,"Attendance record not found.")
            before=record["status"]
            if row["attendance_submitted_at"]:raise HTTPException(409,"Use a reasoned correction for submitted attendance.")
            if before=="late_pending" and body.status=="present":raise HTTPException(409,"Approve late arrival or mark absent.")
            if before not in ("pending","late_pending"):raise HTTPException(409,"Attendance was already finalized. Use the correction workflow.")
            if body.status=="late" and before!="late_pending":raise HTTPException(409,"Flag the record for late review before approving late arrival.")
            now=now_kolkata().isoformat(timespec="seconds")
            evidence=db.execute("""SELECT observed_at FROM recognition_events WHERE run_id=? AND student_id=? AND outcome='candidate'""",
              (row["run_id"],row["student_id"])).fetchone()
            method="checkpoint" if evidence and body.status in ("present","late") else "manual"
            observed=evidence["observed_at"] if evidence else now
            db.execute("""UPDATE attendance_records SET status=?,method=?,checked_at=CASE WHEN ? IN ('present','late') THEN COALESCE(checked_at,?) ELSE NULL END,
              marked_by=?,updated_at=?,reason=?,finalized_at=? WHERE session_id=? AND student_id=?""",
              (body.status,method,body.status,observed,user["id"],now,reason,now,row["session_id"],row["student_id"]))
        db.execute("UPDATE review_cases SET state='resolved',resolved_at=?,resolved_by=?,resolution=? WHERE id=?",(stamp(),user["id"],reason,review_id))
        if body.status!="dismiss":
            db.execute("""UPDATE review_cases SET state='resolved',resolved_at=?,resolved_by=?,resolution=?
              WHERE session_id=? AND student_id=? AND state='open' AND reason='Checkpoint face candidate'""",
              (stamp(),user["id"],f"Resolved through review {review_id}: {reason}",row["session_id"],row["student_id"]))
        database.audit(db,user["id"],"resolve_checkpoint_review","review_case",review_id,{"before":before,"after":body.status,"reason":reason})
    return {"ok":True}

class CameraSelection(BaseModel):
    camera_index:int=Field(default=0,ge=0,le=8)

class DemoCheckpoint(CameraSelection):
    classroom:str=Field(default="CSE 101",min_length=1,max_length=80,pattern=r"\S")
    create_missing:bool=False
    mapping:Mapping|None=None
    mappings:list[Mapping]=Field(default_factory=list,max_length=30)

@router.post("/camera/reserve")
def reserve(user:dict=Depends(get_active_user)):
    from .checkpoint_worker import reserve_browser
    if not reserve_browser(user["session_hash"]):
        raise HTTPException(409,"Camera already in use by a checkpoint or another browser. Try again after it closes.")
    return {"ok":True}

@router.post("/camera/release")
def release(user:dict=Depends(get_active_user)):
    from .checkpoint_worker import release_browser
    release_browser(user["session_hash"])
    return {"ok":True}

@router.post("/camera/test")
def camera_test(body:CameraSelection,user=admin):
    from .checkpoint_worker import test_camera
    with database.connection() as db:configuration.active_camera(db,body.camera_index)
    result=test_camera(body.camera_index)
    with database.connection(immediate=True) as db:
        database.audit(db,user["id"],"camera_test" if result["ok"] else "camera_test_failed","camera",body.camera_index,
            {"message":result["detail"]})
    return result

@router.get("/diagnostics")
def diagnostics(user=admin):
    from .checkpoint_worker import camera_status, camera_health_snapshot
    from . import attendance_routes
    import os
    now=datetime.now(timezone.utc)
    upcoming=[]
    with database.connection() as db:
        for rule in db.execute("SELECT * FROM checkpoint_rules WHERE enabled=1"):
            zone=ZoneInfo(rule["timezone"])
            local=now.astimezone(zone)
            day=max(local.date(),date.fromisoformat(rule["effective_from"]))
            day+=timedelta(days=(rule["weekday"]-day.weekday())%7)
            start=datetime.combine(day,time.fromisoformat(rule["local_time"]),zone)
            if start<=local:start+=timedelta(days=7)
            if not rule["effective_until"] or start.date()<=date.fromisoformat(rule["effective_until"]):
                upcoming.append(start)
        events=[dict(r) for r in db.execute("""SELECT e.run_id,e.outcome,e.distance,e.observed_at,s.roll_number,s.full_name
          FROM recognition_events e LEFT JOIN students s ON s.id=e.student_id ORDER BY e.id DESC LIMIT 30""")]
        cameras=[dict(r,status=configuration.readiness(r["camera_index"])) for r in db.execute("SELECT * FROM cameras WHERE active ORDER BY camera_index")]
        rooms=configuration.rooms_for(db,user)
        failures=[dict(r) for r in db.execute("""SELECT created_at at,entity_id camera,json_extract(details_json,'$.message') message FROM audit_logs
            WHERE action='camera_test_failed' UNION ALL SELECT finished_at,camera_index,detail FROM checkpoint_runs
            WHERE state='camera_error' ORDER BY 1 DESC LIMIT 40""")]
        stored=db.execute("SELECT COUNT(*) FROM face_profiles").fetchone()[0]
    matcher=attendance_routes.matcher
    import cv2
    from pathlib import Path
    detector=Path(cv2.data.haarcascades)/"haarcascade_frontalface_default.xml"
    model=hasattr(cv2,"face") and detector.exists() and not cv2.CascadeClassifier(str(detector)).empty()
    return {"cameras":cameras,"rooms":rooms,"errors":failures,"model":model,"camera_enabled":camera_enabled(),"camera_status":camera_status(),"camera_health":camera_health_snapshot(),"demo_mode":os.environ.get("ATTENDANCE_DEMO_MODE")=="true",
      "stored_templates":stored,"usable_templates":len(matcher.usable_ids()) if matcher and hasattr(matcher,"usable_ids") else 0,
      "next_checkpoint":min(upcoming).isoformat() if upcoming else None,"events":events,"runs":runs(user)[:12]}

def selection(db,body,day,usable):
    items=body.mappings or ([body.mapping] if body.mapping else [])
    if not items or len({m.class_id for m in items})!=1 or len({m.subject_id for m in items})!=len(items):
        raise HTTPException(422,"Choose distinct subjects from one class.")
    details=[]
    for m in items:
        ids=(m.subject_id,m.class_id,m.lecturer_user_id)
        assignment=db.execute("""SELECT s.subject_code FROM lecturer_subject_assignments a JOIN subjects s ON s.id=a.subject_id
            JOIN classes c ON c.id=a.class_id JOIN users u ON u.id=a.lecturer_user_id
            WHERE a.subject_id=? AND a.class_id=? AND a.lecturer_user_id=? AND s.is_active AND c.is_active AND u.is_active""",ids).fetchone()
        if not assignment:raise HTTPException(422,"Missing active subject assignment.")
        people=[dict(r,usable=r["id"] in usable) for r in db.execute("""SELECT DISTINCT st.id,st.full_name,st.roll_number
            FROM students st JOIN subject_enrollments e ON e.student_id=st.id
            WHERE e.subject_id=? AND st.class_id=? AND st.is_active AND e.enrolled_from<=?
            AND (e.enrolled_until IS NULL OR e.enrolled_until>=?) ORDER BY st.roll_number""",(*ids[:2],day,day))]
        sessions=[dict(r) for r in db.execute("""SELECT cs.id,cs.timetable_entry_id,cs.scheduled_start_time,cs.scheduled_end_time,
            cs.classroom_name,cs.session_status,cs.attendance_status FROM class_sessions cs JOIN timetable_entries t ON t.id=cs.timetable_entry_id
            WHERE cs.subject_id=? AND cs.class_id=? AND cs.lecturer_user_id=? AND cs.session_date=?
            AND cs.session_status<>'cancelled' AND t.is_active ORDER BY cs.scheduled_start_time""",(*ids,day))]
        details.append(dict(code=assignment[0],students=people,usable=sum(p["usable"] for p in people),sessions=sessions))
    return items,details


def usable_profiles():
    from .attendance_routes import matcher
    return matcher.usable_ids() if matcher else set()


def conflict(db,target,index):
    now=target-timedelta(minutes=2)
    if db.execute("SELECT 1 FROM checkpoint_runs WHERE state='open' AND camera_index=?",(index,)).fetchone():
        return "Camera busy with an active checkpoint. Wait for completion."
    for r in db.execute("SELECT * FROM checkpoint_rules WHERE enabled AND camera_index=?",(index,)):
        zone=ZoneInfo(r["timezone"])
        for offset in (-1,0,1):
            day=target.astimezone(zone).date()+timedelta(days=offset)
            if day.weekday()!=r["weekday"] or day.isoformat()<r["effective_from"] or (r["effective_until"] and day.isoformat()>r["effective_until"]):continue
            start=datetime.combine(day,time.fromisoformat(r["local_time"]),zone)
            if start<target+timedelta(minutes=3) and start+timedelta(minutes=r["window_minutes"])>now:
                return f"Camera reserved for {r['name']} at {start.isoformat()}. Wait for this window to finish."
    return None


@router.post("/selection")
def inspect_selection(body:DemoCheckpoint,user=admin):
    target=now_kolkata()+timedelta(minutes=2)
    usable=usable_profiles()
    with database.connection() as db:
        _,details=selection(db,body,target.date().isoformat(),usable)
        return dict(subjects=details,day=target.date(),busy=conflict(db,target,body.camera_index))


@router.post("/live/start")
def live_start(body:DemoCheckpoint,user=admin):
    from . import attendance_routes, live_camera
    if not camera_enabled():raise HTTPException(409,"Camera service is disabled.")
    usable=usable_profiles()
    with database.connection() as db:
        configuration.require_room(db,user,body.classroom,body.camera_index)
        _,details=selection(db,body,now_kolkata().date().isoformat(),usable)
    allowed={s["id"] for d in details for s in d["students"] if s["usable"]}
    if not allowed:raise HTTPException(409,"No usable enrolled faces for this selection.")
    if not live_camera.start(body.camera_index,attendance_routes.matcher,allowed,user["session_hash"]):
        raise HTTPException(409,"Camera busy. Close other previews or select the active camera.")
    return {"eligible":len(allowed)}


@router.get("/live/frame")
def live_frame(user=admin):
    from . import live_camera
    return live_camera.poll(user["session_hash"])


@router.post("/live/stop")
def live_stop(user=admin):
    from . import live_camera
    live_camera.stop(user["session_hash"])
    return {"ok":True}


@router.post("/demo-test",status_code=201)
def schedule_demo(body:DemoCheckpoint,user=admin):
    import os
    from . import timetable_routes as tt
    if os.environ.get("ATTENDANCE_DEMO_MODE")!="true" or not camera_enabled():
        raise HTTPException(409,"Open the existing workspace with Start-Camera-Demo.ps1.")
    target=(now_kolkata()+timedelta(minutes=2)).replace(microsecond=0)
    day=target.date()
    usable=usable_profiles()
    with database.connection(immediate=True) as db:
        configuration.require_room(db,user,body.classroom,body.camera_index)
        problem=conflict(db,target,body.camera_index)
        if problem:raise HTTPException(409,problem)
        if db.execute("SELECT 1 FROM academic_holidays WHERE enabled AND holiday_date=?",(day.isoformat(),)).fetchone():
            raise HTTPException(409,"Holiday. Choose a teaching day.")
        items,details=selection(db,body,day.isoformat(),usable)
        mapped=[]
        slot=target.replace(second=0)+timedelta(minutes=1)
        for m,d in zip(items,details):
            if not d["usable"]:raise HTTPException(409,d["code"]+": no eligible student with a usable face. Check subject enrollment.")
            rows=d["sessions"]
            if m.timetable_entry_id:
                rows=[r for r in rows if r["timetable_entry_id"]==m.timetable_entry_id]
                if not rows:raise HTTPException(409,"Session changed. Refresh the selection.")
            if len(rows)>1:raise HTTPException(409,"Choose the exact session for "+d["code"])
            if rows:
                row=rows[0]
                if row["attendance_status"]=="submitted" or row["classroom_name"].casefold()!=body.classroom.strip().casefold():
                    raise HTTPException(409,"Choose an unsubmitted session in the selected classroom.")
                entry=row["timetable_entry_id"]
            else:
                if not body.create_missing:raise HTTPException(409,"Missing dated session. Confirm creation of one-day demo sessions.")
                end=slot+timedelta(minutes=5)
                if end.date()!=day:raise HTTPException(409,"Insufficient time today. Try tomorrow.")
                t=tt.TimetableIn(subject_id=m.subject_id,class_id=m.class_id,lecturer_user_id=m.lecturer_user_id,
                    classroom=body.classroom,day_of_week=day.weekday(),start_time=slot.time(),end_time=end.time(),
                    effective_from=day,effective_until=day)
                entry=tt.insert_entry(db,t,user,now_kolkata().isoformat(timespec="seconds"))["id"]
                slot=end
            mapped.append(m.model_copy(update={"timetable_entry_id":entry}))
        rule=Rule(name="Camera demonstration "+target.strftime("%H:%M:%S"),
          local_time=target.time(),weekday=target.weekday(),effective_from=day,effective_until=day,window_minutes=3,
          classroom=body.classroom,camera_index=body.camera_index,mappings=mapped)
        result=insert_rule(db,rule,user)
    return {**result,"starts_at":target.isoformat(timespec="seconds")}
