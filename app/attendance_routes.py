"""Sessions, attendance records, biometric enrollment, and reports."""

from __future__ import annotations

import csv
from datetime import date, datetime
from io import BytesIO, StringIO

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field

from . import crypto, database
from .recognition import FaceMatcher, RecognitionError, crop_faces, decode_image, template_from_faces, vectors_from_template, vectors_from_encrypted_profile, view_change, duplicate_severity, consistent_samples, profile_version
from .security import get_active_user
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
    status: str = Field(pattern=r"^(present|late|absent|pending|late_pending)$")
    reason: str | None = Field(default=None,min_length=5,max_length=500)


class FaceEnrollment(BaseModel):
    images: list[str] = Field(min_length=3,max_length=5)
    consent_confirmed: bool
    identity_confirmed: bool
    delete_after: date | None=None
    replace: bool=False
    reason: str | None=Field(default=None,max_length=500)


class RecognitionIn(BaseModel):
    image: str


def _scope_session(db, session_id: int, user: dict):
    row=db.execute("SELECT * FROM attendance_sessions WHERE id=?",(session_id,)).fetchone()
    if row is None: raise HTTPException(404,"Attendance session not found.")
    if not database.owns_session(db,row,user):
        raise HTTPException(404,"Attendance session not found.")
    return row


def _scope_student_face(db, student_id: int, user: dict, subject_id: int | None):
    if user["role"]!="admin":raise HTTPException(403,"Only administrators can manage biometric enrolment.")
    student=db.execute("SELECT id,class_id FROM students WHERE id=? AND is_active=1",(student_id,)).fetchone()
    if student is None: raise HTTPException(404,"Student not found.")
    if user["role"]=="lecturer":
        allowed=db.execute("SELECT 1 FROM lecturer_subject_assignments WHERE lecturer_user_id=? AND class_id=? AND (? IS NULL OR subject_id=?)",(user["id"],student["class_id"],subject_id,subject_id)).fetchone()
        if not allowed: raise HTTPException(404,"Student not found in your assigned classes.")
    return student


@router.get("/sessions")
def list_sessions(user: dict=Depends(get_active_user),subject_id: int | None=None,class_id: int | None=None,on: date | None=None):
    sql="""SELECT se.id,se.subject_id,s.subject_code,s.name subject_name,se.class_id,c.code class_code,c.name class_name,
      se.started_at,se.ended_at,se.attendance_submitted_at,se.timetable_entry_id,t.classroom,t.start_time scheduled_start,se.status,
      COUNT(a.student_id) AS roster_count,SUM(CASE WHEN a.status IN ('present','late') THEN 1 ELSE 0 END) AS present_count
      FROM attendance_sessions se JOIN subjects s ON s.id=se.subject_id JOIN classes c ON c.id=se.class_id
      LEFT JOIN timetable_entries t ON t.id=se.timetable_entry_id
      LEFT JOIN attendance_records a ON a.session_id=se.id WHERE 1=1"""
    args=[]
    if user["role"]=="lecturer": sql+=" AND EXISTS(SELECT 1 FROM lecturer_subject_assignments x WHERE x.lecturer_user_id=se.lecturer_user_id AND x.lecturer_user_id=? AND x.subject_id=se.subject_id AND x.class_id=se.class_id)"; args.append(user["id"])
    if subject_id is not None: sql+=" AND se.subject_id=?";args.append(subject_id)
    if class_id is not None: sql+=" AND se.class_id=?";args.append(class_id)
    if on is not None: sql+=" AND substr(se.started_at,1,10)=?";args.append(on.isoformat())
    sql+=" GROUP BY se.id ORDER BY se.started_at DESC LIMIT 200"
    with database.connection() as db:return [dict(r) for r in db.execute(sql,args).fetchall()]


