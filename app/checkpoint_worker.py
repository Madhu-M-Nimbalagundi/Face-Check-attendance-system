"""Local checkpoint scheduling and camera capture. No raw frames are persisted."""
from __future__ import annotations
import os
import math
import threading
import time
import uuid
from datetime import datetime, date, time as wall_time, timedelta, timezone
from zoneinfo import ZoneInfo
import cv2
from . import database, live_camera as live, checkpoint_auto as auto
from .recognition import crop_faces, RecognitionError, view_change

def stamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

def camera_enabled():
    return os.environ.get("CHECKPOINT_CAMERA_ENABLED","false").lower()=="true"

# A browser camera reservation expires if the tab disconnects. All local
# backend camera users share the same lock within the single server process.

reservation_lock=threading.Lock()
browser_reservations={}
backend_camera_active=set()
_device_files={}


def claim_device(index=0):
    if os.name!="nt":return True
    import msvcrt
    from pathlib import Path
    if index in _device_files:return False
    folder=Path(__file__).resolve().parents[1]/".local-temp"
    folder.mkdir(exist_ok=True)
    handle=(folder/f"camera-{index}.lock").open("a+b")
    try:
        handle.seek(0)
        msvcrt.locking(handle.fileno(),msvcrt.LK_NBLCK,1)
    except OSError:
        handle.close()
        return False
    _device_files[index]=handle
    return True


def free_device(index=0):
    handle=_device_files.pop(index,None)
    if handle:handle.close()


def release_browser_devices():
    for index in list(_device_files):free_device(index)


def expire_browser():
    if browser_reservations and max(browser_reservations.values())<=time.monotonic():
        browser_reservations.clear()
        release_browser_devices()


def reserve_browser(owner):
    with reservation_lock:
        expire_browser()
        if backend_camera_active or (browser_reservations and owner not in browser_reservations):return False
        # Browser device IDs cannot be mapped reliably to OpenCV camera indices.
        if not browser_reservations:
            for index in range(9):
                if not claim_device(index):
                    release_browser_devices()
                    return False
        browser_reservations[owner]=time.monotonic()+30
        return True


def release_browser(owner):
    with reservation_lock:
        if browser_reservations.pop(owner,None) is not None:release_browser_devices()


def acquire_camera(index=0):
    with reservation_lock:
        expire_browser()
        if browser_reservations or index in backend_camera_active or not claim_device(index):return False
        backend_camera_active.add(index)
        return True


def release_camera(index=0):
    with reservation_lock:
        if index in backend_camera_active:
            free_device(index)
            backend_camera_active.discard(index)


def camera_status():
    with reservation_lock:
        return "backend_active" if backend_camera_active else "browser_reserved" if any(v>time.monotonic() for v in browser_reservations.values()) else "idle_unverified"

camera_health={}
def update_camera_health(index,*,frame=None,error=None):
    with reservation_lock:
        row=camera_health.setdefault(index,{})
        if frame is not None:
            row["last_success"]=stamp()
            if hasattr(frame,"shape"):row["resolution"]=[int(frame.shape[1]),int(frame.shape[0])]
            row["last_error"]=None
        if error:
            row["last_error"]=error
            row["last_error_at"]=stamp()
        return dict(row)

def camera_health_snapshot():
    with reservation_lock:return {str(k):dict(v) for k,v in camera_health.items()}

def test_camera(index):
    if not acquire_camera(index):return {"ok":False,"detail":"Camera reserved by another capture. Close it and retry."}
    camera=None
    try:
        camera=cv2.VideoCapture(index)
        if not camera.isOpened():
            raise RuntimeError("Camera could not open. Check index, Windows privacy settings and other camera apps.")
        frame=live.read(camera,threading.Event())
        health=update_camera_health(index,frame=frame)
        return {"ok":True,"detail":"Camera opened and returned a frame.",**health}
    except Exception as exc:
        detail=str(exc) if isinstance(exc,RuntimeError) else "Camera driver failed to return a frame."
        return {"ok":False,"detail":detail,**update_camera_health(index,error=detail)}
    finally:
        try:
            if camera is not None:camera.release()
        finally:release_camera(index)

