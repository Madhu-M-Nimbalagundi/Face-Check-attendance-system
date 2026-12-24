"""Local-only browser smoke test with an isolated synthetic database.

Run from the project root with: python -B -m tools.browser_smoke
Requires requirements-dev.txt and an existing Microsoft Edge installation.
"""
import contextlib
import io
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

def main():
    laptop="--laptop" in sys.argv
    os.environ["FACE_CHECK_LAPTOP"]="1" if laptop else "0"
    root=Path.cwd().resolve()
    temporary=root/".local-temp"
    temporary.mkdir(exist_ok=True)
    output=root/"test-results"
    output.mkdir(exist_ok=True)
    edge=Path(os.environ.get("EDGE_EXECUTABLE",r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"))
    if not edge.is_file():raise SystemExit("Set EDGE_EXECUTABLE to the installed Edge executable.")
    with tempfile.TemporaryDirectory(dir=temporary) as folder:
        os.environ["ATTENDANCE_DATA_DIR"]=folder
        os.environ["CHECKPOINT_CAMERA_ENABLED"]="false"
        os.environ["ATTENDANCE_DEMO_MODE"]="true"
        os.environ["CHECKPOINT_AUTO_ACCEPT"]="false"
        os.environ["CHECKPOINT_AUTO_FINALIZE"]="false"
        os.environ["SESSION_COOKIE_SECURE"]="false"
        from cryptography.fernet import Fernet
        os.environ["FACE_ENCRYPTION_KEY"]=Fernet.generate_key().decode()
        from app import database, cli, timetable_routes
        from app.security import hash_password
        from app.timeutil import now_kolkata
        database.initialize()
        password=secrets.token_urlsafe(24)
        now=now_kolkata()
        with database.connection(immediate=True) as db:
            admin_id=db.execute("INSERT INTO users(email,password_hash,role,created_at) VALUES(?,?,'admin',?)",
                ("admin@example.invalid",hash_password(password),now.isoformat())).lastrowid
        with contextlib.redirect_stdout(io.StringIO()):cli.seed_demo()
        with database.connection(immediate=True) as db:
            db.execute("UPDATE users SET password_hash=?,password_change_required=0 WHERE role='lecturer'",(hash_password(password),))
            db.execute("INSERT INTO cameras VALUES(0,'Practice camera',1)")
            db.execute("UPDATE classrooms SET camera_index=0 WHERE name='CSE 101'")
            assignment=db.execute("SELECT * FROM lecturer_subject_assignments ORDER BY id LIMIT 1").fetchone()
        if laptop:
            from app import practice
            practice.install()
        else:timetable_routes.create_timetable_entry(timetable_routes.TimetableIn(
          subject_id=assignment["subject_id"],class_id=assignment["class_id"],
          lecturer_user_id=assignment["lecturer_user_id"],classroom="Synthetic Lab",
          day_of_week=now.weekday(),start_time="09:00",end_time="10:00",
          effective_from=now.date(),effective_until=now.date()),{"id":admin_id,"role":"admin"})
        with socket.socket() as sock:
            sock.bind(("127.0.0.1",0));port=sock.getsockname()[1]
        url=f"http://127.0.0.1:{port}"
        env=os.environ.copy()
        env["PYTHONDONTWRITEBYTECODE"]="1"
        env["TEMP"]=str(temporary);env["TMP"]=str(temporary)
        with open(os.devnull,"w") as log:
            server=subprocess.Popen([sys.executable,"-B","-m","uvicorn","app.main:app","--host","127.0.0.1","--port",str(port)],
              env=env,stdout=log,stderr=log,cwd=root)
            try:
                for _ in range(100):
                    if server.poll() is not None:raise RuntimeError("Local server exited during startup.")
                    try:
                        with urllib.request.urlopen(url+"/api/health",timeout=1):break
                    except OSError:time.sleep(.2)
                else:raise RuntimeError("Local server did not start.")
                from playwright.sync_api import sync_playwright
                failures=[]
                with sync_playwright() as playwright:
                    browser=playwright.chromium.launch(executable_path=str(edge),headless=True,
                      args=["--disable-background-networking","--disable-component-update","--no-first-run"])
                    def context(width,height):
                        ctx=browser.new_context(viewport={"width":width,"height":height})
                        ctx.route("**/*",lambda route:route.continue_() if route.request.url.startswith(url+"/") else route.abort())
                        page=ctx.new_page()
                        page.set_default_timeout(6500)
                        page.on("pageerror",lambda error:failures.append("JS: "+str(error)))
                        page.on("console",lambda msg:failures.append("Console: "+msg.text) if msg.type=="error" and "401" not in msg.text and not (laptop and "409" in msg.text) else None)
                        page.on("response",lambda res:failures.append(f"HTTP {res.status}: {res.url.split('?')[0]}")
                          if res.status>=400 and not (laptop and res.status==409 and "/practice/start" in res.url) and not (res.status==401 and "/api/auth/me" in res.url) else None)
                        return ctx,page
                    def login(page,email):
                        page.goto(url)
                        page.locator('#loginForm input[name="email"]').fill(email)
                        page.locator('#loginForm input[name="password"]').fill(password)
                        page.locator('#loginForm button[type="submit"]').click()
                        page.locator("#workspace:not(.hidden)").wait_for()
                    def visit(page,name,mobile=False):
                        if mobile:page.locator("#mobileMenu").click()
                        page.locator('[data-page="'+name+'"]').first.click()
                        page.locator("#pageTitle").get_by_text(name,exact=True).wait_for()
                        page.locator("#pageContent .loading").wait_for(state="hidden")
                        if page.locator("#pageContent .notice.error").count():
                            raise AssertionError(name+" displayed an error: "+page.locator("#pageContent .notice.error").first.inner_text()[:140])
                    ctx,page=context(1440,900)
                    login(page,"admin@example.invalid")
                    if laptop:
                        page.locator('#startInterview').wait_for()
                        page.screenshot(path=str(output/"laptop-dashboard.png"))
                        page.locator('#startInterview').click()
                        page.locator('#demoMessage').filter(has_text="launcher").wait_for()
                        page.locator('#quickBook').click()
                        assert page.locator('#simpleBooking select[name=code] option').count()==4
                        page.locator('#simpleBooking select[name=code]').select_option("CSE")
                        for i in range(2):page.locator('#quickSubjects input').nth(i).check()
                        target=now.date()+__import__("datetime").timedelta(days=7-now.weekday())
                        page.locator('#simpleBooking input[name=date]').fill(target.isoformat())
                        page.locator('#simpleBooking input[name=start]').fill("09:15")
                        page.locator('#compactSummary').filter(has_text="10 eligible").wait_for()
                        page.locator('#simpleBooking button[type=submit]').click()
                        page.locator('#newRule').wait_for()
                        with database.connection() as db:
                            booking_id=db.execute("SELECT rule_id FROM practice_rules WHERE kind='booking' ORDER BY rule_id DESC LIMIT 1").fetchone()[0]
                            expected={str(r[0]) for r in db.execute("SELECT subject_id FROM checkpoint_mappings WHERE rule_id=?",(booking_id,))}
                        assert len(expected)==2
                        edit=page.locator('[data-reschedule="'+str(booking_id)+'"]')
                        edit.wait_for()
                        edit.click()
                        page.locator('#simpleBooking').wait_for()
                        page.locator('#quickSubjects input:checked').nth(1).wait_for(timeout=8000)
                        restored=set(page.locator('#quickSubjects input:checked').evaluate_all("nodes=>nodes.map(n=>n.value)"))
                        assert restored==expected,(restored,expected)
                        page.locator('#simpleBooking input[name=start]').fill("09:25")
                        page.locator('#simpleBooking button[type=submit]').click()
                        page.locator('#simpleBooking').wait_for(state='hidden')
                        with database.connection() as db:
                            assert db.execute("SELECT enabled FROM checkpoint_rules WHERE id=?",(booking_id,)).fetchone()[0]==0
                            updated=db.execute("SELECT rule_id FROM practice_rules WHERE kind='booking' ORDER BY rule_id DESC LIMIT 1").fetchone()[0]
                            assert {str(r[0]) for r in db.execute("SELECT subject_id FROM checkpoint_mappings WHERE rule_id=?",(updated,))}==expected
                        visit(page,"Timetable")
                        page.locator('#weekGrid tbody tr').first.wait_for()
                        assert page.locator('#weekGrid tbody tr').count()==30
                        assert page.locator('#weekGrid th[scope=col]').count()==4
                        page.screenshot(path=str(output/'laptop-timetable-table.png'))
                        visit(page,"Students")
                        page.locator('[data-action=new-student]').first.click()
                        page.locator('#quickStudent input[name=full_name]').fill('Meera Joshi')
                        page.locator('#quickStudent input[name=roll_number]').fill('TEST-502')
                        page.locator('#quickStudent button.primary').click()
                        page.locator('#consent').wait_for()
                        page.locator('#modalLayer [data-action=close-modal]').first.click()
                        visit(page,'Lecturers')
                        page.locator('#lecturerForm details').first.locator('summary').click()
                        page.locator('#lecturerForm input[name=teach]').first.check()
                        for field,value in [('full_name','Neha Bhat'),('staff_code','EXTRA01'),('email','staff99@example.invalid')]:
                            page.locator('#lecturerForm input[name='+field+']').fill(value)
                        page.locator('#lecturerForm button').click()
                        page.locator('#modalTitle').filter(has_text='Temporary').wait_for()
                        page.locator('#modalLayer [data-action=close-modal]').first.click()
                        for name in ['Camera Management','Reports','Attendance','Review queue','Live attendance']:
                            visit(page,name)
                        ctx.close()
                        ctx,page=context(390,844)
                        login(page,"faculty01@example.invalid")
                        page.locator('#quickBook').wait_for()
                        assert not page.locator('#startInterview').count()
                        page.locator('#quickBook').click()
                        assert page.locator('#simpleBooking select[name=code] option').count()==1
                        assert page.locator('#simpleBooking').evaluate("el=>el.scrollWidth<=el.clientWidth+2")
                        page.screenshot(path=str(output/"laptop-scheduling-mobile.png"))
                        page.locator('#quickSubjects input').first.check()
                        page.locator('#simpleBooking input[name=date]').fill(target.isoformat())
                        page.locator('#simpleBooking input[name=start]').fill("10:15")
                        page.locator('#simpleBooking button[type=submit]').click()
                        page.locator('#newRule').wait_for()
                        with database.connection() as db:
                            assert db.execute("SELECT COUNT(*) FROM checkpoint_rules WHERE enabled").fetchone()[0]==2
                            assert db.execute("SELECT count(*) FROM practice_rules WHERE kind='booking'").fetchone()[0]==3
                        ctx.close()
                        browser.close()
                        if failures:raise AssertionError(failures[:8])
                        print("PASS laptop UI, safe disabled service, simplified registration, teaching assignment, 30-period grid, editing, mobile lecturer scheduling and isolation")
                        return
                    page.locator("#pageContent .stats-grid").first.wait_for()
                    page.screenshot(path=str(output/"admin-desktop.png"))
                    for name in ["Students","Lecturers","Academics","Timetable","Holidays","Class sessions","Attendance","Reports","Academic reports","Security & audit","Classrooms","Checkpoints","Camera diagnostics","Face identity review","Review queue","Account settings"]:
                        visit(page,name)
                    visit(page,"Camera Management")
                    page.locator("#addType").click()
                    page.locator("#configForm input[name=label]").fill("Practical Session")
                    page.locator("#configForm button").click()
                    page.locator("#configForm").wait_for(state="hidden",timeout=5000)
                    page.get_by_text("Practical Session",exact=True).wait_for(timeout=5000)
                    visit(page,"Classrooms")
                    page.locator("#newRoom").click()
                    for key,value in {"code":"R201","name":"Room 201","building":"Science block","floor":"2","capacity":"60"}.items():
                        page.locator("#roomForm input[name="+key+"]").fill(value)
                    page.locator("#roomForm select[name=camera]").select_option("")
                    page.locator("#roomForm button").click()
                    page.locator("#roomForm").wait_for(state="hidden",timeout=5000)
                    page.get_by_text("Room 201",exact=True).wait_for(timeout=5000)
                    visit(page,"Students")
                    def begin_enrollment():
                        page.locator("[data-face-student]").first.click()
                        page.locator("#consent").check()
                        page.locator("#identity").check()
                        page.locator("#beginCapture").click()
                    # Isolated browser errors and a blank canvas stream exercise cleanup only.
                    for error,expected in [("NotAllowedError","permission was denied"),("NotFoundError","No camera was found")]:
                        page.evaluate("""name=>{navigator.mediaDevices.getUserMedia=async()=>{throw new DOMException("test",name)}}""",error)
                        with page.expect_response("**/camera/release"):
                            begin_enrollment()
                        assert expected in page.locator("#toast").inner_text()
                    page.evaluate("""()=>{navigator.mediaDevices.getUserMedia=async()=>{
                        const c=document.createElement('canvas');c.width=640;c.height=480;
                        c.getContext('2d').fillRect(0,0,640,480);
                        return window.testStream=c.captureStream(5);
                    }}""")
                    for mode in ("cancel","timeout"):
                        if mode=="timeout":
                            with page.expect_response("**/face/preview",timeout=8000):
                                begin_enrollment()
                        else:
                            begin_enrollment()
                        page.locator("#captureStatus").wait_for()
                        with page.expect_response("**/camera/release",timeout=7000):
                            if mode=="cancel":
                                page.locator("#cancelCapture").click()
                            else:
                                page.evaluate("()=>{window.oldNow=Date.now; Date.now=()=>oldNow()+61000}")
                                page.locator("#restartCapture").wait_for(timeout=6000)
                                page.evaluate("()=>{Date.now=window.oldNow}")
                                page.locator("#modalBody [data-action=close-modal]").click()
                        assert page.evaluate("()=>testStream.getTracks().every(t=>t.readyState==='ended')")
                    print("PASS: simulated camera denial, missing device, cancellation and timeout cleanup.")
                    page.reload()
                    page.locator("#sideNav [data-page='Camera diagnostics']").wait_for(timeout=5000)
                    visit(page,"Camera diagnostics")
                    page.locator("#cameraHealth").get_by_text("Stored templates:",exact=False).wait_for()
                    assert page.locator("#scheduleCameraTest").is_disabled()
                    page.locator("#testMapping input").first.check()
                    page.locator("#eligibility").get_by_text("0 usable faces",exact=False).wait_for(timeout=5000)
                    assert page.locator("#startLive").is_disabled()
                    assert page.locator("#scheduleCameraTest").is_disabled()
                    visit(page,"Checkpoints")
                    page.locator("#newRule").click()
                    page.locator("#ruleForm select[name=type_id]").select_option(label="Practical Session")
                    assert page.locator('#ruleForm input[name=name]').is_hidden()
                    page.locator('#roomSearch').fill('201')
                    assert page.locator('#ruleForm select[name=classroom]').input_value()=='Room 201'
                    page.locator('#assignRoom').click()
                    page.locator('#linkCamera').click()
                    page.locator('#cpCamera').filter(has_text="Practice camera").wait_for()
                    page.locator('#saveDraft').click()
                    page.locator('#resumeDraft').click()
                    assert page.locator('#ruleForm select[name=classroom]').input_value()=='Room 201'
                    assert page.locator('#ruleForm select[name=type_id] option:checked').inner_text()=='Practical Session'
                    assert page.locator('#cpCamera').inner_text()=='Practice camera'
                    page.locator('#roomSearch').fill('')
                    page.locator('#ruleForm select[name=duration]').select_option('custom')
                    page.locator('#ruleForm input[name=minutes]').fill('7')
                    page.locator('#ruleForm select[name=repeat]').select_option("five")
                    assert page.locator('#cpUntil').is_visible()
                    page.locator('#ruleForm select[name=repeat]').select_option("once")
                    page.locator('#cpDept').select_option(label="Computer Science and Engineering")
                    page.locator('#ruleForm input[name="day"]').fill((now.date()+__import__("datetime").timedelta(days=1)).isoformat())
                    page.locator('#ruleForm input[name="local_time"]').fill("17:15")
                    page.locator('#ruleForm select[name="classroom"]').select_option("CSE 101")
                    page.locator('#ruleForm input[name="mapping"]').first.check()
                    page.locator('#ruleForm input[name="mapping"]').nth(1).check()
                    page.locator('#addLectures summary').click()
                    for n,(start,end) in enumerate([("17:15","17:45"),("17:45","18:15")]):
                        page.locator('[data-bound=start]').nth(n).fill(start)
                        page.locator('[data-bound=end]').nth(n).fill(end)
                    page.locator('#cpInfo').get_by_text("CSE102",exact=False).first.wait_for(timeout=5000)
                    page.locator('#ruleForm button[type=submit]').click()
                    page.locator('#confirmRule').click(timeout=5000)
                    page.locator("#modalLayer").wait_for(state="hidden",timeout=5000)
                    page.get_by_text("Practical Session",exact=False).first.wait_for(timeout=5000)
                    visit(page,"Live attendance")
                    visit(page,"Class sessions")
                    page.on("dialog",lambda dialog:dialog.accept())
                    page.locator("[data-conduct-session]").first.click()
                    page.locator(".decision-form").first.wait_for()
                    form=page.locator(".decision-form").first
                    credited_student=int(form.get_attribute("data-student-id"))
                    form.locator("select").select_option("present")
                    form.locator('input[name="reason"]').fill("Synthetic browser test")
                    form.locator("button").click()
                    page.locator(".decision-form").first.wait_for()
                    for fmt,magic in [("pdf",b"%PDF"),("xlsx",b"PK"),("csv",b"")]:
                        response=ctx.request.get(url+"/api/reports/attendance/export?report_type=student&format="+fmt)
                        assert response.ok and response.body().startswith(magic) and len(response.body())>50
                    print("PASS: authenticated PDF, Excel and CSV attendance downloads.")
                    visit(page,"Students")
                    page.locator('[data-open-student-profile="'+str(credited_student)+'"]').click()
                    page.locator('#overallAttendanceGraph').wait_for()
                    page.locator('#subjectAttendanceGraph').wait_for()
                    assert page.locator('#overallAttendanceGraph').get_attribute("aria-label")=="Overall attendance 100%"
                    assert page.locator('#attendanceGraphs th[scope=row]').count()>=5
                    assert page.locator('#subjectAttendanceGraph').evaluate("el=>el.getContext('2d').getImageData(0,0,el.width,el.height).data.some((x,i)=>i%4!==3&&x<120)")
                    page.locator("#attendanceGraphs").scroll_into_view_if_needed()
                    page.screenshot(path=str(output/"student-attendance-graphs-desktop.png"))
                    page.set_viewport_size({"width":390,"height":844})
                    assert page.locator('#attendanceGraphs').evaluate("el=>el.scrollWidth<=el.clientWidth+2")
                    page.locator('#subjectAttendanceGraph').scroll_into_view_if_needed()
                    page.screenshot(path=str(output/"student-attendance-graphs-mobile.png"))
                    other=page.locator('#graphStudent option').evaluate_all("(options,id)=>options.find(o=>o.value!==String(id)).value",credited_student)
                    page.locator('#graphStudent').select_option(other)
                    page.locator('#attendanceGraphs').get_by_text("No finalized attendance",exact=True).wait_for()
                    assert not page.locator('#overallAttendanceGraph').count()
                    print("PASS: student selection, actual overall and subject 3D graphs, accessible data, mobile and empty state.")
                    ctx.close()
                    ctx,page=context(390,844)
                    login(page,"faculty01@example.invalid")
                    page.locator("#pageContent .stats-grid").first.wait_for()
                    if not laptop:
                        assert ctx.request.get(url+"/api/admin/students/1/attendance-overview").status==403
                    page.screenshot(path=str(output/"lecturer-mobile.png"))
                    for name in ["My subjects","My timetable","Class sessions","Attendance","Reports","Review queue","Account settings","Camera readiness","Live attendance","Checkpoints"]:
                        visit(page,name,True)
                    page.locator("#newRule").click()
                    assert page.locator("#cpDept option").count()==1
                    assert page.locator("#ruleForm").evaluate("el=>el.scrollWidth<=el.clientWidth+2")
                    assert page.locator("#assignRoom").is_hidden()
                    assert page.locator("#tryCamera").is_hidden()
                    page.locator("#ruleForm select[name=type_id]").select_option(label="Custom Checkpoint")
                    page.locator('#ruleForm input[name="name"]').fill("Lecturer window")
                    page.locator('#ruleForm input[name="day"]').fill((now.date()+__import__("datetime").timedelta(days=2)).isoformat())
                    page.locator('#ruleForm input[name="local_time"]').fill("18:15")
                    page.locator('#ruleForm select[name="classroom"]').select_option("CSE 101")
                    page.locator('#ruleForm input[name="mapping"]').first.check()
                    page.locator('#practiceOptions summary').click()
                    page.locator('#ruleForm input[name="missing"]').check()
                    page.locator('#ruleForm button[type=submit]').click()
                    page.locator('#confirmRule').click(timeout=5000)
                    page.locator("#modalLayer").wait_for(state="hidden",timeout=5000)
                    page.get_by_text("Lecturer window",exact=False).first.wait_for(timeout=5000)
                    with database.connection() as db:
                        assert db.execute("SELECT count(*) FROM checkpoint_mappings WHERE timetable_entry_id IS NOT NULL").fetchone()[0]==3
                    page.locator("[data-reschedule]").last.click()
                    page.locator('#ruleForm input[name="local_time"]').fill("18:35")
                    page.locator('#ruleForm button[type=submit]').click()
                    page.locator('#confirmRule').click(timeout=5000)
                    page.locator("#modalLayer").wait_for(state="hidden",timeout=5000)
                    page.locator("#disableSeries").click()
                    page.locator("#batch input").first.check()
                    page.once("dialog",lambda dialog:dialog.dismiss())
                    page.locator("#batch button").click()
                    assert page.locator("#batch").is_visible()
                    with database.connection() as db:
                        assert db.execute("SELECT count(*) FROM checkpoint_rules WHERE enabled").fetchone()[0]==2
                    page.once("dialog",lambda dialog:dialog.accept())
                    page.locator("#batch button").click()
                    page.locator("#batch").wait_for(state="hidden",timeout=5000)
                    with database.connection() as db:
                        assert db.execute("SELECT count(*) FROM checkpoint_rules WHERE enabled").fetchone()[0]==1
                    page.locator("#mobileMenu").click()
                    page.locator('.sidebar [data-action="logout"]').first.click()
                    page.locator("#loginScreen:not(.hidden)").wait_for(timeout=5000)
                    ctx.close()
                    # Restart the isolated HTTP service in normal mode and verify the same records.
                    server.terminate()
                    server.wait(timeout=10)
                    env["ATTENDANCE_DEMO_MODE"]="false"
                    server=subprocess.Popen([sys.executable,"-B","-m","uvicorn","app.main:app","--host","127.0.0.1","--port",str(port)],
                        env=env,stdout=log,stderr=log,cwd=root)
                    for _ in range(80):
                        try:
                            with urllib.request.urlopen(url+"/api/health",timeout=1):break
                        except OSError:time.sleep(.2)
                    ctx,page=context(1280,780)
                    login(page,"admin@example.invalid")
                    page.reload()
                    page.locator('#sideNav [data-page="Camera diagnostics"]').wait_for()
                    visit(page,"Camera diagnostics")
                    page.locator("#cameraHealth").get_by_text("Normal application",exact=False).wait_for()
                    assert page.locator("#testCamera").is_visible()
                    visit(page,"Checkpoints")
                    page.get_by_text("Lecturer window",exact=False).first.wait_for()
                    page.locator("[data-detail]").first.click()
                    page.locator("#modalTitle").get_by_text("Checkpoint details").wait_for()
                    print("PASS: scheduling, edit, cancel, persistent bookings and normal-mode admin diagnostics after restart.")
                    ctx.close();browser.close()
                if failures:raise AssertionError("Browser issues: "+" | ".join(failures[:10]))
                print("PASS: isolated Edge desktop admin and mobile lecturer login, navigation and attendance edit.")
                print("Synthetic screenshots: test-results/admin-desktop.png and test-results/lecturer-mobile.png")
            finally:
                if os.name=="nt":
                    subprocess.run(["taskkill","/PID",str(server.pid),"/T","/F"],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                else:server.terminate()
                try:server.wait(timeout=8)
                except subprocess.TimeoutExpired:server.kill();server.wait()

if __name__=="__main__":main()
