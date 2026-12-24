"""Administrator-managed classrooms, with historical session snapshots."""
import sqlite3
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from . import database,configuration
from .security import require_roles
from .timeutil import now_kolkata

router=APIRouter(prefix="/api/admin/classrooms",tags=["classrooms"])
admin=Depends(require_roles("admin"))

class Room(BaseModel):
    code:str=Field(min_length=1,max_length=30,pattern=r"^[A-Za-z0-9_-]+$")
    name:str=Field(min_length=1,max_length=80)
    capacity:int|None=Field(default=None,ge=1,le=10000)
    active:bool=True
    building:str=Field(default="",max_length=80)
    floor:str=Field(default="",max_length=30)
    camera_index:int|None=Field(default=None,ge=0,le=8)

@router.get("")
def rooms(user=admin):
    with database.connection() as db:return [dict(r) for r in db.execute("SELECT * FROM classrooms ORDER BY code")]

@router.post("",status_code=201)
def create(body:Room,user=admin):
    if not body.name.strip():raise HTTPException(422,"Room name is required.")
    with database.connection(immediate=True) as db:
        configuration.active_camera(db,body.camera_index)
        try:rid=db.execute("INSERT INTO classrooms(code,name,capacity,is_active,building,floor,camera_index) VALUES(?,?,?,?,?,?,?)",
          (body.code.upper(),body.name.strip(),body.capacity,int(body.active),body.building.strip(),body.floor.strip(),body.camera_index)).lastrowid
        except sqlite3.IntegrityError as exc:raise HTTPException(409,"Room code or name already exists.") from exc
        database.audit(db,user["id"],"create","classroom",rid)
    return {"id":rid}

@router.patch("/{room_id}")
def update(room_id:int,body:Room,user=admin):
    if not body.name.strip():raise HTTPException(422,"Room name is required.")
    with database.connection(immediate=True) as db:
        old=db.execute("SELECT * FROM classrooms WHERE id=?",(room_id,)).fetchone()
        if not old:raise HTTPException(404,"Classroom not found.")
        configuration.active_camera(db,body.camera_index)
        if old["camera_index"]!=body.camera_index and db.execute("""SELECT 1 FROM checkpoint_rules
           WHERE classroom_id=? AND enabled AND (effective_until IS NULL OR effective_until>=?)""",(room_id,now_kolkata().date().isoformat())).fetchone():
            raise HTTPException(409,"Disable upcoming checkpoints for this room before reassigning its camera.")
        if not body.active and (db.execute("SELECT 1 FROM timetable_entries WHERE classroom_id=? AND is_active=1",(room_id,)).fetchone()
            or db.execute("SELECT 1 FROM checkpoint_rules WHERE classroom_id=? AND enabled=1",(room_id,)).fetchone()):
            raise HTTPException(409,"Disable active timetable entries and checkpoints first.")
        try:db.execute("UPDATE classrooms SET code=?,name=?,capacity=?,is_active=?,building=?,floor=?,camera_index=? WHERE id=?",
          (body.code.upper(),body.name.strip(),body.capacity,int(body.active),body.building.strip(),body.floor.strip(),body.camera_index,room_id))
        except sqlite3.IntegrityError as exc:raise HTTPException(409,"Room code or name already exists.") from exc
        if old["name"]!=body.name.strip():
            db.execute("UPDATE timetable_entries SET classroom=? WHERE classroom_id=?",(body.name.strip(),room_id))
            db.execute("UPDATE checkpoint_rules SET classroom=? WHERE classroom_id=?",(body.name.strip(),room_id))
            db.execute("""UPDATE class_sessions SET classroom_name=? WHERE session_status='scheduled' AND session_date>=?
              AND timetable_entry_id IN (SELECT id FROM timetable_entries WHERE classroom_id=?)""",
              (body.name.strip(),now_kolkata().date().isoformat(),room_id))
        database.audit(db,user["id"],"update","classroom",room_id,{"before":old["name"],"after":body.name.strip(),"active":body.active})
    return {"ok":True}
