"""Add configurable names and devices while keeping historical labels and camera indices."""
TYPES=("Morning Attendance","After First Break","After Lunch Break","After Second Break",
       "Afternoon Attendance","Evening Attendance","Laboratory Attendance","Project Session",
       "Special Class","Custom Checkpoint")


def upgrade(db):
    version=db.execute("SELECT version FROM schema_version").fetchone()[0]
    if version==10:return
    if version!=9:raise RuntimeError("Expected schema 9")
    db.execute("""CREATE TABLE checkpoint_types(id INTEGER PRIMARY KEY,name TEXT NOT NULL UNIQUE COLLATE NOCASE,
        active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)),custom INTEGER NOT NULL DEFAULT 0 CHECK(custom IN (0,1)))""")
    db.executemany("INSERT INTO checkpoint_types(name,custom) VALUES(?,?)",[(n,int(n==TYPES[-1])) for n in TYPES])
    db.execute("""CREATE TABLE cameras(camera_index INTEGER PRIMARY KEY CHECK(camera_index BETWEEN 0 AND 8),
        name TEXT NOT NULL UNIQUE COLLATE NOCASE,active INTEGER NOT NULL CHECK(active IN (0,1)))""")
    db.execute("ALTER TABLE classrooms ADD COLUMN building TEXT NOT NULL DEFAULT ''")
    db.execute("ALTER TABLE classrooms ADD COLUMN floor TEXT NOT NULL DEFAULT ''")
    db.execute("ALTER TABLE classrooms ADD COLUMN camera_index INTEGER REFERENCES cameras(camera_index)")
    db.execute("ALTER TABLE checkpoint_rules ADD COLUMN type_id INTEGER REFERENCES checkpoint_types(id)")
    db.execute("""INSERT INTO cameras SELECT DISTINCT camera_index,'Camera '||camera_index,1
        FROM checkpoint_rules WHERE camera_index BETWEEN 0 AND 8""")
    db.execute("""UPDATE classrooms SET camera_index=(SELECT camera_index FROM checkpoint_rules
        WHERE classroom_id=classrooms.id AND camera_index BETWEEN 0 AND 8 ORDER BY id DESC LIMIT 1)""")
    db.execute("UPDATE schema_version SET version=10")