def queue_missed_capture(db,run_id,detail):
    reason="Checkpoint missed: "+detail
    db.execute("""INSERT INTO review_cases(run_id,reason,state,created_at)
        SELECT ?,?,'open',? WHERE NOT EXISTS
        (SELECT 1 FROM review_cases WHERE run_id=? AND reason=?)""",
        (run_id,reason,stamp(),run_id,reason))


def plan(now=None):
    """Create each due occurrence once. Expired windows become missed, never absent."""
    now=now or datetime.now(timezone.utc)
    with database.connection(immediate=True) as db:
        rules=db.execute("SELECT * FROM checkpoint_rules WHERE enabled=1").fetchall()
        for rule in rules:
            local=now.astimezone(ZoneInfo(rule["timezone"]))
            first=max(date.fromisoformat(rule["effective_from"]),local.date()-timedelta(days=366))
            last=min(date.fromisoformat(rule["effective_until"]),local.date()) if rule["effective_until"] else local.date()
            day=first+timedelta(days=(rule["weekday"]-first.weekday())%7)
            while day<=last:
                start=datetime.combine(day,wall_time.fromisoformat(rule["local_time"]),ZoneInfo(rule["timezone"]))
                end=start+timedelta(minutes=rule["window_minutes"])
                if start<=local:
                    holiday=db.execute("SELECT reason FROM academic_holidays WHERE holiday_date=? AND enabled=1",(day.isoformat(),)).fetchone()
                    state="cancelled" if holiday else "missed" if end<=local else "open"
                    detail="Holiday: "+holiday["reason"] if holiday else "Window elapsed before capture" if state=="missed" else None
                    cur=db.execute("""INSERT OR IGNORE INTO checkpoint_runs(rule_id,local_date,starts_at,ends_at,classroom,camera_index,state,created_at,finished_at,detail)
                        VALUES(?,?,?,?,?,?,?,?,?,?)""",(rule["id"],day.isoformat(),start.isoformat(),end.isoformat(),rule["classroom"],rule["camera_index"],state,stamp(),stamp() if state!="open" else None,detail))
                    if cur.rowcount:
                        run_id=cur.lastrowid
                        if state=="missed":queue_missed_capture(db,run_id,detail)
                        if state=="open":
                            auto.register(db,run_id)
                            from .timetable_routes import _materialize_entry_sessions
                            for entry in db.execute("""SELECT DISTINCT t.id FROM timetable_entries t
                               JOIN checkpoint_mappings m ON m.subject_id=t.subject_id AND m.class_id=t.class_id AND m.lecturer_user_id=t.lecturer_user_id
                               WHERE m.rule_id=? AND t.day_of_week=? AND t.is_active=1""",(rule["id"],day.weekday())).fetchall():
                                _materialize_entry_sessions(db,entry["id"],today=day,requested_from=day,requested_to=day)
                        reconcile_run(db,run_id)
                        database.audit(db,None,"checkpoint_created","checkpoint_run",run_id,{"state":state})
                day+=timedelta(days=7)
        # Reconcile evidence collected before a class was conducted, including older runs.
        for row in db.execute("SELECT id FROM checkpoint_runs WHERE state IN ('open','completed','missed','camera_error') ORDER BY starts_at,id").fetchall():
            reconcile_run(db,row["id"])
        # An interrupted capture whose window has elapsed is never converted to absences.
        rows=db.execute("SELECT id,ends_at FROM checkpoint_runs WHERE state='open' AND (lease_until IS NULL OR lease_until<?)",(time.time(),)).fetchall()
        for row in rows:
            if datetime.fromisoformat(row["ends_at"])<=now:
                queue_missed_capture(db,row["id"],"Capture interrupted. Check device availability and review attendance manually.")
                db.execute("UPDATE checkpoint_runs SET state='missed',finished_at=?,detail='Capture window elapsed before completion; inspect camera availability or overlapping windows',lease_owner=NULL,lease_until=NULL WHERE id=? AND state='open'",(stamp(),row["id"]))

class CandidateTracker:
    """Require repeated, consistent observations; this is not proof of liveness."""
    def __init__(self):
        self.student=None
        self.count=0
        self.previous=None
        self.motion=0
        self.emitted=set()
    def observe(self, student_id, distance, face=None):
        if student_id is None:
            self.student=None;self.count=0;self.previous=None;self.motion=0
            return False
        if self.student!=student_id:
            self.student=student_id;self.count=0;self.previous=None;self.motion=0
        self.count+=1
        if face is not None and self.previous is not None:
            if view_change(face,self.previous)>=1.5:self.motion+=1
        self.previous=face.copy() if face is not None else None
        if self.count>=4 and self.motion>=2 and student_id not in self.emitted:
            self.emitted.add(student_id)
            return True
        return False

