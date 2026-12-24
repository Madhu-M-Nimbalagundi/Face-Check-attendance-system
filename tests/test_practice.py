"""Isolated practice data. No webcam or participant required."""
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
import tempfile,unittest,os
from fastapi import HTTPException
from app import database,practice,practice_routes as routes,checkpoint_worker as worker
from app import admin_routes,attendance_routes
from app.timeutil import now_kolkata
from app.college_fixture import install as base_fixture


class PracticeTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root=Path(tmp.name)
        for p in [patch.dict(os.environ,ATTENDANCE_DEMO_MODE="true",FACE_CHECK_LAPTOP="1",CHECKPOINT_CAMERA_ENABLED="true",CHECKPOINT_AUTO_ACCEPT="false",CHECKPOINT_AUTO_FINALIZE="false"),
                  patch.object(database,"DATA_DIR",root),patch.object(database,"DB_PATH",root/"test.sqlite3"),
                  patch("app.college_fixture.hash_password",return_value="unused"),patch("app.practice.hash_password",return_value="unused")]:
            p.start()
            self.addCleanup(p.stop)
        database.initialize()
        with database.connection() as db:
            db.execute("INSERT INTO users(email,password_hash,role,created_at) VALUES('staff@example.invalid','unused','admin',?)",(now_kolkata().isoformat(),))
        base_fixture()
        self.assertTrue(practice.install())
        self.admin=dict(id=1,role='admin')
        self.courses=routes.catalogue(self.admin)["subjects"]
        self.now=now_kolkata().replace(hour=8,minute=0,second=0,microsecond=0)
        self.now+=timedelta(days=(7-self.now.weekday())%7)
        self.request=routes.Booking(code='CSE',subjects=[x["subject_id"] for x in self.courses[:2]],dates=[self.now.date()],start="09:00",label=1)

    def test_dual_demo_review_reopens_with_two_real_report_rows(self):
        with patch.object(routes,"now_kolkata",return_value=self.now),patch.object(routes.cp,"usable_profiles",return_value={1}),patch.object(routes.cp,"camera_test",return_value={"ok":True}):
            booking=routes.start_demo(routes.Demo(),self.admin)
            worker.plan(booking["start"])
        result=lambda:routes.demo_result(booking["id"],self.admin)
        rid=result()["run_id"]
        with patch.object(worker,"stamp",return_value=booking["start"].isoformat()):
            self.assertTrue(worker.record_candidate(rid,1,51))
        self.assertFalse(result()["people"][0]["recorded"])
        with patch.object(routes.tt,"now_kolkata",return_value=booking["start"]):
            for s in result()["sessions"]:routes.tt.conduct_dated_session(s["id"],self.admin)
        reviews=[x for x in routes.cp.reviews(self.admin) if x["student_id"]==1]
        self.assertEqual(len(reviews),2)
        for i,case in enumerate(reviews):
            routes.cp.resolve(case["id"],routes.cp.Resolution(status="present",reason="Synthetic test review"),self.admin)
            self.assertEqual(result()["people"][0]["recorded"],i==1)
        database.initialize()
        self.assertFalse(worker.record_candidate(rid,1,51))
        p=result()["people"][0]
        self.assertTrue(p["recorded"])
        rows=attendance_routes.attendance_report(self.admin,report_type="detail")["rows"]
        self.assertEqual({r["subject_name"] for r in rows if r["roll_number"]==p["roll"] and r["attendance_status"]=="present"},
            {"Python Programming","Database Management Systems"})

    def test_catalogue_presets_and_repeated_setup(self):
        self.assertFalse(practice.install())
        d=routes.catalogue(self.admin)
        self.assertEqual([d["stats"][key] for key in ("Classes","Students","Lecturers","Subjects")],[4,40,16,26])
        self.assertEqual(len(d["weekly"]),120)
        with database.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM checkpoint_rules WHERE enabled=0").fetchone()[0],60)
            self.assertEqual(db.execute("SELECT count(*) FROM attendance_records").fetchone()[0],0)
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
            for key in ["class_id","lecturer_user_id","classroom_id"]:
                self.assertFalse(db.execute(f"""SELECT 1 FROM timetable_entries t JOIN timetable_entries u
                    ON u.id>t.id AND u.{key}=t.{key} AND t.day_of_week=u.day_of_week AND t.is_active AND u.is_active
                    AND t.start_time<u.end_time AND t.end_time>u.start_time""").fetchone())

    def test_scope_booking_and_overlap(self):
        lecturer={"role":"lecturer","id":self.courses[0]["teacher"]}
        other={"role":"lecturer","id":self.courses[-1]["teacher"]}
        with patch.object(routes,"now_kolkata",return_value=self.now):
            with self.assertRaises(HTTPException):routes.schedule(self.request,other)
            self.assertEqual(routes.preview(self.request,lecturer)["students"],10)
            routes.schedule(self.request,lecturer)
            with self.assertRaises(HTTPException) as conflict:routes.schedule(self.request,self.admin)
            self.assertEqual(conflict.exception.status_code,409)
        with patch.dict(os.environ,ATTENDANCE_DEMO_MODE="false"):
            with self.assertRaises(HTTPException):routes.require_practice()

    def test_no_enrolment_or_camera_no_booking(self):
        with patch.object(routes.cp,"usable_profiles",return_value=set()),patch.object(routes.cp,"camera_test") as device:
            with self.assertRaises(HTTPException):routes.start_demo(routes.Demo(),self.admin)
            device.assert_not_called()
        with patch.object(routes.cp,"usable_profiles",return_value={1}),patch.object(routes.cp,"camera_test",return_value={"ok":False,"detail":"Not available"}):
            with self.assertRaises(HTTPException):routes.start_demo(routes.Demo(),self.admin)
        with database.connection() as db:self.assertFalse(db.execute("SELECT 1 FROM checkpoint_rules WHERE enabled").fetchone())

    def test_automatic_lesson_button_books_next_in_period_window(self):
        with patch.dict(os.environ,{"CHECKPOINT_AUTO_FINALIZE":"true"}),patch.object(routes,"now_kolkata",return_value=self.now),patch.object(routes.cp,"usable_profiles",return_value={1}),patch.object(routes.cp,"camera_test",return_value={"ok":True}):
            booking=routes.start_demo(routes.Demo(next_lesson=True),self.admin)
            self.assertEqual(len(booking["subjects"]),1)
            self.assertGreaterEqual(booking["start"],self.now+timedelta(seconds=30))
            worker.plan(booking["start"])
        result=routes.demo_result(booking["id"],self.admin)
        self.assertTrue(result["automatic"])
        self.assertEqual(len(result["sessions"]),1)

    def test_live_demo_countdown_mapping_and_stop(self):
        with patch.object(routes,"now_kolkata",return_value=self.now),patch.object(routes.cp,"usable_profiles",return_value={1}),patch.object(routes.cp,"camera_test",return_value={"ok":True}):
            result=routes.start_demo(routes.Demo(),self.admin)
            self.assertEqual(result["start"],self.now+timedelta(seconds=30))
            worker.plan(self.now+timedelta(seconds=29))
            self.assertEqual(routes.demo_result(result["id"],self.admin)["state"],"scheduled")
            worker.plan(result["start"])
            detail=routes.demo_result(result["id"],self.admin)
            self.assertEqual(len(detail["sessions"]),2)
            self.assertTrue(worker.record_candidate(detail["run_id"],1,52))
            self.assertFalse(worker.record_candidate(detail["run_id"],1,52))
            routes.stop_demo(result["id"],self.admin)
            self.assertEqual(routes.demo_result(result["id"],self.admin)["state"],"cancelled")
            with database.connection() as db:self.assertFalse(db.execute("SELECT 1 FROM attendance_records").fetchone())

    def test_period_presets_follow_the_week_and_filtered_exports(self):
        with patch.object(routes,"now_kolkata",return_value=self.now):
            req=self.request.model_copy(update={"pair":0,"dates":[self.now.date(),self.now.date()+timedelta(days=1)]})
            bookings=routes.schedule(req,self.admin)
        with database.connection() as db:
            subjects=[{r[0] for r in db.execute("SELECT subject_id FROM checkpoint_mappings WHERE rule_id=?",(b["id"],))} for b in bookings]
        self.assertNotEqual(*subjects)
        for mode in ("low","pending","weekly","cancelled"):
            result=attendance_routes.attendance_report(self.admin,report_type=mode)
            export=attendance_routes.export_report(self.admin,format="csv",report_type=mode)
            self.assertEqual(len(export.body.splitlines()),result["count"]+1)
        rows=[dict(student_id=1,roll_number="T1",full_name="Test",class_name="CSE",class_id=1,subject_id=1,
            subject_code="S",subject_name="Subject",warning_threshold=75,session_id=1,attendance_status="absent")]
        self.assertEqual(len(attendance_routes._group_report(rows,"low")),1)
        self.assertEqual(attendance_routes._group_report(rows,"pending"),[])

    def test_student_standard_enrolment_and_weekly(self):
        row=self.courses[0]
        body=admin_routes.StudentIn(full_name="Test student",roll_number="TEST-501",department_id=row["department_id"],
            class_id=row["class_id"],standard=True,phone="0000000000")
        created=admin_routes.create_student(body,self.admin)
        with database.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM subject_enrollments WHERE student_id=?",(created["id"],)).fetchone()[0],8)
            self.assertFalse(db.execute("SELECT 1 FROM face_profiles").fetchone())
        data=[dict(started_at="2026-12-22",session_id=i,student_id=1,attendance_status=s) for i,s in enumerate(["present"]*8+["absent"]*2+["pending"]*2)]
        weekly=attendance_routes._group_report(data,"weekly")[0]
        self.assertEqual((weekly["percentage"],weekly["pending"]),(80,2))