@router.get("/sessions/{session_id}")
def session_detail(session_id: int,user: dict=Depends(get_active_user)):
    with database.connection() as db:
        session=_scope_session(db,session_id,user)
        rows=db.execute("""SELECT st.id,st.roll_number,st.full_name,st.is_active,a.status,a.method,a.checked_at
          FROM attendance_records a JOIN students st ON st.id=a.student_id WHERE a.session_id=? ORDER BY st.roll_number""",(session_id,)).fetchall()
        roster=[dict(r) for r in rows]
        usable=matcher.usable_ids() if matcher is not None and hasattr(matcher,"usable_ids") else set()
        for record in roster:record["face_enrolled"]=bool(record["is_active"] and record["id"] in usable)
        eligible=0
        if session["status"]=="conducted" and not session["attendance_submitted_at"]:
            eligible=sum(r["face_enrolled"] and r["status"]=="pending" for r in roster)
        return {"id":session["id"],"subject_id":session["subject_id"],"class_id":session["class_id"],"face_scan_eligible":eligible,
            "started_at":session["started_at"],"ended_at":session["ended_at"],
            "attendance_submitted_at":session["attendance_submitted_at"],"timetable_entry_id":session["timetable_entry_id"],
            "status":session["status"],"students":roster}


@router.post("/sessions",status_code=201)
def create_session(body: SessionIn,user: dict=Depends(get_active_user)):
    raise HTTPException(409,"Ad hoc sessions are disabled. Mark a scheduled class as conducted from the timetable.")


@router.post("/sessions/{session_id}/cancel")
def cancel_session(session_id: int,user: dict=Depends(get_active_user)):
    raise HTTPException(409,"Use the audited class-session cancellation workflow.")


@router.patch("/sessions/{session_id}/records/{student_id}")
def correct_attendance(session_id: int,student_id: int,body: RecordIn,user: dict=Depends(get_active_user)):
    if body.reason is None or len(body.reason.strip())<5:raise HTTPException(422,"A correction reason of at least five characters is required.")
    now=now_kolkata().isoformat(timespec="seconds")
    with database.connection(immediate=True) as db:
        session=_scope_session(db,session_id,user)
        if session["status"]!="conducted":raise HTTPException(409,"Cancelled sessions cannot be changed.")
        old=db.execute("SELECT * FROM attendance_records WHERE session_id=? AND student_id=?",(session_id,student_id)).fetchone()
        if old is None:raise HTTPException(404,"Student is not eligible for this session.")
        if body.status=="late" and old["status"]!="late_pending" and user["role"]=="lecturer":raise HTTPException(409,"Flag the record for late review before approving it.")
        if session["attendance_submitted_at"] and body.status in ("pending","late_pending"):
            raise HTTPException(409,"Submitted attendance requires a final decision.")
        if old["status"]=="late_pending" and body.status=="present":
            raise HTTPException(409,"Approve late arrival or mark absent.")
        checked=(old["checked_at"] or now) if body.status in ("present","late","late_pending") else None
        db.execute("UPDATE attendance_records SET status=?,method='manual',checked_at=?,marked_by=?,updated_at=?,reason=?,finalized_at=? WHERE session_id=? AND student_id=?",(body.status,checked,user["id"],now,body.reason.strip(),now if body.status in ('present','late','absent') else None,session_id,student_id))
        if body.status in ("present","late","absent"):
            db.execute("""UPDATE review_cases SET state='resolved',resolved_at=?,resolved_by=?,resolution=?
              WHERE session_id=? AND student_id=? AND state='open' AND reason='Checkpoint face candidate'""",
              (now,user["id"],body.reason.strip(),session_id,student_id))
        database.audit(db,user["id"],"correct_attendance","attendance_record",f"{session_id}:{student_id}",{"before":old["status"],"after":body.status,"session_id":session_id,"student_id":student_id,"reason":body.reason})
    return {"ok":True,"status":body.status,"checked_at":checked}


class EnrollmentPreview(BaseModel):
    image:str
    previous:list[str]=Field(default_factory=list,max_length=2)
    replace:bool=False

def distinct_views(faces):
    return all(view_change(faces[i],faces[j])>=2.0
        for i in range(len(faces)) for j in range(i))

def require_unenrolled(db,student_id,replace=False):
    exists=db.execute("SELECT 1 FROM face_profiles WHERE student_id=?",(student_id,)).fetchone()
    if exists and not replace:
        raise HTTPException(409,"This student already has a face profile. Enrollment is blocked. Use Re-enroll face with a reason to replace it safely.")