def auto_accept_enabled():
    return os.environ.get("CHECKPOINT_AUTO_ACCEPT","false").lower()=="true"


def laptop_rule(db,rule_id):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='practice_rules'").fetchone()
        and db.execute("SELECT 1 FROM practice_rules WHERE rule_id=? AND kind IN ('live','booking')",(rule_id,)).fetchone())


def eligible_ids(db,run_id):
    # A scheduled checkpoint can collect evidence from enrolled students independently
    # of whether the class has been confirmed as conducted.
    return {r[0] for r in db.execute("""SELECT DISTINCT st.id FROM checkpoint_runs r
        JOIN checkpoint_mappings m ON m.rule_id=r.rule_id
        JOIN students st ON st.class_id=m.class_id AND st.is_active=1
        JOIN subject_enrollments e ON e.student_id=st.id AND e.subject_id=m.subject_id
        JOIN lecturer_subject_assignments la ON la.class_id=m.class_id AND la.subject_id=m.subject_id AND la.lecturer_user_id=m.lecturer_user_id
        WHERE r.id=? AND (m.timetable_entry_id IS NULL OR EXISTS(
           SELECT 1 FROM class_sessions cs WHERE cs.timetable_entry_id=m.timetable_entry_id
           AND cs.session_date=r.local_date AND cs.session_status<>'cancelled'
           AND cs.attendance_status='pending' AND cs.subject_id=m.subject_id AND cs.class_id=m.class_id
           AND cs.lecturer_user_id=m.lecturer_user_id AND (cs.classroom_name=r.classroom COLLATE NOCASE OR ?)))
        AND e.enrolled_from<=r.local_date AND
        (e.enrolled_until IS NULL OR e.enrolled_until>=r.local_date)
        UNION SELECT a.student_id FROM checkpoint_run_sessions rs
        JOIN class_sessions cs ON cs.id=rs.class_session_id
        JOIN attendance_records a ON a.session_id=cs.attendance_session_id
        JOIN students st ON st.id=a.student_id AND st.is_active=1
        WHERE rs.run_id=? AND cs.session_status='conducted' AND cs.attendance_status='pending'
        AND EXISTS(SELECT 1 FROM lecturer_subject_assignments la WHERE la.subject_id=cs.subject_id AND la.class_id=cs.class_id AND la.lecturer_user_id=cs.lecturer_user_id)""",(run_id,laptop_rule(db,db.execute("SELECT rule_id FROM checkpoint_runs WHERE id=?",(run_id,)).fetchone()[0]),run_id))}


