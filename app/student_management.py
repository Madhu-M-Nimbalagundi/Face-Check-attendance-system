"""Administrator-only semester workflow and recoverable student removal."""
from datetime import date, timedelta
import hashlib
import json
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from . import database
from .security import require_roles
from .timeutil import now_kolkata

router=APIRouter(prefix="/api/admin/student-management",tags=["administrator"])
admin=Depends(require_roles("admin"))
DEMO_CODE="INT-SAMPLE"


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS student_class_history(
      student_id INTEGER NOT NULL REFERENCES students(id),class_id INTEGER NOT NULL REFERENCES classes(id),
      started_on TEXT NOT NULL,ended_on TEXT,
      PRIMARY KEY(student_id,class_id,started_on),CHECK(ended_on IS NULL OR ended_on>=started_on))""")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS idx_student_current_membership
      ON student_class_history(student_id) WHERE ended_on IS NULL""")
    db.execute("""CREATE TABLE IF NOT EXISTS interview_demo_seed(
      name TEXT PRIMARY KEY,department_id INTEGER NOT NULL REFERENCES departments(id),created_at TEXT NOT NULL)""")


def active_class(db,cid):
    row=db.execute("""SELECT c.*,d.name department_name,d.code department_code FROM classes c JOIN departments d ON d.id=c.department_id
       WHERE c.id=? AND c.is_active=1 AND d.is_active=1""",(cid,)).fetchone()
    if not row:raise HTTPException(422,"Choose an active class in an active department.")
    return row


def curriculum(db,cls):
    return [dict(r) for r in db.execute("""SELECT id,subject_code,name FROM subjects
        WHERE department_id=? AND semester=? AND is_active=1 ORDER BY subject_code""",
        (cls["department_id"],cls["semester"]))]


@router.get("/catalogue")
def catalogue(user=admin):
    with database.connection() as db:
        classes=[dict(r) for r in db.execute("""SELECT c.*,d.name department_name,d.code department_code,
          (SELECT count(*) FROM students s WHERE s.class_id=c.id AND s.is_active=1) active_students
          FROM classes c JOIN departments d ON d.id=c.department_id WHERE c.is_active AND d.is_active
          ORDER BY d.name,c.academic_year,c.semester,c.code""")]
        for c in classes:c["subjects"]=curriculum(db,c)
    return {"classes":classes}


class NewSemesterStudent(BaseModel):
    name:str=Field(min_length=2,max_length=100)
    roll_number:str=Field(min_length=1,max_length=32)
    email:str|None=Field(default=None,max_length=254)
    class_id:int=Field(gt=0)
    subject_ids:list[int]=Field(min_length=1,max_length=100)


@router.post("/enroll",status_code=201)
def enroll(body:NewSemesterStudent,user=admin):
    name=body.name.strip()
    roll=body.roll_number.strip().upper()
    email=body.email.strip().lower() if body.email else None
    if len(name)<2 or not roll or email and ("@" not in email or email.startswith("@") or email.endswith("@")):
        raise HTTPException(422,"Enter a valid name, roll number and optional email.")
    stamp=now_kolkata()
    today=stamp.date().isoformat()
    with database.connection(immediate=True) as db:
        cls=active_class(db,body.class_id)
        available={s["id"] for s in curriculum(db,cls)}
        if len(set(body.subject_ids))!=len(body.subject_ids) or not set(body.subject_ids)<=available:
            raise HTTPException(422,"Choose distinct active subjects in the selected department and semester.")
        if db.execute("SELECT 1 FROM students WHERE upper(trim(roll_number))=?",(roll,)).fetchone():
            raise HTTPException(409,"This roll number already exists, including archived students. Restore or edit that record.")
        sid=db.execute("""INSERT INTO students(roll_number,full_name,email,department_id,class_id,created_at)
           VALUES(?,?,?,?,?,?)""",(roll,name,email,cls["department_id"],cls["id"],stamp.isoformat())).lastrowid
        db.execute("INSERT INTO student_class_history VALUES(?,?,?,NULL)",(sid,cls["id"],today))
        db.executemany("INSERT INTO subject_enrollments(student_id,subject_id,enrolled_from) VALUES(?,?,?)",
                       [(sid,sub,today) for sub in body.subject_ids])
        database.audit(db,user["id"],"enroll_new_semester","student",sid,
                       {"class_id":cls["id"],"semester":cls["semester"],"subject_ids":body.subject_ids})
    return {"id":sid,"subjects":len(body.subject_ids)}


