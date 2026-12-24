"""Practice-only laptop workflow. The standard scheduler consumes these reservations."""
import os
from datetime import date,time,datetime,timedelta
from fastapi import APIRouter,Depends,HTTPException
from pydantic import BaseModel,Field
from . import database, practice, configuration, staff_checkpoints as staff
from . import checkpoint_worker as worker, checkpoint_routes as cp, timetable_routes as tt
from .security import require_roles,get_active_user
from .timeutil import now_kolkata


def require_practice():
    if not practice.enabled():raise HTTPException(404,"Practice mode is not running.")


router=APIRouter(prefix="/api/practice",dependencies=[Depends(require_practice)])
admin=Depends(require_roles("admin"))
signed=Depends(get_active_user)


class Booking(BaseModel):
    code:str
    subjects:list[int]=Field(min_length=1,max_length=8)
    dates:list[date]=Field(min_length=1,max_length=100)
    start:time
    duration:int=Field(default=5,ge=1,le=120)
    label:int
    name:str=Field(default="",max_length=100)
    replace:int|None=None
    pair:int|None=Field(default=None,ge=0,le=2)


class Demo(BaseModel):
    duration:int=Field(default=1,ge=1,le=5)
    next_lesson:bool=False


def courses(db,user):
    return [dict(r) for r in db.execute("""SELECT p.code,p.room,p.class_id,c.department_id,x.subject_id,a.lecturer_user_id teacher,
      s.subject_code,s.name,l.full_name lecturer FROM practice_classes p JOIN practice_subjects x ON x.class_id=p.class_id
      JOIN classes c ON c.id=p.class_id JOIN subjects s ON s.id=x.subject_id
      JOIN lecturer_subject_assignments a ON a.class_id=p.class_id AND a.subject_id=x.subject_id
      JOIN lecturers l ON l.user_id=a.lecturer_user_id JOIN users u ON u.id=l.user_id
      WHERE c.is_active AND s.is_active AND u.is_active AND ((? AND a.lecturer_user_id=x.teacher) OR (NOT ? AND a.lecturer_user_id=?)) ORDER BY p.rowid,x.position""",
      (user["role"]=="admin",user["role"]=="admin",user["id"]))]


def camera(db):
    entry=db.execute("SELECT entity_id FROM audit_logs WHERE action='practice_device' ORDER BY id DESC LIMIT 1").fetchone()
    index=int(entry[0]) if entry else 0
    configuration.active_camera(db,index)
    return index


@router.post("/camera")
def select_camera(body:cp.CameraSelection,user=admin):
    with database.connection(immediate=True) as db:
        configuration.active_camera(db,body.camera_index)
        database.audit(db,user["id"],"practice_device","camera",body.camera_index)
    return {"ok":True}


@router.get("/catalogue")
def catalogue(user=signed):
    with database.connection() as db:
        subjects=courses(db,user)
        weekly=tt._entry_rows(db,lecturer_id=user["id"] if user["role"]=="lecturer" else None)
        names=[dict(r) for r in db.execute("SELECT * FROM checkpoint_types WHERE active ORDER BY custom,id")]
        try:index=camera(db)
        except HTTPException:index=None
        label=db.execute("SELECT name FROM cameras WHERE camera_index=?",(index,)).fetchone()
        today=now_kolkata().date().isoformat()
        stats={}
        if user["role"]=="admin":
            for key,sql in {
                "Classes":"SELECT count(*) FROM practice_classes",
                "Subjects":"SELECT count(*) FROM practice_subjects",
                "Students":"SELECT count(*) FROM students WHERE is_active AND department_id NOT IN (SELECT department_id FROM interview_demo_seed)",
                "Lecturers":"SELECT count(*) FROM lecturers l JOIN users u ON u.id=l.user_id WHERE u.is_active",
                "Open reviews":"SELECT count(*) FROM review_cases WHERE state='open'",
                "Scheduled today":"SELECT count(*) FROM class_sessions WHERE session_status='scheduled' AND session_date=?",
                "Conducted today":"SELECT count(*) FROM class_sessions WHERE session_status='conducted' AND session_date=?"
            }.items():stats[key]=db.execute(sql,(today,) if '?' in sql else ()).fetchone()[0]
            demo_count=db.execute("SELECT count(*) FROM students WHERE is_active AND department_id IN (SELECT department_id FROM interview_demo_seed)").fetchone()[0]
            if demo_count:stats["Fictional sample students"]=demo_count
            stats["Usable profiles"]=len(cp.usable_profiles())
            counts=dict(db.execute("""SELECT a.status,count(*) FROM attendance_records a JOIN attendance_sessions s ON s.id=a.session_id
                WHERE s.status='conducted' AND substr(s.started_at,1,10)=? GROUP BY a.status""",(today,)).fetchall())
            present=counts.get("present",0)+counts.get("late",0)
            absent=counts.get("absent",0)
            stats.update({"Credited today":present,"Absent today":absent,"Today’s attendance":f"{100*present/(present+absent):.1f}%" if present+absent else "N/A"})
        stats["Active teaching periods"]=len([r for r in weekly if not r["effective_until"] or r["effective_until"]>=today])
        return dict(subjects=subjects,weekly=[r for r in weekly if not r["effective_until"] or r["effective_until"]>=today],
          types=names,device="Laptop Webcam" if index==0 else label[0] if label else "Unavailable",
          status=configuration.readiness(index),stats=stats,index=index if user["role"]=="admin" else None)