@router.post("/students/{student_id}/face/preview")
def enrollment_preview(student_id:int,body:EnrollmentPreview,user:dict=Depends(get_active_user)):
    with database.connection() as db:
        _scope_student_face(db,student_id,user,None)
        require_unenrolled(db,student_id,body.replace)
    try:
        faces=[]
        for image in [*body.previous,body.image]:
            detected=crop_faces(decode_image(image),guided=True)
            if len(detected)!=1:
                return {"valid":False,"message":"Position exactly one face in view."}
            faces.append(detected[0])
        if not distinct_views(faces):
            return {"valid":False,"message":"Move your head slightly to capture a different view."}
        if len(faces)>1 and not consistent_samples(vectors_from_template(template_from_faces(faces))):
            return {"valid":False,"message":"Face views are too dissimilar. Verify the same participant and retry."}
        return {"valid":True,"message":"Clear distinct face view detected."}
    except RecognitionError as exc:return {"valid":False,"message":str(exc)}

@router.post("/students/{student_id}/face",status_code=201)
def enroll_face(student_id:int,body:FaceEnrollment,user:dict=Depends(get_active_user)):
    if not body.consent_confirmed or not body.identity_confirmed:
        raise HTTPException(422,"Explicit consent and in-person identity verification are required.")
    reason=(body.reason or "").strip()
    if body.replace and len(reason)<5:
        raise HTTPException(422,"Provide a reason for replacing the existing face profile.")
    with database.connection() as db:
        _scope_student_face(db,student_id,user,None)
        require_unenrolled(db,student_id,body.replace)
        previous=db.execute("SELECT encrypted_image FROM face_profiles WHERE student_id=?",(student_id,)).fetchone()
        initial_version=profile_version(previous[0]) if previous else "new"
    if body.delete_after and body.delete_after<now_kolkata().date():
        raise HTTPException(422,"Retention date must be today or later.")
    try:
        faces=[]
        for image in body.images:
            detected=crop_faces(decode_image(image),guided=True)
            if len(detected)!=1:raise HTTPException(422,"Each sample must contain exactly one clear face.")
            faces.append(detected[0])
        if not distinct_views(faces):raise HTTPException(422,"Capture distinct enrollment views.")
        template=template_from_faces(faces)
        vectors=vectors_from_template(template)
        if not consistent_samples(vectors):
            raise HTTPException(422,"The samples are too dissimilar to establish a consistent identity. Retry with the same participant.")
        encrypted=crypto.encrypt_data(template)
    except RecognitionError as exc:raise HTTPException(422,str(exc)) from exc
    except RuntimeError as exc:raise HTTPException(503,str(exc)) from exc
    now=now_kolkata().isoformat(timespec="seconds")
    blocked=None
    with database.connection(immediate=True) as db:
        _scope_student_face(db,student_id,user,None)
        require_unenrolled(db,student_id,body.replace)
        old=db.execute("SELECT * FROM face_profiles WHERE student_id=?",(student_id,)).fetchone()
        if body.replace and not old:raise HTTPException(409,"There is no profile to replace. Use Enroll face.")
        old_version=profile_version(old["encrypted_image"]) if old else "new"
        if old_version!=initial_version:
            raise HTTPException(409,"The face profile changed while capturing. Refresh and retry.")
        if old:
            try:old_vectors=vectors_from_encrypted_profile(old["encrypted_image"])
            except (RecognitionError,RuntimeError,ValueError) as exc:
                raise HTTPException(503,"The original profile could not be verified. Restore its encryption key before replacing it.") from exc
            if duplicate_severity(vectors,old_vectors)!="strong":
                raise HTTPException(409,"The replacement does not sufficiently match the existing identity. The original template is preserved.")
        approved_pairs=[]
        profiles=db.execute("""SELECT student_id,encrypted_image FROM face_profiles
            WHERE student_id<>? AND (delete_after IS NULL OR delete_after>=?)""",
            (student_id,now_kolkata().date().isoformat())).fetchall()
        for profile in profiles:
            other=profile["student_id"]
            version=profile_version(profile["encrypted_image"])
            try:
                reference=vectors_from_encrypted_profile(profile["encrypted_image"])
            except (RecognitionError,RuntimeError,ValueError) as exc:
                raise HTTPException(503,"An existing face profile cannot be checked. Resolve the encryption or profile problem first.") from exc
            forward=duplicate_severity(vectors,reference)
            reverse=duplicate_severity(reference,vectors)
            severity="strong" if "strong" in (forward,reverse) else forward or reverse
            if not severity:continue
            approved=db.execute("""SELECT id FROM face_identity_reviews WHERE student_id=? AND other_student_id=?
              AND kind='enrollment' AND profile_version=? AND other_version=? AND state='distinct_verified'""",
              (student_id,other,old_version,version)).fetchone()
            if severity=="uncertain" and approved:
                approved_pairs.append((other,version,approved["id"]))
                continue
            db.execute("""INSERT INTO face_identity_reviews(student_id,other_student_id,kind,severity,state,profile_version,
              other_version,created_at,created_by) VALUES(?,?,'enrollment',?,'pending',?,?,?,?)
              ON CONFLICT(student_id,other_student_id,kind,profile_version,other_version) DO UPDATE SET
              severity=excluded.severity,state='pending',reviewed_at=NULL,reviewed_by=NULL,reason=NULL""",
              (student_id,other,severity,old_version,version,now,user["id"]))
            database.audit(db,user["id"],"duplicate_face_blocked","student",student_id,{"other_student_id":other,"severity":severity,"replacement":body.replace})
            blocked="Possible duplicate identity. Enrollment was held for administrator identity review." if severity=="uncertain" else "Likely duplicate identity. Enrollment blocked. Verify both records and use manual attendance."
        if not blocked:
            if old:
                db.execute("UPDATE face_profiles SET encrypted_image=?,consent_at=?,delete_after=? WHERE student_id=?",
                  (encrypted,now,body.delete_after.isoformat() if body.delete_after else old["delete_after"],student_id))
            else:
                db.execute("INSERT INTO face_profiles(student_id,encrypted_image,consent_at,delete_after) VALUES(?,?,?,?)",
                  (student_id,encrypted,now,body.delete_after.isoformat() if body.delete_after else None))
            # Carry the explicitly reviewed distinction forward only for the
            # exact new encrypted record; one-time approval is then consumed.
            for other,version,review_id in approved_pairs:
                a,b=sorted((student_id,other))
                v1,v2=(profile_version(encrypted),version) if a==student_id else (version,profile_version(encrypted))
                review=db.execute("SELECT reason,reviewed_by,reviewed_at FROM face_identity_reviews WHERE id=?",(review_id,)).fetchone()
                db.execute("""INSERT OR IGNORE INTO face_identity_reviews(student_id,other_student_id,kind,severity,state,
                  profile_version,other_version,created_at,created_by,reviewed_at,reviewed_by,reason)
                  VALUES(?,?,'existing','uncertain','distinct_verified',?,?,?,?,?,?,?)""",
                  (a,b,v1,v2,now,user["id"],review["reviewed_at"],review["reviewed_by"],review["reason"]))
                db.execute("UPDATE face_identity_reviews SET state='dismissed' WHERE id=?",(review_id,))
            database.audit(db,user["id"],"replace_face" if old else "enroll_face","student",student_id,
              {"consent_at":now,"samples":len(faces),"reason":reason if old else None})
    if blocked:raise HTTPException(409,blocked)
    if matcher:matcher.rebuild()
    return {"ok":True,"student_id":student_id,"consent_at":now,"samples":len(faces),"face_enrolled":True}


