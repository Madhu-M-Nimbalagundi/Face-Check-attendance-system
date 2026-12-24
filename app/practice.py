"""Opt-in local laptop catalogue. Never applied to the normal workspace."""
import os
import secrets
from datetime import timedelta
from . import database, timetable_routes as tt, checkpoint_routes as cp
from .college_fixture import DEPTS, NAMES
from .security import hash_password
from .timeutil import now_kolkata

TITLES={
 "CSE":["Python Programming","Database Management Systems","Java Programming","Operating Systems","Computer Networks","Python Laboratory","Database Laboratory","Project Work"],
 "ISE":["Web Technologies","Cloud Computing","Software Engineering","Data Structures","Information Security","Web Development Laboratory"],
 "ECE":["Digital Electronics","Embedded Systems","Microprocessors","Communication Systems","Digital Signal Processing","Electronics Laboratory"],
 "AIML":["Artificial Intelligence","Machine Learning","Deep Learning","Data Science","Natural Language Processing","Machine Learning Laboratory"]}
PERIODS=[("09:00","10:00"),("10:00","11:00"),("11:20","12:20"),("12:20","13:20"),("14:00","15:00"),("15:00","16:00")]
CSE=[[0,1,2,3,4,5],[1,2,0,4,3,6],[2,0,3,1,4,7],[0,3,4,2,1,5],[4,1,2,0,3,7]]
STAFF=["Kavitha Hegde","Nikhil Rao","Anita Kulkarni","Ravi Bhat","Soumya Patil","Aditya Nayak","Vani Desai","Kiran Joshi"]
LABELS=["Morning Attendance","After Morning Break","After Lunch"]


def enabled():
    return os.getenv("ATTENDANCE_DEMO_MODE")=="true" and os.getenv("FACE_CHECK_LAPTOP")=="1"


