"""Sessions, attendance records, biometric enrollment, and reports."""

from __future__ import annotations

import base64
import binascii
import csv
from datetime import date, datetime
from io import BytesIO, StringIO

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field

from . import crypto, database
from .recognition import FaceMatcher, RecognitionError, crop_faces, decode_image, template_from_face
from .security import get_current_user
from .timeutil import now_kolkata


router=APIRouter(prefix="/api",tags=["attendance"])
matcher: FaceMatcher | None=None


def set_matcher(value: FaceMatcher) -> None:
    global matcher
    matcher=value


class SessionIn(BaseModel):
    subject_id: int = Field(gt=0)
    class_id: int = Field(gt=0)


class RecordIn(BaseModel):
    status: str = Field(pattern=r"^(present|late|absent)$")
    reason: str | None = Field(default=None,min_length=5,max_length=500)


class FaceEnrollment(BaseModel):
    image: str
    consent_confirmed: bool
    identity_confirmed: bool
    delete_after: date | None=None


class RecognitionIn(BaseModel):
    image: str


def _scope_session(db, session_id: int, user: dict):
    row=db.execute("SELECT * FROM attendance_sessions WHERE id=?",(session_id,)).fetchone()
    if row is None: raise HTTPException(404,"Attendance session not found.")
    if user["role"]=="lecturer" and not db.execute("SELECT 1 FROM lecturer_subject_assignments WHERE lecturer_user_id=? AND subject_id=? AND class_id=?",(user["id"],row["subject_id"],row["class_id"])).fetchone():
        raise HTTPException(404,"Attendance session not found.")
    return row


def _scope_student_face(db, student_id: int, user: dict, subject_id: int | None):
    student=db.execute("SELECT id,class_id FROM students WHERE id=? AND is_active=1",(student_id,)).fetchone()
    if student is None: raise HTTPException(404,"Student not found.")
    if user["role"]=="lecturer":
        allowed=db.execute("SELECT 1 FROM lecturer_subject_assignments WHERE lecturer_user_id=? AND class_id=? AND (? IS NULL OR subject_id=?)",(user["id"],student["class_id"],subject_id,subject_id)).fetchone()
        if not allowed: raise HTTPException(404,"Student not found in your assigned classes.")
    return student


@router.get("/sessions")
def list_sessions(user: dict=Depends(get_current_user),subject_id: int | None=None,class_id: int | None=None,on: date | None=None):
    sql="""SELECT se.id,se.subject_id,s.subject_code,s.name subject_name,se.class_id,c.code class_code,c.name class_name,
      se.started_at,se.ended_at,se.attendance_submitted_at,se.timetable_entry_id,t.classroom,t.start_time scheduled_start,se.status,
      COUNT(a.student_id) AS roster_count,SUM(CASE WHEN a.status IN ('present','late') THEN 1 ELSE 0 END) AS present_count
      FROM attendance_sessions se JOIN subjects s ON s.id=se.subject_id JOIN classes c ON c.id=se.class_id
      LEFT JOIN timetable_entries t ON t.id=se.timetable_entry_id
      LEFT JOIN attendance_records a ON a.session_id=se.id WHERE 1=1"""
    args=[]
    if user["role"]=="lecturer": sql+=" AND EXISTS(SELECT 1 FROM lecturer_subject_assignments x WHERE x.lecturer_user_id=? AND x.subject_id=se.subject_id AND x.class_id=se.class_id)"; args.append(user["id"])
    if subject_id is not None: sql+=" AND se.subject_id=?";args.append(subject_id)
    if class_id is not None: sql+=" AND se.class_id=?";args.append(class_id)
    if on is not None: sql+=" AND substr(se.started_at,1,10)=?";args.append(on.isoformat())
    sql+=" GROUP BY se.id ORDER BY se.started_at DESC LIMIT 200"
    with database.connection() as db:return [dict(r) for r in db.execute(sql,args).fetchall()]


