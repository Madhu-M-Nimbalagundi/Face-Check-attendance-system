# Database Guide

The application uses a local SQLite database at `var/academic.sqlite3` by default. Set `ATTENDANCE_DATA_DIR` before starting the app to store its files in a different local directory. Foreign keys are enabled on every connection, and schema version 5 is applied by `app.database.initialize()`.

## Academic and identity tables

| Table | Purpose |
|---|---|
| `roles`, `users` | Fixed roles and sign-in accounts; password hashes use Argon2. |
| `departments`, `classes`, `subjects` | Institutional structure; a class and subject carry semester and year information. |
| `students`, `lecturers` | Student records and lecturer profiles linked to user accounts. |
| `subject_enrollments` | Student-to-subject membership and effective date interval. |
| `lecturer_subject_assignments` | Authorized lecturer, subject and class combinations. |
| `timetable_entries` | Recurring weekday/time rule with effective dates, room, lecturer, subject and class. |

## Class and attendance tables

`class_sessions` is the dated class activity record. It stores a unique row ID; optional timetable and attendance-session links; lecturer, subject, class and semester; calendar date; planned start/end; actual start/end; `scheduled`, `conducted` or `cancelled` status; `pending` or `submitted` attendance state; cancellation reason; and timestamps. The unique `(timetable_entry_id, session_date)` constraint prevents a recurring timetable occurrence from creating duplicate dated rows. A unique `attendance_session_id` links at most one attendance roster to a class session.

`attendance_sessions` stores the attendance roster's operating state and actual timestamps. `attendance_records` has a composite primary key `(session_id, student_id)`, so a student has at most one record per session. Its status is `present`, `late` or `absent`; method is `face` or `manual`; check-in time is optional.

Database triggers mirror attendance-session inserts and state changes into `class_sessions`. This keeps the current class-session view aligned with older attendance operations. Scheduled rows are created when a timetable is saved and extended across a rolling horizon at startup. A custom date-range report materializes the corresponding occurrences for that range. A scheduled row remains scheduled until a lecturer conducts it or an administrator cancels it.

## Security and audit tables

| Table | Purpose |
|---|---|
| `login_sessions` | Hash of an opaque browser token and expiration metadata. |
| `login_attempts` | Time-window rate limiting by hashed email/IP fingerprint. |
| `login_activity` | Successful/failed sign-in activity and hashed network fingerprint. |
| `password_reset_tokens` | Hashed, expiring, single-use reset token. |
| `audit_logs` | Actor, action, entity, JSON details and timestamp. |
| `face_profiles` | Fernet-encrypted LBPH histogram template, consent timestamp and optional deletion date. The legacy column name `encrypted_image` remains for compatibility; new enrollments store a versioned template payload, not a photograph. |
| `schema_version` | Database migration version. |

The local SQLite file itself is not encrypted. The face template field is Fernet-encrypted using `FACE_ENCRYPTION_KEY`; there is no fallback key, so enrollment fails closed when the key is missing or invalid. Keep that key outside source control and separate from database backups. New camera frames are processed in memory and discarded; the app does not store photographs or continuous footage. A legacy local database may still contain encrypted photographs from earlier versions; on startup, if its original key is available, the matcher converts a decodable one-face legacy enrollment to a template. Keep a protected backup before migration. If conversion cannot complete, the legacy record is skipped and not used for matching. The application does not include automatic off-device backups or a production retention scheduler. The LBPH comparison uses OpenCV's alternative chi-square histogram metric and rejects scores above `MAX_DISTANCE=65`; this threshold has not been calibrated for institutional decisions and does not imply a target accuracy.

Face templates are removed by an authorized user through the student record's **Delete face** action or automatically at the stored `delete_after` date when the application starts. Deletion writes an audit event and rebuilds the in-memory matcher. Because SQLite is not whole-file encrypted, use full-disk encryption and protect copies/backups. A future HTTPS deployment also needs secure cookies, TLS termination, key rotation/management, operational backup retention and a documented biometric deletion process.

## Attendance calculation

Attendance reports count unique sessions whose status is `conducted`, then join eligible enrolled students and their unique attendance record. Sessions outside the enrollment date range and cancelled sessions are excluded. `present` and `late` count as attended; `absent` counts as missed. A class session with `attendance_status='pending'` still counts as conducted, but student-level attendance is only complete after its roster has been submitted and reviewed.

## Data safety

Use synthetic values when demonstrating or testing. Never commit `var/`, `.env`, face images, biometric templates, or institution data. Before migrating a real local database, make an offline copy and verify the restored copy independently.
