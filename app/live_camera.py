"""On-demand, in-memory operator preview. Checkpoints retain camera priority."""
import base64
import logging
import sqlite3
import threading
import time
import cv2
from .tracking import Tracking
from .recognition import FaceMatcher, face_from_template, template_from_face
from . import database

guard=threading.Lock()
watch_until=0
latest=None
thread=None
interrupt=threading.Event()
sources={}
watches={}
images={}
owner=None
selected=None


class CameraFault(RuntimeError):
    pass


def safe_detail(exc,stage):
    kind=getattr(exc,"sqlite_errorname",type(exc).__name__)
    logging.getLogger(__name__).error("Capture stage=%s category=%s",stage,kind)
    try:
        with (database.DATA_DIR/"capture-errors.log").open("a",encoding="utf8") as log:
            log.write(f"{time.time():.0f} stage={stage} category={kind}\n")
    except OSError:
        pass
    if isinstance(exc,CameraFault):return str(exc)
    if isinstance(exc,sqlite3.Error):return f"Database write failed ({kind}). Check disk space and other writers."
    if isinstance(exc,cv2.error):return f"OpenCV failed during {stage} (code {exc.code}). Check camera and model."
    return f"{stage} failed ({kind}). Check local service diagnostics."


def read(camera,stop):
    for _ in range(3):
        try:
            ok,frame=camera.read()
            if ok and frame is not None and getattr(frame,"size",1)>0 and (not hasattr(frame,"ndim") or frame.ndim==3 and frame.shape[2]==3):
                return frame
        except cv2.error:
            pass
        if stop.wait(.12):break
    raise CameraFault("Camera returned no valid colour frame after retries. Check connection and camera index.")


def analyse(frame,matcher,allowed,tracker,detector):
    positions=[]
    # Browser enrolment sends JPEG at quality .88. Match its texture
    # preprocessing before detection, keeping the original frame for display.
    if isinstance(matcher,FaceMatcher) and hasattr(frame,"shape"):
        ok,encoded=cv2.imencode(".jpg",frame,[cv2.IMWRITE_JPEG_QUALITY,88])
        if ok:frame=cv2.imdecode(encoded,cv2.IMREAD_COLOR)
    faces=detector(frame,positions=positions)
    if getattr(tracker,"single",False) and len(faces)>1:
        tracker.tracks.clear()
        return [],[dict(box=list(map(int,b)),status="One person at a time",student=None,quality=q) for b,q in positions]
    observations=[]
    for n,face in enumerate(faces):
        box,quality=positions[n] if positions else ((n*120,0,100,100),"Clear")
        if positions and face is not None:
            x,y,w,h=box
            height,width=frame.shape[:2]
            if w<width*.18 or h<height*.22:quality="Move closer"
            elif w>width*.70 or h>height*.88:quality="Move slightly backwards"
            elif not (.25*width<=x+w/2<=.75*width and .2*height<=y+h/2<=.8*height):
                quality="Position your face inside the guide"
            if quality!="Clear":face=None
        if face is not None and isinstance(matcher,FaceMatcher):
            query=face_from_template(template_from_face(face)).reshape(1,-1)
            person,distance=matcher.identify_vector(query,allowed,live=True)
        else:
            person,distance=matcher.identify(face,allowed_ids=allowed) if face is not None else (None,None)
        observations.append((box,face,person,distance,quality))
    return tracker.process(observations)


