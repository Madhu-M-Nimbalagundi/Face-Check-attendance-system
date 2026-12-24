"""Add biometric review metadata and explicit dated-session mapping preferences."""

def upgrade(db):
    version=db.execute("SELECT version FROM schema_version LIMIT 1").fetchone()[0]
    if version==8:return
    if version!=7:raise RuntimeError("Unsupported database version.")
    db.execute("""CREATE TABLE face_identity_reviews(
      id INTEGER PRIMARY KEY, student_id INTEGER NOT NULL REFERENCES students(id),
      other_student_id INTEGER NOT NULL REFERENCES students(id),
      kind TEXT NOT NULL CHECK(kind IN ('enrollment','existing')),
      severity TEXT NOT NULL CHECK(severity IN ('strong','uncertain')),
      state TEXT NOT NULL CHECK(state IN ('pending','distinct_verified','dismissed')),
      profile_version TEXT NOT NULL,other_version TEXT NOT NULL,
      created_at TEXT NOT NULL,created_by INTEGER REFERENCES users(id),
      reviewed_at TEXT,reviewed_by INTEGER REFERENCES users(id),reason TEXT,
      UNIQUE(student_id,other_student_id,kind,profile_version,other_version))""")
    db.execute("CREATE INDEX idx_biometric_review_state ON face_identity_reviews(state,kind)")
    db.execute("ALTER TABLE checkpoint_mappings ADD COLUMN timetable_entry_id INTEGER REFERENCES timetable_entries(id)")
    db.execute("UPDATE schema_version SET version=8")
