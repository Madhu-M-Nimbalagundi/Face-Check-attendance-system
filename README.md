# Face Check Attendance System

Face Check Attendance System is an academic attendance management application built with Python, FastAPI and OpenCV. It combines class scheduling, consent-based facial recognition, manual attendance correction and reporting in a local web application.

**Developer:** Madhu M Nimbalagundi

## Features

- Administrator and lecturer accounts with server-side access control.
- Departments, subjects, classrooms, student registration, recoverable archiving and semester promotion.
- Timetables, dated class sessions, camera assignments and scheduled checkpoints.
- Guided three-view face enrollment, image quality validation and duplicate identity review.
- Automatic attendance credit for eligible completed checkpoints, with late and uncertain results routed for review.
- Student attendance graphs, subject and lecturer reports, PDF and Excel exports, and audit history.

## Technology stack

| Component | Technologies |
| --- | --- |
| Backend | Python, FastAPI, Uvicorn |
| Frontend | HTML, CSS, JavaScript |
| Database | SQLite |
| Face recognition | OpenCV Haar cascades, LBPH, NumPy |
| Security | Argon2, Fernet encryption, role-based authorization |
| Reporting | openpyxl, ReportLab |
| Testing | unittest, HTTPX, Playwright |

## Architecture

```mermaid
flowchart TD
    Staff["Administrator / Lecturer"] --> UI["Browser interface"]
    UI -->|"HTTP API + session cookie"| API["FastAPI"]
    API --> Academic["Academic records and reports"]
    API --> Enrollment["Face enrollment"]
    Camera["Configured classroom camera"] --> Checkpoint["Checkpoint worker"]
    Enrollment --> Vision["Haar detection and LBPH"]
    Checkpoint --> Vision
    Vision --> Policy["Session mapping, eligibility and review"]
    Academic --> DB[("SQLite")]
    Enrollment --> DB
    Policy --> DB
    DB --> Reports["Attendance graphs, PDF and Excel"]
```

The browser handles enrollment and staff interaction. A single local Uvicorn process serves the API and interface and runs the checkpoint worker. See [architecture notes](docs/ARCHITECTURE.md) for the code organization.

## Database design

```mermaid
erDiagram
    DEPARTMENTS ||--o{ CLASSES : contains
    DEPARTMENTS ||--o{ SUBJECTS : offers
    CLASSES ||--o{ STUDENTS : contains
    STUDENTS ||--o{ SUBJECT_ENROLLMENTS : enrolls
    SUBJECTS ||--o{ SUBJECT_ENROLLMENTS : includes
    LECTURERS ||--o{ LECTURER_SUBJECT_ASSIGNMENTS : teaches
    SUBJECTS ||--o{ LECTURER_SUBJECT_ASSIGNMENTS : assigned
    CLASSES ||--o{ LECTURER_SUBJECT_ASSIGNMENTS : assigned
    CLASSES ||--o{ CLASS_SESSIONS : schedules
    SUBJECTS ||--o{ CLASS_SESSIONS : lesson
    CLASS_SESSIONS ||--o| ATTENDANCE_SESSIONS : links
    ATTENDANCE_SESSIONS ||--o{ ATTENDANCE_RECORDS : records
    STUDENTS ||--o{ ATTENDANCE_RECORDS : receives
    STUDENTS ||--o| FACE_PROFILES : consents
    CHECKPOINT_RULES ||--o{ CHECKPOINT_RUNS : executes
    CHECKPOINT_RUNS ||--o{ RECOGNITION_EVENTS : observes
    CHECKPOINT_RUNS ||--o{ REVIEW_CASES : flags
```

The versioned SQLite schema maintains enrollment periods, dated sessions, attendance records, encrypted face profiles and audit history. See [database documentation](docs/DATABASE.md) for additional tables and migration details.

## Installation (Windows)