def reconcile_run(db,run_id):
    run=db.execute("""SELECT r.*,q.created_by FROM checkpoint_runs r
      JOIN checkpoint_rules q ON q.id=r.rule_id WHERE r.id=?""",(run_id,)).fetchone()
    if not run or run["state"]=="cancelled":return
    mappings=db.execute("SELECT * FROM checkpoint_mappings WHERE rule_id=?",(run["rule_id"],)).fetchall()
    for mapping in mappings:
        # Keep any previously selected dated session; an ambiguous occurrence
        # needs an administrator rather than an arbitrary selection.
        linked=db.execute("""SELECT cs.* FROM checkpoint_run_sessions rs JOIN class_sessions cs ON cs.id=rs.class_session_id
            WHERE rs.run_id=? AND cs.subject_id=? AND cs.class_id=? AND cs.lecturer_user_id=?""",
            (run_id,mapping["subject_id"],mapping["class_id"],mapping["lecturer_user_id"])).fetchall()
        sessions=linked or db.execute("""SELECT cs.* FROM class_sessions cs WHERE session_date=? AND subject_id=?
            AND class_id=? AND lecturer_user_id=? AND session_status<>'cancelled' AND (? IS NULL OR timetable_entry_id=?)
            AND (? IS NOT NULL OR cs.timetable_entry_id IS NULL OR EXISTS (
              SELECT 1 FROM timetable_entries t WHERE t.id=cs.timetable_entry_id AND julianday(t.created_at)<=julianday(?)))""",
            (run["local_date"],mapping["subject_id"],mapping["class_id"],mapping["lecturer_user_id"],mapping["timetable_entry_id"],mapping["timetable_entry_id"],mapping["timetable_entry_id"],run["created_at"])).fetchall()
        scope=db.execute("""SELECT s.subject_code,c.code FROM subjects s JOIN classes c WHERE s.id=? AND c.id=?""",
          (mapping["subject_id"],mapping["class_id"])).fetchone()
        label=f"{scope['subject_code']} / {scope['code']}: confirm the dated class or select its timetable entry if multiple classes exist."
        old_label=f"Mapping {mapping['id']}: waiting for a unique conducted session"
        if not db.execute("SELECT 1 FROM review_cases WHERE run_id=? AND reason=?",(run_id,label)).fetchone():
            db.execute("UPDATE review_cases SET reason=? WHERE run_id=? AND reason=? AND state='open'",(label,run_id,old_label))
        if mapping["timetable_entry_id"] is not None and not linked and not laptop_rule(db,run["rule_id"]):
            sessions=[s for s in sessions if (s["classroom_name"] or "").casefold()==run["classroom"].casefold()]
        if len(sessions)==1:
            session=sessions[0]
            db.execute("INSERT OR IGNORE INTO checkpoint_run_sessions VALUES(?,?)",(run_id,session["id"]))
            if session["session_status"]=="cancelled":
                db.execute("UPDATE review_cases SET state='resolved',resolved_at=?,resolution='Class cancelled' WHERE run_id=? AND reason=? AND state='open'",(stamp(),run_id,label))
                continue
            if session["session_status"]=="conducted" and session["attendance_session_id"] is not None:
                db.execute("""UPDATE review_cases SET state='resolved',resolved_at=?,resolution='Conducted session linked'
                  WHERE run_id=? AND reason=? AND state='open'""",(stamp(),run_id,label))
                continue
        if not db.execute("SELECT 1 FROM review_cases WHERE run_id=? AND reason=?",(run_id,label)).fetchone():
            db.execute("INSERT INTO review_cases(run_id,reason,state,created_at) VALUES(?,?,'open',?)",(run_id,label,stamp()))
    # Only resolve the old generic warning when every mapping has a conducted link.
    if mappings and not db.execute("SELECT 1 FROM review_cases WHERE run_id=? AND reason LIKE '%: confirm the dated class or select its timetable entry if multiple classes exist.' AND state='open'",(run_id,)).fetchone():
        db.execute("""UPDATE review_cases SET state='resolved',resolved_at=?,resolution='Conducted session linked'
          WHERE run_id=? AND reason='No unique conducted session for configured subject/class' AND state='open'""",(stamp(),run_id))
    # Prospective automatic runs are credited only in the successful close
    # transaction. A missed or failed run can still be reviewed manually.
    if run["state"]=="open" and auto.policy(db,run_id):
        return
    for event in db.execute("SELECT * FROM recognition_events WHERE run_id=? AND outcome='candidate'",(run_id,)).fetchall():
        apply_candidate(db,run,event)