def publish(index,frame,boxes,mode):
    global latest
    source_run=sources.get(index)
    watching=source_run is not None and time.monotonic()<watches.get(source_run,0)
    if not watching and (time.monotonic()>watch_until or selected!=index):return
    try:
        image=frame.copy()
        # Checkpoint display draws labels on the original frame using its
        # matching coordinates. Diagnostics also use the supplied boxes.
        ok,jpeg=cv2.imencode(".jpg",image,[cv2.IMWRITE_JPEG_QUALITY,75])
        if ok:
            with guard:
                if watching and source_run==sources.get(index):
                    images[source_run]=(time.monotonic(),dict(image=base64.b64encode(jpeg).decode(),boxes=boxes,
                        width=int(frame.shape[1]),height=int(frame.shape[0])))
                if time.monotonic()<watch_until and selected==index:
                    for row in boxes:
                        x,y,w,h=row["box"]
                        cv2.rectangle(image,(x,y),(x+w,y+h),(80,220,80) if row["student"] else (0,180,255),2)
                    diagnostic_ok,diagnostic_jpeg=cv2.imencode(".jpg",image,[cv2.IMWRITE_JPEG_QUALITY,75])
                    if diagnostic_ok:
                        latest=(time.monotonic(),dict(mode=mode,boxes=boxes,image=base64.b64encode(diagnostic_jpeg).decode()))
    except Exception as exc:safe_detail(exc,"preview encoding")


def diagnostic(index,matcher,allowed):
    from . import checkpoint_worker as worker
    global latest
    camera=None
    try:
        camera=cv2.VideoCapture(index)
        if not camera.isOpened():raise CameraFault("Cannot open camera. Check Windows permission and device index.")
        tracker=Tracking()
        while time.monotonic()<watch_until and not interrupt.is_set():
            frame=read(camera,interrupt)
            worker.update_camera_health(index,frame=frame)
            _,boxes=analyse(frame,matcher,allowed,tracker,worker.crop_faces)
            publish(index,frame,boxes,"Diagnostic only")
            interrupt.wait(.12)
    except Exception as exc:
        message=safe_detail(exc,"live diagnostic")
        worker.update_camera_health(index,error=message)
        with guard:latest=(time.monotonic(),dict(error=message))
    finally:
        try:
            if camera is not None:camera.release()
        finally:
            worker.release_camera(index)


def start(index,matcher,allowed,session):
    from . import checkpoint_worker as worker
    global watch_until,thread,latest,owner,selected
    with guard:
        if thread and thread.is_alive():return False
        source=sources.get(index)
        if source is None and not worker.acquire_camera(index):return False
        latest=None
        owner=session
        selected=index
        watch_until=time.monotonic()+5
        if source is None:
            interrupt.clear()
            thread=threading.Thread(target=diagnostic,args=(index,matcher,allowed),daemon=True)
            thread.start()
        return True


def poll(session):
    global watch_until,latest
    with guard:
        if owner!=session or time.monotonic()>=watch_until:
            if time.monotonic()>=watch_until:latest=None
            return {"error":"Preview expired. Start again."}
        watch_until=time.monotonic()+5
        if not latest or time.monotonic()-latest[0]>3:
            if selected not in sources and not (thread and thread.is_alive()):return {"error":"Capture ended."}
            return {"mode":"Waiting for frames"}
        data=dict(latest[1])
    with database.connection() as db:
        rows=[]
        for b in data.get("boxes",[]):
            row=db.execute("SELECT full_name FROM students WHERE id=? AND is_active=1",(b["student"],)).fetchone() if b["student"] else None
            rows.append(dict(status=b["status"],quality=b["quality"],name=row[0] if row else None,box=b["box"]))
        data["boxes"]=rows
    return data


def watch_run(rid):
    with guard:
        if rid not in sources.values():return {"image":None}
        watches[rid]=time.monotonic()+2
        frame=images.get(rid)
        return dict(frame[1]) if frame and time.monotonic()-frame[0]<1.5 else {"image":None}


def expire():
    global latest,owner
    with guard:
        for rid,until in list(watches.items()):
            if time.monotonic()>=until:
                images.pop(rid,None)
                watches.pop(rid,None)
        if time.monotonic()>=watch_until:
            latest=owner=None


def stop(session=None):
    global watch_until,latest,owner
    with guard:
        if session is not None and session!=owner:return
        interrupt.set()
        watch_until=0
        latest=owner=None
