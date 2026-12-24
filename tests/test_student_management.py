"""Fictional cohort regressions. The local user database is never opened."""
import tempfile
import unittest
from pathlib import Path
from datetime import timedelta
from unittest.mock import patch
import os
import numpy as np
from cryptography.fernet import Fernet
from fastapi import HTTPException
from app import database, interview_demo, student_management as sm, admin_routes as admin
from app import attendance_routes as attendance, timetable_routes as timetable, checkpoint_worker as worker
from app import recognition, crypto
from app.timeutil import now_kolkata


class StudentManagementTests(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for p in (patch.object(database,"DATA_DIR",Path(folder.name)),
                  patch.object(database,"DB_PATH",Path(folder.name)/"test.sqlite3"),
                  patch.dict(os.environ,FACE_ENCRYPTION_KEY=Fernet.generate_key().decode(),CHECKPOINT_AUTO_FINALIZE="false"),
                  patch.object(interview_demo,"hash_password",return_value="disabled-test"),
                  patch.object(attendance,"matcher",None)):
            p.start();self.addCleanup(p.stop)
        database.initialize()
        self.admin={"id":1,"role":"admin"}
        with database.connection() as db:
            db.execute("INSERT INTO users(id,email,password_hash,role,created_at) VALUES(1,'admin@example.invalid','test','admin','2026-01-01')")
        self.seed=interview_demo.seed()
        with database.connection() as db:
            self.classes=[dict(r) for r in db.execute("SELECT * FROM classes ORDER BY semester")]
            self.students=[dict(r) for r in db.execute("SELECT * FROM students ORDER BY id")]
            self.subjects=[dict(r) for r in db.execute("SELECT * FROM subjects ORDER BY semester,subject_code")]
        self.first=self.students[0]["id"]
        self.old=self.classes[0]["id"]
        self.new=self.classes[1]["id"]
        self.subject=self.subjects[0]["id"]

    def test_seed_idempotent_separate_finalized_and_no_biometrics(self):
        self.assertEqual((self.seed["students"],self.seed["sessions"],self.seed["attendance_records"]),(8,30,120))
        self.assertFalse(interview_demo.seed()["created"])
        with database.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM students").fetchone()[0],8)
            self.assertEqual(db.execute("SELECT count(*) FROM face_profiles").fetchone()[0],0)
            self.assertEqual(db.execute("SELECT count(*) FROM attendance_records WHERE status IN ('pending','late_pending')").fetchone()[0],0)
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
        values=[admin.student_attendance_overview(s["id"],None,None,None,None,self.admin)["student"]["attendance_percentage"] for s in self.students]
        self.assertGreater(len(set(values)),2)

    def test_enroll_validate_duplicates_and_rollback(self):
        ids=[s["id"] for s in self.subjects if s["semester"]==2]
        body=sm.NewSemesterStudent(name="Fictional Priya",roll_number="SEM-NEW-01",class_id=self.new,subject_ids=ids)
        result=sm.enroll(body,self.admin)
        self.assertEqual(result["subjects"],3)
        with self.assertRaises(HTTPException) as error:sm.enroll(body,self.admin)
        self.assertEqual(error.exception.status_code,409)
        with self.assertRaises(HTTPException):sm.enroll(body.model_copy(update={"roll_number":"INVALID","subject_ids":[self.subject]}),self.admin)
        with self.assertRaises(HTTPException):sm.enroll(body.model_copy(update={"roll_number":"DUP","subject_ids":[ids[0],ids[0]]}),self.admin)
        with database.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM students").fetchone()[0],9)
            self.assertEqual(db.execute("SELECT count(*) FROM subject_enrollments WHERE student_id=?",(result["id"],)).fetchone()[0],3)

    def test_promotion_atomic_preview_and_historical_graphs(self):
        body=sm.PromotionIn(source_class_ids=[self.old],target_class_id=self.new)
        before=admin.student_attendance_overview(self.first,None, self.classes[0]["academic_year"],None,None,self.admin)
        preview=sm.preview(body,self.admin)
        self.assertEqual(len(preview["students"]),6)
        self.assertEqual(len(preview["subjects"]),3)
        commit=sm.PromotionCommit(**body.model_dump(),preview_token=preview["preview_token"],confirmation="PROMOTE",reason="Synthetic semester promotion")
        with self.assertRaises(HTTPException):sm.promote(commit.model_copy(update={"confirmation":"NO"}),self.admin)
        with database.connection() as db:
            db.execute("UPDATE students SET full_name='Changed fictional name' WHERE id=?",(self.first,))
        with self.assertRaises(HTTPException) as error:sm.promote(commit,self.admin)
        self.assertEqual(error.exception.status_code,409)
        token=sm.preview(body,self.admin)["preview_token"]
        result=sm.promote(commit.model_copy(update={"preview_token":token}),self.admin)
        self.assertEqual(result["promoted"],6)
        after=admin.student_attendance_overview(self.first,None,None,None,None,self.admin)
        self.assertEqual(after["student"]["class_semester"],2)
        self.assertEqual(after["student"]["attendance_percentage"],before["student"]["attendance_percentage"])
        self.assertEqual(after["student"]["classes_conducted"],15)
        self.assertEqual(len(after["subjects"]),6)
        self.assertEqual(len(admin.student_history(self.first,self.admin)),15)
        with database.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM students WHERE class_id=? AND is_active",(self.old,)).fetchone()[0],0)
            self.assertEqual(db.execute("SELECT count(*) FROM attendance_records").fetchone()[0],120)
            self.assertEqual(db.execute("SELECT count(*) FROM subject_enrollments WHERE student_id=? AND enrolled_until IS NULL",(self.first,)).fetchone()[0],3)
            self.assertEqual(db.execute("SELECT count(*) FROM student_class_history WHERE student_id=?",(self.first,)).fetchone()[0],2)
        with self.assertRaises(HTTPException):sm.promote(commit,self.admin)

    def test_archive_restore_and_recognition_exclusion(self):
        # A synthetic profile proves archive affects matching without deleting the template.
        a=np.random.default_rng(19).integers(0,255,(160,160),dtype=np.uint8)
        blob=crypto.encrypt_data(recognition.template_from_faces([a,np.roll(a,3,0),np.roll(a,3,1)]))
        now=now_kolkata()
        with database.connection() as db:
            db.execute("INSERT INTO face_profiles(student_id,encrypted_image,consent_at) VALUES(?,?,?)",(self.first,blob,now.isoformat()))
            lecturer=db.execute("SELECT user_id FROM lecturers").fetchone()[0]
            db.execute("UPDATE users SET is_active=1 WHERE id=?",(lecturer,))
            # Today's real test timetable occurrence. Create before archive; roster is formed afterward.
            tid=db.execute("""INSERT INTO timetable_entries(subject_id,class_id,lecturer_user_id,classroom,day_of_week,start_time,end_time,effective_from,effective_until,created_by,created_at)
                VALUES(?,?,?,'Synthetic room',?,'09:00','10:00',?,?,1,?)""",
                (self.subject,self.old,lecturer,now.weekday(),now.date().isoformat(),now.date().isoformat(),now.isoformat())).lastrowid
            timetable._materialize_entry_sessions(db,tid,today=now.date(),requested_from=now.date(),requested_to=now.date())
            class_id=db.execute("SELECT id FROM class_sessions WHERE timetable_entry_id=?",(tid,)).fetchone()[0]
            historical=db.execute("SELECT session_id FROM attendance_records WHERE student_id=? LIMIT 1",(self.first,)).fetchone()[0]
        model=recognition.FaceMatcher()
        model.rebuild()
        self.assertIn(self.first,model.usable_ids())
        roll=self.students[0]["roll_number"]
        with patch.object(attendance,"matcher",model):
            with self.assertRaises(HTTPException):sm.archive(self.first,sm.ArchiveIn(roll_number="WRONG",reason="Synthetic archive"),self.admin)
            sm.archive(self.first,sm.ArchiveIn(roll_number=roll,reason="Synthetic archive"),self.admin)
            self.assertNotIn(self.first,model.usable_ids())
            self.assertEqual(sm.removal_preview(self.first,self.admin)["attendance_records"],15)
            result=timetable.conduct_dated_session(class_id,self.admin)
            with database.connection() as db:
                self.assertIsNone(db.execute("SELECT 1 FROM attendance_records WHERE session_id=? AND student_id=?",(result["attendance_session_id"],self.first)).fetchone())
                db.execute("UPDATE attendance_sessions SET attendance_submitted_at=NULL WHERE id=?",(historical,))
            with patch.object(attendance,"decode_image",return_value=a),patch.object(attendance,"crop_faces",return_value=[a]),patch.object(model,"identify",return_value=(self.first,20)),patch.object(model,"ready",True):
                result=attendance.recognize(historical,attendance.RecognitionIn(image="dummy"),self.admin)
                self.assertFalse(result["matches"][0]["recognized"])
                with self.assertRaises(HTTPException):attendance.confirm_recognition(historical,attendance.RecognitionConfirmIn(image="dummy",student_id=self.first),self.admin)
            with database.connection(immediate=True) as db:
                rid=db.execute("""INSERT INTO checkpoint_rules(name,local_time,timezone,window_minutes,weekday,effective_from,
                    effective_until,classroom,camera_index,enabled,created_by,created_at)
                    VALUES('Synthetic','09:00','Asia/Kolkata',5,?,?,?,'Synthetic room',0,1,1,?)""",
                    (now.weekday(),now.date().isoformat(),now.date().isoformat(),now.isoformat())).lastrowid
                db.execute("INSERT INTO checkpoint_mappings(rule_id,subject_id,class_id,lecturer_user_id,timetable_entry_id) VALUES(?,?,?,?,?)",
                    (rid,self.subject,self.old,lecturer,tid))
                run=db.execute("""INSERT INTO checkpoint_runs(rule_id,local_date,starts_at,ends_at,classroom,camera_index,state,created_at)
                    VALUES(?,?,?,?,'Synthetic room',0,'open',?)""",(rid,now.date().isoformat(),now.isoformat(),(now+timedelta(minutes=5)).isoformat(),now.isoformat())).lastrowid
                self.assertNotIn(self.first,worker.eligible_ids(db,run))
            self.assertFalse(worker.record_candidate(run,self.first,20))
            admin.reactivate_student(self.first,self.admin)
            self.assertIn(self.first,model.usable_ids())
            with database.connection() as db:
                self.assertEqual(bytes(db.execute("SELECT encrypted_image FROM face_profiles WHERE student_id=?",(self.first,)).fetchone()[0]),blob)
                self.assertEqual(db.execute("SELECT count(*) FROM attendance_records WHERE student_id=?",(self.first,)).fetchone()[0],15)


    def test_api_permissions_catalogue_archive_enroll_and_promote(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.security import get_current_user
        app=FastAPI();app.include_router(sm.router)
        app.dependency_overrides[get_current_user]=lambda:{"id":2,"role":"lecturer"}
        client=TestClient(app)
        prefix="/api/admin/student-management"
        self.assertEqual(client.get(prefix+"/catalogue").status_code,403)
        self.assertEqual(client.get(prefix+f"/students/{self.first}/removal-preview").status_code,403)
        self.assertEqual(client.post(prefix+f"/students/{self.first}/archive",json={"roll_number":"TEST","reason":"Denied action"}).status_code,403)
        self.assertEqual(client.post(prefix+"/enroll",json={"name":"Test Student","roll_number":"TEST","class_id":self.new,"subject_ids":[self.subject]}).status_code,403)
        self.assertEqual(client.post(prefix+"/promotion/preview",json={"source_class_ids":[self.old],"target_class_id":self.new}).status_code,403)
        self.assertEqual(client.post(prefix+"/promotion",json={"source_class_ids":[self.old],"target_class_id":self.new,
            "preview_token":"a"*64,"confirmation":"PROMOTE","reason":"Denied action"}).status_code,403)
        app.dependency_overrides[get_current_user]=lambda:self.admin
        self.assertEqual(client.get(prefix+"/catalogue").status_code,200)

    def test_seed_namespace_collision_fails_closed_and_invalid_promotion(self):
        with self.assertRaises(HTTPException):sm.preview(sm.PromotionIn(source_class_ids=[self.new],target_class_id=self.old),self.admin)
        with database.connection(immediate=True) as db:
            db.execute("DELETE FROM interview_demo_seed")
        with self.assertRaises(RuntimeError):interview_demo.seed()
        with database.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM students").fetchone()[0],8)

    def test_multiple_source_sections_archive_exclusion_and_atomic_failure(self):
        roll=self.students[0]["roll_number"]
        sm.archive(self.first,sm.ArchiveIn(roll_number=roll,reason="Synthetic archived participant"),self.admin)
        c=self.classes[0]
        with database.connection(immediate=True) as db:
            second_class=db.execute("""INSERT INTO classes(code,name,department_id,semester,academic_year)
                VALUES('INT-DEMO-S1-B','Fictional section B',?,?,?)""",(c["department_id"],1,c["academic_year"])).lastrowid
        ids=[s["id"] for s in self.subjects if s["semester"]==1]
        extra=sm.enroll(sm.NewSemesterStudent(name="Fictional section student",roll_number="INT-DEMO-S1-B01",
            class_id=second_class,subject_ids=ids),self.admin)["id"]
        request=sm.PromotionIn(source_class_ids=[self.old,second_class],target_class_id=self.new)
        preview=sm.preview(request,self.admin)
        self.assertEqual(len(preview["students"]),6)
        self.assertNotIn(self.first,{s["id"] for s in preview["students"]})
        tomorrow=(now_kolkata().date()+timedelta(days=1)).isoformat()
        with database.connection(immediate=True) as db:
            enrollment=db.execute("INSERT INTO subject_enrollments(student_id,subject_id,enrolled_from) VALUES(?,?,?)",
                (extra,self.subject,tomorrow)).lastrowid
        commit=sm.PromotionCommit(**request.model_dump(),preview_token=preview["preview_token"],confirmation="PROMOTE",reason="Synthetic cohort transfer")
        with self.assertRaises(HTTPException):sm.promote(commit,self.admin)
        with database.connection(immediate=True) as db:
            self.assertEqual(db.execute("SELECT class_id FROM students WHERE id=?",(extra,)).fetchone()[0],second_class)
            self.assertEqual(db.execute("SELECT count(*) FROM students WHERE class_id=? AND is_active=1",(self.old,)).fetchone()[0],5)
            db.execute("DELETE FROM subject_enrollments WHERE id=?",(enrollment,))
        refreshed=sm.preview(request,self.admin)
        self.assertEqual(sm.promote(commit.model_copy(update={"preview_token":refreshed["preview_token"]}),self.admin)["promoted"],6)
        with database.connection() as db:
            row=db.execute("SELECT class_id,is_active FROM students WHERE id=?",(self.first,)).fetchone()
            self.assertEqual(tuple(row),(self.old,0))
            self.assertEqual(db.execute("SELECT count(*) FROM attendance_records").fetchone()[0],120)

    def test_lecturer_dashboard_concurrent_materialization_and_unique_students(self):
        from concurrent.futures import ThreadPoolExecutor
        from app import lecturer_routes
        now=now_kolkata()
        with database.connection(immediate=True) as db:
            lecturer=db.execute("SELECT user_id FROM lecturers").fetchone()[0]
            db.execute("UPDATE users SET is_active=1 WHERE id=?",(lecturer,))
            db.execute("""INSERT INTO timetable_entries(subject_id,class_id,lecturer_user_id,classroom,day_of_week,
                start_time,end_time,effective_from,effective_until,created_by,created_at)
                VALUES(?,?,?,'Sample room',?,'09:00','10:00',?,?,1,?)""",
                (self.subject,self.old,lecturer,now.weekday(),now.date().isoformat(),now.date().isoformat(),now.isoformat()))
        user={"id":lecturer,"role":"lecturer"}
        with ThreadPoolExecutor(max_workers=4) as pool:
            results=list(pool.map(lambda _ : lecturer_routes.dashboard(user),range(8)))
        self.assertTrue(all(r["enrolled_students"]==8 and r["sessions_conducted"]==30 for r in results))
        rows=lecturer_routes.subjects(user)
        self.assertEqual(len(rows),6)
        self.assertEqual(sorted(r["enrolled"] for r in rows),[2,2,2,6,6,6])
        with database.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM class_sessions WHERE session_status='scheduled'").fetchone()[0],1)