class IdentityDecision(BaseModel):
    distinct_confirmed:bool
    reason:str=Field(min_length=5,max_length=500)

@router.get("/face-identity-reviews")
def identity_reviews(user:dict=Depends(get_active_user)):
    if user["role"]!="admin":raise HTTPException(403,"Administrator access required.")
    with database.connection() as db:
        return [dict(r) for r in db.execute("""SELECT r.id,r.kind,r.severity,r.state,r.created_at,
          a.roll_number student_roll,b.roll_number other_roll,r.reason
          FROM face_identity_reviews r JOIN students a ON a.id=r.student_id JOIN students b ON b.id=r.other_student_id
          ORDER BY r.id DESC LIMIT 500""")]

@router.post("/face-identity-reviews/{review_id}/resolve")
def resolve_identity(review_id:int,body:IdentityDecision,user:dict=Depends(get_active_user)):
    if user["role"]!="admin":raise HTTPException(403,"Administrator access required.")
    if len(body.reason.strip())<5:raise HTTPException(422,"Provide a meaningful review reason.")
    with database.connection(immediate=True) as db:
        row=db.execute("SELECT * FROM face_identity_reviews WHERE id=?",(review_id,)).fetchone()
        if not row:raise HTTPException(404,"Identity review not found.")
        if row["state"]!="pending":raise HTTPException(409,"Review is no longer pending.")
        if body.distinct_confirmed and row["severity"]=="strong":
            raise HTTPException(409,"A strong conflict requires correction of the underlying identity records. Keep the profiles on manual attendance.")
        state="distinct_verified" if body.distinct_confirmed else "dismissed"
        db.execute("UPDATE face_identity_reviews SET state=?,reason=?,reviewed_at=?,reviewed_by=? WHERE id=?",
          (state,body.reason.strip(),now_kolkata().isoformat(timespec="seconds"),user["id"],review_id))
        database.audit(db,user["id"],"review_face_identity","face_identity_review",review_id,{"state":state,"reason":body.reason.strip()})
    if matcher:matcher.rebuild()
    return {"ok":True,"state":state}


