"""Version 6 migration. Keep the old attendance table as a recovery reference."""

def upgrade(db):
    version = db.execute("SELECT version FROM schema_version LIMIT 1").fetchone()[0]
    if version == 6:
        return
    if version != 5:
        raise RuntimeError("Unsupported database version.")
    db.execute("ALTER TABLE attendance_records RENAME TO attendance_records_v5")
    db.execute("""CREATE TABLE attendance_records(
      session_id INTEGER NOT NULL REFERENCES attendance_sessions(id) ON DELETE CASCADE,
      student_id INTEGER NOT NULL REFERENCES students(id),
      status TEXT NOT NULL CHECK(status IN ('pending','late_pending','present','late','absent')),
      method TEXT NOT NULL CHECK(method IN ('face','manual','checkpoint')),
      checked_at TEXT, marked_by INTEGER NOT NULL REFERENCES users(id), updated_at TEXT NOT NULL,
      reason TEXT, finalized_at TEXT, PRIMARY KEY(session_id,student_id))""")
    db.execute("""INSERT INTO attendance_records(session_id,student_id,status,method,checked_at,marked_by,updated_at,reason,finalized_at)
      SELECT a.session_id,a.student_id,CASE WHEN s.attendance_submitted_at IS NULL THEN 'pending' ELSE a.status END,
        a.method,a.checked_at,a.marked_by,a.updated_at,
        CASE WHEN s.attendance_submitted_at IS NULL THEN 'Imported unsubmitted record; review required' ELSE NULL END,
        s.attendance_submitted_at FROM attendance_records_v5 a JOIN attendance_sessions s ON s.id=a.session_id""")
    db.execute("CREATE INDEX idx_attendance_v6_student ON attendance_records(student_id,session_id)")
    statements = [
      """CREATE TABLE checkpoint_rules(id INTEGER PRIMARY KEY, name TEXT NOT NULL, local_time TEXT NOT NULL,
        timezone TEXT NOT NULL, window_minutes INTEGER NOT NULL CHECK(window_minutes BETWEEN 1 AND 120),
        weekday INTEGER NOT NULL CHECK(weekday BETWEEN 0 AND 6), effective_from TEXT NOT NULL,
        effective_until TEXT, classroom TEXT NOT NULL, camera_index INTEGER NOT NULL DEFAULT 0,
        enabled INTEGER NOT NULL DEFAULT 1, created_by INTEGER NOT NULL REFERENCES users(id), created_at TEXT NOT NULL,
        CHECK(effective_until IS NULL OR effective_until>=effective_from))""",
      """CREATE TABLE checkpoint_mappings(id INTEGER PRIMARY KEY, rule_id INTEGER NOT NULL REFERENCES checkpoint_rules(id),
        subject_id INTEGER NOT NULL REFERENCES subjects(id), class_id INTEGER NOT NULL REFERENCES classes(id),
        lecturer_user_id INTEGER NOT NULL REFERENCES lecturers(user_id), UNIQUE(rule_id,subject_id,class_id))""",
      """CREATE TABLE checkpoint_runs(id INTEGER PRIMARY KEY,rule_id INTEGER NOT NULL REFERENCES checkpoint_rules(id),
        local_date TEXT NOT NULL, starts_at TEXT NOT NULL, ends_at TEXT NOT NULL, classroom TEXT NOT NULL,
        camera_index INTEGER NOT NULL, state TEXT NOT NULL CHECK(state IN ('open','completed','missed','camera_error','cancelled')),
        detail TEXT, created_at TEXT NOT NULL, finished_at TEXT, lease_owner TEXT, lease_until REAL, UNIQUE(rule_id,local_date))""",
      """CREATE TABLE checkpoint_run_sessions(run_id INTEGER NOT NULL REFERENCES checkpoint_runs(id),
        class_session_id INTEGER NOT NULL REFERENCES class_sessions(id), PRIMARY KEY(run_id,class_session_id))""",
      """CREATE TABLE recognition_events(id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL REFERENCES checkpoint_runs(id),
        student_id INTEGER REFERENCES students(id), distance REAL, outcome TEXT NOT NULL, observed_at TEXT NOT NULL)""",
      """CREATE TABLE review_cases(id INTEGER PRIMARY KEY,run_id INTEGER REFERENCES checkpoint_runs(id),
        session_id INTEGER REFERENCES attendance_sessions(id), student_id INTEGER REFERENCES students(id),
        reason TEXT NOT NULL,state TEXT NOT NULL CHECK(state IN ('open','resolved')),
        created_at TEXT NOT NULL,resolved_at TEXT,resolved_by INTEGER REFERENCES users(id), resolution TEXT,
        UNIQUE(run_id,session_id,student_id,reason))""",
      "CREATE INDEX idx_checkpoint_runs_date ON checkpoint_runs(local_date,state)",
      "CREATE UNIQUE INDEX idx_candidate_once ON recognition_events(run_id,student_id,outcome) WHERE student_id IS NOT NULL",
      "CREATE UNIQUE INDEX idx_unknown_once ON recognition_events(run_id,outcome) WHERE student_id IS NULL",
      "CREATE INDEX idx_review_scope ON review_cases(state,session_id)",
    ]
    for sql in statements:
        db.execute(sql)
    db.execute("UPDATE schema_version SET version=6")