Use an authorized local copy of the repository. Python 3.13 is used in the examples. Open PowerShell in the project directory.

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
.\.venv\Scripts\python.exe -m app.cli init-db
.\.venv\Scripts\python.exe -m app.cli create-admin --email admin@example.invalid
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Choose your own administrator email and a password of at least 12 characters. Copy the environment template only on initial setup. Open [http://127.0.0.1:8000](http://127.0.0.1:8000). Use Ctrl+C to stop the server.

### Optional sample data and camera setup

After creating an administrator in an empty database, run:

```powershell
.\.venv\Scripts\python.exe -m app.cli seed-sample
```

The command creates fictional students, subjects and manual attendance records for exploring the reporting features. It is idempotent and refuses a nonempty academic workspace without its seed marker. It creates zero biometric profiles or recognition events.

To enable face enrollment, generate a local encryption key with `.\.venv\Scripts\python.exe -m app.cli new-face-key`, set FACE_ENCRYPTION_KEY in the private .env file and restart. Configure an actual device in Camera Settings. Set CHECKPOINT_CAMERA_ENABLED=true only when using the local checkpoint camera service. See the [Windows setup guide](docs/WINDOWS_SETUP.md).

## Usage

1. Sign in as an administrator. Create departments, classes, subjects, classroom assignments, lecturer accounts and student enrollments.
2. Use **Semester Management** to preview and promote cohorts. Historical attendance and enrollment periods are preserved.
3. Register students and obtain consent before collecting the three face views. Haar detection identifies face crops; LBPH histograms are encrypted and stored for matching.
4. Schedule attendance checkpoints for assigned lessons. The worker checks recognition confidence, session mapping, active enrollment and timing. Completing an eligible checkpoint credits valid in-time matches once per student and lesson. Late or uncertain evidence may require review.
5. Open **Students → Attendance graphs & overview** to inspect an individual student's overall and subject-wise attendance. Use **Attendance Reports** for filtered reports and exports. Lecturers can access their assigned classes and records.

## Screenshots

The following screenshots use fictional sample records.

| Student management | Student attendance |
| --- | --- |
| ![Student records](docs/screenshots/students.png) | ![Attendance graphs](docs/screenshots/student-attendance.png) |

<details>
<summary>Mobile semester promotion</summary>

![Semester promotion on mobile](docs/screenshots/semester-mobile.png)

</details>

## Testing

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -m compileall -q app tests tools
```

The browser checks require an existing Microsoft Edge installation. Run `python -m tools.browser_smoke` and `python -m tools.browser_student_management_smoke` from the activated project environment. The optional `python -m tools.browser_live_smoke --automatic` uses synthetic recognition inputs.

Local Windows verification passed 82 automated tests, a fresh dependency installation, Python and JavaScript syntax checks, application startup and three isolated Edge workflows. Browser tests exercised administrator and lecturer navigation, student management, reports and automatic attendance with synthetic recognition inputs. Physical webcam accuracy was outside this verification. The offline browser tests reused an installed Playwright environment.

## Security and privacy

Passwords are hashed with Argon2, session cookies are HttpOnly and state-changing requests are origin-checked. The server enforces role-based permissions. Face templates are encrypted with Fernet and require consent. Keep the local database, encryption key, credentials and attendance exports private. HTTPS and institutional data-retention rules require additional configuration before use beyond localhost.

## Limitations and future improvements

- Haar detection and LBPH matching are sensitive to lighting, pose and camera quality. Reliable liveness detection and multi-person accuracy require independent evaluation.
- Physical camera availability and permissions depend on the host.
- SQLite and the single-worker scheduler are designed for local operation. Larger deployments require concurrency, capacity and operational testing.
- Future work includes evaluated recognition and liveness methods, broader accessibility checks, and stronger deployment and privacy controls.

## License

Copyright © 2026 Madhu M Nimbalagundi. All rights reserved. See [LICENSE](LICENSE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for applicable terms and dependency notices.
