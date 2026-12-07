# Face Check Attendance System — Architecture

## Architecture

- One FastAPI process serves the responsive browser application and API from the same origin.
- SQLite is the local data store. A versioned schema initializer creates normalized institution, identity, enrollment, attendance, session, login, and audit tables.
- Passwords use Argon2id hashes. Browser sessions use random opaque tokens; only token hashes are stored in SQLite. Cookies are HttpOnly, SameSite=Strict, and expire server-side.
- Mutating browser requests require same-origin headers. Login attempts are throttled by an identifier/IP-derived key.
- Every admin and lecturer API route is guarded server-side. Lecturer queries are scoped to assigned subject/class pairs.
- Attendance uses conducted sessions, effective enrollment dates, unique session/student records, Asia/Kolkata timestamps, status values (present/late/absent), and audit events for corrections.
- Recurring timetable definitions store a weekday, time, class, subject, lecturer, and effective date range. Dated occurrences are materialized into `class_sessions` rows with a unique timetable/date constraint. Scheduled rows remain scheduled until a lecturer conducts or an authorized administrator cancels them.
- `class_sessions` is the canonical dated class activity record. It links to an optional attendance session and stores lecturer, subject, class, semester, date, scheduled and actual times, session status, attendance status, and cancellation reason. Database triggers keep it synchronized with attendance-session operations.
- The normalized database includes departments, classes, students, lecturers, subjects, enrollments, lecturer assignments, timetable entries, class sessions, attendance sessions and records, users, login sessions, face profiles, and audit logs. Foreign keys enforce relationships; unique keys prevent duplicate assignments, enrollment periods, attendance rows, timetable sessions, and timetable/date session rows.
- Face enrollment is optional and consent-gated. OpenCV Haar cascades locate a face; OpenCV LBPH histograms are encrypted before database storage. Camera frames are processed in memory and discarded. Attendance recognition is preview-only until an authorized user confirms; the server rechecks the captured frame before recording. Manual attendance remains available when face matching is not configured.
- Static UI panels render real API data and expose only actions supported by the API. Exports are generated from filtered authorized data.

## Operational limits

The application is a local academic prototype. Automated tests exercise route and service functions directly; a synthetic-data browser pass verifies Admin and Lecturer sign-in, dashboards, navigation, session tables, and filters, but does not cover every form or export workflow. Camera hardware and recognition accuracy, independent security testing, a production backup/retention policy, and institutional biometric/privacy review remain outside the current verification. Email delivery is not configured; account recovery uses an administrator-issued, expiring, single-use reset token, with a local CLI recovery path for a locked-out administrator. The default session cookie is not Secure for localhost; set `SESSION_COOKIE_SECURE=true` when deploying behind HTTPS. Production TLS, proxy trust, and deployment hardening are not configured here.
