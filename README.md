# Face Check Attendance System

**Smart Attendance System with role-based workflows and optional face matching**

**Madhu M Nimbalagundi · © 2026**

I built this project to make academic attendance traceable to actual class sessions, with separate administrative and lecturer workflows. Administrators manage academic records and institution-wide reports. Lecturers conduct their assigned sessions and review attendance; authorized users can also use an optional face-matching aid before confirming a record.

The application is a local-first academic project built with FastAPI, SQLite, and a responsive browser interface. Face recognition is a convenience feature, not identity proof: every suggestion requires authorized-user review and explicit confirmation.

## Problem and goals

Attendance data is useful only when it is linked to the right students, subjects, enrollment periods, and classes that actually took place. A recurring timetable represents a plan; it should not by itself increase conducted-class counts. This system stores dated class-session records, makes attendance changes auditable, scopes lecturer access to assigned classes, and generates reports from database records.

The project aims to:

- Keep scheduled, conducted, and cancelled classes distinct.
- Tie each attendance record to one student and one conducted session.
- Give administrators institution-wide reports while limiting lecturers to assigned classes.
- Support manual attendance and an optional consent-based face-matching workflow.
- Keep corrections and important account/attendance actions in an audit history.

## Features

- **Academic administration:** manage departments, classes, semesters, subjects, warning thresholds, students, lecturer accounts, subject enrollment, and lecturer assignments.
- **Dated class sessions:** recurring timetable entries materialize into dated database records. Lecturers mark a scheduled class conducted; administrators can review or cancel records. A schedule entry alone is never counted as a conducted class.
- **Attendance:** create an eligible roster when a class is conducted; record present, late, or absent; submit a roster; require a reason for corrections; prevent duplicate student/session records.
- **Student attendance overview:** search by name or roll number; inspect semester, academic-year, and date-filtered attendance; open date-wise subject history; export reports to Excel or PDF.
- **Lecturer engagement and reports:** review conducted, scheduled, and cancelled activity, pending/submitted attendance, and subject-wise activity. Reports include student, subject, lecturer, and session views.
- **Dashboards and notifications:** show database-backed totals, low-attendance warnings, upcoming classes, and pending attendance submissions, scoped to the signed-in role.
- **Optional face matching:** enroll one clear face after consent and operator identity verification; process webcam frames locally; preview the suggested student and matching distance; require explicit lecturer confirmation before recording attendance.
- **Audit history:** record attendance corrections, face enrollment/confirmation, sign-in activity, and other important administrative actions.

## Technology

| Area | Technology |
|---|---|
| Backend and API | Python, FastAPI, Uvicorn |
| Data | SQLite with foreign keys, constraints, indexes, and versioned schema initialization |
| Browser interface | HTML, CSS, and vanilla JavaScript served by the FastAPI application |
| Face pipeline | OpenCV-contrib Haar cascade detection and LBPH histogram comparison; NumPy arrays |
| Authentication and protection | Argon2 password hashing, opaque server-side sessions, Fernet encryption, same-origin checks, and security headers |
| Reports | openpyxl for Excel and ReportLab for PDF |
| Tests | Python `unittest`, synthetic records, and mocked image frames |

`requirements-lock.txt` captures the tested Windows x64 / Python 3.13.15 environment. `requirements.txt` contains supported package ranges. Third-party package and bundled-asset notices are in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Architecture

One Uvicorn process serves both the browser UI and JSON API from the same origin. The browser does not access SQLite directly; FastAPI authenticates and authorizes each request, validates input, then reads or updates the database.

```text
Browser (HTML/CSS/JavaScript)
          │ same-origin API requests
          ▼
FastAPI routes ── authentication and role checks
          │
          ├── SQLite records and audit events
          └── OpenCV detection/matching for face workflows
```

Route modules separate authentication, administration, lecturer views, attendance, timetables, and performance reports. See [ARCHITECTURE.md](ARCHITECTURE.md) for the design and operational limits.

## How attendance works