def install(participant=None):
    if not enabled():raise RuntimeError("Use the laptop practice launcher.")
    now=now_kolkata()
    today=now.date()
    stamp=now.isoformat(timespec="seconds")
    with database.connection(immediate=True) as db:
        if db.execute("SELECT 1 FROM audit_logs WHERE action='laptop_catalogue_v1'").fetchone():return False
        seed=db.execute("SELECT created_at FROM audit_logs WHERE action='college_fixture_v1'").fetchone()
        if not seed:raise ValueError("Missing college seed provenance.")
        admin={"id":db.execute("SELECT id FROM users WHERE role='admin' ORDER BY id").fetchone()[0],"role":"admin"}
        # New practice tables have no effect on the normal data directory.
        db.execute("CREATE TABLE practice_classes(code TEXT PRIMARY KEY,class_id INTEGER UNIQUE REFERENCES classes(id),room TEXT)")
        db.execute("""CREATE TABLE practice_subjects(class_id INTEGER REFERENCES classes(id),subject_id INTEGER REFERENCES subjects(id),
            teacher INTEGER REFERENCES users(id),position INTEGER,PRIMARY KEY(class_id,subject_id))""")
        db.execute("""CREATE TABLE practice_rules(rule_id INTEGER PRIMARY KEY REFERENCES checkpoint_rules(id),
            kind TEXT CHECK(kind IN ('preset','live','booking')))""")
        db.execute("CREATE TABLE practice_contacts(student_id INTEGER PRIMARY KEY REFERENCES students(id),phone TEXT)")
        db.execute("INSERT OR IGNORE INTO cameras VALUES(0,'Laptop Webcam',1)")
        db.execute("INSERT OR IGNORE INTO checkpoint_types(name) VALUES('After Morning Break'),('After Lunch')")
        # The fixture produces exactly 24 initial entries with this timestamp, shape and creator.
        old=db.execute("""SELECT t.*,c.code FROM timetable_entries t JOIN classes c ON c.id=t.class_id
            JOIN subjects s ON s.id=t.subject_id WHERE t.is_active AND t.created_by=?
            AND julianday(t.created_at) BETWEEN julianday(?)-0.00035 AND julianday(?)
            AND julianday(t.effective_until)-julianday(t.effective_from)=83
            AND NOT EXISTS(SELECT 1 FROM checkpoint_mappings m WHERE m.timetable_entry_id=t.id)
            AND NOT EXISTS(SELECT 1 FROM class_sessions cs WHERE cs.timetable_entry_id=t.id AND cs.session_status='conducted')
            AND NOT EXISTS(SELECT 1 FROM audit_logs l WHERE l.entity_type='timetable_entry' AND l.entity_id=CAST(t.id AS TEXT) AND l.action='update')""",
            (admin["id"],seed[0],seed[0])).fetchall()
        if len(old)!=24:raise ValueError(f"Expected 24 unchanged seed entries, found {len(old)}. No changes committed.")
        for row in old:
            db.execute("UPDATE timetable_entries SET is_active=0 WHERE id=?",(row["id"],))
            tt._refresh_entry_sessions(db,row["id"],admin["id"])
        for idx,(code,_,sem,_) in enumerate(DEPTS):
            cls=db.execute("SELECT * FROM classes WHERE code=?",(f"{code}-{sem}A",)).fetchone()
            secondary=db.execute("SELECT id FROM classes WHERE code=?",(f"{code}-{sem}B",)).fetchone()[0]
            cid,dep=cls["id"],cls["department_id"]
            room=f"{code} {sem}01"
            db.execute("INSERT INTO practice_classes VALUES(?,?,?)",(code,cid,room))
            faculty=[db.execute("""SELECT l.user_id FROM lecturers l JOIN users u ON u.id=l.user_id
                WHERE l.staff_code=? AND u.email LIKE '%@example.invalid' AND u.is_active""",(f"{code}-0{n}",)).fetchone()[0] for n in (1,2)]
            for n in range(2):
                uid=db.execute("""INSERT INTO users(email,password_hash,role,created_at,password_change_required)
                    VALUES(?,?,'lecturer',?,1)""",(f"college.{code.lower()}{n+3}@example.invalid",hash_password(secrets.token_urlsafe(32)),stamp)).lastrowid
                db.execute("INSERT INTO lecturers VALUES(?,?,?)",(uid,f"{code}-0{n+3}","Prof. "+STAFF[2*idx+n]))
                faculty.append(uid)
            courses=[]
            for pos,title in enumerate(TITLES[code]):
                subject=db.execute("SELECT id FROM subjects WHERE department_id=? AND semester=? AND name=? COLLATE NOCASE AND is_active",(dep,sem,title)).fetchone()
                sid=subject[0] if subject else db.execute("INSERT INTO subjects(subject_code,name,department_id,semester) VALUES(?,?,?,?)",
                    (f"{code}{sem}{pos+11:02}",title,dep,sem)).lastrowid
                teacher=faculty[([0,0,1,2,3,0,0,1] if code=="CSE" else [0,1,2,3,0,1])[pos]]
                db.execute("INSERT OR IGNORE INTO lecturer_subject_assignments(lecturer_user_id,subject_id,class_id) VALUES(?,?,?)",(teacher,sid,cid))
                db.execute("INSERT INTO practice_subjects VALUES(?,?,?,?)",(cid,sid,teacher,pos))
                courses.append((sid,teacher))
            # Confirm the fixture roll, class, supplied name, existing relationships and absence of manual changes.
            for n in range(10):
                split=6 if idx==0 else 5
                number=n+1 if n<split else 61+n-split
                roll=f"1FC{26-sem//2}{['CS','IS','EC','AI'][idx]}{number:03}"
                st=db.execute("""SELECT id FROM students WHERE roll_number=? AND full_name=? AND department_id=? AND class_id=?
                    AND NOT EXISTS(SELECT 1 FROM face_profiles WHERE student_id=students.id)
                    AND EXISTS(SELECT 1 FROM subject_enrollments WHERE student_id=students.id)
                    AND NOT EXISTS(SELECT 1 FROM audit_logs WHERE entity_type='student' AND entity_id=CAST(students.id AS TEXT) AND action IN ('create','update'))""",
                    (roll,NAMES[idx*10+n],dep,cid if n<split else secondary)).fetchone()
                if not st:continue
                db.execute("UPDATE students SET class_id=? WHERE id=?",(cid,st[0]))
                enroll(db,st[0],cid,today.isoformat())
            if not db.execute("SELECT 1 FROM students WHERE class_id=?",(secondary,)).fetchone():
                db.execute("UPDATE classes SET is_active=0 WHERE id=?",(secondary,))
            if code=="CSE" and participant:
                person=db.execute("""SELECT st.id FROM students st JOIN face_profiles fp ON fp.student_id=st.id
                    WHERE st.roll_number=? AND st.class_id=? AND st.is_active""",(participant,cid)).fetchone()
                if not person:raise ValueError("Existing CSE participant not found.")
                enroll(db,person[0],cid,today.isoformat(),2)
            for day in range(5):
                order=CSE[day] if code=="CSE" else [(day+i)%5 for i in range(5)]+[5]
                mapped=[]
                for (start,end),pos in zip(PERIODS,order):
                    sid,uid=courses[pos]
                    t=tt.TimetableIn(class_id=cid,lecturer_user_id=uid,subject_id=sid,classroom=room,day_of_week=day,
                        start_time=start,end_time=end,effective_from=today,effective_until=today+timedelta(days=167))
                    tid=tt.insert_entry(db,t,admin,stamp)["id"]
                    mapped.append(cp.Mapping(subject_id=sid,class_id=cid,lecturer_user_id=uid,timetable_entry_id=tid))
                for pair,label in enumerate(LABELS):
                    rule=cp.Rule(name=label,local_time=PERIODS[pair*2][0],weekday=day,window_minutes=5,
                        effective_from=today,effective_until=t.effective_until,classroom=room,camera_index=0,mappings=mapped[2*pair:2*pair+2])
                    rid=cp.insert_rule(db,rule,admin)["id"]
                    db.execute("UPDATE checkpoint_rules SET enabled=0,type_id=(SELECT id FROM checkpoint_types WHERE name=?) WHERE id=?",(label,rid))
                    db.execute("INSERT INTO practice_rules VALUES(?,'preset')",(rid,))
        if db.execute("PRAGMA foreign_key_check").fetchone():raise ValueError("Relationship error")
        database.audit(db,admin["id"],"laptop_catalogue_v1","workspace",None,{"replaced_seed_entries":[r["id"] for r in old],"weeks":24})
    return True


def enroll(db,student,cid,day,limit=100):
    for (sid,) in db.execute("SELECT subject_id FROM practice_subjects WHERE class_id=? AND position<?",(cid,limit)).fetchall():
        if not db.execute("SELECT 1 FROM subject_enrollments WHERE student_id=? AND subject_id=?",(student,sid)).fetchone():
            db.execute("INSERT INTO subject_enrollments(student_id,subject_id,enrolled_from) VALUES(?,?,?)",(student,sid,day))
            database.audit(db,None,"practice_enrolment","student",student,{"subject_id":sid,"from":day})