def apply_candidate(db,run,event):
    sessions=db.execute("""SELECT cs.attendance_session_id,s.started_at,a.status FROM checkpoint_run_sessions rs
      JOIN class_sessions cs ON cs.id=rs.class_session_id JOIN attendance_sessions s ON s.id=cs.attendance_session_id
      JOIN attendance_records a ON a.session_id=s.id AND a.student_id=?
      WHERE rs.run_id=? AND cs.session_status='conducted' AND s.status='conducted'
      AND s.attendance_submitted_at IS NULL AND a.status IN ('pending','late_pending')""",(event["student_id"],run["id"])).fetchall()
    for session in sessions:
        sid=session[0]
        student=event["student_id"]
        status=session["status"]
        # Preserve an earlier unresolved observation across multiple windows.
        # Dismissal releases the next candidate, but never reopens this event.
        if db.execute("""SELECT 1 FROM review_cases WHERE (run_id=? OR state='open')
          AND session_id=? AND student_id=? AND reason='Checkpoint face candidate'""",
          (run["id"],sid,student)).fetchone():
            continue
        observed=datetime.fromisoformat(event["observed_at"])
        started=datetime.fromisoformat(session["started_at"])
        grace=timedelta(minutes=int(os.environ.get("ATTENDANCE_LATE_GRACE_MINUTES","15")))
        # Evidence may precede class confirmation. Never use the reconciliation time.
        comparable=observed.tzinfo is not None and started.tzinfo is not None
        if comparable and observed > started + grace and status=="pending":
            status="late_pending"
            db.execute("""UPDATE attendance_records SET status='late_pending',method='checkpoint',
              checked_at=?,updated_at=?,marked_by=?,reason='Late checkpoint candidate awaiting review'
              WHERE session_id=? AND student_id=? AND status='pending'""",
              (event["observed_at"],stamp(),run["created_by"],sid,student))
            database.audit(db,None,"checkpoint_late_review","attendance_record",f"{sid}:{student}",
              {"run_id":run["id"],"before":"pending","after":status})
        if comparable and run["state"]=="open" and not auto.policy(db,run["id"]) and auto_accept_enabled() and event["distance"]<=min(live.FaceMatcher.MAX_DISTANCE,float(os.environ.get("FACE_AUTO_MAX_DISTANCE","40"))) and status=="pending":
            now=stamp()
            db.execute("""UPDATE attendance_records SET status='present',method='checkpoint',checked_at=?,updated_at=?,
              finalized_at=?,marked_by=?,reason='Configured checkpoint candidate accepted'
              WHERE session_id=? AND student_id=? AND status='pending'""",
              (event["observed_at"],now,now,run["created_by"],sid,student))
            database.audit(db,None,"checkpoint_attendance","attendance_record",f"{sid}:{student}",
              {"run_id":run["id"],"before":"pending","after":"present","distance":round(event["distance"],2)})
        else:
            db.execute("""INSERT OR IGNORE INTO review_cases(run_id,session_id,student_id,reason,state,created_at)
              VALUES(?,?,?,'Checkpoint face candidate','open',?)""",(run["id"],sid,student,stamp()))


def record_candidate(run_id,student_id,distance):
    with database.connection(immediate=True) as db:
        run=db.execute("""SELECT r.*,q.created_by FROM checkpoint_runs r JOIN checkpoint_rules q ON q.id=r.rule_id
            WHERE r.id=?""",(run_id,)).fetchone()
        if not run or run["state"]!="open" or student_id not in eligible_ids(db,run_id):return False
        if not isinstance(distance,(int,float)) or not math.isfinite(distance) or distance<0:return False
        observed=stamp()
        if auto.policy(db,run_id):
            event_time=auto.as_time(observed)
            if event_time is None or not auto.as_time(run["starts_at"])<=event_time<auto.as_time(run["ends_at"]):return False
        cur=db.execute("""INSERT OR IGNORE INTO recognition_events(run_id,student_id,distance,outcome,observed_at)
           VALUES(?,?,?,'candidate',?)""",(run_id,student_id,distance,observed))
        if cur.rowcount:reconcile_run(db,run_id)
        # A continued confirmed track can cross into a later scheduled lesson.
        # Keep at most one valid observation per student and dated lesson.
        auto.observe(db,run,student_id,distance,observed)
        return bool(cur.rowcount)

def record_observation(run_id,outcome):
    with database.connection(immediate=True) as db:
        if not db.execute("SELECT 1 FROM checkpoint_runs WHERE id=? AND state='open'",(run_id,)).fetchone():
            return
        cur=db.execute("""INSERT OR IGNORE INTO recognition_events(run_id,student_id,distance,outcome,observed_at)
          VALUES(?,NULL,NULL,?,?)""",(run_id,outcome,stamp()))
        if cur.rowcount:
            reason="Recognition evidence needs review: "+outcome.replace("_"," ")
            db.execute("INSERT INTO review_cases(run_id,reason,state,created_at) VALUES(?,?,'open',?)",(run_id,reason,stamp()))

