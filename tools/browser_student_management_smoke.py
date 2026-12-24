"""Isolated laptop Edge smoke for demo cohort and student management."""
import os
import secrets
import socket
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch
from cryptography.fernet import Fernet
from playwright.sync_api import sync_playwright


def main():
    root = Path.cwd()
    temporary = root / ".local-temp"
    temporary.mkdir(exist_ok=True)
    (root / "test-results").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=temporary) as tmp:
        os.environ.update(ATTENDANCE_DATA_DIR=tmp,FACE_CHECK_LAPTOP="1",ATTENDANCE_DEMO_MODE="true",
            CHECKPOINT_CAMERA_ENABLED="false",CHECKPOINT_AUTO_FINALIZE="false",SESSION_COOKIE_SECURE="false",
            FACE_ENCRYPTION_KEY=Fernet.generate_key().decode())
        from app import database, college_fixture, practice, interview_demo, main as service
        from app.security import hash_password
        from app.timeutil import now_kolkata
        from app import checkpoint_worker as worker
        import uvicorn
        database.initialize()
        password=secrets.token_urlsafe(24)
        stamp=now_kolkata().isoformat()
        with database.connection(immediate=True) as db:
            db.execute("INSERT INTO users(email,password_hash,role,created_at) VALUES(?,?,'admin',?)",
                       ("student-admin@example.invalid",hash_password(password),stamp))
        college_fixture.install()
        practice.install()
        seeded=interview_demo.seed()
        with database.connection(immediate=True) as db:
            db.execute("UPDATE users SET password_hash=?,password_change_required=0 WHERE email='faculty01@example.invalid'",(hash_password(password),))
            classes=[dict(r) for r in db.execute("SELECT * FROM classes WHERE department_id=? ORDER BY semester",(seeded["department_id"],))]
            sample=dict(db.execute("SELECT * FROM students WHERE class_id=? ORDER BY id LIMIT 1",(classes[0]["id"],)).fetchone())
        with socket.socket() as sock:
            sock.bind(("127.0.0.1",0));port=sock.getsockname()[1]
        url=f"http://127.0.0.1:{port}"
        server=uvicorn.Server(uvicorn.Config(service.app,host="127.0.0.1",port=port,log_level="warning"))
        thread=threading.Thread(target=server.run,daemon=True)
        with patch.object(worker.CheckpointWorker,"start"),patch.object(worker.CheckpointWorker,"close"):
            thread.start()
            try:
                for _ in range(100):
                    if server.started:break
                    time.sleep(.1)
                assert server.started
                with sync_playwright() as pw:
                    edge=Path(os.environ.get("EDGE_EXECUTABLE",r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"))
                    browser=pw.chromium.launch(executable_path=str(edge),headless=True,
                      args=["--disable-background-networking","--disable-component-update","--no-first-run"])
                    def login(email):
                        ctx=browser.new_context(viewport={"width":1440,"height":900})
                        ctx.route("**/*",lambda route:route.continue_() if route.request.url.startswith(url+"/") else route.abort())
                        page=ctx.new_page();page.set_default_timeout(10000)
                        page.goto(url)
                        page.locator('#loginForm input[name=email]').fill(email)
                        page.locator('#loginForm input[name=password]').fill(password)
                        page.locator('#loginForm button[type=submit]').click()
                        page.locator('#workspace:not(.hidden)').wait_for()
                        return ctx,page
                    ctx,page=login("student-admin@example.invalid")
                    errors=[]
                    page.on("pageerror",lambda e:errors.append(str(e)))
                    def students():
                        page.locator('#sideNav [data-page=Students]').click()
                        page.locator('#viewInterviewDemo').wait_for()
                        page.locator('#viewInterviewDemo').click()
                    students()
                    assert page.locator('#studentRows tbody tr').count()==8
                    page.screenshot(path=str(root/'test-results/interview-students-synthetic.png'))
                    page.locator('[data-open-student-profile="'+str(sample["id"])+'"]').click()
                    page.locator('#overallAttendanceGraph').wait_for()
                    assert page.locator('#subjectAttendanceGraph').count()==1
                    page.locator('#attendanceGraphs').scroll_into_view_if_needed()
                    page.screenshot(path=str(root/'test-results/interview-graphs-synthetic.png'))
                    before=ctx.request.get(url+f"/api/admin/students/{sample['id']}/attendance-overview").json()["student"]
                    students()
                    page.locator('#studentClass').select_option(str(classes[1]["id"]))
                    page.locator('#enrollSemesterStudent').click()
                    page.locator('#semesterEnroll').wait_for()
                    group=f"{seeded['department_id']}|2|{classes[1]['academic_year']}"
                    page.locator('#semesterEnroll select[name=group]').select_option(group)
                    page.locator('#semesterEnroll select[name=class_id]').select_option(str(classes[1]["id"]))
                    assert page.locator('#semesterSubjects input:checked').count()==3
                    page.locator('#semesterEnroll input[name=name]').fill("Fictional Arjun Test")
                    page.locator('#semesterEnroll input[name=roll_number]').fill("INT-DEMO-BROWSER-01")
                    page.locator('#semesterEnroll button[type=submit]').click()
                    page.locator('#semesterEnroll').wait_for(state="hidden")
                    with database.connection() as db:
                        newcomer=db.execute("SELECT id FROM students WHERE roll_number='INT-DEMO-BROWSER-01'").fetchone()[0]
                    students()
                    page.locator(f'[data-archive-student="{newcomer}"]').click()
                    page.locator('#archiveStudentForm input[name=roll_number]').fill("WRONG")
                    page.locator('#archiveStudentForm textarea[name=reason]').fill("Isolated archive test")
                    page.locator('#archiveStudentForm button').click()
                    page.locator('#archiveError').filter(has_text="exact roll number").wait_for()
                    page.locator('#archiveStudentForm input[name=roll_number]').fill("INT-DEMO-BROWSER-01")
                    page.locator('#archiveStudentForm button').click()
                    page.locator('#archiveStudentForm').wait_for(state="hidden")
                    students()
                    page.locator('#studentActive').select_option('inactive')
                    restore=page.locator(f'[data-reactivate-student="{newcomer}"]')
                    restore.wait_for()
                    page.once('dialog',lambda d:d.accept())
                    restore.click()
                    page.locator('#toast').filter(has_text="restored").wait_for()
                    students()
                    page.locator('#sideNav [data-page="Semester Management"]').click()
                    page.locator('#promotionForm').wait_for()
                    assert page.locator('#modalLayer').is_hidden()
                    assert page.locator('#promotionForm select[name=group]').input_value()==""
                    assert page.locator('#promotionForm select[name=target]').input_value()==""
                    assert page.locator('#enrollSemesterStudent').is_visible()
                    page.locator('#promotionForm select[name=group]').select_option(f"{seeded['department_id']}|1|{classes[0]['academic_year']}")
                    page.locator('#promotionForm select[name=target]').select_option(str(classes[1]["id"]))
                    page.locator('#previewPromotion').click()
                    page.locator('#commitPromotion').wait_for()
                    assert page.locator('#promotionPreview table').nth(1).locator('tbody tr').count()==6
                    page.screenshot(path=str(root/'test-results/promotion-preview-synthetic.png'))
                    page.set_viewport_size({"width":390,"height":844})
                    assert page.locator('#pageContent').evaluate("el=>el.scrollWidth<=el.clientWidth+2")
                    page.locator('#promotionPreview').scroll_into_view_if_needed()
                    page.screenshot(path=str(root/'test-results/promotion-mobile-synthetic.png'))
                    page.locator('#commitPromotion textarea[name=reason]').fill("Isolated browser semester promotion")
                    page.locator('#commitPromotion input[name=confirmation]').fill("PROMOTE")
                    page.locator('#commitPromotion button').click()
                    page.locator('#commitPromotion').wait_for(state="hidden")
                    after=ctx.request.get(url+f"/api/admin/students/{sample['id']}/attendance-overview").json()["student"]
                    assert after["class_semester"]==2 and after["attendance_percentage"]==before["attendance_percentage"] and after["classes_conducted"]==15
                    with database.connection() as db:
                        assert db.execute("SELECT count(*) FROM students WHERE class_id=? AND is_active=1",(classes[0]["id"],)).fetchone()[0]==0
                        assert db.execute("SELECT count(*) FROM students WHERE class_id=? AND is_active=1",(classes[1]["id"],)).fetchone()[0]==9
                    assert not errors,errors
                    ctx.close()
                    ctx,page=login("faculty01@example.invalid")
                    assert not page.locator('#sideNav [data-page=Students]').count()
                    assert not page.locator('#sideNav [data-page="Semester Management"]').count()
                    assert ctx.request.get(url+"/api/admin/student-management/catalogue").status==403
                    ctx.close();browser.close()
                    print("PASS isolated laptop Edge: eight demo students, graphs, semester enrollment, archive confirmation, restore, promotion preview and commit, history, mobile and lecturer denial.")
            finally:
                server.should_exit=True
                thread.join(10)


if __name__=="__main__":main()