def resolve(db,body,user):
    choices={r["subject_id"]:r for r in courses(db,user) if r["code"]==body.code}
    if len(set(body.subjects))!=len(body.subjects) or any(s not in choices for s in body.subjects):
        raise HTTPException(403,"Select only assigned subjects in one class.")
    if body.start.tzinfo or body.start.microsecond or len(set(body.dates))!=len(body.dates):
        raise HTTPException(422,"Choose distinct dates and a local time in IST.")
    rows=[choices[s] for s in body.subjects]
    return rows,[cp.Mapping(class_id=r["class_id"],subject_id=r["subject_id"],lecturer_user_id=r["teacher"]) for r in rows]


def roster(db,mapping,day,usable):
    people={r[0] for r in db.execute("""SELECT DISTINCT s.id FROM students s JOIN subject_enrollments e ON e.student_id=s.id
        WHERE s.class_id=? AND s.is_active AND e.subject_id=? AND e.enrolled_from<=? AND (e.enrolled_until IS NULL OR e.enrolled_until>=?)""",
        (mapping.class_id,mapping.subject_id,day.isoformat(),day.isoformat()))}
    return people,people & usable


def select_sessions(db,m,day):
    return db.execute("""SELECT cs.* FROM class_sessions cs JOIN timetable_entries t ON t.id=cs.timetable_entry_id
      WHERE t.is_active AND cs.subject_id=? AND cs.class_id=? AND cs.session_date=?""",
      (m.subject_id,m.class_id,day.isoformat())).fetchall()


def day_plan(db,body,user,day,default):
    if body.pair is None:return default
    slots=[x[0] for x in practice.PERIODS[body.pair*2:body.pair*2+2]]
    allowed={r["subject_id"]:r for r in courses(db,user) if r["code"]==body.code}
    rows=db.execute("""SELECT cs.subject_id,cs.lecturer_user_id FROM class_sessions cs JOIN timetable_entries t
      ON t.id=cs.timetable_entry_id WHERE t.is_active AND cs.class_id=? AND cs.session_date=?
      AND cs.scheduled_start_time IN (?,?) AND cs.session_status<>'cancelled' ORDER BY cs.scheduled_start_time""",
      (default[0][0]["class_id"],day.isoformat(),*slots)).fetchall()
    ids=list(dict.fromkeys(r[0] for r in rows if r[0] in allowed and (user["role"]=="admin" or r[1]==user["id"])))
    if not ids:return [],[]
    return resolve(db,body.model_copy(update={"subjects":ids}),user)


@router.post("/preview")
def preview(body:Booking,user=signed):
    usable=cp.usable_profiles()
    with database.connection() as db:
        default=resolve(db,body,user)
        all_ids=set()
        missing=set()
        profiles=set()
        for day in body.dates:
            rows,mappings=day_plan(db,body,user,day,default)
            for m,row in zip(mappings,rows):
                if day==min(body.dates):
                    people,faces=roster(db,m,day,usable)
                    all_ids.update(people)
                    profiles.update(faces)
                if not select_sessions(db,m,day):missing.add(row["name"])
        return dict(students=len(all_ids),faces=len(profiles),missing=sorted(missing))


def create_slot(db,m,day,room,user,now,live):
    # A teaching period is independent of the camera window.
    periods=practice.PERIODS+[("16:00","17:00"),("17:00","18:00")]
    for start,end in periods:
        if not live and day==now.date() and start<=now.strftime("%H:%M"):continue
        t=tt.TimetableIn(subject_id=m.subject_id,class_id=m.class_id,lecturer_user_id=m.lecturer_user_id,
            effective_from=day,effective_until=day,day_of_week=day.weekday(),classroom=room,start_time=start,end_time=end)
        try:tt._check_conflict(db,t)
        except HTTPException as exc:
            if exc.status_code==409:continue
            raise
        return tt.insert_entry(db,t,user,now.isoformat(timespec="seconds"))["id"]
    raise HTTPException(409,"No free teaching period. Choose another teaching date.")


