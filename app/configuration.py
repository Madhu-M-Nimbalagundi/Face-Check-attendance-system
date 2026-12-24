"""Manage camera configuration independently from actual hardware health."""
from fastapi import APIRouter,Depends,HTTPException
from pydantic import BaseModel,Field
import sqlite3
from . import database,checkpoint_worker as worker
from .security import require_roles
from .timeutil import now_kolkata

router=APIRouter(prefix="/api/admin/configuration")
admin=Depends(require_roles("admin"))


class Label(BaseModel):
    name:str=Field(min_length=1,max_length=80,pattern=r"\S")
    active:bool=True


class Device(Label):
    camera_index:int=Field(ge=0,le=8)


def settings(db):
    devices=[]
    for row in db.execute("SELECT * FROM cameras ORDER BY camera_index"):
        index=row["camera_index"]
        last=db.execute("""SELECT created_at FROM audit_logs WHERE action='camera_test'
            AND entity_type='camera' AND entity_id=? ORDER BY id DESC LIMIT 1""",(str(index),)).fetchone()
        rooms=[r[0] for r in db.execute("SELECT name FROM classrooms WHERE camera_index=? AND is_active",(index,))]
        devices.append(dict(row,rooms=rooms,last_test=last[0] if last else None,
            readiness=readiness(index) if row["active"] else "Disabled"))
    return dict(types=[dict(r) for r in db.execute("SELECT * FROM checkpoint_types ORDER BY custom,id")],
        cameras=devices)


@router.get("")
def get_config(user=admin):
    with database.connection() as db:return settings(db)


@router.post("/types")
@router.patch("/types/{type_id}")
def save_type(body:Label,type_id:int|None=None,user=admin):
    with database.connection(immediate=True) as db:
        try:
            if type_id is None:
                type_id=db.execute("INSERT INTO checkpoint_types(name,active) VALUES(?,?)",(body.name.strip(),body.active)).lastrowid
            else:
                row=db.execute("SELECT custom FROM checkpoint_types WHERE id=?",(type_id,)).fetchone()
                if not row:raise HTTPException(404,"Checkpoint type not found.")
                if row[0]:raise HTTPException(409,"Custom Checkpoint is reserved for custom names.")
                db.execute("UPDATE checkpoint_types SET name=?,active=? WHERE id=?",(body.name.strip(),body.active,type_id))
        except sqlite3.IntegrityError as exc:raise HTTPException(409,"That checkpoint name already exists.") from exc
        database.audit(db,user["id"],"save_checkpoint_type","checkpoint_type",type_id,body.model_dump())
    return {"id":type_id}


@router.post("/cameras")
@router.patch("/cameras/{index}")
def save_camera(body:Device,index:int|None=None,user=admin):
    with database.connection(immediate=True) as db:
        if index is not None and index!=body.camera_index:raise HTTPException(422,"Device index cannot be changed.")
        if not body.active and (db.execute("SELECT 1 FROM classrooms WHERE camera_index=? AND is_active",(index,)).fetchone()
            or db.execute("SELECT 1 FROM checkpoint_runs WHERE state='open' AND camera_index=?",(index,)).fetchone()):
            raise HTTPException(409,"Unassign this camera from active classrooms and finish live sessions first.")
        try:
            if index is None:
                db.execute("INSERT INTO cameras VALUES(?,?,?)",(body.camera_index,body.name.strip(),body.active))
            elif not db.execute("UPDATE cameras SET name=?,active=? WHERE camera_index=?",(body.name.strip(),body.active,index)).rowcount:
                raise HTTPException(404,"Camera not found.")
        except sqlite3.IntegrityError as exc:raise HTTPException(409,"Name or device index already configured.") from exc
        database.audit(db,user["id"],"save_camera","camera",body.camera_index,body.model_dump())
    return {"index":body.camera_index}


class Assignment(BaseModel):
    camera_index:int=Field(ge=0,le=8)


@router.post("/rooms/{room_id}/camera")
def assign_camera(room_id:int,body:Assignment,user=admin):
    with database.connection(immediate=True) as db:
        active_camera(db,body.camera_index)
        room=db.execute("SELECT * FROM classrooms WHERE id=? AND is_active",(room_id,)).fetchone()
        if not room:raise HTTPException(404,"Select an active classroom.")
        if room["camera_index"] not in (None,body.camera_index):
            raise HTTPException(409,"This room already has a device. Review assignments in Classrooms.")
        if db.execute("""SELECT 1 FROM checkpoint_rules WHERE classroom_id=? AND enabled AND camera_index<>?
            AND (effective_until IS NULL OR effective_until>=?)""",(room_id,body.camera_index,now_kolkata().date().isoformat())).fetchone():
            raise HTTPException(409,"Resolve upcoming camera bookings first.")
        db.execute("UPDATE classrooms SET camera_index=? WHERE id=?",(body.camera_index,room_id))
        database.audit(db,user["id"],"assign_camera","classroom",room_id,body.model_dump())
        name=db.execute("SELECT name FROM cameras WHERE camera_index=?",(body.camera_index,)).fetchone()[0]
    return dict(camera_index=body.camera_index,camera_name=name,readiness=readiness(body.camera_index))


def active_camera(db,index):
    if index is not None and not db.execute("SELECT 1 FROM cameras WHERE camera_index=? AND active",(index,)).fetchone():
        raise HTTPException(409,"Configure this camera in Camera Management first.")


def rooms_for(db,user):
    return [dict(r) for r in db.execute("""SELECT c.id,c.code,c.name,c.building,c.floor,c.capacity,d.camera_index,d.name camera_name
        FROM classrooms c LEFT JOIN cameras d ON d.camera_index=c.camera_index AND d.active
        WHERE c.is_active AND (? OR EXISTS (
          SELECT 1 FROM timetable_entries t JOIN lecturer_subject_assignments a ON
          a.class_id=t.class_id AND a.subject_id=t.subject_id AND a.lecturer_user_id=t.lecturer_user_id
          WHERE t.classroom_id=c.id AND t.lecturer_user_id=? AND t.is_active AND (t.effective_until IS NULL OR t.effective_until>=?)
        )) ORDER BY d.camera_index IS NULL,c.name""",(user["role"]=="admin",user["id"],now_kolkata().date().isoformat()))]


def require_room(db,user,name,index):
    room=next((r for r in rooms_for(db,user) if r["name"]==name.strip()),None)
    if not room:raise HTTPException(403,"Choose an active classroom assigned to you.")
    if room["camera_index"] is None or room["camera_index"]!=index:
        raise HTTPException(409,"Refresh and choose a classroom with its configured camera.")
    return room


def readiness(index):
    if index is None:return "No assigned camera"
    if not worker.camera_enabled():return "Capture service disabled"
    with worker.reservation_lock:
        if index in worker.backend_camera_active:return "Camera in use"
        if worker.browser_reservations:return "Browser camera reserved"
    health=worker.camera_health_snapshot().get(str(index),{})
    if health.get("last_error"):return "Last camera check failed"
    return "Frame received on last check" if health.get("last_success") else "Not tested since startup"
