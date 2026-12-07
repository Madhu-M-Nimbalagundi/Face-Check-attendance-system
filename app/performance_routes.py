"""Database-backed lecturer activity summaries and exports."""

from __future__ import annotations

import calendar
from datetime import date, timedelta
from io import BytesIO
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response

from . import database, timetable_routes
from .security import require_roles
from .timeutil import now_kolkata

admin_router = APIRouter(prefix="/api/admin/lecturer-performance", tags=["lecturer-performance"])
lecturer_router = APIRouter(prefix="/api/lecturer/performance", tags=["lecturer-performance"])


def _period(period: str, from_date: date | None, to_date: date | None) -> tuple[date, date]:
    today = now_kolkata().date()
    if period == "custom":
        if not from_date or not to_date or from_date > to_date:
            raise HTTPException(422, "A valid start and end date are required for a custom range.")
        if (to_date - from_date).days > 366:
            raise HTTPException(422, "Date range cannot exceed 367 days.")
        return from_date, to_date
    if from_date or to_date:
        raise HTTPException(422, "Use period=custom when providing dates.")
    if period == "today": return today, today
    if period == "week":
        start=today-timedelta(days=today.weekday())
        return start,start+timedelta(days=6)
    if period == "month":
        start=today.replace(day=1)
        return start,today.replace(day=calendar.monthrange(today.year,today.month)[1])
    raise HTTPException(422, "Period must be today, week, month, or custom.")


def _build_report(lecturer_id: int | None, period: str, from_date: date | None,
                  to_date: date | None, semester: int | None, academic_year: str | None) -> dict:
    start, end = _period(period, from_date, to_date)
    timetable_routes.materialize_scheduled_sessions(start,end)
    with database.connection() as db:
        lecturers = db.execute("""SELECT u.id lecturer_id,l.full_name lecturer_name,l.staff_code,u.email
          FROM lecturers l JOIN users u ON u.id=l.user_id WHERE (? IS NULL OR u.id=?) ORDER BY l.full_name""",(lecturer_id,lecturer_id)).fetchall()
        result=[]
        for lecturer in lecturers:
            lid=lecturer["lecturer_id"]
            sessions=db.execute("""SELECT cs.id,cs.attendance_session_id,cs.subject_id,s.subject_code,cs.subject_name,
              cs.class_id,c.code class_code,c.name class_name,cs.semester,c.academic_year,cs.session_date,
              cs.session_status status,cs.attendance_status,cs.actual_started_at started_at,cs.actual_ended_at ended_at,
              cs.scheduled_start_time,cs.scheduled_end_time,cs.created_at,cs.updated_at,cs.cancellation_reason
              FROM class_sessions cs JOIN subjects s ON s.id=cs.subject_id JOIN classes c ON c.id=cs.class_id
              WHERE cs.lecturer_user_id=? AND cs.session_date BETWEEN ? AND ? AND (? IS NULL OR cs.semester=?)
              AND (? IS NULL OR c.academic_year=?) ORDER BY cs.session_date DESC,cs.scheduled_start_time DESC,cs.id DESC""",
              (lid,start.isoformat(),end.isoformat(),semester,semester,academic_year,academic_year)).fetchall()
            subjects={}
            for row in sessions:
                key=(row["subject_id"],row["class_id"])
                item=subjects.setdefault(key,{"subject_id":row["subject_id"],"subject_code":row["subject_code"],
                    "subject_name":row["subject_name"],"class_id":row["class_id"],"class_code":row["class_code"],
                    "class_name":row["class_name"],"semester":row["semester"],"academic_year":row["academic_year"],
                    "conducted":0,"scheduled":0,"cancelled":0,"pending":0,"submitted":0,"sessions":[]})
                item["sessions"].append(dict(row))
                if row["status"]=="conducted":
                    item["conducted"]+=1
                    item["pending"]+=int(row["attendance_status"]=="pending")
                    item["submitted"]+=int(row["attendance_status"]=="submitted")
                elif row["status"]=="cancelled":item["cancelled"]+=1
                elif row["status"]=="scheduled":item["scheduled"]+=1
            rows=list(subjects.values())
            summary={"lecturer_id":lid,"lecturer_name":lecturer["lecturer_name"],"staff_code":lecturer["staff_code"],
                "email":lecturer["email"],"conducted":sum(x["conducted"] for x in rows),"scheduled":sum(x["scheduled"] for x in rows),
                "cancelled":sum(x["cancelled"] for x in rows),"attendance_pending":sum(x["pending"] for x in rows),
                "attendance_submitted":sum(x["submitted"] for x in rows),"subjects":sorted(rows,key=lambda x:(x["subject_code"],x["class_code"]))}
            if lecturer_id is not None:
                summary["activity"]=sorted([s for x in rows for s in x["sessions"]],key=lambda x:(x["session_date"],x["scheduled_start_time"]),reverse=True)
            result.append(summary)
        return {"filters":{"period":period,"from_date":start.isoformat(),"to_date":end.isoformat(),"semester":semester,"academic_year":academic_year},"lecturers":result}

