# Face Check Attendance System

**Developer:** Madhu M Nimbalagundi
**Copyright:** © 2026 Madhu M Nimbalagundi. All rights reserved.
**Repository name:** `face-check-attendance-system`

A local-first academic attendance management application for administrators and lecturers. It combines academic records, role-scoped attendance sessions, audit trails, downloadable reports, and optional consent-based face matching in one FastAPI application.

This is an independent implementation of an academic attendance system. It is presented as Madhu M Nimbalagundi's implementation; the source audit found no substantial source-code overlap with the earlier project. The application files in this repository are reserved to the copyright holder. Dependency licenses and notices remain separate; see [LICENSE](LICENSE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Development timeline

The earlier college mini-project was presented at a college exhibition in 2025. Madhu M Nimbalagundi independently implemented and enhanced this version in 2026. A December 2026 GitHub publication is planned, pending final review and approval; nothing has been published.

## Problem and objectives

Academic attendance often involves separate records for student enrollment, class delivery, attendance review, and reporting. This application brings those records into one role-scoped system. Its objectives are to make attendance counts traceable to conducted sessions, keep lecturer access within assigned classes, support auditable corrections, and provide an optional consent-based face-matching aid.

## What it does

- Provides one sign-in flow for administrators and lecturers, with Argon2 password hashing, server-side sessions, session expiry, login throttling, logout, and administrator-issued password reset tokens.
- Lets administrators manage departments, classes, subjects and warning thresholds, student records and subject enrollment, lecturer accounts and subject/class assignments.
- Provides administrators with a searchable student profile and institution-wide attendance overview, semester/year/date filters, subject histories, Excel/PDF reports, and reason-required corrections written to the audit log. Lecturer APIs remain restricted to assigned subject/class pairs at the server for attendance, histories, corrections, face enrollment, and reports.
- Lets administrators create recurring timetables with subject, assigned lecturer, class, room, day/time and effective dates. Lecturer timetable access is limited to their assignments. Schedule entries remain scheduled until a lecturer marks that date's class conducted.
- Adds an admin lecturer-performance view with today/week/month/custom date filters, semester and academic-year filters, subject/class breakdowns, individual session histories, pending/submitted counts, and PDF/Excel exports. Its Academic Reports dashboard combines institution-wide attendance, lecturer engagement, subject performance, pending submissions, and low-attendance warnings. Lecturer dashboards show only their own conducted activity, subject counts, submissions, and upcoming schedule.
- Lecturer activity endpoints enforce administrator-wide versus lecturer-self access on the backend. Each scheduled calendar occurrence is stored as a dated `class_sessions` row with a unique timetable/date constraint. Conducted and cancelled totals come from persisted session records; scheduled totals count persisted scheduled rows. A scheduled occurrence is not counted as conducted.
- Creates a unique conducted session only from an active timetable entry, records actual start time, initializes the eligible student roster, and records end/submission time when attendance is submitted. Ad hoc session creation is disabled; duplicate sessions for a timetable entry/date are rejected.
- Supports `present`, `late`, and `absent`; prevents duplicate student/session records; excludes cancelled sessions; and calculates attendance using only conducted sessions inside each student's enrollment window.
- Keeps attendance changes, account actions, and login attempts in an audit/activity trail.
- Provides student-wise, subject-wise, lecturer-wise, and session-detail reports with date, semester and academic-year filters. Excel and PDF exports use the selected filters and report type. Totals derive from unique conducted sessions and eligible student-session records.
- Shows database-backed pending-submission and low-attendance notifications, scoped to the signed-in role.
- Offers optional camera enrollment and face matching using OpenCV Haar detection and LBPH. Enrollment validates capture size, lighting, blur and exactly one detected face, then stores only a Fernet-encrypted LBPH histogram template (not a photograph). Matching is a preview; recording requires an explicit user confirmation and a server-side re-match. Unknown, poor-quality and duplicate attempts do not silently mark attendance. Profiles support a deletion date or authorized manual deletion.

Face matching is a convenience for taking attendance, not proof of identity. A lecturer should review matches and can correct records manually. Do not use biometric matching as the only basis for consequential decisions.

## Technology

- Python 3.11–3.13, FastAPI, Uvicorn
- SQLite with foreign keys and a versioned schema
- Vanilla JavaScript, HTML and CSS (served by the same backend; no separate frontend server)
- OpenCV-contrib and NumPy for face detection and LBPH matching
- Argon2, cryptography/Fernet, python-dotenv
- openpyxl and ReportLab for exports

Resolved dependency and asset notes are in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). `requirements.txt` contains supported version ranges. [requirements-lock.txt](requirements-lock.txt) pins the complete locally verified Python 3.13.15 Windows x64 environment; regenerate and audit a separate resolution for other platforms or Python versions.

## Architecture and database

