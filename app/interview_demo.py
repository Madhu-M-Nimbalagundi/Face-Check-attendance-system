"""Explicit, idempotent fictional interview cohort; no cameras or photographs."""
from datetime import timedelta, datetime, time
import secrets
from . import database
from .security import hash_password
from .timeutil import now_kolkata
from .student_management import DEMO_CODE

NAMES=("Ananya Rao","Rohan Kulkarni","Ishita Menon","Karthik Shetty","Meera Patil","Aditya Iyer",
       "Nandini Joshi","Vivek Desai")
COURSES={1:("Programming Fundamentals","Discrete Mathematics","Digital Logic"),
         2:("Data Structures","Database Fundamentals","Computer Organization")}


def seed(*, require_empty=False):
    now=now_kolkata()
    today=now.date()
    days=[]
    candidate=today-timedelta(days=1)
    while len(days)<5:
        if candidate.weekday()<5:days.append(candidate)
        candidate-=timedelta(days=1)
    days.sort()
    academic_year=f"{today.year if today.month>=6 else today.year-1}-{(today.year+1 if today.month>=6 else today.year)%100:02d}"
    with database.connection(immediate=True) as db:
        marker=db.execute("SELECT department_id FROM interview_demo_seed WHERE name='interview-v1'").fetchone()
        if marker:return {"created":False,"department_id":marker[0]}
        if require_empty and db.execute("SELECT 1 FROM departments UNION ALL SELECT 1 FROM students").fetchone():
            raise ValueError("Use an empty, isolated academic database for sample data.")
        if db.execute("SELECT 1 FROM departments WHERE code IN (?,'INT-DEMO') OR name=?",(DEMO_CODE,"Interview Sample - Computer Science")).fetchone():
            raise RuntimeError("Interview demo department code/name already exists without its seed marker.")
        if db.execute("SELECT 1 FROM students WHERE upper(roll_number) LIKE 'INT-SAMPLE-%'").fetchone():
            raise RuntimeError("Interview demo student namespace already in use.")
        if db.execute("SELECT 1 FROM classes WHERE code LIKE 'INT-SAMPLE-%'").fetchone() or db.execute("SELECT 1 FROM subjects WHERE subject_code LIKE 'INT-SAMPLE-%'").fetchone():
            raise RuntimeError("Interview demo class or subject namespace already in use.")
        if db.execute("SELECT 1 FROM users WHERE email='interview-faculty@example.invalid'").fetchone():
            raise RuntimeError("Interview demo lecturer namespace already in use.")
        actor=db.execute("SELECT id FROM users WHERE role='admin' AND is_active=1 ORDER BY id LIMIT 1").fetchone()
        if not actor:raise RuntimeError("An active administrator is required.")
        actor=actor[0]
        dep=db.execute("INSERT INTO departments(code,name) VALUES(?,?)",(DEMO_CODE,"Interview Sample - Computer Science")).lastrowid
        lecturer=db.execute("""INSERT INTO users(email,password_hash,role,is_active,created_at)
          VALUES(?,?,'lecturer',0,?)""",("interview-faculty@example.invalid",hash_password(secrets.token_urlsafe(32)),now.isoformat())).lastrowid
        db.execute("INSERT INTO lecturers VALUES(?,?,?)",(lecturer,"INT-SAMPLE-T1","Prof. Kavitha Raman (Sample)"))
        student_count=session_count=record_count=0
        for sem,names in ((1,NAMES[:6]),(2,NAMES[6:])):
            cls=db.execute("INSERT INTO classes(code,name,department_id,semester,academic_year) VALUES(?,?,?,?,?)",
                (f"INT-SAMPLE-S{sem}-A",f"Interview Sample - Semester {sem} A",dep,sem,academic_year)).lastrowid
            subjects=[]
            for i,title in enumerate(COURSES[sem],1):
                sub=db.execute("INSERT INTO subjects(subject_code,name,department_id,semester) VALUES(?,?,?,?)",
                    (f"INT-SAMPLE-{sem}0{i}",title,dep,sem)).lastrowid
                db.execute("INSERT INTO lecturer_subject_assignments(lecturer_user_id,class_id,subject_id) VALUES(?,?,?)",(lecturer,cls,sub))
                subjects.append(sub)
            students=[]
            for i,name in enumerate(names,1):
                sid=db.execute("INSERT INTO students(roll_number,full_name,department_id,class_id,created_at) VALUES(?,?,?,?,?)",
                    (f"INT-SAMPLE-S{sem}-{i:03}",name,dep,cls,days[0].isoformat()+"T08:00:00+05:30")).lastrowid
                db.execute("INSERT INTO student_class_history VALUES(?,?,?,NULL)",(sid,cls,days[0].isoformat()))
                db.executemany("INSERT INTO subject_enrollments(student_id,subject_id,enrolled_from) VALUES(?,?,?)",
                    [(sid,sub,days[0].isoformat()) for sub in subjects])
                students.append(sid);student_count+=1
            for j,sub in enumerate(subjects):
                for k,day in enumerate(days):
                    start=datetime.combine(day,time(9+j,sem*5),now.tzinfo)
                    end=start+timedelta(minutes=45)
                    sid=db.execute("""INSERT INTO attendance_sessions(subject_id,class_id,started_at,ended_at,
                      attendance_submitted_at,lecturer_user_id,status,created_by,created_at)
                      VALUES(?,?,?,?,?,?,'conducted',?,?)""",
                      (sub,cls,start.isoformat(),end.isoformat(),end.isoformat(),lecturer,actor,now.isoformat())).lastrowid
                    session_count+=1
                    for i,student in enumerate(students):
                        absent=min(4,(i+j)%5)
                        missed=(k+2*i+j)%5<absent
                        status="absent" if missed else "late" if (i+j+k)%7==3 else "present"
                        checked=None if missed else (start+timedelta(minutes=18 if status=="late" else 2)).isoformat()
                        db.execute("""INSERT INTO attendance_records(session_id,student_id,status,method,checked_at,marked_by,
                            updated_at,reason,finalized_at) VALUES(?,?,?,'manual',?,?,?,?,?)""",
                            (sid,student,status,checked,actor,end.isoformat(),"Fictional interview sample data",end.isoformat()))
                        record_count+=1
        db.execute("INSERT INTO interview_demo_seed VALUES('interview-v1',?,?)",(dep,now.isoformat()))
        database.audit(db,actor,"seed_interview_demo","department",dep,
                       {"students":student_count,"sessions":session_count,"attendance_records":record_count,"fictional":True})
        return {"created":True,"department_id":dep,"students":student_count,"sessions":session_count,"attendance_records":record_count}
