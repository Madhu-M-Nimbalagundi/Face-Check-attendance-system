"""Add managed classrooms and preserve dated room snapshots."""
import uuid

def upgrade(db):
    version=db.execute("SELECT version FROM schema_version LIMIT 1").fetchone()[0]
    if version==7:return
    if version!=6:raise RuntimeError("Unsupported database version.")
    db.execute("""CREATE TABLE classrooms(id INTEGER PRIMARY KEY,code TEXT NOT NULL UNIQUE COLLATE NOCASE,
      name TEXT NOT NULL UNIQUE COLLATE NOCASE,capacity INTEGER CHECK(capacity IS NULL OR capacity>0),
      is_active INTEGER NOT NULL DEFAULT 1)""")
    db.execute("ALTER TABLE timetable_entries ADD COLUMN classroom_id INTEGER REFERENCES classrooms(id)")
    db.execute("ALTER TABLE checkpoint_rules ADD COLUMN classroom_id INTEGER REFERENCES classrooms(id)")
    db.execute("ALTER TABLE class_sessions ADD COLUMN classroom_name TEXT")
    names=db.execute("SELECT classroom FROM timetable_entries UNION SELECT classroom FROM checkpoint_rules").fetchall()
    for row in names:
        name=row[0].strip()
        if not name:continue
        ensure_room(db,name)
    db.execute("""UPDATE timetable_entries SET classroom_id=(SELECT id FROM classrooms c
      WHERE c.name=trim(timetable_entries.classroom) COLLATE NOCASE)""")
    db.execute("""UPDATE checkpoint_rules SET classroom_id=(SELECT id FROM classrooms c
      WHERE c.name=trim(checkpoint_rules.classroom) COLLATE NOCASE)""")
    db.execute("""UPDATE class_sessions SET classroom_name=(SELECT classroom FROM timetable_entries t
      WHERE t.id=class_sessions.timetable_entry_id)""")
    db.execute("UPDATE schema_version SET version=7")

def ensure_room(db,name):
    name=name.strip()
    if not name:raise ValueError("Classroom name is required.")
    row=db.execute("SELECT * FROM classrooms WHERE name=? COLLATE NOCASE",(name,)).fetchone()
    if row:
        if not row["is_active"]:raise ValueError("Classroom is inactive.")
        return row["id"]
    return db.execute("INSERT INTO classrooms(code,name) VALUES(?,?)",("ROOM-"+uuid.uuid4().hex[:10].upper(),name)).lastrowid
