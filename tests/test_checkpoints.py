"""Deterministic integration tests; all identities and images are synthetic."""
import os
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo
import numpy as np
from fastapi import HTTPException
from app import database, checkpoint_worker as worker, checkpoint_routes as routes
from app import attendance_routes as attendance, timetable_routes as timetable, admin_routes as admin
from app.recognition import FaceMatcher, template_from_face, template_from_faces, vectors_from_template

TZ=ZoneInfo("Asia/Kolkata")
NOW=datetime(2026,12,16,9,0,tzinfo=TZ)

class CheckpointTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        root=Path(self.tmp.name)
        self.patches=[patch.object(worker,"claim_device",return_value=True),patch.object(database,"DATA_DIR",root),patch.object(database,"DB_PATH",root/"test.sqlite3"),
          patch.dict(os.environ,{"CHECKPOINT_AUTO_FINALIZE":"false","CHECKPOINT_AUTO_ACCEPT":"false","CHECKPOINT_CAMERA_ENABLED":"false","ATTENDANCE_LATE_GRACE_MINUTES":"15"})]
        for p in self.patches:p.start()
        database.initialize()
        with database.connection() as db:
            db.executemany("INSERT INTO users(id,email,password_hash,role,created_at) VALUES(?,?,?,?,?)",
              [(1,"admin@example.invalid","unused","admin","2026-12-01"),(2,"l@example.invalid","unused","lecturer","2026-12-01"),(3,"other@example.invalid","unused","lecturer","2026-12-01")])
            db.executemany("INSERT INTO lecturers VALUES(?,?,?)",[(2,"L1","Lecturer One"),(3,"L2","Lecturer Two")])
            db.execute("INSERT INTO departments(id,code,name) VALUES(1,'D','Department')")
            db.execute("INSERT INTO classes(id,code,name,department_id,semester,academic_year) VALUES(1,'C','Class',1,1,'2026-27')")
            db.executemany("INSERT INTO subjects(id,subject_code,name,department_id,semester) VALUES(?,?,?,1,1)",[(1,"S1","Subject One"),(2,"S2","Subject Two")])
            db.executemany("INSERT INTO students(id,roll_number,full_name,department_id,class_id,created_at) VALUES(?,?,?,1,1,'2026-12-01')",[(1,"R1","Student One"),(2,"R2","Student Two")])
            for sub in (1,2):
                db.execute("INSERT INTO lecturer_subject_assignments(lecturer_user_id,subject_id,class_id) VALUES(2,?,1)",(sub,))
                for student in (1,2):db.execute("INSERT INTO subject_enrollments(student_id,subject_id,enrolled_from) VALUES(?,?,'2026-12-01')",(student,sub))
                db.execute("INSERT INTO attendance_sessions(subject_id,class_id,started_at,lecturer_user_id,status,created_by,created_at) VALUES(?,1,?,2,'conducted',2,?)",
                  (sub,f"2026-12-16T0{7+sub}:00:00+05:30",NOW.isoformat()))
                sid=db.execute("SELECT last_insert_rowid()").fetchone()[0]
                for student in (1,2):db.execute("INSERT INTO attendance_records(session_id,student_id,status,method,marked_by,updated_at) VALUES(?,?,'pending','manual',2,?)",(sid,student,NOW.isoformat()))
            db.executemany("INSERT INTO cameras VALUES(?,?,1)",[(i,f"Test device {i}") for i in range(3)])
            db.executemany("INSERT INTO classrooms(code,name,camera_index) VALUES(?,?,?)",[
                ("CSE","CSE 101",0),("R101","Room 101",0),("R1","R1",1),("D2","Room 2",2)])
        self.admin={"id":1,"role":"admin"}
        self.lecturer={"id":2,"role":"lecturer"}
        self.other={"id":3,"role":"lecturer"}
    def assigned_room(self):
        with database.connection() as db:
            db.execute("""INSERT INTO timetable_entries(subject_id,class_id,lecturer_user_id,classroom,day_of_week,start_time,end_time,
                effective_from,created_by,created_at,classroom_id) SELECT 1,1,2,name,0,'06:00','06:30','2027-01-01',1,'2026-12-01',id FROM classrooms WHERE code='R101'""")
    def tearDown(self):
        for p in reversed(self.patches):p.stop()
        self.tmp.cleanup()
    def rule(self):
        return routes.create_rule(routes.Rule(name="Morning",local_time="09:00",timezone="Asia/Kolkata",window_minutes=5,
          weekday=NOW.weekday(),effective_from=NOW.date(),classroom="Lab",camera_index=0,
          mappings=[routes.Mapping(subject_id=i,class_id=1,lecturer_user_id=2) for i in (1,2)]),self.admin)["id"]
    def run_id(self):
        self.rule();worker.plan(NOW+timedelta(seconds=10))
        with database.connection() as db:return db.execute("SELECT id FROM checkpoint_runs").fetchone()[0]
    def test_live_pose_support_never_overrides_identity_or_ambiguity(self):
        matcher=FaceMatcher()
        q=np.ones((1,8*8*256),dtype=np.float32)
        matcher.templates={42:[q,q,q]}
        def match(values,ids={42}):
            with patch("app.recognition.cv2.compareHist",side_effect=values):
                return matcher.identify_vector(q,ids,live=True)
        self.assertEqual(match([0,77,85]),(42,77))
        self.assertEqual(match([41,77,85])[0],None)
        self.assertEqual(match([0,90,95])[0],None)
        self.assertEqual(match([0,77,85],{1})[0],None)
        matcher.templates[1]=[q,q,q]
        self.assertEqual(match([0,77,85,4,94,98])[0],None)

    def test_live_packet_requires_committed_evidence_and_scoped_access(self):
        import base64,time
        from app import staff_checkpoints as staff,live_camera as live
        rid=self.run_id()
        frame=np.zeros((480,640,3),dtype=np.uint8)
        boxes=[dict(student=1,box=[101,110,130,130],status="Confirmed",quality="Clear")]
        with patch.dict(live.sources,{0:rid}),patch.dict(live.images,{}),patch.dict(live.watches,{}):
            with self.assertRaises(HTTPException):staff.display(rid,self.other)
            self.assertIsNone(staff.display(rid,self.admin)["image"])
            live.publish(0,frame,boxes,"Checkpoint capture")
            packet=staff.display(rid,self.lecturer)
            self.assertIsNone(packet["boxes"][0]["person"])
            decoded=worker.cv2.imdecode(np.frombuffer(base64.b64decode(packet["image"]),np.uint8),1)
            self.assertEqual(decoded.shape,frame.shape)
            self.assertEqual(packet["boxes"][0]["box"],boxes[0]["box"])
            self.assertTrue(worker.record_candidate(rid,1,50))
            self.assertFalse(worker.record_candidate(rid,1,50))
            person=staff.display(rid,self.admin)["boxes"][0]["person"]
            self.assertEqual((person["name"],person["roll"]),("Student One","R1"))
            self.assertFalse(person["recorded"])
            self.assertEqual(len(person["subjects"]),2)
            self.assertEqual(len(staff.live(self.lecturer)["runs"][0]["people"]),1)
            with patch.object(live.time,"monotonic",return_value=time.monotonic()+5):
                self.assertIsNone(staff.display(rid,self.admin)["image"])

    def test_historical_results_authorized_and_pending(self):
        from app import staff_checkpoints as staff
        rid=self.run_id()
        self.assertTrue(worker.record_candidate(rid,1,50))
        with database.connection(immediate=True) as db:
            db.execute("UPDATE checkpoint_runs SET state='completed' WHERE id=?",(rid,))
        for user in (self.admin,self.lecturer):
            result=staff.results(rid,user)
            self.assertEqual(result["people"][0]["roll"],"R1")
            self.assertEqual(len(result["people"][0]["subjects"]),2)
            self.assertFalse(result["people"][0]["recorded"])
        with self.assertRaises(HTTPException):
            staff.results(rid,self.other)
        self.assertEqual(staff.display(rid,self.admin)["image"],None)

    def automatic_booking(self):
        from app import staff_checkpoints as staff
        day=NOW+timedelta(days=1)
        body=staff.Schedule(type_id=1,name="Automatic capture",local_time="09:00",dates=[day.date()],
            classroom="Room 101",camera_index=0,window_minutes=120,
            mappings=[routes.Mapping(subject_id=i,class_id=1,lecturer_user_id=2) for i in (1,2)],
            lectures=[staff.Lecture(subject_id=1,start="09:00",end="09:50"),staff.Lecture(subject_id=2,start="10:00",end="10:50")])
        with patch.object(staff,"now_kolkata",return_value=NOW):
            staff.save(body,self.admin)
        with patch.dict(os.environ,{"CHECKPOINT_AUTO_FINALIZE":"true"}):
            worker.plan(day)
        with database.connection() as db:
            rid=db.execute("SELECT id FROM checkpoint_runs WHERE state='open'").fetchone()[0]
        return rid,day

    def test_automatic_completion_two_subjects_late_and_duplicate(self):
        from app import checkpoint_auto as auto, staff_checkpoints as staff
        rid,day=self.automatic_booking()
        with patch.object(worker,"stamp",return_value=(day+timedelta(minutes=5)).isoformat()):
            self.assertTrue(worker.record_candidate(rid,1,62))
            self.assertFalse(worker.record_candidate(rid,1,62))
            self.assertFalse(worker.record_candidate(rid,999,12))
            self.assertFalse(worker.record_candidate(rid,2,float("nan")))
        with patch.object(worker,"stamp",return_value=(day+timedelta(minutes=20)).isoformat()):
            self.assertTrue(worker.record_candidate(rid,2,35))
        with patch.object(worker,"stamp",return_value=(day+timedelta(minutes=55)).isoformat()):
            self.assertFalse(worker.record_candidate(rid,1,40))
        with patch.object(worker,"stamp",return_value=(day+timedelta(minutes=65)).isoformat()):
            self.assertFalse(worker.record_candidate(rid,1,60))
        with database.connection(immediate=True) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM automatic_checkpoint_evidence WHERE run_id=?",(rid,)).fetchone()[0],3)
            self.assertEqual(db.execute("SELECT count(*) FROM class_sessions WHERE session_date=? AND session_status='conducted'",(day.date().isoformat(),)).fetchone()[0],0)
            db.execute("UPDATE checkpoint_runs SET state='completed' WHERE id=?",(rid,))
            auto.finalize(db,rid,{1,2})
            worker.reconcile_run(db,rid)
            auto.finalize(db,rid,{1,2})
            rows=db.execute("""SELECT se.subject_id,a.student_id,a.status FROM attendance_records a
               JOIN attendance_sessions se ON se.id=a.session_id WHERE substr(se.started_at,1,10)=?
               ORDER BY se.subject_id,a.student_id""",(day.date().isoformat(),)).fetchall()
            self.assertEqual([tuple(x) for x in rows],[(1,1,'present'),(1,2,'late_pending'),(2,1,'present'),(2,2,'pending')])
            self.assertEqual(db.execute("SELECT count(*) FROM audit_logs WHERE action='checkpoint_attendance'").fetchone()[0],2)
        data=staff.results(rid,self.admin)
        self.assertTrue(next(p for p in data["people"] if p["roll"]=="R1")["recorded"])
        self.assertEqual([(x["credited"],x["unresolved"],x["roster_size"],x["attendance_status"]) for x in data["sessions"]],
                         [(1,1,2,"pending"),(1,1,2,"pending")])
        overview=admin.student_attendance_overview(1,None,None,day.date(),day.date(),self.admin)
        self.assertEqual((overview["student"]["classes_attended"],overview["student"]["attendance_percentage"]),(2,100.0))
        report=attendance.attendance_report(self.admin,from_date=day.date(),to_date=day.date(),report_type="detail")
        self.assertEqual({row["subject_name"] for row in report["rows"] if row["roll_number"]=="R1" and row["attendance_status"]=="present"},{"Subject One","Subject Two"})

        with self.assertRaises(HTTPException):staff.results(rid,self.other)
        self.assertEqual(len([x for x in routes.reviews(self.lecturer) if x["student_id"]==2 and x["attendance_state"]=="late_pending"]),1)

    def test_automatic_invalid_cancelled_and_historical(self):
        from app import checkpoint_auto as auto
        old=self.run_id()
        with patch.object(worker,"stamp",return_value=NOW.isoformat()):
            worker.record_candidate(old,1,10)
        with database.connection(immediate=True) as db:
            db.execute("UPDATE checkpoint_runs SET state='completed' WHERE id=?",(old,))
            auto.finalize(db,old,{1})
            self.assertIsNone(auto.policy(db,old))
            self.assertFalse(db.execute("SELECT 1 FROM attendance_records WHERE status='present'").fetchone())
        rid,day=self.automatic_booking()
        with patch.object(worker,"stamp",return_value=(day-timedelta(seconds=1)).isoformat()):
            self.assertFalse(worker.record_candidate(rid,1,10))
        with patch.object(worker,"stamp",return_value=(day+timedelta(minutes=3)).isoformat()):
            self.assertTrue(worker.record_candidate(rid,1,70))
            self.assertTrue(worker.record_candidate(rid,2,30))
        with database.connection(immediate=True) as db:
            db.execute("""UPDATE class_sessions SET session_status='cancelled'
                WHERE id IN (SELECT class_session_id FROM checkpoint_run_sessions WHERE run_id=?)""",(rid,))
            db.execute("UPDATE checkpoint_runs SET state='completed' WHERE id=?",(rid,))
            auto.finalize(db,rid,{1,2})
            self.assertFalse(db.execute("SELECT 1 FROM attendance_records WHERE status='present'").fetchone())

    def test_automatic_worker_successful_close_transaction(self):
        from datetime import timezone
        rid,day=self.automatic_booking()
        with database.connection(immediate=True) as db:
            db.execute("UPDATE checkpoint_runs SET lease_owner='auto-test',ends_at=? WHERE id=?",((day+timedelta(minutes=10)).isoformat(),rid))
            run=dict(db.execute("SELECT * FROM checkpoint_runs WHERE id=?",(rid,)).fetchone())
        class Clock(datetime):
            value=day
            @classmethod
            def now(cls,tz=None):
                cls.value+=timedelta(minutes=2)
                return cls.value.astimezone(tz or timezone.utc)
        matcher=type("Matcher",(),{"ready":True,"usable_ids":lambda self:{1}})()
        service=worker.CheckpointWorker(matcher)
        service.owner="auto-test"
        frame=np.zeros((480,640,3),dtype=np.uint8)
        with patch.dict(os.environ,{"CHECKPOINT_CAMERA_ENABLED":"true"}),patch.object(worker,"datetime",Clock),patch.object(worker,"stamp",return_value=(day+timedelta(minutes=3)).isoformat()),patch.object(worker.cv2,"VideoCapture") as camera,patch.object(worker.live,"read",return_value=frame),patch.object(worker.live,"analyse",return_value=([("candidate",1,32)],[])):
            camera.return_value.isOpened.return_value=True
            service.capture(run)
            camera.return_value.release.assert_called_once()
        with database.connection() as db:
            self.assertEqual(db.execute("SELECT state FROM checkpoint_runs WHERE id=?",(rid,)).fetchone()[0],"completed")
            self.assertEqual(db.execute("""SELECT COUNT(*) FROM attendance_records a JOIN attendance_sessions se ON se.id=a.session_id
                WHERE substr(se.started_at,1,10)=? AND a.status='present'""",(day.date().isoformat(),)).fetchone()[0],1)

    def test_automatic_partial_camera_failure_never_credits(self):
        from app import checkpoint_auto as auto
        rid,day=self.automatic_booking()
        with patch.object(worker,"stamp",return_value=(day+timedelta(minutes=5)).isoformat()):
            self.assertTrue(worker.record_candidate(rid,1,25))
        with database.connection(immediate=True) as db:
            db.execute("UPDATE checkpoint_runs SET state='camera_error' WHERE id=?",(rid,))
            auto.finalize(db,rid,{1})
            worker.reconcile_run(db,rid)
            self.assertFalse(db.execute("SELECT 1 FROM attendance_records WHERE status='present'").fetchone())

    def test_live_crops_motion_rejection_and_single_person_mode(self):
        from app import live_camera as live
        frame=np.zeros((480,640,3),dtype=np.uint8)
        t=live.Tracking()
        t.single=True
        m=FaceMatcher()
        a=np.random.default_rng(43).integers(0,255,(160,160),dtype=np.uint8)
        b=np.roll(a,3,axis=0)
        m.templates={19:vectors_from_template(template_from_faces([a,b,a]))}
        def step(faces):
            def detect(frame,positions):
                positions.extend([((130+i*190,100,160,160),"Clear") for i in range(len(faces))])
                return faces
            return live.analyse(frame,m,{19},t,detect)
        for sample in [a,b,a]:self.assertEqual(step([sample])[0],[])
        events,boxes=step([b])
        self.assertEqual(events[0][:2],("candidate",19))
        self.assertEqual(boxes[0]["student"],19)
        self.assertTrue(all(x["student"] is None for x in step([a,b])[1]))
        for _ in range(7):
            self.assertIsNone(step([np.zeros_like(a)])[1][0]["student"])
        self.assertTrue(("unknown_or_uncertain",None) in t.sent)

    def test_real_lecture_times_two_subjects_and_recognition_window(self):
        from app import staff_checkpoints as staff
        day=NOW+timedelta(days=1)
        with database.connection() as db:
            db.execute("UPDATE classes SET code='CSE-A' WHERE id=1")
            db.execute("UPDATE subjects SET name=CASE id WHEN 1 THEN 'Python' ELSE 'DBMS' END")
            db.execute("UPDATE classrooms SET name='Room 301' WHERE code='R101'")
        body=staff.Schedule(type_id=1,name="Morning Attendance",local_time="09:00",dates=[day.date()],
            classroom="Room 301",camera_index=0,window_minutes=5,
            mappings=[routes.Mapping(subject_id=i,class_id=1,lecturer_user_id=2) for i in (1,2)],
            lectures=[staff.Lecture(subject_id=1,start="09:00",end="09:50"),staff.Lecture(subject_id=2,start="10:00",end="10:50")])
        with patch.object(staff,"now_kolkata",return_value=NOW),patch.dict(os.environ,{"ATTENDANCE_DEMO_MODE":"false"}):
            with patch.object(routes,"usable_profiles",return_value={1,999}):
                summary=staff.eligibility(body,self.admin)[0]
                self.assertEqual((summary["total"],summary["profiles"]),(2,1))
            with self.assertRaises(HTTPException):staff.save(body,self.other)
            invalid=body.model_copy(deep=True)
            invalid.lectures[1].start=invalid.lectures[0].start
            with self.assertRaises(HTTPException):staff.save(invalid,self.admin)
            with database.connection() as db:self.assertEqual(db.execute("SELECT count(*) FROM timetable_entries").fetchone()[0],0)
            staff.save(body,self.admin)
            self.assertTrue(staff.eligibility(body,self.admin)[0]["warning"])
        worker.plan(day)
        with database.connection() as db:
            run=db.execute("SELECT * FROM checkpoint_runs").fetchone()
            self.assertEqual(datetime.fromisoformat(run["ends_at"]),day+timedelta(minutes=5))
            classes=db.execute("""SELECT cs.id,cs.scheduled_end_time FROM class_sessions cs JOIN checkpoint_run_sessions rs
                ON rs.class_session_id=cs.id ORDER BY cs.id""").fetchall()
            self.assertEqual([r[1] for r in classes],["09:50","10:50"])
        with patch.object(worker,"stamp",return_value=day.isoformat()):
            self.assertTrue(worker.record_candidate(run["id"],1,42))
            self.assertFalse(worker.record_candidate(run["id"],1,42))
        self.assertEqual(routes.reviews(self.lecturer),[])
        for n,row in enumerate(classes):
            with patch.object(timetable,"now_kolkata",return_value=day+timedelta(hours=n)):
                timetable.conduct_dated_session(row[0],self.lecturer)
        worker.plan(day+timedelta(hours=1))
        for r in routes.reviews(self.lecturer):
            routes.resolve(r["id"],routes.Resolution(status="present",reason="Verified in person"),self.lecturer)
        for subject in (1,2):
            self.assertEqual(database.attendance_summary(subject,1)[0]["percentage"],100)

    def test_confirmed_track_tolerates_short_loss_without_new_identity(self):
        from app.tracking import Track
        t=Track((0,0,100,100))
        a=np.random.default_rng(14).integers(10,220,(160,160),dtype=np.uint8)
        for i in range(5):t.update(1,52,np.roll(a,i,0))
        self.assertEqual(t.confirmed,1)
        for _ in range(11):self.assertIsNone(t.update(None,90,a)[1])
        self.assertEqual(t.update(None,90,a)[1],"unknown_or_uncertain")

    def test_shared_assignment_does_not_grant_attendance_access(self):
        from app import lecturer_routes
        with database.connection() as db:
            db.execute("INSERT INTO lecturer_subject_assignments(lecturer_user_id,subject_id,class_id) VALUES(3,1,1)")
            db.execute("UPDATE attendance_records SET status='absent' WHERE session_id=1")
        self.assertEqual(attendance.list_sessions(self.other),[])
        self.assertEqual(attendance._report_rows(self.other,None,None,None,None,None),[])
        self.assertEqual(lecturer_routes.student_history(1,1,1,self.other),[])
        self.assertEqual(lecturer_routes.subject_attendance(1,1,self.other)[0]["sessions_conducted"],0)
        self.assertEqual(timetable.attendance_notifications(self.other)["low_attendance_count"],0)
        self.assertEqual(timetable.attendance_notifications(self.other)["pending_count"],0)
        self.assertEqual(timetable.attendance_notifications(self.admin)["low_attendance_count"],2)
        for action in (lambda:attendance.session_detail(1,self.other),
                       lambda:attendance.correct_attendance(1,1,attendance.RecordIn(status="present",reason="Changed by staff"),self.other),
                       lambda:timetable.submit_attendance(1,self.other)):
            with self.assertRaises(HTTPException) as err:action()
            self.assertEqual(err.exception.status_code,404)
        timetable.submit_attendance(1,self.lecturer)

    def test_submitted_roster_requires_final_decisions(self):
        with database.connection() as db:
            db.execute("UPDATE attendance_records SET status='absent' WHERE session_id=1")
        timetable.submit_attendance(1,self.lecturer)
        for status in ("pending","late_pending"):
            with self.assertRaises(HTTPException) as err:
                attendance.correct_attendance(1,1,attendance.RecordIn(status=status,reason="Review request"),self.admin)
            self.assertEqual(err.exception.status_code,409)
        attendance.correct_attendance(1,1,attendance.RecordIn(status="present",reason="Verified correction"),self.admin)

    def test_late_candidate_uses_evidence_time_and_requires_approval(self):
        rid=self.run_id()
        with patch.object(worker,"stamp",return_value=NOW.isoformat()), patch.dict(os.environ,{"CHECKPOINT_AUTO_ACCEPT":"true","FACE_AUTO_MAX_DISTANCE":"40"}):
            worker.record_candidate(rid,1,20)
        review=routes.reviews(self.lecturer)[0]
        self.assertEqual(review["attendance_state"],"late_pending")
        with self.assertRaises(HTTPException):
            routes.resolve(review["id"],routes.Resolution(status="present",reason="Bypass attempt"),self.lecturer)
        routes.resolve(review["id"],routes.Resolution(status="late",reason="Confirmed late arrival"),self.lecturer)
        with database.connection() as db:
            self.assertEqual(tuple(db.execute("SELECT status,checked_at FROM attendance_records WHERE session_id=1 AND student_id=1").fetchone()),("late",NOW.isoformat()))
            self.assertEqual(db.execute("SELECT status FROM attendance_records WHERE session_id=2 AND student_id=1").fetchone()[0],"present")

    def test_two_windows_share_one_final_decision(self):
        rid=self.run_id()
        with patch.object(worker,"stamp",return_value=NOW.isoformat()):
            worker.record_candidate(rid,1,20)
        routes.create_rule(routes.Rule(name="Follow up",local_time="09:20",weekday=NOW.weekday(),
            effective_from=NOW.date(),window_minutes=5,classroom="Lab",
            mappings=[routes.Mapping(subject_id=1,class_id=1,lecturer_user_id=2)]),self.admin)
        second=NOW+timedelta(minutes=20)
        worker.plan(second+timedelta(seconds=5))
        with database.connection() as db:
            second_id=db.execute("SELECT id FROM checkpoint_runs WHERE state='open'").fetchone()[0]
        with patch.object(worker,"stamp",return_value=second.isoformat()):
            self.assertTrue(worker.record_candidate(second_id,1,20))
        reviews=[r for r in routes.reviews(self.lecturer) if r["session_id"]==1]
        self.assertEqual(len(reviews),1)
        self.assertEqual(reviews[0]["run_id"],rid)
        with database.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM recognition_events WHERE student_id=1").fetchone()[0],2)
        routes.resolve(reviews[0]["id"],routes.Resolution(status="late",reason="Confirmed late arrival"),self.lecturer)
        self.assertFalse(any(r["session_id"]==1 for r in routes.reviews(self.lecturer)))
        self.assertTrue(any(r["session_id"]==2 for r in routes.reviews(self.lecturer)))

    def test_track_interruption_unknown_neighbour_and_identity_change(self):
        from app.tracking import Tracking
        track=Tracking()
        a=np.random.default_rng(11).integers(10,220,(160,160),dtype=np.uint8)
        events=[]
        for n,i in enumerate([None,1,1,None,1,1,1,1]):
            if n==2:track.process([])
            rows=[((10+n,10,110,110),np.roll(a,n,0),i,52,"Clear"),
                  ((220,10,100,100),a,None,91,"Clear")]
            events.extend(track.process(rows)[0])
        self.assertCountEqual(events,[("candidate",1,52.),("unknown_or_uncertain",None,None)])
        events,boxes=track.process([((10,10,110,110),a,2,42,"Clear")])
        self.assertEqual(events,[("ambiguous",None,None)])
        self.assertIsNone(boxes[0]["student"])

    def test_simultaneous_faces_and_poor_quality(self):
        from app.tracking import Tracking
        track=Tracking()
        a=np.random.default_rng(11).integers(10,220,(160,160),dtype=np.uint8)
        found=[]
        for n in range(6):
            rows=[((j*140,10,100,100),np.roll(a,n,0) if j else None,j or None,38,"Clear" if j else "Blur") for j in range(3)]
            # one bad crop must not cancel either of the two usable faces
            found.extend(track.process(rows)[0])
        self.assertEqual({e[1] for e in found},{1,2})

    def test_snapshot_upgrade_race_reproduced(self):
        # Former capture transaction read a lease before upgrading to a writer.
        with database.connection() as reader:
            reader.execute("SELECT * FROM users").fetchall()
            with database.connection(immediate=True) as writer:
                writer.execute("UPDATE users SET password_hash='synthetic' WHERE id=1")
            with self.assertRaises(sqlite3.OperationalError) as error:
                reader.execute("UPDATE checkpoint_runs SET lease_until=1")
            self.assertEqual(error.exception.sqlite_errorname,"SQLITE_BUSY_SNAPSHOT")

    def test_demo_eligibility_overlap_two_subject_review_and_restart(self):
        target=NOW+timedelta(days=1)
        body=routes.DemoCheckpoint(mappings=[routes.Mapping(subject_id=i,class_id=1,lecturer_user_id=2) for i in (1,2)])
        with patch.dict(os.environ,{"ATTENDANCE_DEMO_MODE":"true","CHECKPOINT_CAMERA_ENABLED":"true"}),patch.object(routes,"now_kolkata",return_value=target),patch.object(routes,"usable_profiles",return_value={1}):
            with self.assertRaises(HTTPException):routes.schedule_demo(body,self.admin)
            body.create_missing=True
            with database.connection(immediate=True) as db:
                db.execute("UPDATE subject_enrollments SET enrolled_from='2027-01-01' WHERE subject_id=2 AND student_id=1")
            self.assertEqual([r["usable"] for r in routes.inspect_selection(body,self.admin)["subjects"]],[1,0])
            with self.assertRaises(HTTPException):routes.schedule_demo(body,self.admin)
            with database.connection(immediate=True) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM timetable_entries").fetchone()[0],0)
                db.execute("UPDATE subject_enrollments SET enrolled_from='2026-12-01' WHERE subject_id=2 AND student_id=1")
            def schedule(_):
                try:return routes.schedule_demo(body,self.admin)["id"]
                except HTTPException as e:return e.status_code
            with ThreadPoolExecutor(max_workers=2) as pool:
                self.assertEqual(sorted(pool.map(schedule,range(2))),[1,409])
        due=target+timedelta(minutes=2,seconds=1)
        worker.plan(due)
        with database.connection() as db:
            links=db.execute("SELECT class_session_id FROM checkpoint_run_sessions WHERE run_id=1").fetchall()
        self.assertEqual(len(links),2)
        with patch.object(worker,"stamp",return_value=due.isoformat()):
            self.assertTrue(worker.record_candidate(1,1,48))
        self.assertFalse(worker.record_candidate(1,1,48))
        with patch.object(timetable,"now_kolkata",return_value=due):
            for row in links:timetable.conduct_dated_session(row[0],self.lecturer)
        reviews=[r for r in routes.reviews(self.lecturer) if r["student_id"]==1]
        self.assertEqual(len(reviews),2)
        for r in reviews:routes.resolve(r["id"],routes.Resolution(status="present",reason="Checked in person"),self.lecturer)
        database.initialize()
        worker.plan(due)
        with database.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM attendance_records WHERE status='present' AND method='checkpoint'").fetchone()[0],2)

    def test_partial_capture_release_and_safe_error(self):
        from datetime import timezone
        rid=self.run_id()
        with database.connection() as db:
            db.execute("UPDATE checkpoint_runs SET lease_owner='test' WHERE id=?",(rid,))
            run=dict(db.execute("SELECT * FROM checkpoint_runs WHERE id=?",(rid,)).fetchone())
        run["ends_at"]=(datetime.now(timezone.utc)+timedelta(seconds=5)).isoformat()
        service=worker.CheckpointWorker(type("Matcher",(),{"ready":True})())
        service.owner="test"
        with patch.dict(os.environ,{"CHECKPOINT_CAMERA_ENABLED":"true"}),patch.object(worker.cv2,"VideoCapture") as camera,patch.object(worker.live,"analyse",side_effect=[([("candidate",1,30)],[]),ValueError("sensitive payload")]):
            camera.return_value.isOpened.return_value=True
            camera.return_value.read.side_effect=[(False,None),(True,object()),(True,object())]
            service.capture(run)
            camera.return_value.release.assert_called_once()
        with database.connection() as db:
            text=db.execute("SELECT detail FROM checkpoint_runs WHERE id=?",(rid,)).fetchone()[0]
            self.assertIn("Partial capture",text)
            self.assertIn("ValueError",text)
            self.assertNotIn("sensitive",text)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM recognition_events WHERE outcome='candidate'").fetchone()[0],1)
        self.assertEqual(worker.camera_status(),"idle_unverified")

    def test_read_exhaustion(self):
        import threading
        from unittest.mock import Mock
        device=Mock()
        device.read.return_value=(True,np.array([]))
        with self.assertRaises(worker.live.CameraFault):worker.live.read(device,threading.Event())
        self.assertEqual(device.read.call_count,3)

    def test_live_preview_is_ephemeral_and_never_marks_attendance(self):
        import time
        from unittest.mock import Mock
        live=worker.live
        matcher=Mock()
        matcher.identify.return_value=(1,45.)
        tex=np.random.default_rng(77).integers(20,220,(160,160),dtype=np.uint8)
        counter=iter(range(100))
        def detect(frame,positions):
            positions.append(((30,30,160,160),"Clear"))
            return [np.roll(tex,next(counter),0)]
        with patch.object(worker.cv2,"VideoCapture") as camera,patch.object(worker,"crop_faces",side_effect=detect):
            camera.return_value.read.return_value=(True,np.zeros((240,320,3),dtype=np.uint8))
            try:
                self.assertTrue(live.start(0,matcher,{1},"admin"))
                self.assertFalse(worker.acquire_camera())
                self.assertIn("error",live.poll("different"))
                for _ in range(40):
                    result=live.poll("admin")
                    if result.get("boxes") and result["boxes"][0]["name"]:break
                    time.sleep(.05)
                self.assertEqual(result["boxes"][0]["name"],"Student One")
                self.assertTrue(result["image"])
            finally:
                live.stop("admin")
                live.thread.join(timeout=2)
            self.assertIsNone(live.latest)
            camera.return_value.release.assert_called_once()
            camera.assert_called_once()
            with database.connection() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM recognition_events").fetchone()[0],0)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM attendance_records WHERE status!='pending'").fetchone()[0],0)

    def test_live_view_of_active_checkpoint_never_opens_second_camera(self):
        live=worker.live
        with patch.dict(live.sources,{0:111}),patch.object(worker.cv2,"VideoCapture") as camera:
            try:
                self.assertTrue(live.start(0,None,{1},"admin"))
                live.publish(0,np.zeros((240,320,3),dtype=np.uint8),[],"Checkpoint capture")
                self.assertEqual(live.poll("admin")["mode"],"Checkpoint capture")
                camera.assert_not_called()
            finally:live.stop()

    def test_old_unmapped_run_cannot_claim_new_demo_session(self):
        rid=self.run_id()
        with database.connection(immediate=True) as db:
            db.execute("DELETE FROM checkpoint_run_sessions WHERE run_id=?",(rid,))
            db.execute("UPDATE checkpoint_runs SET created_at='2026-12-16T08:59:00+05:30',state='completed' WHERE id=?",(rid,))
            db.execute("UPDATE class_sessions SET session_status='cancelled'")
        with patch.object(timetable,"now_kolkata",return_value=NOW+timedelta(hours=2)):
            timetable.create_timetable_entry(timetable.TimetableIn(subject_id=1,class_id=1,lecturer_user_id=2,
                classroom="Lab",day_of_week=NOW.weekday(),start_time="11:00",end_time="11:05",
                effective_from=NOW.date(),effective_until=NOW.date()),self.admin)
        worker.plan(NOW+timedelta(hours=2))
        with database.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM checkpoint_run_sessions WHERE run_id=?",(rid,)).fetchone()[0],0)

    def test_staff_schedule_scope_edit_overlap_and_live(self):
        self.assigned_room()
        from app import staff_checkpoints as staff
        day=NOW+timedelta(days=2)
        payload=staff.Schedule(name="Practice",local_time="14:15",dates=[day.date()],window_minutes=4,
           classroom="Room 101",camera_index=0,create_missing=True,mappings=[routes.Mapping(subject_id=s,class_id=1,lecturer_user_id=2) for s in (1,2)])
        with patch.dict(os.environ,{"ATTENDANCE_DEMO_MODE":"true"}),patch.object(staff,"now_kolkata",return_value=NOW):
            with self.assertRaises(HTTPException) as denial:staff.save(payload,self.other)
            self.assertEqual(denial.exception.status_code,403)
            with self.assertRaises(HTTPException):staff.eligibility(payload,self.other)
            self.assertEqual(len(staff.eligibility(payload,self.lecturer)),2)
            rid=staff.save(payload,self.lecturer)["ids"][0]
            self.assertFalse(staff.overview(self.other)["upcoming"])
            self.assertEqual(len(staff.overview(self.admin)["upcoming"]),1)
            with self.assertRaises(HTTPException):staff.disable_rule(rid,self.other)
            with self.assertRaises(HTTPException):staff.save(payload,self.admin)
            payload.local_time=datetime.strptime("14:18","%H:%M").time()
            with self.assertRaises(HTTPException):staff.save(payload,self.admin)
            payload.replace_id=rid
            new=staff.save(payload,self.lecturer)["ids"][0]
            due=day.replace(hour=14,minute=18,second=1)
            worker.plan(due)
            worker.plan(due)
            rows=staff.live(self.lecturer)["runs"]
            self.assertEqual(len(rows),1)
            self.assertEqual(len(rows[0]["subjects"]),2)
            self.assertFalse(staff.live(self.other)["runs"])
            run=rows[0]["id"]
            with self.assertRaises(HTTPException):staff.watch(run,self.other)
            with self.assertRaises(HTTPException):staff.cancel(run,self.other)
            staff.cancel(run,self.lecturer)
            self.assertFalse(staff.live(self.admin)["runs"])

    def test_staff_daily_custom_disable_and_invalid_dates(self):
        from app import staff_checkpoints as staff
        dates=[NOW.date()+timedelta(days=n) for n in (1,2,7)]
        payload=staff.Schedule(name="Lab",local_time="15:30",dates=dates,window_minutes=12,classroom="R1",
            camera_index=1,create_missing=True,mappings=[routes.Mapping(subject_id=1,class_id=1,lecturer_user_id=2)])
        with patch.object(staff,"now_kolkata",return_value=NOW):
            with patch.dict(os.environ,{"ATTENDANCE_DEMO_MODE":"false"}):
                with self.assertRaises(HTTPException):staff.save(payload,self.admin)
            with patch.dict(os.environ,{"ATTENDANCE_DEMO_MODE":"true"}):
                with self.assertRaises(HTTPException):staff.save(payload.model_copy(update={"dates":[NOW.date()-timedelta(days=1)]}),self.admin)
                with self.assertRaises(HTTPException):staff.save(payload.model_copy(update={"dates":[dates[0],dates[0]]}),self.admin)
                ids=staff.save(payload,self.admin)["ids"]
                self.assertEqual(len(ids),3)
                self.assertTrue(staff.live(self.lecturer)["next"])
                staff.disable_selected(ids,self.lecturer)
                self.assertIsNone(staff.live(self.lecturer)["next"])

    def test_independent_devices_and_same_device_exclusion(self):
        self.assertTrue(worker.acquire_camera(0))
        try:
            self.assertFalse(worker.acquire_camera(0))
            self.assertTrue(worker.acquire_camera(1))
            self.assertFalse(worker.reserve_browser("another"))
        finally:
            worker.release_camera(0)
            worker.release_camera(1)

    def test_configured_names_and_camera_integrity(self):
        self.assigned_room()
        from app import configuration as config, staff_checkpoints as staff
        self.assertEqual(len(config.get_config(self.admin)["types"]),11)
        self.assertEqual(staff.readiness(self.other),[])
        self.assertEqual([r["room"] for r in staff.readiness(self.lecturer)],["Room 101"])
        ident=config.save_type(config.Label(name="Practical"),user=self.admin)["id"]
        body=staff.Schedule(type_id=ident,name="Client override",local_time="15:00",window_minutes=5,
           dates=[NOW.date()+timedelta(days=1)],camera_index=1,classroom="Room 101",create_missing=True,
           mappings=[routes.Mapping(subject_id=1,class_id=1,lecturer_user_id=2)])
        with patch.object(staff,"now_kolkata",return_value=NOW),patch.dict(os.environ,{"ATTENDANCE_DEMO_MODE":"true"}):
            with self.assertRaises(HTTPException):staff.save(body,self.admin)
            body.camera_index=0
            with self.assertRaises(HTTPException):staff.save(body.model_copy(update={"classroom":"Unknown room"}),self.admin)
            result=staff.save(body,self.lecturer)
            config.save_type(config.Label(name="Renamed",active=False),ident,self.admin)
            with self.assertRaises(HTTPException):staff.save(body,self.lecturer)
            database.initialize()
            saved=staff.overview(self.admin)["upcoming"][0]
            self.assertEqual((saved["name"],saved["type_id"]),("Practical",ident))
            self.assertEqual(saved["id"],result["ids"][0])

    def test_classroom_management_preserves_historical_snapshots(self):
        from app import classroom_routes as rooms
        room=rooms.create(rooms.Room(code="LAB1",name="Lab One",capacity=30),self.admin)["id"]
        with self.assertRaises(HTTPException):rooms.create(rooms.Room(code="LAB1",name="Duplicate"),self.admin)
        entry=timetable.create_timetable_entry(timetable.TimetableIn(subject_id=1,class_id=1,lecturer_user_id=2,
          classroom="Lab One",day_of_week=NOW.weekday(),start_time="10:00",end_time="11:00",
          effective_from=NOW.date(),effective_until=NOW.date()),self.admin)
        with database.connection() as db:
            self.assertEqual(db.execute("SELECT classroom_id FROM timetable_entries WHERE id=?",(entry["id"],)).fetchone()[0],room)
        with self.assertRaises(HTTPException):rooms.update(room,rooms.Room(code="LAB1",name="Lab One",active=False),self.admin)
        rooms.update(room,rooms.Room(code="LAB1",name="Renamed Lab",capacity=32),self.admin)
        with database.connection() as db:
            self.assertEqual(db.execute("SELECT classroom FROM timetable_entries WHERE id=?",(entry["id"],)).fetchone()[0],"Renamed Lab")

    def test_due_multi_subject_and_restart_idempotence(self):
        rid=self.run_id();worker.plan(NOW+timedelta(seconds=20))
        with database.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM checkpoint_runs").fetchone()[0],1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM checkpoint_run_sessions WHERE run_id=?",(rid,)).fetchone()[0],2)
        with patch.object(worker,"stamp",return_value=NOW.isoformat()):
            self.assertTrue(worker.record_candidate(rid,1,20))
        self.assertFalse(worker.record_candidate(rid,1,20))
        with database.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM review_cases WHERE student_id=1").fetchone()[0],2)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM attendance_records WHERE status='pending'").fetchone()[0],3)
            self.assertEqual(db.execute("SELECT status FROM attendance_records WHERE session_id=1 AND student_id=1").fetchone()[0],"late_pending")
    def test_evidence_before_conduct_reconciles_to_review(self):
        day=NOW.date()+timedelta(days=1)
        rule=routes.create_rule(routes.Rule(name="Future evidence",local_time="09:00",weekday=day.weekday(),
          effective_from=day,effective_until=day,window_minutes=5,classroom="Lab",
          mappings=[routes.Mapping(subject_id=1,class_id=1,lecturer_user_id=2)]),self.admin)
        entry=timetable.create_timetable_entry(timetable.TimetableIn(subject_id=1,class_id=1,lecturer_user_id=2,
          classroom="Lab",day_of_week=day.weekday(),start_time="09:00",end_time="10:00",
          effective_from=day,effective_until=day),self.admin)
        target=NOW+timedelta(days=1,seconds=10)
        worker.plan(target)
        with database.connection() as db:
            rid=db.execute("SELECT id FROM checkpoint_runs WHERE rule_id=?",(rule["id"],)).fetchone()[0]
            cs=db.execute("SELECT id FROM class_sessions WHERE timetable_entry_id=? AND session_date=?",(entry["id"],day.isoformat())).fetchone()[0]
        with patch.object(worker,"stamp",return_value=target.isoformat()):
            self.assertTrue(worker.record_candidate(rid,1,20))
        self.assertFalse(worker.record_candidate(rid,1,20))
        with database.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM review_cases WHERE run_id=? AND student_id=1",(rid,)).fetchone()[0],0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM attendance_sessions WHERE substr(started_at,1,10)=?",(day.isoformat(),)).fetchone()[0],0)
        with patch("app.timetable_routes.now_kolkata",return_value=target):
            result=timetable.conduct_dated_session(cs,self.lecturer)
        worker.plan(target+timedelta(seconds=30))
        worker.plan(target+timedelta(seconds=40))
        with database.connection() as db:
            review=db.execute("SELECT id,session_id FROM review_cases WHERE run_id=? AND student_id=1 AND state='open'",(rid,)).fetchall()
        self.assertEqual(len(review),1)
        self.assertEqual(review[0]["session_id"],result["id"])
        routes.resolve(review[0]["id"],routes.Resolution(status="present",reason="Verified participant"),self.lecturer)
        with database.connection() as db:
            self.assertEqual(db.execute("SELECT status FROM attendance_records WHERE session_id=? AND student_id=1",(result["id"],)).fetchone()[0],"present")

    def test_camera_reservation_excludes_backend_and_expires(self):
        self.assertTrue(worker.reserve_browser("test-browser"))
        try:
            self.assertFalse(worker.acquire_camera())
            self.assertFalse(worker.reserve_browser("other-browser"))
        finally:worker.release_browser("test-browser")
        self.assertTrue(worker.acquire_camera())
        try:self.assertFalse(worker.reserve_browser("test-browser"))
        finally:worker.release_camera()

    def test_demo_test_rule_uses_real_scheduler_and_two_minute_window(self):
        with patch.dict(os.environ,{"ATTENDANCE_DEMO_MODE":"true","CHECKPOINT_CAMERA_ENABLED":"true"}),patch("app.checkpoint_routes.now_kolkata",return_value=NOW):
            with patch.object(routes,"usable_profiles",return_value={1}):
                result=routes.schedule_demo(routes.DemoCheckpoint(classroom="Room 2",camera_index=2,create_missing=True,mapping=routes.Mapping(subject_id=1,class_id=1,lecturer_user_id=2)),self.admin)
        worker.plan(NOW+timedelta(minutes=1))
        with database.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM checkpoint_runs WHERE rule_id=?",(result["id"],)).fetchone()[0],0)
        worker.plan(NOW+timedelta(minutes=2,seconds=1))
        with database.connection() as db:
            row=db.execute("SELECT state,camera_index FROM checkpoint_runs WHERE rule_id=?",(result["id"],)).fetchone()
            self.assertEqual(tuple(row),("open",2))

    def test_explicit_timetable_mapping_disambiguates_two_same_day_classes(self):
        day=NOW.date()+timedelta(days=1)
        entries=[]
        for start,end in [("09:00","10:00"),("11:00","12:00")]:
            entries.append(timetable.create_timetable_entry(timetable.TimetableIn(subject_id=1,class_id=1,lecturer_user_id=2,
              classroom="Lab",day_of_week=day.weekday(),start_time=start,end_time=end,effective_from=day,effective_until=day),self.admin)["id"])
        rule=routes.create_rule(routes.Rule(name="Specific class",local_time="09:00",weekday=day.weekday(),
          effective_from=day,effective_until=day,window_minutes=5,classroom="Lab",mappings=[
          routes.Mapping(subject_id=1,class_id=1,lecturer_user_id=2,timetable_entry_id=entries[0])]),self.admin)
        worker.plan(NOW+timedelta(days=1,seconds=10))
        with database.connection() as db:
            selected=db.execute("""SELECT cs.timetable_entry_id FROM checkpoint_run_sessions rs JOIN class_sessions cs ON cs.id=rs.class_session_id
             JOIN checkpoint_runs r ON r.id=rs.run_id WHERE r.rule_id=?""",(rule["id"],)).fetchall()
            self.assertEqual([x[0] for x in selected],[entries[0]])

    def test_student_reactivation_and_report_groups(self):
        with database.connection(immediate=True) as db:
            db.execute("UPDATE attendance_records SET status='present' WHERE session_id=1 AND student_id=1")
            db.execute("UPDATE attendance_records SET status='absent' WHERE session_id=1 AND student_id=2")
        admin.deactivate_student(1,self.admin)
        self.assertNotIn(1,[r["id"] for r in database.list_students()])
        self.assertIn(1,[r["id"] for r in database.list_students(include_inactive=True)])
        admin.reactivate_student(1,self.admin)
        self.assertIn(1,[r["id"] for r in database.list_students()])
        for report_type in ("class","department","daily","monthly"):
            report=attendance.attendance_report(self.admin,report_type=report_type)["rows"]
            self.assertEqual(len(report),1)
            self.assertEqual(report[0]["percentage"],50.0)
            self.assertEqual(report[0]["pending"],2)
        with database.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM attendance_records").fetchone()[0],4)

    def test_holiday_cancels_dated_class_and_checkpoint_without_attendance(self):
        from app import holiday_routes as holidays
        day=NOW.date()+timedelta(days=1)
        with patch("app.holiday_routes.now_kolkata",return_value=NOW):
            with self.assertRaises(HTTPException):
                holidays.create_holiday(holidays.Holiday(holiday_date=NOW.date(),reason="Synthetic holiday"),self.admin)
            holidays.create_holiday(holidays.Holiday(holiday_date=day,reason="Synthetic holiday"),self.admin)
        entry=timetable.create_timetable_entry(timetable.TimetableIn(subject_id=1,class_id=1,lecturer_user_id=2,
          classroom="Lab",day_of_week=day.weekday(),start_time="09:00",end_time="10:00",effective_from=day,effective_until=day),self.admin)
        rule=routes.create_rule(routes.Rule(name="Holiday class",local_time="09:00",weekday=day.weekday(),
          effective_from=day,effective_until=day,window_minutes=5,classroom="Lab",mappings=[
          routes.Mapping(subject_id=1,class_id=1,lecturer_user_id=2,timetable_entry_id=entry["id"])]),self.admin)
        worker.plan(NOW+timedelta(days=1,seconds=1))
        with database.connection() as db:
            self.assertEqual(db.execute("SELECT session_status FROM class_sessions WHERE timetable_entry_id=?",(entry["id"],)).fetchone()[0],"cancelled")
            self.assertEqual(db.execute("SELECT state FROM checkpoint_runs WHERE rule_id=?",(rule["id"],)).fetchone()[0],"cancelled")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM attendance_records").fetchone()[0],4)
        with patch("app.holiday_routes.now_kolkata",return_value=NOW):
            holidays.disable_holiday(day,self.admin)
        with database.connection() as db:
            self.assertEqual(db.execute("SELECT session_status FROM class_sessions WHERE timetable_entry_id=?",(entry["id"],)).fetchone()[0],"scheduled")

    def test_scheduler_thread_starts_and_releases_local_camera(self):
        import threading
        from app.timeutil import now_kolkata
        now=now_kolkata()
        routes.create_rule(routes.Rule(name="Thread test",local_time=now.time().replace(second=0,microsecond=0),
          weekday=now.weekday(),effective_from=now.date(),effective_until=now.date(),window_minutes=5,
          classroom="Lab",mappings=[routes.Mapping(subject_id=1,class_id=1,lecturer_user_id=2)]),self.admin)
        opened=threading.Event()
        class Camera:
            released=False
            def isOpened(self):return True
            def read(self):return True,object()
            def release(self):self.released=True
        camera=Camera()
        def open_camera(index):opened.set();return camera
        matcher=type("Matcher",(),{"ready":True})()
        service=worker.CheckpointWorker(matcher)
        with patch.dict(os.environ,{"CHECKPOINT_CAMERA_ENABLED":"true"}),patch.object(worker.cv2,"VideoCapture",side_effect=open_camera),patch.object(worker,"crop_faces",return_value=[]):
            service.start()
            try:self.assertTrue(opened.wait(8))
            finally:service.close()
        self.assertTrue(camera.released)
        with database.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM checkpoint_runs WHERE rule_id=(SELECT id FROM checkpoint_rules WHERE name='Thread test')").fetchone()[0],1)

    def test_camera_worker_persists_candidates_and_releases_mock_camera(self):
        import time
        from datetime import timezone
        rid=self.run_id()
        with database.connection() as db:run=dict(db.execute("SELECT * FROM checkpoint_runs WHERE id=?",(rid,)).fetchone())
        run["ends_at"]=(datetime.now(timezone.utc)+timedelta(seconds=1.5)).isoformat()
        with database.connection() as db:db.execute("UPDATE checkpoint_runs SET lease_owner='test' WHERE id=?",(rid,))
        matcher=type("Matcher",(),{"ready":True,"identify":lambda self,face,allowed_ids=None:(1,12.0)})()
        service=worker.CheckpointWorker(matcher);service.owner="test"
        a=np.zeros((160,160),dtype=np.uint8);a[:,40:90]=100;b=np.roll(a,8,axis=1)
        frames=iter([a,b]*20)
        with patch.dict(os.environ,{"CHECKPOINT_CAMERA_ENABLED":"true"}),patch.object(worker.cv2,"VideoCapture") as camera, \
             patch.object(worker,"crop_faces",side_effect=lambda frame,**kwargs:[next(frames)]):
            camera.return_value.isOpened.return_value=True
            camera.return_value.read.return_value=(True,object())
            service.capture(run)
            camera.return_value.release.assert_called_once()
        with database.connection() as db:
            self.assertEqual(db.execute("SELECT state FROM checkpoint_runs WHERE id=?",(rid,)).fetchone()[0],"completed")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM review_cases WHERE student_id=1").fetchone()[0],2)

    def test_missing_templates_skip_camera_and_queue_once(self):
        rid=self.run_id()
        with database.connection() as db:
            db.execute("UPDATE checkpoint_runs SET lease_owner='test' WHERE id=?",(rid,))
            run=dict(db.execute("SELECT * FROM checkpoint_runs WHERE id=?",(rid,)).fetchone())
        service=worker.CheckpointWorker(type("Matcher",(),{"ready":False})())
        service.owner="test"
        with patch.dict(os.environ,{"CHECKPOINT_CAMERA_ENABLED":"true"}),patch.object(worker.cv2,"VideoCapture") as camera,patch.object(worker,"update_camera_health") as health:
            service.capture(run)
            camera.assert_not_called()
            health.assert_not_called()
        with database.connection() as db:
            row=db.execute("SELECT state,detail FROM checkpoint_runs WHERE id=?",(rid,)).fetchone()
            self.assertEqual(row["state"],"missed")
            self.assertIn("No usable",row["detail"])
            worker.queue_missed_capture(db,rid,row["detail"])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM review_cases WHERE run_id=? AND reason LIKE 'Checkpoint missed:%'",(rid,)).fetchone()[0],1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM attendance_records WHERE status='absent'").fetchone()[0],0)

    def test_missed_and_camera_failure_never_mark_absent(self):
        self.rule();worker.plan(NOW+timedelta(minutes=6))
        with database.connection() as db:
            self.assertEqual(db.execute("SELECT state FROM checkpoint_runs").fetchone()[0],"missed")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM attendance_records WHERE status='absent'").fetchone()[0],0)
        with database.connection() as db:run=dict(db.execute("SELECT * FROM checkpoint_runs").fetchone())
        with database.connection() as db:db.execute("UPDATE checkpoint_runs SET state='open',lease_owner='test' WHERE id=?",(run["id"],))
        from datetime import timezone
        run["ends_at"]=(datetime.now(timezone.utc)+timedelta(seconds=10)).isoformat()
        w=worker.CheckpointWorker(type("Matcher",(),{"ready":True})());w.owner="test"
        with patch.dict(os.environ,{"CHECKPOINT_CAMERA_ENABLED":"true"}),patch.object(worker.cv2,"VideoCapture") as camera:
            camera.return_value.isOpened.return_value=False
            w.capture(run)
            self.assertEqual(camera.return_value.release.call_count,3)
        with database.connection() as db:
            self.assertEqual(db.execute("SELECT state FROM checkpoint_runs").fetchone()[0],"camera_error")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM attendance_records WHERE status='absent'").fetchone()[0],0)
    def test_review_scope_and_late_approval(self):
        rid=self.run_id()
        with patch.object(worker,"stamp",return_value=NOW.isoformat()):
            worker.record_candidate(rid,1,20)
        review=next(r for r in routes.reviews(self.lecturer) if r["session_id"]==2)
        self.assertEqual(routes.reviews(self.other),[])
        with self.assertRaises(HTTPException):routes.resolve(review["id"],routes.Resolution(status="present",reason="Verified in class"),self.other)
        with self.assertRaises(HTTPException):routes.resolve(review["id"],routes.Resolution(status="late",reason="Verified in class"),self.lecturer)
        attendance.correct_attendance(review["session_id"],1,attendance.RecordIn(status="late_pending",reason="Arrival after grace period"),self.lecturer)
        routes.resolve(review["id"],routes.Resolution(status="late",reason="Lecturer verified late arrival"),self.lecturer)
        with database.connection() as db:
            self.assertEqual(db.execute("SELECT status FROM attendance_records WHERE session_id=? AND student_id=1",(review["session_id"],)).fetchone()[0],"late")
            self.assertTrue(db.execute("SELECT 1 FROM audit_logs WHERE action='resolve_checkpoint_review'").fetchone())
    def test_permission_isolation_and_pending_submission(self):
        with self.assertRaises(HTTPException):attendance.session_detail(1,self.other)
        with self.assertRaises(HTTPException):timetable.submit_attendance(1,self.other)
        with self.assertRaises(HTTPException):timetable.submit_attendance(1,self.lecturer)
        with self.assertRaises(HTTPException):attendance.correct_attendance(1,1,attendance.RecordIn(status="present"),self.lecturer)
        for student,status in [(1,"present"),(2,"absent")]:
            attendance.correct_attendance(1,student,attendance.RecordIn(status=status,reason="Verified register"),self.lecturer)
        self.assertTrue(timetable.submit_attendance(1,self.lecturer)["ok"])
    def test_finalised_denominator_cancel_and_history(self):
        # 8 present, 2 absent, 2 pending, and 2 cancelled sessions.
        with database.connection() as db:
            for i in range(14):
                day=(NOW-timedelta(days=i+1)).isoformat()
                sid=db.execute("INSERT INTO attendance_sessions(subject_id,class_id,started_at,lecturer_user_id,status,created_by,created_at) VALUES(1,1,?,2,?,2,?)",
                  (day,"cancelled" if i>=12 else "conducted",day)).lastrowid
                status="present" if i<8 else "absent" if i<10 else "pending"
                db.execute("INSERT INTO attendance_records(session_id,student_id,status,method,marked_by,updated_at) VALUES(?,1,?,'manual',2,?)",(sid,status,day))
            db.execute("INSERT INTO classes(id,code,name,department_id,semester,academic_year) VALUES(2,'C2','New Class',1,2,'2026-27')")
            db.execute("UPDATE students SET class_id=2 WHERE id=1")
        overview=admin.student_attendance_overview(1,None,None,None,None,self.admin)["subjects"]
        row=next(x for x in overview if x["subject_id"]==1)
        self.assertEqual((row["percentage"],row["attended"],row["absent"],row["pending"]),(80.0,8,2,3))
        summary=database.attendance_summary(1,1)
        self.assertEqual(summary[0]["percentage"],80.0)
        report=attendance._report_rows(self.lecturer,None,None,1,None,None)
        self.assertEqual(len(report),14) # two initial roster rows and twelve conducted records
    def test_brightness_flicker_is_not_motion(self):
        tracker=worker.CandidateTracker()
        face=np.random.default_rng(19).integers(10,110,(160,160),dtype=np.uint8)
        for frame in [face,face+20,face*2]*3:
            self.assertFalse(tracker.observe(1,10,frame))

    def test_candidate_tracking_requires_motion_and_is_deduplicated(self):
        tracker=worker.CandidateTracker()
        a=np.zeros((160,160),dtype=np.uint8);a[:,40:90]=100;b=np.roll(a,8,axis=1)
        self.assertFalse(tracker.observe(1,10,a))
        self.assertFalse(tracker.observe(1,10,b))
        self.assertFalse(tracker.observe(1,10,a))
        self.assertTrue(tracker.observe(1,10,b))
        self.assertFalse(tracker.observe(1,10,a))
        self.assertFalse(worker.CandidateTracker().observe(None,99,a))
    def test_auto_accept_is_opt_in_and_late_pending_never_auto_approved(self):
        rid=self.run_id()
        with database.connection() as db:db.execute("UPDATE attendance_records SET status='late_pending' WHERE session_id=1 AND student_id=1")
        with patch.object(worker,"stamp",return_value=NOW.isoformat()), patch.dict(os.environ,{"CHECKPOINT_AUTO_ACCEPT":"true","FACE_AUTO_MAX_DISTANCE":"40"}):
            worker.record_candidate(rid,1,20)
        with database.connection() as db:
            self.assertEqual(db.execute("SELECT status FROM attendance_records WHERE session_id=1 AND student_id=1").fetchone()[0],"late_pending")
            self.assertEqual(db.execute("SELECT status FROM attendance_records WHERE session_id=2 AND student_id=1").fetchone()[0],"present")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM review_cases WHERE student_id=1").fetchone()[0],1)
    def test_future_timetable_edits_preserve_past_sessions(self):
        with database.connection() as db:
            tid=db.execute("INSERT INTO timetable_entries(subject_id,class_id,lecturer_user_id,classroom,day_of_week,start_time,end_time,effective_from,created_by,created_at) VALUES(1,1,2,'Lab',2,'09:00','10:00','2026-12-01',1,?)",(NOW.isoformat(),)).lastrowid
            db.execute("""INSERT INTO class_sessions(timetable_entry_id,lecturer_user_id,subject_id,subject_name,class_id,semester,session_date,scheduled_start_time,scheduled_end_time,session_status,attendance_status,created_at,updated_at)
              VALUES(?,2,1,'Subject One',1,1,'2026-12-09','09:00','10:00','scheduled','pending',?,?)""",(tid,NOW.isoformat(),NOW.isoformat()))
            with patch("app.timetable_routes.now_kolkata",return_value=NOW):timetable._refresh_entry_sessions(db,tid,1)
            row=db.execute("SELECT scheduled_start_time,session_status FROM class_sessions WHERE timetable_entry_id=? AND session_date='2026-12-09'",(tid,)).fetchone()
            self.assertEqual(tuple(row),("09:00","scheduled"))
    def test_multisample_match_unknown_margin_and_legacy_format(self):
        a=np.random.default_rng(1).integers(20,230,(160,160),dtype=np.uint8)
        b=np.random.default_rng(2).integers(20,230,(160,160),dtype=np.uint8)
        blob=template_from_faces([a,np.roll(a,1,0),np.roll(a,1,1)])
        self.assertEqual(len(vectors_from_template(blob)),3)
        self.assertEqual(len(vectors_from_template(template_from_face(a))),1)
        matcher=FaceMatcher();matcher.templates={1:vectors_from_template(blob)};matcher.ready=True
        self.assertEqual(matcher.identify(a)[0],1)
        self.assertIsNone(matcher.identify(a,allowed_ids={2})[0])
        matcher.templates[2]=vectors_from_template(blob)
        self.assertIsNone(matcher.identify(a)[0])
    def test_concurrent_session_corrections_keep_one_record(self):
        def change(i):
            attendance.correct_attendance(1,1,attendance.RecordIn(status="present",reason="Verified register"),self.lecturer)
        with ThreadPoolExecutor(max_workers=4) as pool:list(pool.map(change,range(8)))
        with database.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM attendance_records WHERE session_id=1 AND student_id=1").fetchone()[0],1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM audit_logs WHERE action='correct_attendance'").fetchone()[0],8)

if __name__=="__main__":unittest.main()