@router.delete("/students/{student_id}/face")
def delete_face(student_id: int,user: dict=Depends(get_active_user)):
    with database.connection(immediate=True) as db:
        if user["role"]!="admin":raise HTTPException(403,"Administrator access required.")
        cur=db.execute("DELETE FROM face_profiles WHERE student_id=?",(student_id,))
        if not cur.rowcount:raise HTTPException(404,"Face profile not found.")
        database.audit(db,user["id"],"delete_face","student",student_id)
    if matcher:matcher.rebuild()
    return {"ok":True}


@router.post("/sessions/{session_id}/recognize")
def recognize(session_id: int,body: RecognitionIn,user: dict=Depends(get_active_user)):
    with database.connection() as db:
        session=_scope_session(db,session_id,user)
        if session["status"]!="conducted" or session["attendance_submitted_at"]:raise HTTPException(409,"This session is not open for attendance.")
        allowed={r[0] for r in db.execute("SELECT a.student_id FROM attendance_records a JOIN students s ON s.id=a.student_id WHERE a.session_id=? AND s.is_active=1",(session_id,))}
    try:faces=crop_faces(decode_image(body.image))
    except RecognitionError as exc:raise HTTPException(422,str(exc)) from exc
    if not faces:return {"matches":[],"message":"No face detected."}
    if len(faces)!=1:return {"matches":[],"message":"Capture exactly one face at a time. No attendance was changed."}
    if matcher is None or not matcher.ready:return {"matches":[],"message":"Face matching is not configured; use manual attendance."}
    results=[]
    for face in faces:
        student_id,distance=matcher.identify(face,allowed_ids=allowed)
        if student_id is None:
            results.append({"recognized":False,"distance":round(distance,2) if distance!=float("inf") else None});continue
        with database.connection() as db:
            session=_scope_session(db,session_id,user)
            if session["status"]!="conducted" or session["attendance_submitted_at"]:raise HTTPException(409,"This session is not open for attendance.")
            record=db.execute("SELECT status FROM attendance_records WHERE session_id=? AND student_id=?",(session_id,student_id)).fetchone()
            if record is None:
                results.append({"recognized":False,"reason":"not enrolled in this subject/class"});continue
            student=db.execute("SELECT roll_number,full_name FROM students WHERE id=? AND is_active=1",(student_id,)).fetchone()
            if student is None:
                results.append({"recognized":False,"reason":"student archived"});continue
            duplicate=record["status"]!="pending"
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
def confirm_recognition(session_id: int,body: RecognitionConfirmIn,user: dict=Depends(get_active_user)):
    try:faces=crop_faces(decode_image(body.image))
    except RecognitionError as exc:raise HTTPException(422,str(exc)) from exc
    if len(faces)!=1:raise HTTPException(422,"Confirmation requires exactly one clear face.")
    if matcher is None or not matcher.ready:raise HTTPException(503,"Face matching is unavailable; use manual attendance.")
    with database.connection(immediate=True) as db:
        session=_scope_session(db,session_id,user)
        if session["status"]!="conducted" or session["attendance_submitted_at"]:
            raise HTTPException(409,"This session is not open for attendance.")
        allowed={r[0] for r in db.execute("SELECT a.student_id FROM attendance_records a JOIN students s ON s.id=a.student_id WHERE a.session_id=? AND s.is_active=1",(session_id,))}
    matched,distance=matcher.identify(faces[0],allowed_ids=allowed)
    if matched!=body.student_id:raise HTTPException(409,"The confirmed student does not match this captured face. Scan again.")
    now=now_kolkata().isoformat(timespec="seconds")
    with database.connection(immediate=True) as db:
        session=_scope_session(db,session_id,user)
        if session["status"]!="conducted" or session["attendance_submitted_at"]:raise HTTPException(409,"This session is not open for attendance.")
        record=db.execute("SELECT status FROM attendance_records WHERE session_id=? AND student_id=?",(session_id,matched)).fetchone()
        if record is None or not db.execute("SELECT 1 FROM students WHERE id=? AND is_active=1",(matched,)).fetchone():
            raise HTTPException(404,"Student is not eligible for this class session.")
        if record["status"]!="pending":raise HTTPException(409,"Attendance already recorded. Review the roster before making a correction.")
        from datetime import timedelta
        import os
        late=datetime.fromisoformat(now)>datetime.fromisoformat(session["started_at"])+timedelta(minutes=int(os.environ.get("ATTENDANCE_LATE_GRACE_MINUTES","15")))
        status="late_pending" if late else "present"
        db.execute("UPDATE attendance_records SET status=?,method='face',checked_at=?,marked_by=?,updated_at=?,finalized_at=?,reason='Operator confirmed face match' WHERE session_id=? AND student_id=?",(status,now,user["id"],now,None if late else now,session_id,matched))
        database.audit(db,user["id"],"confirm_face_attendance","attendance_record",f"{session_id}:{matched}",{"distance":round(distance,2)})
    return {"ok":True,"student_id":matched,"status":status,"checked_at":now,"distance":round(distance,2)}


