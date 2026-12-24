# Database and data lifecycle

SQLite is initialized by app/database.py and versioned migrations in app/migrations_v6.py through app/migrations_v10.py. Additional feature tables are initialized by the feature modules. The database is academic.sqlite3 under ATTENDANCE_DATA_DIR. Foreign keys are enabled on every connection, WAL supports local concurrency, and pre-upgrade backups protect earlier schemas.

| Records | Purpose |
| --- | --- |
| users, roles, lecturers, login_sessions | Scoped staff identities and hashed sessions |
| departments, classes, subjects, subject_enrollments | Academic structure, enrollment periods and current class |
| lecturer_subject_assignments, timetable_entries, class_sessions | Assigned teaching and dated session lifecycle |
| attendance_sessions, attendance_records | Conducted lesson data and one record per session/student |
| checkpoint_rules, checkpoint_mappings, checkpoint_runs, checkpoint_run_sessions | Camera scheduling and run-to-lesson mappings |
| recognition_events, review_cases, automatic_checkpoint_evidence | Candidate evidence, completion policy and review |
| face_profiles, face_identity_reviews | Encrypted biometric templates and conflict review |
| audit_logs, login_activity, password_reset_tokens | Security and correction history |

Overall and subject-wise reports are calculated from the selected eligible finalized records. Preserve the original database and the corresponding encryption key separately. Do not publish SQLite files, WAL/SHM files, backups or any biometric exports. Use a fresh data directory when testing or seeding fictional records.