One FastAPI/Uvicorn process serves the HTML, CSS, JavaScript, and JSON API from the same origin. Route modules separate authentication, administration, lecturer views, timetable operations, attendance, and reporting. Server-side dependencies enforce the admin and lecturer roles. SQLite stores users, academic structure, enrollments, timetable definitions, class sessions, attendance, login sessions, face profiles, and audit events. Foreign keys and unique constraints protect relationships and prevent duplicate student-session records and duplicate timetable sessions. Schema changes are versioned and migrations run during initialization. See [ARCHITECTURE.md](ARCHITECTURE.md) for the system design and current operational limits.

Attendance totals use unique conducted sessions and eligible student-session rows within enrollment dates. Cancelled sessions are excluded. A class on the recurring timetable is not counted as conducted. Scheduled occurrences are persisted as dated session rows, and custom report filters materialize occurrences for their selected date range.

## Screenshots

The Admin overview, Lecturer dashboard and class-session table were opened in Chrome with synthetic records during this local review. The screenshots were shown in the review but were not saved as repository image files. Add only exported browser captures made with synthetic records before a public release; never use real student photographs or attendance data.

## Documentation

- [Database guide](docs/DATABASE.md)
- [Windows setup guide](docs/WINDOWS_SETUP.md)
- [Architecture](ARCHITECTURE.md)
- [Third-party notices](THIRD_PARTY_NOTICES.md)

## Run on Windows

Open PowerShell in the project folder. Python 3.11–3.13 and a webcam are needed for camera use.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements-lock.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

Generate a biometric encryption key and add the printed value to `.env` as `FACE_ENCRYPTION_KEY` if you plan to use face enrollment. Keep `.env` private and back up the key securely; existing encrypted profiles cannot be read if the key is lost.

```powershell
python -m app.cli new-face-key
```

Create the initial administrator. The command prompts for a password (minimum 12 characters):

```powershell
python -m app.cli create-admin --email admin@your-institution.edu
```

Start the application:

```powershell
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000). The frontend and backend are served by the same process, so only one server is required. Camera permissions are requested by the browser after an explicit camera action; localhost is treated as a secure context by current browsers. Stop the server with `Ctrl+C`.

## Live face enrollment and recognition check

Use a consenting participant and a local development database only. Never enroll a person's face without informed consent and authorization. Enrollment stores only an encrypted LBPH histogram template; the captured frame is processed in memory and is not retained. Recognition shows a suggested match and requires the lecturer to review and confirm it. LBPH distance is a matching score, not an identity confidence or accuracy guarantee.

In PowerShell, from the project folder, install dependencies and configure a local key:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-lock.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
.\.venv\Scripts\python.exe -m app.cli new-face-key
notepad .env
```

Copy the generated key into the `FACE_ENCRYPTION_KEY` entry in `.env` and save it. Keep `.env` private. Create an administrator when the local database is empty, then add the fictional demo records:

```powershell
.\.venv\Scripts\python.exe -m app.cli create-admin --email admin@your-institution.edu
.\.venv\Scripts\python.exe -m app.cli seed-demo
```