@router.get("/sessions/{session_id}")
def session_detail(session_id: int,user: dict=Depends(get_current_user)):
    with database.connection() as db:
        session=_scope_session(db,session_id,user)
        rows=db.execute("""SELECT st.id,st.roll_number,st.full_name,a.status,a.method,a.checked_at
          FROM attendance_records a JOIN students st ON st.id=a.student_id WHERE a.session_id=? ORDER BY st.roll_number""",(session_id,)).fetchall()
        return {"id":session["id"],"subject_id":session["subject_id"],"class_id":session["class_id"],
            "started_at":session["started_at"],"ended_at":session["ended_at"],
            "attendance_submitted_at":session["attendance_submitted_at"],"timetable_entry_id":session["timetable_entry_id"],
            "status":session["status"],"students":[dict(r) for r in rows]}


@router.post("/sessions",status_code=201)
def create_session(body: SessionIn,user: dict=Depends(get_current_user)):
    raise HTTPException(409,"Ad hoc sessions are disabled. Mark a scheduled class as conducted from the timetable.")


@router.post("/sessions/{session_id}/cancel")
def cancel_session(session_id: int,user: dict=Depends(get_current_user)):
    with database.connection() as db:
        session=_scope_session(db,session_id,user)
        if session["status"]=="cancelled":return {"ok":True,"status":"cancelled"}
        db.execute("UPDATE attendance_sessions SET status='cancelled' WHERE id=?",(session_id,))
        database.audit(db,user["id"],"cancel","attendance_session",session_id)
    return {"ok":True,"status":"cancelled"}


@router.patch("/sessions/{session_id}/records/{student_id}")
def correct_attendance(session_id: int,student_id: int,body: RecordIn,user: dict=Depends(get_current_user)):
    if user["role"]=="admin" and (body.reason is None or len(body.reason.strip())<5):raise HTTPException(422,"Administrators must provide a correction reason of at least five characters.")
    now=now_kolkata().isoformat(timespec="seconds")
    with database.connection() as db:
        session=_scope_session(db,session_id,user)
        if session["status"]!="conducted":raise HTTPException(409,"Cancelled sessions cannot be changed.")
        old=db.execute("SELECT * FROM attendance_records WHERE session_id=? AND student_id=?",(session_id,student_id)).fetchone()
        if old is None:raise HTTPException(404,"Student is not eligible for this session.")
        checked=now if body.status in ("present","late") else None
        db.execute("UPDATE attendance_records SET status=?,method='manual',checked_at=?,marked_by=?,updated_at=? WHERE session_id=? AND student_id=?",(body.status,checked,user["id"],now,session_id,student_id))
        database.audit(db,user["id"],"correct_attendance","attendance_record",f"{session_id}:{student_id}",{"before":old["status"],"after":body.status,"session_id":session_id,"student_id":student_id,"reason":body.reason})
    return {"ok":True,"status":body.status,"checked_at":checked}


@router.post("/students/{student_id}/face",status_code=201)
def enroll_face(student_id: int,body: FaceEnrollment,user: dict=Depends(get_current_user)):
    if not body.consent_confirmed:raise HTTPException(422,"Explicit participant consent is required.")
    if not body.identity_confirmed:raise HTTPException(422,"An authorized operator must verify the participant against the selected student record before enrollment.")
    with database.connection() as db:
        _scope_student_face(db,student_id,user,None)
    try:
        image=decode_image(body.image)
        faces=crop_faces(image)
        if len(faces)!=1:raise HTTPException(422,"Enrollment image must contain exactly one detectable face.")
        encrypted=crypto.encrypt_data(template_from_face(faces[0]))
    except RecognitionError as exc:raise HTTPException(422,str(exc)) from exc
    except RuntimeError as exc:raise HTTPException(503,str(exc)) from exc
    now=now_kolkata().isoformat(timespec="seconds")
    with database.connection() as db:
        _scope_student_face(db,student_id,user,None)
        db.execute("INSERT INTO face_profiles(student_id,encrypted_image,consent_at,delete_after) VALUES(?,?,?,?) ON CONFLICT(student_id) DO UPDATE SET encrypted_image=excluded.encrypted_image,consent_at=excluded.consent_at,delete_after=excluded.delete_after",(student_id,encrypted,now,body.delete_after.isoformat() if body.delete_after else None))
        database.audit(db,user["id"],"enroll_face","student",student_id,{"consent_at":now,"delete_after":body.delete_after.isoformat() if body.delete_after else None})
    if matcher:matcher.rebuild()
    return {"ok":True,"student_id":student_id,"consent_at":now}