class CheckpointWorker:
    def __init__(self,matcher):
        self.matcher=matcher
        self.owner=uuid.uuid4().hex
        self.stop=threading.Event()
        self.thread=None
        self.captures={}
    def start(self):
        if self.thread and self.thread.is_alive():return
        self.thread=threading.Thread(target=self.loop,name="checkpoint-scheduler",daemon=True)
        self.thread.start()
    def close(self):
        self.stop.set()
        live.stop()
        if self.thread:self.thread.join(timeout=5)
        for thread in list(self.captures.values()):thread.join(timeout=5)
    def loop(self):
        while not self.stop.is_set():
            try:
                with reservation_lock:expire_browser()
                live.expire()
                plan()
                self.captures={rid:t for rid,t in self.captures.items() if t.is_alive()}
                with database.connection() as db:
                    runs=db.execute("SELECT * FROM checkpoint_runs WHERE state='open'").fetchall()
                for run in runs:
                    if run["id"] in self.captures and self.captures[run["id"]].is_alive():continue
                    # Lease prevents two processes from opening the same occurrence.
                    with database.connection() as db:
                        cur=db.execute("""UPDATE checkpoint_runs SET lease_owner=?,lease_until=? WHERE id=? AND state='open'
                          AND (lease_until IS NULL OR lease_until<? OR lease_owner=?)
                          AND NOT EXISTS(SELECT 1 FROM checkpoint_runs other WHERE other.id<>? AND other.camera_index=checkpoint_runs.camera_index AND other.state='open' AND other.lease_until>=?)""",
                          (self.owner,time.time()+15,run["id"],time.time(),self.owner,run["id"],time.time()))
                    if cur.rowcount:
                        t=threading.Thread(target=self.capture,args=(dict(run),),name="checkpoint-camera",daemon=True)
                        self.captures[run["id"]]=t
                        t.start()
            except Exception:
                # A transient SQLite lock must not kill scheduling.
                import logging
                logging.getLogger(__name__).exception("Checkpoint scheduler iteration failed")
            self.stop.wait(2)
    def capture(self,run):
        camera=None
        acquired=False
        state="completed"
        detail=None
        tracker=live.Tracking()
        stage="camera acquisition"
        try:
            if not camera_enabled():
                state="missed"
                detail="Camera service disabled. Check configuration and review attendance manually."
                return
            if not self.matcher.ready or (hasattr(self.matcher,"usable_ids") and not self.matcher.usable_ids()):
                state="missed"
                detail="No usable enrolled face templates. Check enrollment and identity reviews. Camera was not opened."
                return
            if hasattr(self.matcher,"usable_ids"):
                with database.connection() as db:eligible=eligible_ids(db,run["id"])
                if not eligible.intersection(self.matcher.usable_ids()):
                    state="missed"
                    detail="No eligible face in the scheduled subjects. Check enrolments, assignments and cancellations."
                    return
            with database.connection() as db:
                portable=laptop_rule(db,run["rule_id"])
                tracker.single=portable
                automatic=bool(auto.policy(db,run["id"]))
                if portable and not db.execute("SELECT 1 FROM cameras WHERE camera_index=? AND active",(run["camera_index"],)).fetchone():
                    state="missed"
                    detail="Selected laptop device is disabled."
                    return
                if not portable and db.execute("""SELECT 1 FROM checkpoint_rules q JOIN classrooms c ON c.id=q.classroom_id
                  LEFT JOIN cameras d ON d.camera_index=c.camera_index WHERE q.id=? AND q.type_id IS NOT NULL
                  AND (NOT c.is_active OR d.active IS NOT 1 OR c.camera_index IS NOT ?)""",
                  (run["rule_id"],run["camera_index"])).fetchone():
                    state="missed"
                    detail="Classroom camera changed or disabled. Review this reservation."
                    return
            if live.selected==run["camera_index"]:live.interrupt.set()
            while not self.stop.is_set() and datetime.now(timezone.utc)<datetime.fromisoformat(run["ends_at"]):
                if acquire_camera(run["camera_index"]):
                    acquired=True
                    break
                with database.connection(immediate=True) as db:
                    active=db.execute("SELECT state,lease_owner FROM checkpoint_runs WHERE id=?",(run["id"],)).fetchone()
                    if not active or active["state"]!="open" or active["lease_owner"]!=self.owner:return
                    db.execute("UPDATE checkpoint_runs SET lease_until=? WHERE id=? AND lease_owner=?",(time.time()+15,run["id"],self.owner))
                self.stop.wait(0.5)
            if not acquired:
                if self.stop.is_set():return
                raise live.CameraFault("Camera remained busy throughout the checkpoint window")
            live.sources[run["camera_index"]]=run["id"]
            for attempt in range(3):
                camera=cv2.VideoCapture(run["camera_index"])
                if camera.isOpened():break
                camera.release()
                camera=None
                if attempt==2 or datetime.now(timezone.utc)>=datetime.fromisoformat(run["ends_at"]):
                    raise live.CameraFault("Webcam unavailable after retries. Close other camera apps and test the selected room.")
                if self.stop.wait(.35):return
                with database.connection() as db:
                    if not db.execute("SELECT 1 FROM checkpoint_runs WHERE id=? AND lease_owner=? AND state='open'",
                                      (run["id"],self.owner)).fetchone():return
            while not self.stop.is_set() and datetime.now(timezone.utc)<datetime.fromisoformat(run["ends_at"]):
                stage="camera read"
                frame=live.read(camera,self.stop)
                stage="checkpoint lease"
                update_camera_health(run["camera_index"],frame=frame)
                with database.connection(immediate=True) as db:
                    current=db.execute("SELECT state,lease_owner FROM checkpoint_runs WHERE id=?",(run["id"],)).fetchone()
                    if not current or current["state"]!="open" or current["lease_owner"]!=self.owner:return
                    allowed=eligible_ids(db,run["id"])
                    db.execute("UPDATE checkpoint_runs SET lease_until=? WHERE id=? AND lease_owner=?",(time.time()+15,run["id"],self.owner))
                stage="face processing"
                try:
                    events,boxes=live.analyse(frame,self.matcher,allowed,tracker,crop_faces)
                except RecognitionError as exc:
                    raise live.CameraFault("Detector unavailable or frame below 320 x 240. Check the local model and camera resolution.") from exc
                stage="saving recognition evidence"
                candidates=set()
                for outcome,student,distance in events:
                    if outcome=="candidate":
                        record_candidate(run["id"],student,distance)
                        candidates.add(student)
                    else:record_observation(run["id"],outcome)
                if automatic:
                    for box in boxes:
                        student=box.get("student")
                        if student is not None and student not in candidates and box.get("distance") is not None:
                            record_candidate(run["id"],student,box["distance"])
                live.publish(run["camera_index"],frame,boxes,"Checkpoint capture")
                self.stop.wait(0.10)
            if self.stop.is_set():
                # Leave open for safe resumption within the window.
                return
        except Exception as exc:
            state="camera_error"
            detail=live.safe_detail(exc,stage)
            update_camera_health(run["camera_index"],error=detail)
        finally:
            try:
                if camera is not None:camera.release()
            except Exception as exc:
                state="camera_error"
                detail=live.safe_detail(exc,"camera release")
            finally:
                if acquired:
                    live.sources.pop(run["camera_index"],None)
                    live.images.pop(run["id"],None)
                    release_camera(run["camera_index"])
            with database.connection(immediate=True) as db:
                if state=="camera_error" and db.execute("SELECT 1 FROM recognition_events WHERE run_id=? AND outcome='candidate'",(run["id"],)).fetchone():
                    detail="Partial capture. Saved candidates retained. "+detail
                if self.stop.is_set():
                    db.execute("UPDATE checkpoint_runs SET lease_owner=NULL,lease_until=NULL WHERE id=? AND lease_owner=?",(run["id"],self.owner))
                else:
                    cur=db.execute("""UPDATE checkpoint_runs SET state=?,detail=?,finished_at=?,lease_owner=NULL,lease_until=NULL
                      WHERE id=? AND lease_owner=? AND state='open'""",(state,detail,stamp(),run["id"],self.owner))
                    if cur.rowcount:
                        if state=="completed" and auto.policy(db,run["id"]):
                            auto.finalize(db,run["id"],self.matcher.usable_ids() if hasattr(self.matcher,"usable_ids") else set())
                            reconcile_run(db,run["id"])
                        database.audit(db,None,"checkpoint_finished","checkpoint_run",run["id"],{"state":state})
                        if state=="missed":queue_missed_capture(db,run["id"],detail)
                        if state=="camera_error":
                            reason="Camera failure: "+(detail or "Unknown error")
                            if not db.execute("SELECT 1 FROM review_cases WHERE run_id=? AND reason=?",(run["id"],reason)).fetchone():
                                db.execute("INSERT INTO review_cases(run_id,reason,state,created_at) VALUES(?,?,'open',?)",(run["id"],reason,stamp()))