def book(db,body,user,live=False):
    now=now_kolkata()
    default=resolve(db,body,user)
    device=camera(db)
    usable=cp.usable_profiles()
    label=db.execute("SELECT * FROM checkpoint_types WHERE active AND id=?",(body.label,)).fetchone()
    if not label:raise HTTPException(422,"Choose an active checkpoint name.")
    name=body.name.strip() if label["custom"] else label["name"]
    if not name:raise HTTPException(422,"Enter a checkpoint name.")
    if body.replace:
        if not db.execute("SELECT 1 FROM practice_rules WHERE rule_id=? AND kind='booking'",(body.replace,)).fetchone():
            raise HTTPException(409,"Only a future practice booking can be replaced.")
        staff.disable(db,body.replace,user,now)
    created=[]
    for day in sorted(body.dates):
        start=datetime.combine(day,body.start,now.tzinfo)
        if start<=now or day>now.date()+timedelta(days=365):raise HTTPException(422,"Choose a future time within a year.")
        if day.weekday()==6 and not live or db.execute("SELECT 1 FROM academic_holidays WHERE enabled AND holiday_date=?",(day.isoformat(),)).fetchone():
            if len(body.dates)>1:continue
            raise HTTPException(409,"Choose a working day outside holidays.")
        rows,mappings=day_plan(db,body,user,day,default)
        if not rows:continue
        staff.check_free(db,start,body.duration,device)
        mapped=[]
        shared=usable.copy()
        for m,item in zip(mappings,rows):
            people,faces=roster(db,m,day,usable)
            if not people:raise HTTPException(409,f"No eligible students for {item['name']} on {day}.")
            shared.intersection_update(faces)
            sessions=select_sessions(db,m,day)
            if sessions and user["role"]=="admin":
                assigned={s["lecturer_user_id"] for s in sessions if s["session_status"]!="cancelled"}
                if len(assigned)==1:m=m.model_copy(update={"lecturer_user_id":next(iter(assigned))})
            if sessions:
                valid=[r for r in sessions if r["session_status"]!="cancelled" and r["attendance_status"]!="submitted" and r["lecturer_user_id"]==m.lecturer_user_id]
                if len(valid)>1:valid=[r for r in valid if r["scheduled_start_time"]<=start.strftime("%H:%M")<r["scheduled_end_time"]]
                if len(valid)!=1:raise HTTPException(409,f"{item['name']} on {day} is cancelled, submitted, reassigned or ambiguous. Review the timetable.")
                tid=valid[0]["timetable_entry_id"]
            else:tid=create_slot(db,m,day,item["room"],user,now,live)
            mapped.append(m.model_copy(update={"timetable_entry_id":tid}))
        if live and not shared:raise HTTPException(409,"No usable face is enrolled in both selected subjects.")
        rule=cp.Rule(name=name,local_time=body.start,window_minutes=body.duration,weekday=day.weekday(),effective_from=day,
                     effective_until=day,classroom=rows[0]["room"],camera_index=device,mappings=mapped)
        rid=cp.insert_rule(db,rule,user)["id"]
        db.execute("UPDATE checkpoint_rules SET type_id=? WHERE id=?",(body.label,rid))
        db.execute("INSERT INTO practice_rules VALUES(?,?)",(rid,"live" if live else "booking"))
        created.append(dict(id=rid,start=start,end=start+timedelta(minutes=body.duration)))
    if not created:raise HTTPException(409,"No matching teaching dates. Check the selected periods, holidays and assignments.")
    return created


@router.post("/book")
def schedule(body:Booking,user=signed):
    with database.connection(immediate=True) as db:return book(db,body,user)


