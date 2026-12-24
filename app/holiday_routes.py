"""Administrator-managed institutional holidays."""
from datetime import date
from fastapi import APIRouter,Depends,HTTPException
from pydantic import BaseModel,Field
from . import database
from .security import require_roles
from .timeutil import now_kolkata

router=APIRouter(prefix="/api/admin/holidays",tags=["holidays"])
admin=Depends(require_roles("admin"))

class Holiday(BaseModel):
    holiday_date:date
    reason:str=Field(min_length=5,max_length=300)

@router.get("")
def list_holidays(user=admin):
    with database.connection() as db:
        return [dict(r) for r in db.execute("SELECT holiday_date,reason,enabled FROM academic_holidays ORDER BY holiday_date DESC LIMIT 500")]

@router.post("",status_code=201)
def create_holiday(body:Holiday,user=admin):
    now=now_kolkata()
    day=body.holiday_date.isoformat()
    reason=body.reason.strip()
    if body.holiday_date<now.date() or len(reason)<5:
        raise HTTPException(422,"Select today or a future date and enter a reason.")
    with database.connection(immediate=True) as db:
        if db.execute("SELECT 1 FROM academic_holidays WHERE holiday_date=? AND enabled=1",(day,)).fetchone():
            raise HTTPException(409,"This date is already an active holiday.")
        if db.execute("SELECT 1 FROM class_sessions WHERE session_date=? AND session_status='conducted'",(day,)).fetchone():
            raise HTTPException(409,"This date already contains conducted classes. Preserve those sessions and cancel individually.")
        db.execute("""INSERT INTO academic_holidays(holiday_date,reason,enabled,created_by,created_at) VALUES(?,?,1,?,?)
          ON CONFLICT(holiday_date) DO UPDATE SET reason=excluded.reason,enabled=1,created_by=excluded.created_by,created_at=excluded.created_at""",
          (day,reason,user["id"],now.isoformat()))
        db.execute("""UPDATE class_sessions SET session_status='cancelled',cancellation_reason=?,updated_at=?
           WHERE session_date=? AND session_status='scheduled'""",("Holiday: "+reason,now.isoformat(),day))
        db.execute("""UPDATE checkpoint_runs SET state='cancelled',detail=?,finished_at=?
           WHERE local_date=? AND state='open'""",("Holiday: "+reason,now.isoformat(),day))
        database.audit(db,user["id"],"create_holiday","academic_holiday",day,{"reason":reason})
    return {"ok":True}

@router.delete("/{holiday_date}")
def disable_holiday(holiday_date:date,user=admin):
    now=now_kolkata()
    if holiday_date<=now.date():raise HTTPException(409,"Only future holidays can be withdrawn safely.")
    day=holiday_date.isoformat()
    with database.connection(immediate=True) as db:
        row=db.execute("SELECT reason FROM academic_holidays WHERE holiday_date=? AND enabled=1",(day,)).fetchone()
        if not row:raise HTTPException(404,"Active holiday not found.")
        db.execute("UPDATE academic_holidays SET enabled=0 WHERE holiday_date=?",(day,))
        db.execute("""UPDATE class_sessions SET session_status='scheduled',cancellation_reason=NULL,updated_at=?
          WHERE session_date=? AND session_status='cancelled' AND cancellation_reason=?
          AND timetable_entry_id IN (SELECT id FROM timetable_entries WHERE is_active=1 AND day_of_week=? AND effective_from<=?
             AND (effective_until IS NULL OR effective_until>=?))""",
          (now.isoformat(),day,"Holiday: "+row["reason"],holiday_date.weekday(),day,day))
        database.audit(db,user["id"],"withdraw_holiday","academic_holiday",day,{"reason":row["reason"]})
    return {"ok":True}