def _report_rows(user: dict,from_date: date | None,to_date: date | None,subject_id: int | None,class_id: int | None,lecturer_id: int | None,semester: int | None=None,academic_year: str | None=None):
    sql="""SELECT st.id student_id,st.roll_number,st.full_name,d.name department,c.id class_id,c.name class_name,c.semester,c.academic_year,s.id subject_id,s.subject_code,s.name subject_name,s.warning_threshold,se.id session_id,se.started_at,se.status session_status,
      COALESCE(se.lecturer_user_id,te.lecturer_user_id,se.created_by) lecturer_id,COALESCE(l.full_name,lu.email,'Unassigned') lecturer_name,
      COALESCE(a.status,'pending') attendance_status,COALESCE(a.method,'unmarked') method,a.checked_at,a.marked_by
      FROM attendance_sessions se JOIN subjects s ON s.id=se.subject_id JOIN classes c ON c.id=se.class_id
      JOIN departments d ON d.id=c.department_id JOIN attendance_records a ON a.session_id=se.id
      JOIN students st ON st.id=a.student_id LEFT JOIN timetable_entries te ON te.id=se.timetable_entry_id
      LEFT JOIN users lu ON lu.id=COALESCE(se.lecturer_user_id,te.lecturer_user_id,se.created_by)
      LEFT JOIN lecturers l ON l.user_id=COALESCE(se.lecturer_user_id,te.lecturer_user_id,se.created_by)
      WHERE se.status='conducted'"""
    args=[]
    if user["role"]=="lecturer":sql+=" AND EXISTS(SELECT 1 FROM lecturer_subject_assignments x WHERE x.lecturer_user_id=se.lecturer_user_id AND x.lecturer_user_id=? AND x.subject_id=se.subject_id AND x.class_id=se.class_id)";args.append(user["id"])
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
    if report_type=="pending":return [r for r in rows if r["attendance_status"] in ("pending","late_pending")]
    if report_type=="low":
        sections={}
        for r in rows:sections.setdefault((r["student_id"],r["class_id"],r["subject_id"]),[]).append(r)
        result=[]
        for section in sections.values():
            record=_group_report(section,"student")[0]
            if record["percentage"] is not None and record["percentage"]<section[0]["warning_threshold"]:
                record["subject"]=section[0]["subject_code"]+" · "+section[0]["subject_name"]
                result.append(record)
        return result
    if report_type in ("detail","cancelled"):return rows
    groups={}
    for row in rows:
        if report_type=="subject":key=(row["subject_id"],row["class_id"]);name=row["subject_name"];identifier=row["subject_code"];subject=row["subject_code"]+" · "+row["subject_name"];class_name=row["class_name"]
        elif report_type=="lecturer":key=row["lecturer_id"];name=row["lecturer_name"];identifier=str(row["lecturer_id"]);subject="All assigned subjects";class_name="All classes"
        elif report_type=="class":key=row["class_id"];name=row["class_name"];identifier=str(key);subject="All subjects";class_name=name
        elif report_type=="department":key=row["department"];name=key;identifier=key;subject="All subjects";class_name="All classes"
        elif report_type=="weekly":
            year,week,_=date.fromisoformat(row["started_at"][:10]).isocalendar()
            key=f"{year}-W{week:02}";name=key;identifier=key;subject="All subjects";class_name="All classes"
        elif report_type in ("daily","monthly"):
            key=row["started_at"][:10 if report_type=="daily" else 7];name=key;identifier=key;subject="All subjects";class_name="All classes"
        else:key=row["student_id"];name=row["full_name"];identifier=row["roll_number"];subject="All subjects";class_name=row["class_name"]
        item=groups.setdefault(key,{"name":name,"identifier":identifier,"subject":subject,"class_name":class_name,"_sessions":set(),"_eligible":set(),"attended":0,"absent":0,"pending":0})
        # Use distinct session IDs for class totals; eligible student-session rows remain the attendance denominator.
        item["_sessions"].add(row["session_id"]);item["_eligible"].add((row["session_id"],row["student_id"]))
        if row["attendance_status"] in ("present","late"):item["attended"]+=1
        elif row["attendance_status"]=="absent":item["absent"]+=1
        else:item["pending"]+=1
    output=[]
    for item in groups.values():
        item.pop("_eligible");denom=item["attended"]+item["absent"];item["classes_conducted"]=len(item.pop("_sessions"));item["percentage"]=round(item["attended"]*100/denom,1) if denom else None;output.append(item)
    return sorted(output,key=lambda x:(x["name"].casefold(),x["identifier"]))