1. An administrator creates academic records, enrolls students in subjects, assigns lecturers, and defines a timetable.
2. The application materializes dated `class_sessions` records for scheduled occurrences.
3. The assigned lecturer marks a scheduled class conducted. The backend creates an attendance session and roster for eligible students.
4. The lecturer records attendance manually or scans faces. A scan returns a suggestion only; attendance remains unchanged.
5. On confirmation, the server processes the frame again, checks the selected student against the match and roster, rechecks the session and duplicate status, then writes the attendance record and audit event.
6. The lecturer submits the roster. Conducted totals are calculated from unique conducted sessions; cancelled and merely scheduled sessions are excluded.

## Face enrollment and matching

The browser captures a single frame only after the operator starts the camera. Enrollment asks for participant consent and in-person verification of the selected student record. The server requires exactly one detected face and checks capture dimensions, brightness, and blur. It converts a grayscale face crop to an LBPH histogram and encrypts the versioned template with Fernet before storing it in SQLite. New raw camera frames and continuous footage are not stored.

During scanning, frames are sent to the local same-origin recognition API one at a time. OpenCV compares the query histogram against decrypted enrolled templates. The configured maximum LBPH distance is 65; a lower value is closer under this metric. This distance is not a probability, confidence value, or accuracy guarantee. Unknown matches and poor captures do not mark attendance. The lecturer must review and confirm a suggested student, and the server rechecks the frame before recording attendance.

The software cannot independently establish legal identity during first enrollment; an authorized operator must verify the participant in person. Browser permission prompts, physical camera behavior, lighting, and recognition accuracy require on-device testing with a consenting participant.

## Database overview

The schema is currently version 5 and is initialized by `app/database.py`. Important relationships include:

- `departments`, `classes`, and `subjects` define the academic structure.
- `students` refer to a department and class; `subject_enrollments` link students to subjects and enrollment dates.
- `users` hold sign-in accounts; `lecturers` extend lecturer accounts. `lecturer_subject_assignments` define permitted subject/class pairs.
- `timetable_entries` define recurring schedules; `class_sessions` store dated scheduled, conducted, or cancelled occurrences.
- `attendance_sessions` hold a roster; `attendance_records` link a student to a session. Their `(session_id, student_id)` primary key prevents duplicate records.
- `face_profiles` store Fernet-encrypted LBPH templates, consent time, and an optional deletion date. The database column retains the legacy name `encrypted_image`; new enrollments store a template, not a photograph.
- `login_sessions`, `login_activity`, `login_attempts`, `password_reset_tokens`, and `audit_logs` support authentication, throttling, and traceability.

See the [database guide](docs/DATABASE.md) for schema details and attendance calculations.

## Project structure

```text
app/
  admin_routes.py          Admin records and management endpoints
  attendance_routes.py     Attendance, face enrollment/matching, and reports
  auth_routes.py            Sign-in, sessions, password changes, and reset tokens
  database.py               SQLite schema, migrations, and data helpers
  lecturer_routes.py        Lecturer dashboard and scoped views
  performance_routes.py     Lecturer activity reports and exports
  recognition.py             OpenCV detection and LBPH matching
  security.py                Passwords, sessions, throttling, and role checks
  timetable_routes.py        Timetables and dated class-session workflows
  static/                    Browser application (HTML, CSS, JavaScript)
  cli.py                     Admin setup and synthetic demo commands
docs/
  DATABASE.md                Database structure and relationships
  WINDOWS_SETUP.md           Windows installation and run guide
tests/
  test_database.py            Schema and migration tests
  test_platform_api.py        API/service tests using synthetic data
ARCHITECTURE.md               System design and operational limits
GITHUB_METADATA.md            Suggested GitHub description and topics
THIRD_PARTY_NOTICES.md        Dependency and bundled-asset notices
```

## Windows installation and setup

Use PowerShell in the project folder. The exact lockfile is for Python 3.13.15 on Windows x64.

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements-lock.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