@router.delete("/students/{student_id}/face")
def delete_face(student_id: int,user: dict=Depends(get_current_user)):
    with database.connection() as db:
        _scope_student_face(db,student_id,user,None)
        cur=db.execute("DELETE FROM face_profiles WHERE student_id=?",(student_id,))
        if not cur.rowcount:raise HTTPException(404,"Face profile not found.")
        database.audit(db,user["id"],"delete_face","student",student_id)
    if matcher:matcher.rebuild()
    return {"ok":True}


@router.post("/sessions/{session_id}/recognize")
def recognize(session_id: int,body: RecognitionIn,user: dict=Depends(get_current_user)):
    with database.connection() as db:
        session=_scope_session(db,session_id,user)
        if session["status"]!="conducted":raise HTTPException(409,"This session is not open for attendance.")
    try:faces=crop_faces(decode_image(body.image))
    except RecognitionError as exc:raise HTTPException(422,str(exc)) from exc
    if not faces:return {"matches":[],"message":"No face detected."}
    if len(faces)!=1:return {"matches":[],"message":"Capture exactly one face at a time. No attendance was changed."}
    if matcher is None or not matcher.ready:return {"matches":[],"message":"Face matching is not configured; use manual attendance."}
    results=[]
    for face in faces:
        student_id,distance=matcher.identify(face)
        if student_id is None:
            results.append({"recognized":False,"distance":round(distance,2) if distance!=float("inf") else None});continue
        with database.connection() as db:
            session=_scope_session(db,session_id,user)
            if session["status"]!="conducted":raise HTTPException(409,"This session is cancelled.")
            record=db.execute("SELECT status FROM attendance_records WHERE session_id=? AND student_id=?",(session_id,student_id)).fetchone()
            if record is None:
                results.append({"recognized":False,"reason":"not enrolled in this subject/class"});continue
            student=db.execute("SELECT roll_number,full_name FROM students WHERE id=?",(student_id,)).fetchone()
            duplicate=record["status"] in ("present","late")
        results.append({"recognized":True,"student_id":student_id,"roll_number":student["roll_number"],"full_name":student["full_name"],"already_marked":duplicate,"distance":round(distance,2)})
    if results and not results[0]["recognized"]:
        message=("The matched face is not enrolled in this subject/class. No attendance was recorded."
            if results[0].get("reason") else
            "Unknown face or match outside the configured threshold. No attendance was recorded.")
    else:
        message="Preview only. Attendance is unchanged until an authorized confirmation."
    return {"matches":results,"message":message}


class RecognitionConfirmIn(RecognitionIn):
    student_id: int = Field(gt=0)


@router.post("/sessions/{session_id}/recognize/confirm")
def confirm_recognition(session_id: int,body: RecognitionConfirmIn,user: dict=Depends(get_current_user)):
    try:faces=crop_faces(decode_image(body.image))
    except RecognitionError as exc:raise HTTPException(422,str(exc)) from exc
    if len(faces)!=1:raise HTTPException(422,"Confirmation requires exactly one clear face.")
    if matcher is None or not matcher.ready:raise HTTPException(503,"Face matching is unavailable; use manual attendance.")
    matched,distance=matcher.identify(faces[0])
    if matched!=body.student_id:raise HTTPException(409,"The confirmed student does not match this captured face. Scan again.")
    now=now_kolkata().isoformat(timespec="seconds")
    with database.connection() as db:
        session=_scope_session(db,session_id,user)
        if session["status"]!="conducted":raise HTTPException(409,"This session is not open for attendance.")
        record=db.execute("SELECT status FROM attendance_records WHERE session_id=? AND student_id=?",(session_id,matched)).fetchone()
        if record is None:raise HTTPException(404,"Student is not eligible for this class session.")
        if record["status"] in ("present","late"):raise HTTPException(409,"Attendance is already recorded for this student and session.")
        db.execute("UPDATE attendance_records SET status='present',method='face',checked_at=?,marked_by=?,updated_at=? WHERE session_id=? AND student_id=?",(now,user["id"],now,session_id,matched))
        database.audit(db,user["id"],"confirm_face_attendance","attendance_record",f"{session_id}:{matched}",{"distance":round(distance,2)})
    return {"ok":True,"student_id":matched,"status":"present","checked_at":now,"distance":round(distance,2)}