Run the server in that PowerShell window:

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000` in Chrome or Edge, sign in as the administrator, and add an authorized consenting participant or use the fictional student record for non-biometric dashboard checks. For a live enrollment test, open **Students**, select the intended student, confirm consent and verify the participant against the institutional record in person, then capture one clear face. Sign in as a lecturer with an assigned class, open or conduct a class session, choose **Scan faces**, and hold the consenting participant's face in view. Review the returned name and roll number, then explicitly confirm or cancel. To test duplicate prevention, scan and confirm the same person again in that session. Remove the enrolled face profile when finished. The synthetic demo command creates fictional academic records but does not create face images or biometric templates.

If camera permission is denied, allow it for the localhost origin in the browser's site settings and retry. A physical webcam, browser permission and consented participant are required for the live camera path. Automated route tests do not verify camera hardware, browser permission prompts, lighting, or recognition accuracy. Stop the server with `Ctrl+C`.

The lockfile is for the locally tested Python 3.13.15 Windows x64 environment. For another supported Python version or platform, install the declared ranges from `requirements.txt` and run the suite. If PowerShell blocks environment activation, use the interpreter directly after creating the venv:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-lock.txt
.\.venv\Scripts\python.exe -m app.cli create-admin --email admin@your-institution.edu
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

## First-time setup and demo data

The SQLite database is created automatically at `var/academic.sqlite3` on first start. `ATTENDANCE_DATA_DIR` can point to another local folder. Do not commit the database or `.env`.

To populate a local demonstration environment with fictional names, sample academic records, and two synthetic attendance sessions, first create the administrator, then run:

```powershell
python -m app.cli seed-demo
```

The command prints a one-time temporary lecturer password and requires that lecturer to change it at first sign-in. No demo password is stored in the repository. It creates no face photographs or biometric templates. Do not seed demo records into a production database.

Other local account recovery command (prompts for a replacement password and revokes active sessions):

```powershell
python -m app.cli set-password --email admin@your-institution.edu
```

Password reset tokens are issued by an administrator and must be delivered to the account holder through a trusted channel. This app does not send reset emails.

## Typical workflow

1. Sign in as the administrator and create a department, class, subject, students and lecturer.
2. Enroll students in the subject with the correct start date, assign the lecturer to the subject/class pair, then create the recurring class under **Timetable**.
3. Sign in as the lecturer, open **My timetable**, select today's date, and mark the scheduled class conducted. Scheduled timetable entries alone do not count toward attendance.
4. Review the roster in **Attendance**, record or verify attendance, then submit it to record the actual class end and submission time. Corrections are audit logged.
5. Admins can use **Lecturers** for filtered lecturer engagement and individual activity, **Academic reports** for the institution overview, and **Reports** for student, subject, lecturer or session detail views and exports.

Face enrollment requires `FACE_ENCRYPTION_KEY`. Administrators can set an optional deletion date during enrollment or remove a face profile from the student directory; the scoped `DELETE /api/students/{student_id}/face` endpoint is also available. A retention date may be set at enrollment; expired profiles are purged during application startup. Deleting a face profile does not delete academic attendance records.

## Configuration and privacy

`.env.example` lists supported environment variables:

- `ATTENDANCE_DATA_DIR`: local database directory (default `./var`)
- `SESSION_COOKIE_SECURE`: set `true` when serving through HTTPS; keep `false` for local HTTP development
- `FACE_ENCRYPTION_KEY`: Fernet key for biometric templates; leave blank to disable face enrollment. Generate one with `python -m app.cli new-face-key` and store it only in the ignored `.env`.

The app sets same-site, HTTP-only session cookies and same-origin checks for state-changing API calls. It sets restrictive browser security headers and limits request bodies to 8 MB. For actual institutional deployment, configure HTTPS, secure backups, retention policy, access monitoring and jurisdiction-specific privacy/biometric compliance. The local development configuration is not a hardened production deployment.

## Tests

Install development dependencies and run the suite:

```powershell
python -m pip install -r requirements-dev.txt
python -m unittest discover -s tests -v
```

The nine unittest cases cover schema initialization/migration and core service/API behavior, including recognition preview leaving attendance untouched, confirmed attendance recording once, duplicate confirmation rejection, unknown/no-face/multiple-face and poor-quality handling, enrollment consent and identity checks, missing/invalid encryption keys, encrypted-template reload, authentication, roles, academic records, attendance calculations, corrections, cancellations, persistent class sessions, lecturer performance and exports. Live camera hardware and recognition accuracy are not covered by automated tests; they require a consented on-device evaluation. Automated tests call route/service functions directly and are not a browser end-to-end suite.

## Security, privacy, and tested limits

New enrollment stores a Fernet-encrypted versioned LBPH histogram template in the local SQLite database; it does not store the submitted camera photo or continuous footage. Legacy encrypted photo records are converted only when the original key can decrypt them and one face can be extracted; keep a protected pre-migration backup. Face detection uses OpenCV Haar cascades. Matching uses OpenCV LBPH-style histogram comparison with a configured maximum distance of 65. This threshold is a development setting, not an accuracy or identity guarantee. Face enrollment requires consent and can be deleted; camera hardware and recognition performance still require a consented device-level evaluation. The automated suite is not a full browser end-to-end suite. A prior synthetic-data Chrome pass verified Admin and Lecturer login, dashboards, navigation, session tables and a status filter; responsive mobile sizing, all forms and exports still need full browser verification. This local academic prototype has not had an independent penetration test or production biometric/privacy review.

## Future improvements

- Complete browser end-to-end, mobile viewport and export-download coverage, and save a verified screenshot set using synthetic data.
- Pin and review a release dependency set and generate a complete environment-specific license inventory.
- Complete a consented camera evaluation and independent security/privacy review before institutional deployment.

## Project layout

```text
app/
  admin_routes.py       Administrator records and audit endpoints
  attendance_routes.py  Sessions, corrections, face enrollment and exports
  auth_routes.py        Login, sessions, password change and reset
  database.py           Versioned SQLite schema and query helpers
  lecturer_routes.py    Lecturer dashboard, scope and student history
  performance_routes.py Lecturer performance summaries, permissions and exports
ARCHITECTURE.md          System architecture and operational limits
  recognition.py        OpenCV detection and LBPH matcher
  security.py           Password hashing, sessions, throttling and roles
  static/               Same-origin responsive web application
  cli.py                Admin setup and synthetic demo commands
docs/                   Public technical database documentation
tests/                  Synchronous database and route/service tests
requirements-lock.txt   Exact verified Windows/Python environment snapshot
var/                    Local runtime data; excluded from version control
```

The database schema is currently version 5. A future schema change requires an explicit migration; the app intentionally raises an error rather than silently altering a database with an unknown version.

## Suggested GitHub listing

**Description:** Local-first academic attendance management with role-scoped access, reports, audit history, and optional consent-based face matching.

**Topics:** `attendance-management`, `face-recognition`, `python`, `fastapi`, `sqlite`, `opencv`, `academic-management`, `privacy`

**Attribution:** Madhu M Nimbalagundi is the developer listed for this independent rebuild. The earlier project is not presented as this implementation's authorship. Third-party software retains its respective licenses and notices.