To enable face enrollment, generate a key and put its output into `.env` as `FACE_ENCRYPTION_KEY`:

```powershell
python -m app.cli new-face-key
notepad .env
```

Keep `.env` and the key private. Losing the key prevents stored face templates from being decrypted. For another supported Python version or platform, install `requirements.txt` and run the tests before use.

Create the first administrator for a new local database; the command prompts for a password of at least 12 characters:

```powershell
python -m app.cli create-admin --email admin@your-institution.edu
```

Optional fictional academic data can be added after the administrator is created:

```powershell
python -m app.cli seed-demo
```

The demo command prints a temporary lecturer password once and requires a password change on first sign-in. It creates no face photographs or templates. Do not seed demo records into an institutional database.

## Environment configuration

The real `.env` is local-only. `.env.example` contains safe defaults:

| Variable | Purpose | Local default |
|---|---|---|
| `ATTENDANCE_DATA_DIR` | Directory for the SQLite database and runtime data. | `./var` |
| `SESSION_COOKIE_SECURE` | Adds the cookie `Secure` attribute when served over HTTPS. | `false` for local HTTP |
| `FACE_ENCRYPTION_KEY` | Fernet key for face templates; leave blank to disable face enrollment. | blank |

Set `ATTENDANCE_DATA_DIR` before starting Uvicorn if you want the database outside the repository. For HTTPS deployment, set `SESSION_COOKIE_SECURE=true`. Keep the face key backed up securely and separate from source code and database backups.

## Run the application

```powershell
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000). The backend and browser application use this one server. Stop it with `Ctrl+C`. Camera permissions are requested only after an enrollment or scan action; modern browsers treat localhost as a secure context.

See the [Windows setup guide](docs/WINDOWS_SETUP.md) for the longer setup walkthrough and dependency notes.

## Run tests

```powershell
python -m pip install -r requirements-dev.txt
python -m unittest discover -s tests -v
```

The suite covers schema initialization and migration, authentication and roles, attendance calculations, class sessions, reporting, enrollment consent/key handling, mocked recognition outcomes, template encryption/reload, confirmation, and duplicate prevention. The tests use temporary SQLite databases and synthetic or mocked frames; they do not test physical webcam hardware or recognition accuracy. These route/service tests are not a full browser end-to-end suite.

## Security and privacy

- Passwords are hashed with Argon2. Session tokens are random and only their hashes are stored in the database; cookies are HttpOnly and SameSite=Strict.
- Admin and lecturer permissions are checked in backend routes. Lecturer access is scoped to assigned subject/class pairs.
- Mutating API requests require same-origin headers. The application sets a content security policy and other browser security headers and limits request bodies.
- Face templates use Fernet encryption with `FACE_ENCRYPTION_KEY`. The local SQLite database itself is not encrypted.
- New camera frames are handled in memory and not retained as photographs or video. Use consent, verify identity in person, and delete templates when no longer required.
- `.gitignore` excludes local databases, environment files, runtime data, face images/video, backups, virtual environments, caches, and personal learning materials. Never commit real attendance data or biometric information.
- For deployment beyond local development, configure HTTPS and secure cookies, protected backups, access monitoring, key management, a retention policy, and applicable biometric/privacy safeguards.

This is an academic prototype, not a production-hardened service or an independently audited biometric system.

## Current limitations and next steps

Automated tests and local browser checks cover core application behavior and the Admin/Lecturer dashboards. A physical webcam evaluation with a consenting participant, browser camera-permission edge cases, full browser end-to-end coverage of every form/export, independent security testing, and institutional privacy review remain to be completed before institutional deployment. The project does not send email; password reset tokens must be delivered through a separate trusted channel.

Potential improvements include a repeatable browser end-to-end suite, a documented operational backup/retention process, and a consented device evaluation across lighting and camera conditions.

## License

The project’s original source and documentation are **All Rights Reserved** under [LICENSE](LICENSE). This does not change the separate licenses of dependencies and bundled components; see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