def report_data(user,from_date,to_date,subject_id,class_id,lecturer_id,semester,academic_year,report_type):
    if report_type!="cancelled":
        return _group_report(_report_rows(user,from_date,to_date,subject_id,class_id,lecturer_id,semester,academic_year),report_type)
    sql="""SELECT cs.id session_id,cs.session_date,cs.scheduled_start_time,cs.subject_name,s.subject_code,c.code class_code,
      l.full_name lecturer,cs.cancellation_reason FROM class_sessions cs JOIN subjects s ON s.id=cs.subject_id
      JOIN classes c ON c.id=cs.class_id JOIN lecturers l ON l.user_id=cs.lecturer_user_id WHERE cs.session_status='cancelled'"""
    args=[]
    if user["role"]=="lecturer":
        lecturer_id=user["id"]
        sql+=" AND EXISTS(SELECT 1 FROM lecturer_subject_assignments a WHERE a.lecturer_user_id=cs.lecturer_user_id AND a.subject_id=cs.subject_id AND a.class_id=cs.class_id)"
    for field,value in [("cs.session_date>=",from_date),("cs.session_date<=",to_date),("cs.subject_id=",subject_id),
                        ("cs.class_id=",class_id),("cs.lecturer_user_id=",lecturer_id),("cs.semester=",semester),("c.academic_year=",academic_year)]:
        if value is not None:
            sql+=" AND "+field+"?"
            args.append(value.isoformat() if isinstance(value,date) else value)
    with database.connection() as db:
        return [dict(r) for r in db.execute(sql+" ORDER BY cs.session_date DESC,cs.scheduled_start_time",args)]


@router.get("/reports/attendance")
def attendance_report(user: dict=Depends(get_active_user),from_date: date | None=None,to_date: date | None=None,subject_id: int | None=None,class_id: int | None=None,lecturer_id: int | None=None,semester: int | None=None,academic_year: str | None=None,report_type: str=Query(default="detail",pattern="^(detail|student|subject|lecturer|class|department|daily|weekly|monthly|pending|low|cancelled)$")):
    if from_date and to_date and from_date>to_date:raise HTTPException(422,"Start date must not be after end date.")
    if user["role"]=="lecturer" and lecturer_id not in (None,user["id"]):raise HTTPException(403,"You can only view your own reports.")
    if user["role"]=="lecturer" and report_type=="lecturer":lecturer_id=user["id"]
    grouped=report_data(user,from_date,to_date,subject_id,class_id,lecturer_id,semester,academic_year,report_type)
    return {"rows":grouped,"count":len(grouped),"report_type":report_type,"generated_at":now_kolkata().isoformat(timespec="seconds")}


