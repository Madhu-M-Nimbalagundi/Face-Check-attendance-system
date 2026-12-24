"""Route/service integration tests using isolated SQLite and synthetic users."""

import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.cookies import SimpleCookie
from pathlib import Path
from unittest.mock import patch

from cryptography.fernet import Fernet
from fastapi import HTTPException, Response
from starlette.requests import Request

from app import admin_routes, attendance_routes, auth_routes, database, lecturer_routes, performance_routes, timetable_routes
from app.admin_routes import (AssignmentIn, ClassIn, DepartmentIn, LecturerIn, StudentIn, SubjectIn,
    StudentAttendanceCorrectionIn)
from app.attendance_routes import RecordIn, SessionIn
from app.auth_routes import LoginBody, ResetBody
from app.security import get_current_user, hash_password, require_roles
from app.timeutil import now_kolkata
from app.timetable_routes import TimetableIn, CancelScheduledSessionIn


def request_with_cookie(token: str | None = None) -> Request:
    headers=[(b"host",b"localhost:8000"),(b"origin",b"http://localhost:8000")]
    if token:headers.append((b"cookie",f"fcas_session={token}".encode()))
    return Request({"type":"http","asgi":{"version":"3.0"},"http_version":"1.1","method":"POST","scheme":"http","path":"/api/auth/login","raw_path":b"/api/auth/login","query_string":b"","headers":headers,"server":("localhost",8000),"client":("127.0.0.1",50000)})


class PlatformRouteTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();root=Path(self.temp.name)
        self.patches=[patch.object(database,"DATA_DIR",root),patch.object(database,"DB_PATH",root/"academic.sqlite3"),patch.dict(os.environ,{"FACE_ENCRYPTION_KEY":Fernet.generate_key().decode(),"SESSION_COOKIE_SECURE":"false"})]
        for item in self.patches:item.start()
        database.initialize()
        created=now_kolkata().isoformat(timespec="seconds")
        with database.connection() as db:
            self.admin_id=db.execute("INSERT INTO users(email,password_hash,role,created_at) VALUES(?,?,?,?)",("admin@example.invalid",hash_password("Admin-Password-123!"),"admin",created)).lastrowid
        self.admin={"id":self.admin_id,"email":"admin@example.invalid","role":"admin","password_change_required":False,"session_hash":"admin-test"}

    def tearDown(self):
        for item in reversed(self.patches):item.stop()
        self.temp.cleanup()

    def test_face_capture_rejects_low_resolution_dark_and_blurry_frames(self):
        import numpy as np
        from app.recognition import RecognitionError,crop_faces
        with self.assertRaisesRegex(RecognitionError,"320×240"):
            crop_faces(np.zeros((239,320,3),dtype=np.uint8))
        with patch("app.recognition.cv2.CascadeClassifier") as cascade:
            cascade.return_value.empty.return_value=False
            cascade.return_value.detectMultiScale.return_value=[(20,20,100,100)]
            with self.assertRaisesRegex(RecognitionError,"too dark"):
                crop_faces(np.zeros((240,320,3),dtype=np.uint8))
            with self.assertRaisesRegex(RecognitionError,"too blurry"):
                crop_faces(np.full((240,320,3),100,dtype=np.uint8))

    def test_face_enrollment_requires_consent_identity_and_key_and_survives_matcher_rebuild(self):
        import base64
        import cv2
        import numpy as np
        from app.recognition import FaceMatcher
        from app.attendance_routes import FaceEnrollment

        dept=admin_routes.create_department(DepartmentIn(code="BIO",name="Synthetic Department"),self.admin)["id"]
        class_id=admin_routes.create_class(ClassIn(code="BIO-1",name="Synthetic Class",department_id=dept,semester=1,academic_year="2026-27"),self.admin)["id"]
        student_id=admin_routes.create_student(StudentIn(roll_number="SYN-001",full_name="Morgan Sample",department_id=dept,class_id=class_id),self.admin)["id"]
        ok,encoded=cv2.imencode(".jpg",np.full((240,320,3),120,dtype=np.uint8));self.assertTrue(ok)
        data_url="data:image/jpeg;base64,"+base64.b64encode(encoded.tobytes()).decode()
        face=np.random.default_rng(4).integers(30,220,(160,160),dtype=np.uint8)
        old_matcher=attendance_routes.matcher
        try:
            with patch("app.attendance_routes.crop_faces",side_effect=lambda _,**kwargs: [face + np.uint8(0)]):
                for body in (FaceEnrollment(images=[data_url]*3,consent_confirmed=False,identity_confirmed=True),
                             FaceEnrollment(images=[data_url]*3,consent_confirmed=True,identity_confirmed=False)):
                    with self.assertRaises(HTTPException) as refused:
                        attendance_routes.enroll_face(student_id,body,self.admin)
                    self.assertEqual(refused.exception.status_code,422)
                for key in ("", "not-a-fernet-key"):
                    with patch.dict(os.environ,{"FACE_ENCRYPTION_KEY":key}):
                        with self.assertRaises(HTTPException) as unavailable:
                            samples=[face,np.roll(face,1,axis=0),np.roll(face,1,axis=1)]
                            with patch("app.attendance_routes.crop_faces",side_effect=[[x] for x in samples]):
                                attendance_routes.enroll_face(student_id,FaceEnrollment(images=[data_url]*3,consent_confirmed=True,identity_confirmed=True),self.admin)
                        self.assertEqual(unavailable.exception.status_code,503)
            from app.attendance_routes import EnrollmentPreview
            with patch("app.attendance_routes.crop_faces",return_value=[face]):
                preview=attendance_routes.enrollment_preview(student_id,EnrollmentPreview(image=data_url,previous=[data_url]),self.admin)
                self.assertFalse(preview["valid"])
            with patch("app.attendance_routes.crop_faces",side_effect=[[face],[np.roll(face,1,axis=0)]]):
                preview=attendance_routes.enrollment_preview(student_id,EnrollmentPreview(image=data_url,previous=[data_url]),self.admin)
                self.assertTrue(preview["valid"])
            with self.assertRaises(HTTPException):
                attendance_routes.enrollment_preview(student_id,EnrollmentPreview(image=data_url),{"id":2,"role":"lecturer"})
            samples=[face,np.roll(face,1,axis=0),np.roll(face,1,axis=1)]
            with patch("app.attendance_routes.crop_faces",side_effect=[[x] for x in samples]):
                attendance_routes.enroll_face(student_id,FaceEnrollment(images=[data_url]*3,consent_confirmed=True,identity_confirmed=True),self.admin)

            from app import crypto
            with database.connection() as db:
                stored=db.execute("SELECT encrypted_image FROM face_profiles WHERE student_id=?",(student_id,)).fetchone()["encrypted_image"]
            plaintext=crypto.decrypt_data(stored)
            self.assertTrue(plaintext.startswith(b"LBPHM1"))
            self.assertNotIn(b"\xff\xd8",stored)
            restarted=FaceMatcher()
            self.assertEqual(restarted.rebuild(),1)
            self.assertEqual(restarted.identify(face)[0],student_id)
            with database.connection() as db:
                event=db.execute("SELECT 1 FROM audit_logs WHERE action='enroll_face' AND entity_id=?",(str(student_id),)).fetchone()
            self.assertIsNotNone(event)
            with database.connection() as db:
                db.execute("UPDATE students SET is_active=0 WHERE id=?",(student_id,))
            with self.assertRaises(HTTPException) as denial:
                attendance_routes.delete_face(student_id,{"role":"lecturer"})
            self.assertEqual(denial.exception.status_code,403)
            attendance_routes.delete_face(student_id,self.admin)
            self.assertEqual(restarted.rebuild(),0)
        finally:
            attendance_routes.set_matcher(old_matcher)

    def test_static_exposure_variations_and_expired_match(self):
        import numpy as np
        from app.recognition import FaceMatcher, template_from_face, face_from_template
        face=np.random.default_rng(12).integers(10,110,(160,160),dtype=np.uint8)
        self.assertFalse(attendance_routes.distinct_views([face,face+20,face*2]))
        matcher=FaceMatcher()
        matcher.templates={1:[face_from_template(template_from_face(face))]}
        self.assertEqual(matcher.identify(face)[0],1)
        matcher.expires={1:"2000-01-01"}
        self.assertFalse(matcher.usable_ids())
        self.assertIsNone(matcher.identify(face)[0])

    def test_duplicate_face_enrollment_preserves_existing_profiles_and_serializes_requests(self):
        import numpy as np
        from app.attendance_routes import FaceEnrollment
        dept=admin_routes.create_department(DepartmentIn(code="DUP",name="Duplicate Test"),self.admin)["id"]
        class_id=admin_routes.create_class(ClassIn(code="DUP-1",name="Synthetic Class",department_id=dept,semester=1,academic_year="2026-27"),self.admin)["id"]
        ids=[]
        for i in range(4):
            ids.append(admin_routes.create_student(StudentIn(roll_number=f"DUP-{i}",full_name=f"Synthetic Student {i}",department_id=dept,class_id=class_id),self.admin)["id"])
        other=admin_routes.create_department(DepartmentIn(code="ALT",name="Other department"),self.admin)["id"]
        section=admin_routes.create_class(ClassIn(code="ALT-1",name="Other class",department_id=other,semester=1,academic_year="2026-27"),self.admin)["id"]
        with database.connection() as db:
            db.execute("UPDATE students SET class_id=?,department_id=? WHERE id=?",(section,other,ids[1]))
        face=np.random.default_rng(44).integers(30,220,(160,160),dtype=np.uint8)
        samples={"a":face,"b":np.roll(face,1,axis=0),"c":np.roll(face,1,axis=1),
                 "d":np.roll(face,2,axis=0),"e":np.roll(face,2,axis=1),"f":np.roll(face,3,axis=0)}
        distinct=np.tile(np.arange(160,dtype=np.uint8),(160,1))
        samples.update({"g":distinct,"h":np.roll(distinct,8,1),"i":np.roll(distinct,16,1)})
        body=FaceEnrollment(images=["a","b","c"],consent_confirmed=True,identity_confirmed=True)
        similar=FaceEnrollment(images=["d","e","f"],consent_confirmed=True,identity_confirmed=True)
        old_matcher=attendance_routes.matcher
        attendance_routes.set_matcher(None)
        def enroll(student,request):
            try:
                attendance_routes.enroll_face(student,request,self.admin)
                return 201
            except HTTPException as exc:return exc.status_code
        try:
            with patch("app.attendance_routes.decode_image",side_effect=lambda key:samples[key]),patch("app.attendance_routes.crop_faces",side_effect=lambda image,**kwargs:[image]):
                with ThreadPoolExecutor(max_workers=2) as pool:
                    outcomes=list(pool.map(lambda sid:enroll(sid,body),ids[:2]))
                self.assertEqual(sorted(outcomes),[201,409])
                winner=ids[outcomes.index(201)]
                with database.connection() as db:
                    original=db.execute("SELECT encrypted_image FROM face_profiles WHERE student_id=?",(winner,)).fetchone()[0]
                self.assertEqual(enroll(winner,body),409)
                self.assertEqual(enroll(ids[2],similar),409)
                mixed=FaceEnrollment(images=["a","g","b"],consent_confirmed=True,identity_confirmed=True)
                self.assertEqual(enroll(ids[3],mixed),422)
                failed=FaceEnrollment(images=["a","a","a"],consent_confirmed=True,identity_confirmed=True,replace=True,reason="Update consented capture")
                self.assertEqual(enroll(winner,failed),422)
                with self.assertRaises(HTTPException) as repeated:
                    attendance_routes.enrollment_preview(winner,attendance_routes.EnrollmentPreview(image="a"),self.admin)
                self.assertEqual(repeated.exception.status_code,409)
                with database.connection() as db:
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM face_profiles").fetchone()[0],1)
                    self.assertEqual(db.execute("SELECT encrypted_image FROM face_profiles WHERE student_id=?",(winner,)).fetchone()[0],original)
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM audit_logs WHERE action='enroll_face'").fetchone()[0],1)
                different=FaceEnrollment(images=["g","h","i"],consent_confirmed=True,identity_confirmed=True)
                self.assertEqual(enroll(ids[3],different),201)
                with database.connection() as db:
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM face_profiles").fetchone()[0],2)
                replacement=FaceEnrollment(images=["d","e","f"],consent_confirmed=True,identity_confirmed=True,replace=True,reason="Update consented capture")
                with patch("app.attendance_routes.duplicate_severity",return_value="uncertain"):
                    self.assertEqual(enroll(winner,replacement),409)
                with database.connection() as db:
                    self.assertEqual(db.execute("SELECT encrypted_image FROM face_profiles WHERE student_id=?",(winner,)).fetchone()[0],original)
                self.assertEqual(enroll(winner,replacement),201)
                with database.connection() as db:
                    self.assertNotEqual(db.execute("SELECT encrypted_image FROM face_profiles WHERE student_id=?",(winner,)).fetchone()[0],original)
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM audit_logs WHERE action='replace_face'").fetchone()[0],1)
                    self.assertGreaterEqual(db.execute("SELECT COUNT(*) FROM audit_logs WHERE action='duplicate_face_blocked'").fetchone()[0],2)
        finally:attendance_routes.set_matcher(old_matcher)

    def test_uncertain_enrollment_review_and_existing_conflict_quarantine(self):
        import numpy as np
        from app import crypto
        from app.recognition import FaceMatcher
        from app.attendance_routes import FaceEnrollment,IdentityDecision
        dept=admin_routes.create_department(DepartmentIn(code="IDR",name="Identity Review"),self.admin)["id"]
        cls=admin_routes.create_class(ClassIn(code="IDR-1",name="Synthetic Class",department_id=dept,semester=1,academic_year="2026-27"),self.admin)["id"]
        dept2=admin_routes.create_department(DepartmentIn(code="ID2",name="Second Department"),self.admin)["id"]
        cls2=admin_routes.create_class(ClassIn(code="IDR-2",name="Other Class",department_id=dept2,semester=1,academic_year="2026-27"),self.admin)["id"]
        first=admin_routes.create_student(StudentIn(roll_number="IDR-1",full_name="Synthetic One",department_id=dept,class_id=cls),self.admin)["id"]
        second=admin_routes.create_student(StudentIn(roll_number="IDR-2",full_name="Synthetic Two",department_id=dept2,class_id=cls2),self.admin)["id"]
        face=np.random.default_rng(42).integers(30,220,(160,160),dtype=np.uint8)
        samples={"a":face,"b":np.roll(face,1,0),"c":np.roll(face,1,1)}
        body=FaceEnrollment(images=list(samples),consent_confirmed=True,identity_confirmed=True)
        old_matcher=attendance_routes.matcher
        attendance_routes.set_matcher(None)
        try:
            with patch("app.attendance_routes.decode_image",side_effect=lambda key:samples[key]),patch("app.attendance_routes.crop_faces",side_effect=lambda image,**kwargs:[image]):
                attendance_routes.enroll_face(first,body,self.admin)
                with self.assertRaises(HTTPException) as strong:
                    attendance_routes.enroll_face(second,body,self.admin)
                self.assertEqual(strong.exception.status_code,409)
                with patch("app.attendance_routes.duplicate_severity",return_value="uncertain"):
                    with self.assertRaises(HTTPException):
                        attendance_routes.enroll_face(second,body,self.admin)
                    review=attendance_routes.identity_reviews(self.admin)[0]
                    self.assertEqual(review["state"],"pending")
                    with self.assertRaises(HTTPException):
                        attendance_routes.resolve_identity(review["id"],IdentityDecision(distinct_confirmed=True,reason="Identity verified in person"),{"id":99,"role":"lecturer"})
                    attendance_routes.resolve_identity(review["id"],IdentityDecision(distinct_confirmed=True,reason="Synthetic distinct identity review"),self.admin)
                    attendance_routes.enroll_face(second,body,self.admin)
                # The actual stored templates are identical in this fixture.
                # Independent recognition rejects the ambiguous ranking despite approval.
                matcher=FaceMatcher();matcher.rebuild()
                self.assertIsNone(matcher.identify(face)[0])
                with database.connection(immediate=True) as db:
                    db.execute("DELETE FROM face_identity_reviews WHERE kind='existing'")
                matcher.rebuild()
                self.assertEqual(matcher.blocked,{first,second})
                self.assertFalse(matcher.ready)
                self.assertIsNone(matcher.identify(face,allowed_ids={first})[0])
        finally:attendance_routes.set_matcher(old_matcher)

    def test_authentication_sessions_rate_limits_and_password_reset(self):
        response=Response()
        result=auth_routes.login(LoginBody(email="admin@example.invalid",password="Admin-Password-123!",remember=True),request_with_cookie(),response)
        self.assertEqual(result["role"],"admin")
        self.assertIn("HttpOnly",response.headers["set-cookie"])
        cookie=SimpleCookie();cookie.load(response.headers["set-cookie"]);token=cookie["fcas_session"].value
        user=get_current_user(request_with_cookie(token));self.assertEqual(user["id"],self.admin_id)
        with ThreadPoolExecutor(max_workers=8) as pool:
            concurrent=list(pool.map(lambda _:get_current_user(request_with_cookie(token)),range(24)))
        self.assertEqual(len(concurrent),24)
        self.assertTrue(all(item["id"]==self.admin_id for item in concurrent))
        with self.assertRaises(HTTPException) as denied:require_roles("lecturer")(user)
        self.assertEqual(denied.exception.status_code,403)
        for _ in range(5):
            with self.assertRaises(HTTPException) as failed:
                auth_routes.login(LoginBody(email="admin@example.invalid",password="incorrect"),request_with_cookie(),Response())
            self.assertEqual(failed.exception.status_code,401)
        with self.assertRaises(HTTPException) as limited:
            auth_routes.login(LoginBody(email="admin@example.invalid",password="Admin-Password-123!"),request_with_cookie(),Response())
        self.assertEqual(limited.exception.status_code,429)
        token_result=admin_routes.issue_reset_token(self.admin_id,self.admin)
        reset_result=auth_routes.reset_password(ResetBody(token=token_result["token"],new_password="Reset-Admin-Password-123!"))
        self.assertTrue(reset_result["ok"])
        with self.assertRaises(HTTPException) as expired:
            auth_routes.reset_password(ResetBody(token=token_result["token"],new_password="Second-Reset-Password-123!"))
        self.assertEqual(expired.exception.status_code,400)
        with self.assertRaises(HTTPException):get_current_user(request_with_cookie(token))

    def test_academic_scope_attendance_calculations_and_exports(self):
        department_id=admin_routes.create_department(DepartmentIn(code="CSE",name="Computing"),self.admin)["id"]
        class_id=admin_routes.create_class(ClassIn(code="CSE-1A",name="Year One A",department_id=department_id,semester=1,academic_year="2026-27"),self.admin)["id"]
        subject_id=admin_routes.create_subject(SubjectIn(subject_code="CSE101",name="Foundations",department_id=department_id,semester=1,warning_threshold=75),self.admin)["id"]
        other_subject=admin_routes.create_subject(SubjectIn(subject_code="CSE102",name="Other Course",department_id=department_id,semester=1),self.admin)["id"]
        student_ids=[]
        for roll,name in [("S-001","Alex Sample"),("S-002","Bailey Example")]:
            student_id=admin_routes.create_student(StudentIn(roll_number=roll,full_name=name,department_id=department_id,class_id=class_id),self.admin)["id"]
            student_ids.append(student_id)
            admin_routes.enroll_student(student_id,admin_routes.EnrollmentIn(subject_id=subject_id,enrolled_from="2026-01-01"),self.admin)
        lecturer_result=admin_routes.create_lecturer(LecturerIn(email="lecturer@example.invalid",full_name="Kavya Rao",staff_code="T-001"),self.admin)
        lecturer_id=lecturer_result["user_id"]
        admin_routes.assign_subject(lecturer_id,AssignmentIn(subject_id=subject_id,class_id=class_id),self.admin)
        lecturer={"id":lecturer_id,"email":lecturer_result["email"],"role":"lecturer","password_change_required":False,"session_hash":"lecturer-test"}
        with self.assertRaises(HTTPException) as out_of_scope:
            lecturer_routes.subject_attendance(other_subject,class_id,lecturer)
        self.assertEqual(out_of_scope.exception.status_code,404)
        with self.assertRaises(HTTPException) as admin_forbidden:
            require_roles("admin")(lecturer)
        self.assertEqual(admin_forbidden.exception.status_code,403)

        current=now_kolkata();today=current.date()
        entry=timetable_routes.create_timetable_entry(TimetableIn(subject_id=subject_id,class_id=class_id,lecturer_user_id=lecturer_id,classroom="Room 1",day_of_week=current.weekday(),start_time="09:00",end_time="10:00",effective_from=today),self.admin)
        with database.connection() as db:
            scheduled_row=db.execute("SELECT * FROM class_sessions WHERE timetable_entry_id=? AND session_date=?",(entry["id"],today.isoformat())).fetchone()
            self.assertIsNotNone(scheduled_row)
            self.assertEqual(scheduled_row["session_status"],"scheduled")
        self.assertEqual(timetable_routes.admin_timetable(today,self.admin)[0]["schedule_status"],"scheduled")
        with patch("app.timetable_routes.now_kolkata",return_value=current):
            session=timetable_routes.conduct_scheduled_class(entry["id"],lecturer)
        self.assertEqual(session["class_session_id"],scheduled_row["id"])
        with database.connection() as db:
            conducted=db.execute("SELECT * FROM class_sessions WHERE id=?",(scheduled_row["id"],)).fetchone()
            self.assertEqual(conducted["session_status"],"conducted")
            self.assertEqual(conducted["attendance_status"],"pending")
        with self.assertRaises(HTTPException) as duplicate:
            with patch("app.timetable_routes.now_kolkata",return_value=current):timetable_routes.conduct_scheduled_class(entry["id"],lecturer)
        self.assertEqual(duplicate.exception.status_code,409)
        with self.assertRaises(HTTPException) as ad_hoc:
            attendance_routes.create_session(SessionIn(subject_id=subject_id,class_id=class_id),lecturer)
        self.assertEqual(ad_hoc.exception.status_code,409)
        detail=attendance_routes.session_detail(session["id"],lecturer)
        self.assertEqual([s["status"] for s in detail["students"]],["pending","pending"])
        import base64,cv2,numpy as np
        ok,encoded=cv2.imencode(".jpg",np.full((240,320,3),127,dtype=np.uint8));self.assertTrue(ok)
        data_url="data:image/jpeg;base64,"+base64.b64encode(encoded.tobytes()).decode()
        class FixedMatcher:
            ready=True
            def identify(self,_face,**kwargs):return student_ids[0],12.5
        old_matcher=attendance_routes.matcher
        attendance_routes.set_matcher(FixedMatcher())
        try:
            with patch("app.attendance_routes.crop_faces",return_value=[np.zeros((160,160),dtype=np.uint8)]):
                preview=attendance_routes.recognize(session["id"],attendance_routes.RecognitionIn(image=data_url),lecturer)
                self.assertTrue(preview["matches"][0]["recognized"])
                with patch("app.attendance_routes.crop_faces",return_value=[]):
                    no_face=attendance_routes.recognize(session["id"],attendance_routes.RecognitionIn(image=data_url),lecturer)
                    self.assertEqual(no_face["message"],"No face detected.")
                with patch("app.attendance_routes.crop_faces",return_value=[np.zeros((160,160),dtype=np.uint8)]*2):
                    multiple=attendance_routes.recognize(session["id"],attendance_routes.RecognitionIn(image=data_url),lecturer)
                    self.assertIn("exactly one",multiple["message"])
                class UnknownMatcher:
                    ready=True
                    def identify(self,_face,**kwargs):return None,80.0
                attendance_routes.set_matcher(UnknownMatcher())
                unknown=attendance_routes.recognize(session["id"],attendance_routes.RecognitionIn(image=data_url),lecturer)
                self.assertFalse(unknown["matches"][0]["recognized"])
                self.assertEqual(unknown["matches"][0]["distance"],80.0)
                self.assertIn("Unknown face",unknown["message"])
                class OutOfClassMatcher:
                    ready=True
                    def identify(self,_face,**kwargs):return 999999,12.5
                attendance_routes.set_matcher(OutOfClassMatcher())
                out_of_class=attendance_routes.recognize(session["id"],attendance_routes.RecognitionIn(image=data_url),lecturer)
                self.assertFalse(out_of_class["matches"][0]["recognized"])
                self.assertIn("not enrolled",out_of_class["message"])
                attendance_routes.set_matcher(FixedMatcher())
                from app.recognition import RecognitionError
                with patch("app.attendance_routes.crop_faces",side_effect=RecognitionError("Face capture is too blurry.")):
                    with self.assertRaises(HTTPException) as poor:
                        attendance_routes.recognize(session["id"],attendance_routes.RecognitionIn(image=data_url),lecturer)
                    self.assertEqual(poor.exception.status_code,422)
                with database.connection() as db:
                    self.assertEqual(db.execute("SELECT status FROM attendance_records WHERE session_id=? AND student_id=?",(session["id"],student_ids[0])).fetchone()["status"],"pending")
                result=attendance_routes.confirm_recognition(session["id"],attendance_routes.RecognitionConfirmIn(image=data_url,student_id=student_ids[0]),lecturer)
                self.assertTrue(result["ok"])
                with self.assertRaises(HTTPException) as duplicate_face:
                    attendance_routes.confirm_recognition(session["id"],attendance_routes.RecognitionConfirmIn(image=data_url,student_id=student_ids[0]),lecturer)
                self.assertEqual(duplicate_face.exception.status_code,409)
        finally:attendance_routes.set_matcher(old_matcher)
        attendance_routes.correct_attendance(session["id"],student_ids[0],RecordIn(status="present",reason="Verified attendance"),lecturer)
        attendance_routes.correct_attendance(session["id"],student_ids[1],RecordIn(status="absent",reason="Verified absence"),lecturer)
        summary=lecturer_routes.subject_attendance(subject_id,class_id,lecturer)
        self.assertEqual(summary[0]["percentage"],100.0)
        self.assertEqual(summary[0]["sessions_conducted"],1)
        self.assertEqual(summary[0]["missed"],0)
        self.assertEqual(summary[1]["percentage"],0.0)
        self.assertEqual(summary[1]["missed"],1)
        attendance_routes.correct_attendance(session["id"],student_ids[0],RecordIn(status="present",reason="Verified attendance"),lecturer)
        summary_after=lecturer_routes.subject_attendance(subject_id,class_id,lecturer)
        self.assertEqual(summary_after[0]["percentage"],100.0)
        self.assertEqual(summary_after[1]["percentage"],0.0)
        cancelled_entry=timetable_routes.create_timetable_entry(TimetableIn(subject_id=subject_id,class_id=class_id,lecturer_user_id=lecturer_id,classroom="Room 1",day_of_week=current.weekday(),start_time="11:00",end_time="12:00",effective_from=today),self.admin)
        with patch("app.timetable_routes.now_kolkata",return_value=current):cancelled=timetable_routes.conduct_scheduled_class(cancelled_entry["id"],lecturer)
        timetable_routes.cancel_scheduled_session(cancelled["class_session_id"],CancelScheduledSessionIn(reason="Class cancelled"),self.admin)
        with database.connection() as db:
            self.assertEqual(db.execute("SELECT session_status FROM class_sessions WHERE attendance_session_id=?",(cancelled["id"],)).fetchone()["session_status"],"cancelled")
        reasoned_entry=timetable_routes.create_timetable_entry(TimetableIn(subject_id=subject_id,class_id=class_id,lecturer_user_id=lecturer_id,classroom="Room 1",day_of_week=current.weekday(),start_time="13:00",end_time="14:00",effective_from=today),self.admin)
        with database.connection() as db:
            reasoned_session=db.execute("SELECT id FROM class_sessions WHERE timetable_entry_id=? AND session_date=?",(reasoned_entry["id"],today.isoformat())).fetchone()["id"]
        cancelled_result=timetable_routes.cancel_scheduled_session(reasoned_session,CancelScheduledSessionIn(reason="Room unavailable"),self.admin)
        self.assertEqual(cancelled_result["session_status"],"cancelled")
        with database.connection() as db:
            reasoned=db.execute("SELECT session_status,cancellation_reason FROM class_sessions WHERE id=?",(reasoned_session,)).fetchone()
            self.assertEqual((reasoned["session_status"],reasoned["cancellation_reason"]),("cancelled","Room unavailable"))
        report=attendance_routes._report_rows(lecturer,None,None,None,None,None)
        self.assertEqual(len(report),2)
        grouped=attendance_routes.attendance_report(lecturer,report_type="student")
        self.assertEqual(len(grouped["rows"]),2)
        self.assertEqual(grouped["rows"][0]["classes_conducted"],1)
        self.assertEqual(sum(x["attended"] for x in grouped["rows"]),1)
        subject_report=attendance_routes.attendance_report(lecturer,semester=1,academic_year="2026-27",report_type="subject")
        lecturer_report=attendance_routes.attendance_report(lecturer,report_type="lecturer")
        self.assertEqual(subject_report["rows"][0]["classes_conducted"],1)
        self.assertEqual(lecturer_report["rows"][0]["percentage"],50.0)
        notices=timetable_routes.attendance_notifications(self.admin)
        self.assertGreaterEqual(notices["pending_count"],1)
        self.assertGreaterEqual(notices["low_attendance_count"],1)
        for kind,mime in [("csv","text/csv"),("xlsx","spreadsheetml"),("pdf","application/pdf")]:
            exported=attendance_routes.export_report(lecturer,kind)
            self.assertIn(mime,exported.headers["content-type"])
        summary_export=attendance_routes.export_report(lecturer,"xlsx",semester=1,academic_year="2026-27",report_type="subject")
        self.assertIn("spreadsheetml",summary_export.headers["content-type"])
        with database.connection() as db:
            self.assertGreaterEqual(db.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0],8)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM attendance_records WHERE session_id=?",(session["id"],)).fetchone()[0],2)
        self.assertEqual(timetable_routes.submit_attendance(session["id"],lecturer)["ok"],True)

    def test_admin_student_overview_filters_history_exports_and_reasoned_corrections(self):
        from datetime import date
        from app import crypto
        department_id=admin_routes.create_department(DepartmentIn(code="MAT",name="Mathematics"),self.admin)["id"]
        class_id=admin_routes.create_class(ClassIn(code="MAT-1A",name="Semester One A",department_id=department_id,semester=1,academic_year="2026-27"),self.admin)["id"]
        math_id=admin_routes.create_subject(SubjectIn(subject_code="MAT101",name="Mathematics",department_id=department_id,semester=1,warning_threshold=75),self.admin)["id"]
        physics_id=admin_routes.create_subject(SubjectIn(subject_code="PHY101",name="Physics",department_id=department_id,semester=1,warning_threshold=75),self.admin)["id"]
        student_id=admin_routes.create_student(StudentIn(roll_number="MAT-001",full_name="Alex Sample",department_id=department_id,class_id=class_id),self.admin)["id"]
        for subject_id in (math_id,physics_id):
            admin_routes.enroll_student(student_id,admin_routes.EnrollmentIn(subject_id=subject_id,enrolled_from="2026-01-01"),self.admin)
        now=now_kolkata().isoformat(timespec="seconds")
        sessions=[]
        with database.connection() as db:
            for subject_id,day,status in [(math_id,"2026-01-02","present"),(math_id,"2026-01-03","absent"),(math_id,"2026-01-04","late"),(physics_id,"2026-01-03","present"),(physics_id,"2026-01-05","absent")]:
                session_id=db.execute("INSERT INTO attendance_sessions(subject_id,class_id,started_at,status,created_by,created_at) VALUES(?,?,?,'conducted',?,?)",(subject_id,class_id,f"{day}T09:00:00+05:30",self.admin_id,now)).lastrowid
                db.execute("INSERT INTO attendance_records(session_id,student_id,status,method,checked_at,marked_by,updated_at) VALUES(?,?,?,'manual',?,?,?)",(session_id,student_id,status,f"{day}T09:10:00+05:30" if status in ("present","late") else None,self.admin_id,now))
                sessions.append((subject_id,session_id,status))

        overview=admin_routes.student_attendance_overview(student_id,1,"2026-27",None,None,self.admin)
        self.assertEqual(overview["student"]["total_subjects"],2)
        self.assertEqual(overview["student"]["classes_conducted"],5)
        self.assertEqual(overview["student"]["classes_attended"],3)
        self.assertEqual(overview["student"]["classes_missed"],2)
        self.assertEqual(overview["student"]["attendance_percentage"],60.0)
        self.assertEqual([row["classes_held"] for row in overview["subjects"]],[3,2])
        self.assertEqual([row["attended"] for row in overview["subjects"]],[2,1])
        self.assertEqual([row["absent"] for row in overview["subjects"]],[1,1])
        self.assertEqual(len(overview["warnings"]),2)
        lecturer={"id":self.admin_id,"email":"lecturer@example.invalid","role":"lecturer","password_change_required":False,"session_hash":"lecturer-test"}
        with self.assertRaises(HTTPException) as admin_scope:
            require_roles("admin")(lecturer)
        self.assertEqual(admin_scope.exception.status_code,403)

        filtered=admin_routes.student_attendance_overview(student_id,1,"2026-27",date(2026,1,3),date(2026,1,4),self.admin)
        self.assertEqual(filtered["student"]["classes_conducted"],3)
        self.assertEqual(filtered["student"]["classes_attended"],2)
        self.assertEqual(admin_routes.student_attendance_overview(student_id,2,None,None,None,self.admin)["student"]["total_subjects"],0)
        history=admin_routes.student_subject_attendance_history(student_id,math_id,1,"2026-27",None,None,self.admin)
        self.assertEqual(len(history),3)
        self.assertEqual(history[0]["checked_at"],"2026-01-04T09:10:00+05:30")

        with self.assertRaises(HTTPException):
            admin_routes.correct_student_attendance(student_id,StudentAttendanceCorrectionIn(session_id=sessions[1][1],status="present",reason="   "),self.admin)
        corrected=admin_routes.correct_student_attendance(student_id,StudentAttendanceCorrectionIn(session_id=sessions[1][1],status="present",reason="Verified against signed register"),self.admin)
        self.assertTrue(corrected["ok"])
        updated=admin_routes.student_attendance_overview(student_id,1,"2026-27",None,None,self.admin)
        self.assertEqual(updated["subjects"][0]["percentage"],100.0)
        with database.connection() as db:
            audit=db.execute("SELECT details_json FROM audit_logs WHERE action='admin_correct_attendance' ORDER BY id DESC LIMIT 1").fetchone()
            self.assertIn("Verified against signed register",audit["details_json"])

        for export_format,mime in [("xlsx","spreadsheetml"),("pdf","application/pdf")]:
            exported=admin_routes.export_student_attendance(student_id,export_format,1,"2026-27",None,None,self.admin)
            self.assertIn(mime,exported.headers["content-type"])
            self.assertGreater(len(exported.body),100)
            if export_format=="xlsx":
                from io import BytesIO
                from openpyxl import load_workbook
                workbook=load_workbook(BytesIO(exported.body),read_only=True)
                self.assertEqual(workbook.sheetnames,["Overview","Session history"])
        with patch.dict(os.environ,{"FACE_ENCRYPTION_KEY":Fernet.generate_key().decode()}):
            import numpy as np
            from app.recognition import face_from_template,template_from_face
            template=template_from_face(np.random.default_rng(7).integers(20,230,(160,160),dtype=np.uint8))
            encrypted=crypto.encrypt_data(template)
            self.assertNotIn(b"\xff\xd8",encrypted)
            self.assertEqual(face_from_template(crypto.decrypt_data(encrypted)).size,8*8*256)
            with database.connection() as db:
                db.execute("INSERT INTO face_profiles(student_id,encrypted_image,consent_at) VALUES(?,?,?)",(student_id,encrypted,now))
            matcher=__import__('app.recognition',fromlist=['FaceMatcher']).FaceMatcher()
            self.assertEqual(matcher.rebuild(),1)
            self.assertTrue(matcher.ready)

    def test_lecturer_performance_filters_permissions_and_export(self):
        from datetime import date, timedelta
        fixed=now_kolkata().replace(hour=12,minute=0,second=0,microsecond=0)
        today=fixed.date(); yesterday=today-timedelta(days=1)
        dept=admin_routes.create_department(DepartmentIn(code="ENG",name="Engineering"),self.admin)["id"]
        class_id=admin_routes.create_class(ClassIn(code="ENG-1",name="Engineering One",department_id=dept,semester=1,academic_year="2026-27"),self.admin)["id"]
        subject=admin_routes.create_subject(SubjectIn(subject_code="ENG101",name="Systems",department_id=dept,semester=1),self.admin)["id"]
        lecturer_id=admin_routes.create_lecturer(LecturerIn(email="eng@example.invalid",full_name="Casey Sample",staff_code="E-01"),self.admin)["user_id"]
        other_lecturer_id=admin_routes.create_lecturer(LecturerIn(email="other@example.invalid",full_name="Jordan Sample",staff_code="E-02"),self.admin)["user_id"]
        admin_routes.assign_subject(lecturer_id,AssignmentIn(subject_id=subject,class_id=class_id),self.admin)
        lecturer={"id":lecturer_id,"email":"eng@example.invalid","role":"lecturer","password_change_required":False,"session_hash":"lecturer-test"}
        with database.connection() as db:
            now=fixed.isoformat(timespec="seconds")
            timetable_id=db.execute("INSERT INTO timetable_entries(subject_id,class_id,lecturer_user_id,classroom,day_of_week,start_time,end_time,effective_from,effective_until,created_by,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (subject,class_id,lecturer_id,"Synthetic Room",today.weekday(),"09:00","10:00",today.isoformat(),today.isoformat(),self.admin_id,now)).lastrowid
            for day,status,submitted in [(today,"conducted",None),(yesterday,"conducted",now),(yesterday-timedelta(days=1),"cancelled",None)]:
                db.execute("INSERT INTO attendance_sessions(subject_id,class_id,started_at,attendance_submitted_at,timetable_entry_id,lecturer_user_id,status,created_by,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                    (subject,class_id,f"{day.isoformat()}T09:00:00+05:30",submitted,timetable_id if day==today else None,lecturer_id,status,lecturer_id,now))
            # One active recurring Monday schedule occurrence has no session, so it is
            # reported as scheduled and is never included in conducted totals.
            db.execute("INSERT INTO timetable_entries(subject_id,class_id,lecturer_user_id,classroom,day_of_week,start_time,end_time,effective_from,effective_until,created_by,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (subject,class_id,lecturer_id,"Synthetic Room",today.weekday(),"14:00","15:00",today.isoformat(),today.isoformat(),self.admin_id,now))
        with patch("app.performance_routes.now_kolkata",return_value=fixed):
            report=performance_routes.admin_performance("today",None,None,None,None,self.admin)
            self.assertEqual(len(report["lecturers"]),2)
            self.assertEqual(report["lecturers"][0]["conducted"],1)
            self.assertEqual(report["lecturers"][0]["scheduled"],1)
            self.assertEqual(report["lecturers"][0]["attendance_pending"],1)
            with database.connection() as db:
                daily=[dict(row) for row in db.execute("SELECT session_date,session_status,attendance_status,attendance_session_id FROM class_sessions WHERE lecturer_user_id=? AND session_date=? ORDER BY scheduled_start_time",(lecturer_id,today.isoformat())).fetchall()]
            self.assertEqual([x["session_status"] for x in daily],["conducted","scheduled"])
            self.assertEqual(daily[0]["attendance_status"],"pending")
            self.assertIsNotNone(daily[0]["attendance_session_id"])
            self.assertIsNone(daily[1]["attendance_session_id"])
            custom=performance_routes.admin_performance("custom",today,today,1,"2026-27",self.admin)
            self.assertEqual(custom["lecturers"][0]["conducted"],1)
            self.assertEqual(custom["filters"]["from_date"],today.isoformat())
            detail=performance_routes.lecturer_activity(lecturer_id,"month",None,None,None,None,self.admin)
            self.assertEqual(detail["lecturers"][0]["conducted"],2)
            self.assertEqual(detail["lecturers"][0]["cancelled"],1)
            self.assertEqual(detail["lecturers"][0]["attendance_submitted"],1)
            own=performance_routes.own_performance("today",None,None,None,None,lecturer)
            self.assertEqual([x["lecturer_id"] for x in own["lecturers"]],[lecturer_id])
            with patch("app.lecturer_routes.now_kolkata",return_value=fixed):
                dashboard=lecturer_routes.dashboard(lecturer)
            self.assertEqual(dashboard["sessions_conducted"],2)
            self.assertEqual(dashboard["sessions_today"],1)
            self.assertEqual(dashboard["sessions_this_week"],2 if today.weekday()>0 else 1)
            self.assertEqual(dashboard["sessions_this_month"],2)
            self.assertEqual(dashboard["pending_attendance_submissions"],1)
            self.assertEqual(dashboard["attendance_submissions_completed"],1)
            self.assertEqual(len(dashboard["upcoming_classes"]),1)
            with self.assertRaises(HTTPException) as admin_only:
                require_roles("admin")(lecturer)
            self.assertEqual(admin_only.exception.status_code,403)
            with self.assertRaises(HTTPException) as lecturer_only:
                require_roles("lecturer")(self.admin)
            self.assertEqual(lecturer_only.exception.status_code,403)
            exported=performance_routes.export_admin("xlsx","month",None,None,None,None,self.admin)
            self.assertIn("spreadsheetml",exported.headers["content-type"])
            with self.assertRaises(HTTPException) as invalid:
                performance_routes.admin_performance("custom",today,None,None,None,self.admin)
            self.assertEqual(invalid.exception.status_code,422)


if __name__=="__main__":unittest.main()