@router.get("/students/{student_id}/removal-preview")
def removal_preview(student_id:int,user=admin):
    with database.connection() as db:
        row=db.execute("""SELECT st.id,st.roll_number,st.full_name,st.is_active,c.code class_code,
          (SELECT count(*) FROM attendance_records a WHERE a.student_id=st.id) attendance_records,
          (SELECT count(*) FROM subject_enrollments e WHERE e.student_id=st.id) enrollments,
          EXISTS(SELECT 1 FROM face_profiles f WHERE f.student_id=st.id) face_profile
          FROM students st JOIN classes c ON c.id=st.class_id WHERE st.id=?""",(student_id,)).fetchone()
        if not row:raise HTTPException(404,"Student not found.")
        return dict(row)


class ArchiveIn(BaseModel):
    roll_number:str=Field(min_length=1,max_length=32)
    reason:str=Field(min_length=5,max_length=500)


@router.post("/students/{student_id}/archive")
def archive(student_id:int,body:ArchiveIn,user=admin):
    reason=body.reason.strip()
    if len(reason)<5:raise HTTPException(422,"Enter a reason of at least five characters.")
    with database.connection(immediate=True) as db:
        row=db.execute("SELECT * FROM students WHERE id=?",(student_id,)).fetchone()
        if not row:raise HTTPException(404,"Student not found.")
        if not row["is_active"]:raise HTTPException(409,"Student is already archived.")
        if body.roll_number.strip().casefold()!=row["roll_number"].casefold():
            raise HTTPException(422,"Enter the exact roll number to confirm removal.")
        db.execute("UPDATE students SET is_active=0 WHERE id=?",(student_id,))
        database.audit(db,user["id"],"archive_student","student",student_id,{"reason":reason,"previous_class":row["class_id"]})
    from . import attendance_routes
    if attendance_routes.matcher:attendance_routes.matcher.rebuild()
    return {"ok":True,"recoverable":True}


class PromotionIn(BaseModel):
    source_class_ids:list[int]=Field(min_length=1,max_length=80)
    target_class_id:int=Field(gt=0)


class PromotionCommit(PromotionIn):
    preview_token:str=Field(min_length=64,max_length=64)
    confirmation:str
    reason:str=Field(min_length=5,max_length=500)


def promotion_plan(db,body):
    if len(set(body.source_class_ids))!=len(body.source_class_ids):
        raise HTTPException(422,"Choose each source class only once.")
    sources=[active_class(db,cid) for cid in sorted(body.source_class_ids)]
    target=active_class(db,body.target_class_id)
    first=sources[0]
    if any((x["department_id"],x["semester"],x["academic_year"])!=(first["department_id"],first["semester"],first["academic_year"]) for x in sources):
        raise HTTPException(422,"Source sections must share the department, semester and academic year.")
    if target["department_id"]!=first["department_id"] or target["semester"]!=first["semester"]+1:
        raise HTTPException(422,"Select the next semester in the same department.")
    if target["academic_year"]!=first["academic_year"]:
        try:next_year=int(target["academic_year"][:4])==int(first["academic_year"][:4])+1
        except ValueError:next_year=False
        if not next_year:raise HTTPException(422,"Target academic year must be the same or next academic year.")
    today=now_kolkata().date().isoformat()
    ids=sorted(body.source_class_ids)
    marks=",".join("?" for _ in ids)
    if db.execute(f"""SELECT 1 FROM checkpoint_runs r JOIN checkpoint_mappings m ON m.rule_id=r.rule_id
        WHERE r.state='open' AND (m.class_id IN ({marks}) OR m.class_id=?)""",(*ids,target["id"])).fetchone():
        raise HTTPException(409,"Wait until the active attendance checkpoint ends before moving a cohort.")
    students=[dict(r) for r in db.execute(f"""SELECT s.id,s.roll_number,s.full_name,s.class_id,c.code class_code,s.created_at
        FROM students s JOIN classes c ON c.id=s.class_id WHERE s.is_active=1 AND s.class_id IN ({marks})
        ORDER BY s.id""",ids)]
    if not students:raise HTTPException(409,"No active students in the selected source semester.")
    subjects=curriculum(db,target)
    if not subjects:raise HTTPException(422,"Create active subjects for the target semester first.")
    target_ids={s["id"] for s in subjects}
    enrollment_rows=[]
    for student in students:
        rows=[dict(x) for x in db.execute("""SELECT id,subject_id,enrolled_from,enrolled_until FROM subject_enrollments
           WHERE student_id=? ORDER BY id""",(student["id"],))]
        if any(x["enrolled_from"]>today for x in rows):
            raise HTTPException(409,f"Resolve future-dated enrolments for roll {student['roll_number']} before promotion.")
        if any(x["subject_id"] in target_ids and x["enrolled_until"] is not None and x["enrolled_until"]>=today for x in rows):
            raise HTTPException(409,f"Resolve an overlapping target-semester enrolment for roll {student['roll_number']}.")
        enrollment_rows.append(rows)
    result=dict(sources=[dict(x) for x in sources],target=dict(target),students=students,subjects=subjects,effective_date=today)
    result["preview_token"]=hashlib.sha256(json.dumps([result,enrollment_rows],sort_keys=True).encode()).hexdigest()
    return result,enrollment_rows