def _report_rows(user: dict,from_date: date | None,to_date: date | None,subject_id: int | None,class_id: int | None,lecturer_id: int | None,semester: int | None=None,academic_year: str | None=None):
    sql="""SELECT st.id student_id,st.roll_number,st.full_name,d.name department,c.id class_id,c.name class_name,c.semester,c.academic_year,s.id subject_id,s.subject_code,s.name subject_name,se.id session_id,se.started_at,se.status session_status,
      COALESCE(se.lecturer_user_id,te.lecturer_user_id,se.created_by) lecturer_id,COALESCE(l.full_name,lu.email,'Unassigned') lecturer_name,
      COALESCE(a.status,'absent') attendance_status,COALESCE(a.method,'unmarked') method,a.checked_at,a.marked_by
      FROM attendance_sessions se JOIN subjects s ON s.id=se.subject_id JOIN classes c ON c.id=se.class_id JOIN departments d ON d.id=c.department_id
      JOIN subject_enrollments e ON e.subject_id=se.subject_id AND substr(se.started_at,1,10)>=date(e.enrolled_from) AND (e.enrolled_until IS NULL OR substr(se.started_at,1,10)<=date(e.enrolled_until))
      JOIN students st ON st.id=e.student_id AND st.class_id=se.class_id
      LEFT JOIN timetable_entries te ON te.id=se.timetable_entry_id
      LEFT JOIN users lu ON lu.id=COALESCE(se.lecturer_user_id,te.lecturer_user_id,se.created_by)
      LEFT JOIN lecturers l ON l.user_id=COALESCE(se.lecturer_user_id,te.lecturer_user_id,se.created_by)
      LEFT JOIN attendance_records a ON a.session_id=se.id AND a.student_id=st.id WHERE se.status='conducted'"""
    args=[]
    if user["role"]=="lecturer":sql+=" AND EXISTS(SELECT 1 FROM lecturer_subject_assignments x WHERE x.lecturer_user_id=? AND x.subject_id=se.subject_id AND x.class_id=se.class_id)";args.append(user["id"])
    if from_date:sql+=" AND substr(se.started_at,1,10)>=date(?)";args.append(from_date.isoformat())
    if to_date:sql+=" AND substr(se.started_at,1,10)<=date(?)";args.append(to_date.isoformat())
    if subject_id is not None:sql+=" AND se.subject_id=?";args.append(subject_id)
    if class_id is not None:sql+=" AND se.class_id=?";args.append(class_id)
    if lecturer_id is not None:sql+=" AND COALESCE(se.lecturer_user_id,te.lecturer_user_id,se.created_by)=?";args.append(lecturer_id)
    if semester is not None:sql+=" AND c.semester=?";args.append(semester)
    if academic_year is not None:sql+=" AND c.academic_year=?";args.append(academic_year)
    sql+=" ORDER BY se.started_at DESC,st.roll_number"
    with database.connection() as db:return [dict(r) for r in db.execute(sql,args).fetchall()]


def _group_report(rows: list[dict], report_type: str):
    if report_type=="detail":return rows
    groups={}
    for row in rows:
        if report_type=="subject":key=(row["subject_id"],row["class_id"]);name=row["subject_name"];identifier=row["subject_code"];subject=row["subject_code"]+" · "+row["subject_name"];class_name=row["class_name"]
        elif report_type=="lecturer":key=row["lecturer_id"];name=row["lecturer_name"];identifier=str(row["lecturer_id"]);subject="All assigned subjects";class_name="All classes"
        else:key=row["student_id"];name=row["full_name"];identifier=row["roll_number"];subject="All subjects";class_name=row["class_name"]
        item=groups.setdefault(key,{"name":name,"identifier":identifier,"subject":subject,"class_name":class_name,"_sessions":set(),"_eligible":set(),"attended":0,"absent":0})
        # Use distinct session IDs for class totals; eligible student-session rows remain the attendance denominator.
        item["_sessions"].add(row["session_id"]);item["_eligible"].add((row["session_id"],row["student_id"]))
        if row["attendance_status"] in ("present","late"):item["attended"]+=1
        else:item["absent"]+=1
    output=[]
    for item in groups.values():
        denom=len(item.pop("_eligible"));item["classes_conducted"]=len(item.pop("_sessions"));item["percentage"]=round(item["attended"]*100/denom,1) if denom else 0;output.append(item)
    return sorted(output,key=lambda x:(x["name"].casefold(),x["identifier"]))