def _filters(period: str, from_date: date | None, to_date: date | None, semester: int | None, academic_year: str | None):
    if semester is not None and not 1<=semester<=16: raise HTTPException(422,"Semester must be between 1 and 16.")
    return period,from_date,to_date,semester,academic_year


@admin_router.get("")
def admin_performance(period: Literal["today","week","month","custom"]="month",from_date: date|None=None,
                      to_date: date|None=None,semester: int|None=Query(default=None,ge=1,le=16),
                      academic_year: str|None=Query(default=None,min_length=4,max_length=12),
                      user: dict=Depends(require_roles("admin"))):
    return _build_report(None,*_filters(period,from_date,to_date,semester,academic_year))


@admin_router.get("/{lecturer_id}")
def lecturer_activity(lecturer_id: int,period: Literal["today","week","month","custom"]="month",
                      from_date: date|None=None,to_date: date|None=None,semester: int|None=Query(default=None,ge=1,le=16),
                      academic_year: str|None=Query(default=None,min_length=4,max_length=12),
                      user: dict=Depends(require_roles("admin"))):
    report=_build_report(lecturer_id,*_filters(period,from_date,to_date,semester,academic_year))
    if not report["lecturers"]: raise HTTPException(404,"Lecturer not found.")
    return report


@lecturer_router.get("")
def own_performance(period: Literal["today","week","month","custom"]="month",from_date: date|None=None,
                    to_date: date|None=None,semester: int|None=Query(default=None,ge=1,le=16),
                    academic_year: str|None=Query(default=None,min_length=4,max_length=12),
                    user: dict=Depends(require_roles("lecturer"))):
    return _build_report(user["id"],*_filters(period,from_date,to_date,semester,academic_year))


def _export(report: dict, kind: str) -> Response:
    rows=[]
    for lecturer in report["lecturers"]:
        for subject in lecturer["subjects"]:
            rows.append([lecturer["lecturer_name"],subject["subject_code"],subject["subject_name"],subject["class_code"],subject["conducted"],subject["scheduled"],subject["cancelled"],subject["pending"],subject["submitted"]])
    headers=["Lecturer","Subject code","Subject","Class","Conducted","Scheduled","Cancelled","Attendance pending","Attendance submitted"]
    if kind=="xlsx":
        from openpyxl import Workbook
        book=Workbook();sheet=book.active;sheet.title="Lecturer activity";sheet.append(headers)
        for row in rows: sheet.append(row)
        sheet.freeze_panes="A2";sheet.auto_filter.ref=sheet.dimensions
        output=BytesIO();book.save(output)
        return Response(output.getvalue(),media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",headers={"Content-Disposition":"attachment; filename=lecturer-performance.xlsx"})
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import landscape, letter
    from reportlab.platypus import SimpleDocTemplate,Table,TableStyle,Paragraph
    from reportlab.lib.styles import getSampleStyleSheet
    output=BytesIO();doc=SimpleDocTemplate(output,pagesize=landscape(letter),title="Lecturer performance report")
    data=[headers]+rows;table=Table(data,repeatRows=1)
    table.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),colors.HexColor("#243b57")),("TEXTCOLOR",(0,0),(-1,0),colors.white),("GRID",(0,0),(-1,-1),.35,colors.HexColor("#d7dee8")),("FONTSIZE",(0,0),(-1,-1),7),("VALIGN",(0,0),(-1,-1),"MIDDLE"),("ROWBACKGROUNDS",(0,1),(-1,-1),[colors.white,colors.HexColor("#f4f7fa")])]))
    doc.build([Paragraph("Lecturer Performance & Class Engagement",getSampleStyleSheet()["Title"]),table])
    return Response(output.getvalue(),media_type="application/pdf",headers={"Content-Disposition":"attachment; filename=lecturer-performance.pdf"})


@admin_router.get("/export/{kind}")
def export_admin(kind: Literal["xlsx","pdf"],period: Literal["today","week","month","custom"]="month",from_date: date|None=None,to_date: date|None=None,
                 semester: int|None=Query(default=None,ge=1,le=16),academic_year: str|None=None,user: dict=Depends(require_roles("admin"))):
    return _export(_build_report(None,*_filters(period,from_date,to_date,semester,academic_year)),kind)
