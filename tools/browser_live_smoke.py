"""Isolated Edge integration check. Synthetic arrays only; no webcam or real database."""
import os
import secrets
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

import numpy as np
from cryptography.fernet import Fernet
from playwright.sync_api import sync_playwright


def main():
    automatic="--automatic" in sys.argv
    root = Path.cwd()
    temporary = root / ".local-temp"
    temporary.mkdir(exist_ok=True)
    (root / "test-results").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=temporary) as tmp:
        os.environ.update(ATTENDANCE_DATA_DIR=tmp,FACE_CHECK_LAPTOP="1",
                          ATTENDANCE_DEMO_MODE="true",CHECKPOINT_CAMERA_ENABLED="true",
                          CHECKPOINT_AUTO_ACCEPT="false",CHECKPOINT_AUTO_FINALIZE="true" if automatic else "false",SESSION_COOKIE_SECURE="false",
                          FACE_ENCRYPTION_KEY=Fernet.generate_key().decode())
        from app import database, college_fixture, practice, practice_routes as routes
        from app import checkpoint_worker as worker, live_camera as live, crypto
        from app import recognition, main as service
        from app.security import hash_password
        from app.timeutil import now_kolkata
        import uvicorn

        database.initialize()
        password=secrets.token_urlsafe(24)
        stamp=now_kolkata().isoformat()
        with database.connection(immediate=True) as db:
            aid=db.execute("INSERT INTO users(email,password_hash,role,created_at) VALUES(?,?,'admin',?)",
                           ("live@example.invalid",hash_password(password),stamp)).lastrowid
        college_fixture.install()
        practice.install()
        with database.connection(immediate=True) as db:
            db.execute("UPDATE students SET full_name='Synthetic Check-in',roll_number='LIVE-101' WHERE id=1")
            first=np.random.default_rng(31).integers(10,235,(160,160),dtype=np.uint8)
            second=np.roll(first,4,0)
            blob=crypto.encrypt_data(recognition.template_from_faces([first,second,first]))
            db.execute("INSERT INTO face_profiles(student_id,encrypted_image,consent_at) VALUES(1,?,?)",(blob,stamp))
        admin=dict(id=aid,role="admin")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1",0))
            port=sock.getsockname()[1]
        url=f"http://127.0.0.1:{port}"
        server=uvicorn.Server(uvicorn.Config(service.app,host="127.0.0.1",port=port,log_level="warning"))
        server_thread=threading.Thread(target=server.run,daemon=True)
        errors=[]
        # Hardware preflight and capture scheduling are controlled only inside
        # this test. Every database transaction and web endpoint is genuine.
        with patch.object(worker.CheckpointWorker,"start"),patch.object(worker.CheckpointWorker,"close"),patch.object(routes.cp,"camera_test",return_value={"ok":True}):
            server_thread.start()
            try:
                for _ in range(100):
                    if server.started:break
                    time.sleep(.1)
                assert server.started
                with sync_playwright() as pw:
                    edge=Path(os.environ.get("EDGE_EXECUTABLE",r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"))
                    browser=pw.chromium.launch(executable_path=str(edge),headless=True,
                                              args=["--disable-background-networking","--disable-component-update","--no-first-run"])
                    ctx=browser.new_context(viewport={"width":1440,"height":900})
                    ctx.route("**/*",lambda route:route.continue_() if route.request.url.startswith(url+"/") else route.abort())
                    page=ctx.new_page()
                    page.set_default_timeout(8000)
                    page.on("pageerror",lambda e:errors.append(str(e)))
                    page.on("console",lambda m:errors.append(m.text) if m.type=="error" and "401" not in m.text else None)
                    page.goto(url)
                    page.locator('#loginForm input[name=email]').fill("live@example.invalid")
                    page.locator('#loginForm input[name=password]').fill(password)
                    page.locator('#loginForm button[type=submit]').click()
                    page.locator('#nextAutoLesson' if automatic else '#startInterview').click()
                    page.locator('#demoClock').filter(has_text="Camera starts in").wait_for()
                    with database.connection() as db:
                        q=db.execute("SELECT r.* FROM checkpoint_rules r JOIN practice_rules p ON p.rule_id=r.id WHERE p.kind='live'").fetchone()
                    from datetime import datetime,timedelta
                    from zoneinfo import ZoneInfo
                    start=datetime.fromisoformat(q["effective_from"]+"T"+q["local_time"]).replace(tzinfo=ZoneInfo(q["timezone"]))
                    worker.plan(start)
                    info=routes.demo_result(q["id"],admin)
                    rid=info["run_id"]
                    assert len(info["sessions"])==(1 if automatic else 2)
                    assert service.matcher.usable_ids()=={1}
                    live.sources[q["camera_index"]]=rid
                    stop=threading.Event()
                    boxes=[dict(box=[210,130,160,160],student=None,status="Unknown or uncertain",quality="Clear")]
                    frame=np.zeros((480,640,3),dtype=np.uint8)
                    frame[130:290,210:370,:]=first[:,:,None]
                    def push_frames():
                        while not stop.wait(.08):
                            live.publish(q["camera_index"],frame,boxes[:],"Checkpoint capture")
                    publisher=threading.Thread(target=push_frames,daemon=True)
                    publisher.start()
                    try:
                        page.locator('#lvLink').filter(has_text="Camera connected").wait_for()
                        page.locator('#lvHint').filter(has_text="Face not recognised").wait_for()
                        assert "Synthetic Check-in" not in page.locator('#lvCard').inner_text()
                        tracker=live.Tracking()
                        tracker.single=True
                        for sample in (first,second,first,second):
                            def detector(_frame,positions):
                                positions.append(((210,130,160,160),"Clear"))
                                return [sample]
                            events,current=live.analyse(frame,service.matcher,{1},tracker,detector)
                            for outcome,student,distance in events:
                                assert outcome=="candidate" and student==1
                                if automatic:
                                    with patch.object(worker,"stamp",return_value=(start+timedelta(seconds=10)).isoformat()):
                                        assert worker.record_candidate(rid,student,distance)
                                else:
                                    assert worker.record_candidate(rid,student,distance)
                        assert current[0]["student"]==1
                        boxes[:]=current
                        page.locator('#lvCard').filter(has_text="Synthetic Check-in").wait_for()
                        assert "LIVE-101" in page.locator('#lvCard').inner_text()
                        assert "Attendance pending confirmation" in page.locator('#lvCard').inner_text()
                        assert page.locator('#lvCard canvas').count()==1
                        assert page.locator('#lvCard table').count()==2
                        assert page.locator('#lvCard th[scope="row"]').count()>=(4 if automatic else 5)
                        assert page.locator('#lvStaff table th[scope="col"]').count()>=6
                        assert page.locator('#lvCard .table-scroll[tabindex="0"]').count()==2
                        page.locator('#lvRoom').click()
                        assert page.locator('dialog[open]').count()==1
                        assert not page.locator('#lvStaff').is_visible()
                        page.screenshot(path=str(root/"test-results/live-classroom-synthetic.png"))
                        page.locator('#lvRoom').click()
                        if automatic:
                            assert not routes.demo_result(q["id"],admin)["people"][0]["recorded"]
                            with database.connection(immediate=True) as db:
                                db.execute("UPDATE checkpoint_runs SET state='completed' WHERE id=?",(rid,))
                                worker.auto.finalize(db,rid,service.matcher.usable_ids())
                                worker.reconcile_run(db,rid)
                            page.locator('#demoResult').filter(has_text="Attendance recorded successfully").wait_for()
                            saved=routes.demo_result(q["id"],admin)
                            assert saved["people"][0]["recorded"]
                            assert saved["sessions"][0]["credited"]==1 and saved["sessions"][0]["unresolved"]==9
                            assert page.locator('#demoResult').get_by_text("Open · unresolved students",exact=False).count()==1
                            day=start.date().isoformat()
                            reports=ctx.request.get(url+"/api/reports/attendance?report_type=detail&from_date="+day+"&to_date="+day)
                            assert reports.ok and any(x["roll_number"]=="LIVE-101" and x["attendance_status"]=="present" for x in reports.json()["rows"])
                            profile=ctx.request.get(url+"/api/admin/students/1/attendance-overview")
                            assert profile.ok and profile.json()["student"]["classes_attended"]==1
                            assert not worker.record_candidate(rid,1,15)
                            page.screenshot(path=str(root/"test-results/automatic-attendance-desktop.png"))
                            page.set_viewport_size({"width":390,"height":844})
                            assert page.locator('#demoResult').evaluate("el=>el.scrollWidth<=el.clientWidth+2")
                            assert page.locator('#demoResult .linked-lessons .table-scroll').evaluate("el=>el.scrollWidth<=el.clientWidth+2")
                            page.locator('#demoResult .linked-lessons').scroll_into_view_if_needed()
                            page.screenshot(path=str(root/"test-results/automatic-attendance-mobile.png"))
                            page.set_viewport_size({"width":1440,"height":900})
                            page.locator('#sideNav [data-page=Students]').click()
                            page.locator('[data-open-student-profile="1"]').click()
                            page.locator('#overallAttendanceGraph').wait_for()
                            assert page.locator('#overallAttendanceGraph').get_attribute("aria-label")=="Overall attendance 100%"
                            assert not errors,errors
                            print("PASS isolated Edge: next valid lesson, verified pending, automatic completion, credited result, duplicate prevention and mobile.")
                            ctx.close();browser.close()
                            return
                        for s in info["sessions"]:
                            routes.tt.conduct_dated_session(s["id"],admin)
                        cases=[x for x in routes.cp.reviews(admin) if x["student_id"]==1]
                        assert len(cases)==2
                        for i,case in enumerate(cases):
                            routes.cp.resolve(case["id"],routes.cp.Resolution(status="present",reason="Synthetic test confirmation"),admin)
                            assert routes.demo_result(q["id"],admin)["people"][0]["recorded"]==(i==1)
                        page.locator('#lvCard').filter(has_text="Attendance recorded successfully").wait_for()
                        assert "Python Programming" in page.locator('#lvCard').inner_text()
                        assert "Database Management Systems" in page.locator('#lvCard').inner_text()
                        page.locator('#demoResult').filter(has_text="Attendance recorded successfully").wait_for()
                        assert page.locator('.live-view').evaluate("el=>el.getBoundingClientRect().top<document.querySelector('#demoResult').getBoundingClientRect().top")
                        page.screenshot(path=str(root/"test-results/live-confirmed-synthetic.png"))
                        assert not worker.record_candidate(rid,1,10)
                        boxes[:]=[dict(box=[210,130,160,160],student=None,status="Unknown or uncertain",quality="Clear")]
                        page.locator('#lvCard').locator('h2').wait_for(state="detached")
                        boxes[:]=current
                        page.locator('#lvCard').filter(has_text="Already checked in").wait_for()
                        page.set_viewport_size({"width":390,"height":844})
                        assert page.locator('.live-view').evaluate("el=>el.scrollWidth<=el.clientWidth+2")
                        page.locator('#lvRoom').click()
                        assert not page.locator('#lvStaff').is_visible()
                        page.screenshot(path=str(root/"test-results/live-mobile-synthetic.png"))
                        with database.connection(immediate=True) as db:
                            db.execute("UPDATE checkpoint_runs SET state='camera_error',detail='Synthetic camera failure' WHERE id=?",(rid,))
                        page.locator('#lvHint').filter(has_text="Camera unavailable").wait_for()
                        assert page.locator('#lvCard').inner_text()==""
                        page.locator('#lvRoom').click()
                        page.set_viewport_size({"width":1440,"height":900})
                        page.locator('#sideNav [data-page=Checkpoints]').click()
                        page.locator('[data-detail]').first.wait_for()
                        page.locator('section.panel').filter(has=page.get_by_role('heading',name='Failed checkpoints · 1')).locator('tr').filter(has_text='Live attendance practice').locator('[data-detail]').click()
                        result=page.locator('#checkpointResults')
                        result.get_by_text("Synthetic Check-in",exact=True).first.wait_for()
                        assert result.locator('table').count()>=2
                        assert result.get_by_text("present",exact=True).count()==2
                        page.screenshot(path=str(root/"test-results/checkpoint-history-synthetic.png"))
                        page.set_viewport_size({"width":390,"height":844})
                        scroll=result.locator('.table-scroll').first
                        assert scroll.evaluate("el=>el.scrollWidth>el.clientWidth")
                        assert page.locator('.modal-card').evaluate("el=>el.getBoundingClientRect().width<=window.innerWidth")
                        scroll.focus()
                        assert scroll.evaluate("el=>document.activeElement===el")
                        page.screenshot(path=str(root/"test-results/checkpoint-history-mobile-synthetic.png"))
                        assert not errors,errors
                    finally:
                        stop.set()
                        publisher.join(2)
                        live.sources.pop(q["camera_index"],None)
                    ctx.close()
                    browser.close()
                print("PASS isolated Edge: real booking, live delivery, identity and pending, two-subject credit, repeat check-in, classroom privacy, mobile, camera error, history tables and keyboard scrolling.")
            finally:
                server.should_exit=True
                server_thread.join(10)


if __name__=="__main__":
    main()