@router.get("/reports/attendance")
def attendance_report(user: dict=Depends(get_current_user),from_date: date | None=None,to_date: date | None=None,subject_id: int | None=None,class_id: int | None=None,lecturer_id: int | None=None,semester: int | None=None,academic_year: str | None=None,report_type: str=Query(default="detail",pattern="^(detail|student|subject|lecturer)$")):
    if from_date and to_date and from_date>to_date:raise HTTPException(422,"Start date must not be after end date.")
    if user["role"]=="lecturer" and lecturer_id not in (None,user["id"]):raise HTTPException(403,"You can only view your own reports.")
    if user["role"]=="lecturer" and report_type=="lecturer":lecturer_id=user["id"]
    rows=_report_rows(user,from_date,to_date,subject_id,class_id,lecturer_id,semester,academic_year)
    grouped=_group_report(rows,report_type)
    return {"rows":grouped,"count":len(grouped),"report_type":report_type,"generated_at":now_kolkata().isoformat(timespec="seconds")}


@router.get("/reports/attendance/export")
def export_report(user: dict=Depends(get_current_user),format: str=Query(default="csv",pattern=r"^(csv|xlsx|pdf)$"),from_date: date | None=None,to_date: date | None=None,subject_id: int | None=None,class_id: int | None=None,lecturer_id: int | None=None,semester: int | None=None,academic_year: str | None=None,report_type: str=Query(default="detail",pattern="^(detail|student|subject|lecturer)$")):
    if from_date and to_date and from_date>to_date:raise HTTPException(422,"Start date must not be after end date.")
    if user["role"]=="lecturer" and lecturer_id not in (None,user["id"]):raise HTTPException(403,"You can only export your own reports.")
    if user["role"]=="lecturer" and report_type=="lecturer":lecturer_id=user["id"]
    rows=_group_report(_report_rows(user,from_date,to_date,subject_id,class_id,lecturer_id,semester,academic_year),report_type)
    columns=(['name','identifier','subject','class_name','classes_conducted','attended','absent','percentage'] if report_type!="detail" else ["roll_number","full_name","department","class_name","semester","subject_code","subject_name","started_at","attendance_status","method","checked_at"])
    def safe(v):
        if v is None:return ""
        if isinstance(v,str) and v.lstrip().startswith(("=","+","-","@")):return "'"+v
        return v
    if format=="csv":
        output=StringIO(newline="");writer=csv.writer(output,quoting=csv.QUOTE_ALL);writer.writerow(columns)
        writer.writerows([[safe(row.get(col) or "") for col in columns] for row in rows])
        return Response(output.getvalue(),media_type="text/csv",headers={"Content-Disposition":"attachment; filename=attendance-report.csv"})
    if format=="xlsx":
        from openpyxl import Workbook
        book=Workbook();sheet=book.active;sheet.title="Attendance";sheet.append(columns)
        for row in rows:sheet.append([safe(row.get(col) or "") for col in columns])
        stream=BytesIO();book.save(stream)
        return Response(stream.getvalue(),media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",headers={"Content-Disposition":"attachment; filename=attendance-report.xlsx"})
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import landscape, letter
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle
    stream=BytesIO();doc=SimpleDocTemplate(stream,pagesize=landscape(letter),title="Attendance report")
    data=[[c.replace("_"," ").title() for c in columns]]+[[str(safe(row.get(col)) or "")[:100] for col in columns] for row in rows]
    table=Table(data,repeatRows=1);table.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),colors.HexColor("#172a45")),("TEXTCOLOR",(0,0),(-1,0),colors.white),("GRID",(0,0),(-1,-1),.25,colors.HexColor("#ccd4df")),("FONTSIZE",(0,0),(-1,-1),7),("ROWBACKGROUNDS",(0,1),(-1,-1),[colors.white,colors.HexColor("#f1f4f8")])]))
    doc.build([table]);return Response(stream.getvalue(),media_type="application/pdf",headers={"Content-Disposition":"attachment; filename=attendance-report.pdf"})
