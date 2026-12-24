"""Add institutional holidays without modifying historical attendance."""

def upgrade(db):
    version=db.execute("SELECT version FROM schema_version LIMIT 1").fetchone()[0]
    if version==9:return
    if version!=8:raise RuntimeError("Unsupported database version.")
    db.execute("""CREATE TABLE academic_holidays(
      holiday_date TEXT PRIMARY KEY,reason TEXT NOT NULL,enabled INTEGER NOT NULL DEFAULT 1,
      created_by INTEGER NOT NULL REFERENCES users(id),created_at TEXT NOT NULL)""")
    db.execute("UPDATE schema_version SET version=9")