@router.post("/start")
def start_demo(body:Demo,user=admin):
    if not worker.camera_enabled():raise HTTPException(409,"Start the laptop practice launcher first.")
    def request(db):
        start=(now_kolkata()+timedelta(seconds=30)).replace(microsecond=0)
        ids=[r[0] for r in db.execute("""SELECT x.subject_id FROM practice_subjects x JOIN practice_classes c ON c.class_id=x.class_id
           WHERE c.code='CSE' AND x.position IN (0,1) ORDER BY x.position""")]
        custom=db.execute("SELECT id FROM checkpoint_types WHERE custom AND active").fetchone()
        if len(ids)!=2 or not custom:raise HTTPException(409,"Restore the practice subject assignments and custom checkpoint type.")
        if body.next_lesson:
            if not worker.auto.enabled():raise HTTPException(409,"Automatic capture completion is disabled.")
            usable=cp.usable_profiles()
            for row in db.execute("""SELECT cs.* FROM class_sessions cs JOIN practice_classes c ON c.class_id=cs.class_id
                JOIN timetable_entries t ON t.id=cs.timetable_entry_id
                WHERE c.code='CSE' AND cs.subject_id IN (?,?) AND cs.session_status<>'cancelled'
                AND cs.attendance_status='pending' AND cs.session_date>=? AND cs.session_date<=?
                AND t.is_active ORDER BY cs.session_date,cs.scheduled_start_time""",
                (*ids,start.date().isoformat(),(start.date()+timedelta(days=14)).isoformat())):
                day=date.fromisoformat(row["session_date"])
                lesson_start=datetime.combine(day,time.fromisoformat(row["scheduled_start_time"]),start.tzinfo)
                lesson_end=datetime.combine(day,time.fromisoformat(row["scheduled_end_time"]),start.tzinfo)
                window=max(start,lesson_start)
                if window+timedelta(minutes=body.duration)>lesson_end or window>lesson_start+timedelta(minutes=int(os.getenv("ATTENDANCE_LATE_GRACE_MINUTES","15"))):
                    continue
                mapping=cp.Mapping(subject_id=row["subject_id"],class_id=row["class_id"],lecturer_user_id=row["lecturer_user_id"])
                eligible=roster(db,mapping,day,usable)[1]
                if row["attendance_session_id"]:
                    eligible.intersection_update(r[0] for r in db.execute(
                        "SELECT student_id FROM attendance_records WHERE session_id=? AND status='pending'",
                        (row["attendance_session_id"],)))
                if not eligible:continue
                if db.execute("SELECT 1 FROM academic_holidays WHERE enabled AND holiday_date=?",(day.isoformat(),)).fetchone():continue
                try:staff.check_free(db,window,body.duration,camera(db))
                except HTTPException:continue
                return Booking(code="CSE",subjects=[row["subject_id"]],dates=[day],start=window.time(),duration=body.duration,label=custom[0],name="Automatic lesson attendance")
            raise HTTPException(409,"No eligible Python or DBMS lesson with a free camera window was found in the next 14 days. Use Schedule Attendance.")
        return Booking(code="CSE",subjects=ids,dates=[start.date()],start=start.time(),duration=body.duration,label=custom[0],name="Live attendance practice")
    with database.connection() as db:
        device=camera(db)
        draft=request(db)
        _,mappings=resolve(db,draft,user)
        shared=cp.usable_profiles().copy()
        for m in mappings:shared.intersection_update(roster(db,m,draft.dates[0],shared)[1])
        if not shared:raise HTTPException(409,"No usable profile is eligible for the selected CSE lesson(s). Check enrolments or identity review.")
        staff.check_free(db,datetime.combine(draft.dates[0],draft.start,now_kolkata().tzinfo),body.duration,device)
    result=cp.camera_test(cp.CameraSelection(camera_index=device),user)
    if not result["ok"]:raise HTTPException(409,result["detail"])
    with database.connection(immediate=True) as db:
        if camera(db)!=device:raise HTTPException(409,"Camera changed. Start again.")
        draft=request(db)
        result=book(db,draft,user,True)[0]
        result["subjects"]=[row["name"] for row in courses(db,user) if row["subject_id"] in draft.subjects]
        return result


@router.post("/stop/{rid}")
def stop_demo(rid:int,user=admin):
    with database.connection(immediate=True) as db:
        if not db.execute("SELECT 1 FROM practice_rules WHERE rule_id=? AND kind='live'",(rid,)).fetchone():
            raise HTTPException(404,"Demo not found.")
        db.execute("UPDATE checkpoint_rules SET enabled=0 WHERE id=?",(rid,))
        db.execute("""UPDATE checkpoint_runs SET state='cancelled',finished_at=?,detail='Stopped by administrator'
            WHERE rule_id=? AND state='open'""",(worker.stamp(),rid))
        database.audit(db,user["id"],"stop_demo","checkpoint_rule",rid)
    return {"ok":True}


@router.get("/result/{rid}")
def demo_result(rid:int,user=admin):
    with database.connection() as db:
        row=db.execute("""SELECT q.enabled,r.id,r.state,r.detail FROM practice_rules p JOIN checkpoint_rules q ON q.id=p.rule_id
            LEFT JOIN checkpoint_runs r ON r.rule_id=q.id WHERE p.rule_id=? AND p.kind='live'""",(rid,)).fetchone()
        if not row:raise HTTPException(404,"No such demonstration.")
        sessions=staff.linked_sessions(db,row["id"])
        events=[dict(e) for e in db.execute("""SELECT e.outcome,e.observed_at,s.full_name,s.roll_number FROM recognition_events e
             LEFT JOIN students s ON s.id=e.student_id WHERE run_id=? ORDER BY e.id DESC""",(row["id"],))]
        return dict(run_id=row["id"],state=row["state"] or ("scheduled" if row["enabled"] else "cancelled"),detail=row["detail"],events=events,sessions=sessions,people=list(staff.receipts(db,row["id"]).values()),automatic=bool(worker.auto.policy(db,row["id"])) if row["id"] else worker.auto.enabled())