@router.post("/promotion/preview")
def preview(body:PromotionIn,user=admin):
    with database.connection() as db:
        result,_=promotion_plan(db,body)
    return result


@router.post("/promotion")
def promote(body:PromotionCommit,user=admin):
    if body.confirmation!="PROMOTE" or len(body.reason.strip())<5:
        raise HTTPException(422,"Type PROMOTE and enter a meaningful reason.")
    with database.connection(immediate=True) as db:
        plan,existing=promotion_plan(db,body)
        if body.preview_token!=plan["preview_token"]:
            raise HTTPException(409,"Cohort or enrolments changed. Refresh the preview before committing.")
        today=plan["effective_date"]
        yesterday=(date.fromisoformat(today)-timedelta(days=1)).isoformat()
        target=plan["target"]
        subject_ids={s["id"] for s in plan["subjects"]}
        for st,rows in zip(plan["students"],existing):
            sid=st["id"]
            # Preserve the originating class and its academic year for zero-
            # attendance subjects, as well as the already frozen attendance rows.
            membership=db.execute("SELECT * FROM student_class_history WHERE student_id=? AND ended_on IS NULL",(sid,)).fetchone()
            if membership:
                db.execute("UPDATE student_class_history SET ended_on=? WHERE student_id=? AND ended_on IS NULL",
                           (max(yesterday,membership["started_on"]),sid))
            else:
                first=min([st["created_at"][:10],today]+[r["enrolled_from"] for r in rows])
                db.execute("INSERT INTO student_class_history VALUES(?,?,?,?)",(sid,st["class_id"],first,max(first,yesterday)))
            db.execute("INSERT INTO student_class_history VALUES(?,?,?,NULL)",(sid,target["id"],today))
            open_target={r["subject_id"] for r in rows if r["subject_id"] in subject_ids and r["enrolled_until"] is None}
            for r in rows:
                if r["subject_id"] not in subject_ids and (r["enrolled_until"] is None or r["enrolled_until"]>=today):
                    db.execute("UPDATE subject_enrollments SET enrolled_until=? WHERE id=?",
                               (max(yesterday,r["enrolled_from"]),r["id"]))
            for subject in sorted(subject_ids-open_target):
                db.execute("INSERT INTO subject_enrollments(student_id,subject_id,enrolled_from) VALUES(?,?,?)",(sid,subject,today))
            db.execute("UPDATE students SET class_id=?,department_id=? WHERE id=? AND is_active=1",
                       (target["id"],target["department_id"],sid))
            database.audit(db,user["id"],"promote_student","student",sid,{"from":st["class_id"],"to":target["id"],
                          "effective_date":today,"reason":body.reason.strip()})
        database.audit(db,user["id"],"promote_cohort","class",target["id"],{"count":len(plan["students"]),
                        "source_classes":body.source_class_ids,"reason":body.reason.strip()})
    return {"promoted":len(plan["students"]),"target_class_id":target["id"],"subjects":len(subject_ids)}