@router.get("/reports/attendance/export")
def export_report(user: dict=Depends(get_active_user),format: str=Query(default="csv",pattern=r"^(csv|xlsx|pdf)$"),from_date: date | None=None,to_date: date | None=None,subject_id: int | None=None,class_id: int | None=None,lecturer_id: int | None=None,semester: int | None=None,academic_year: str | None=None,report_type: str=Query(default="detail",pattern="^(detail|student|subject|lecturer|class|department|daily|weekly|monthly|pending|low|cancelled)$")):
    if from_date and to_date and from_date>to_date:raise HTTPException(422,"Start date must not be after end date.")
    if user["role"]=="lecturer" and lecturer_id not in (None,user["id"]):raise HTTPException(403,"You can only export your own reports.")
    if user["role"]=="lecturer" and report_type=="lecturer":lecturer_id=user["id"]
    rows=report_data(user,from_date,to_date,subject_id,class_id,lecturer_id,semester,academic_year,report_type)
    columns=(['name','identifier','subject','class_name','classes_conducted','attended','absent','pending','percentage'] if report_type not in ("detail","pending") else ["roll_number","full_name","department","class_name","semester","subject_code","subject_name","started_at","attendance_status","method","checked_at"])
    if report_type=="cancelled":columns=["session_id","session_date","scheduled_start_time","subject_name","subject_code","class_code","lecturer","cancellation_reason"]
    def safe(v):
        if v is None:return ""
        if isinstance(v,str) and v.lstrip().startswith(("=","+","-","@")):return "'"+v
        return v
    if format=="csv":
        output=StringIO(newline="");writer=csv.writer(output,quoting=csv.QUOTE_ALL);writer.writerow(columns)
        writer.writerows([[safe(row.get(col)) for col in columns] for row in rows])
        return Response(output.getvalue(),media_type="text/csv",headers={"Content-Disposition":"attachment; filename=attendance-report.csv"})
    if format=="xlsx":
        from openpyxl import Workbook
        book=Workbook();sheet=book.active;sheet.title="Attendance";sheet.append(columns)
        for row in rows:sheet.append([safe(row.get(col)) for col in columns])
        from openpyxl.utils import get_column_letter
        for i,col in enumerate(columns,1):
            sheet.column_dimensions[get_column_letter(i)].width=min(45,max(14,len(col)+3))
        sheet.freeze_panes="A2";sheet.auto_filter.ref=sheet.dimensions
        stream=BytesIO();book.save(stream)
        return Response(stream.getvalue(),media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",headers={"Content-Disposition":"attachment; filename=attendance-report.xlsx"})
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import landscape, letter
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph
    from reportlab.lib.styles import ParagraphStyle
    from html import escape
    stream=BytesIO();doc=SimpleDocTemplate(stream,pagesize=landscape(letter),title="Attendance report")
    header=ParagraphStyle("header",fontSize=7,leading=9,textColor=colors.white,fontName="Helvetica-Bold")
    body=ParagraphStyle("cell",fontSize=7,leading=9,splitLongWords=True)
    data=[[Paragraph(escape(c.replace("_"," ").title()),header) for c in columns]]+[
        [Paragraph(escape(str(safe(row.get(col)))),body) for col in columns] for row in rows]
    table=Table(data,repeatRows=1,colWidths=[doc.width/len(columns)]*len(columns));table.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),colors.HexColor("#172a45")),("TEXTCOLOR",(0,0),(-1,0),colors.white),("GRID",(0,0),(-1,-1),.25,colors.HexColor("#ccd4df")),("FONTSIZE",(0,0),(-1,-1),7),("ROWBACKGROUNDS",(0,1),(-1,-1),[colors.white,colors.HexColor("#f1f4f8")])]))
    doc.build([table]);return Response(stream.getvalue(),media_type="application/pdf",headers={"Content-Disposition":"attachment; filename=attendance-report.pdf"})
