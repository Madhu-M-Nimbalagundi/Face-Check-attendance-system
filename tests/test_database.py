import tempfile
import sqlite3
import unittest
from pathlib import Path
from unittest.mock import patch

from app import database


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();root=Path(self.temp.name)
        self.patches=[patch.object(database,"DATA_DIR",root),patch.object(database,"DB_PATH",root/"academic.sqlite3")]
        for p in self.patches:p.start()
        database.initialize()

    def tearDown(self):
        for p in reversed(self.patches):p.stop()
        self.temp.cleanup()

    def test_schema_and_core_relations_are_initialized(self):
        with database.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM roles").fetchone()[0],2)
            tables={r["name"] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertTrue({"users","students","subjects","subject_enrollments","attendance_sessions","attendance_records","login_sessions","audit_logs","face_profiles","class_sessions"}.issubset(tables))
            indexes={r["name"] for r in db.execute("SELECT name FROM sqlite_master WHERE type='index'")}
            self.assertIn("idx_class_session_date",indexes)
            self.assertIn("idx_class_session_lecturer",indexes)

    def test_schema_initialization_is_idempotent_and_foreign_keys_are_enabled(self):
        database.initialize()
        with database.connection() as db:
            self.assertEqual(db.execute("PRAGMA foreign_keys").fetchone()[0],1)
            with self.assertRaises(Exception):
                db.execute("INSERT INTO attendance_records(session_id,student_id,status,method,marked_by,updated_at) VALUES(1,1,'present','manual',1,'2026-12-06')")

    def test_v5_migration_preserves_submitted_and_pending_history(self):
        from app.migrations_v6 import upgrade
        db=sqlite3.connect(":memory:")
        db.row_factory=sqlite3.Row
        db.executescript("""
          CREATE TABLE schema_version(version INTEGER NOT NULL); INSERT INTO schema_version VALUES(5);
          CREATE TABLE users(id INTEGER PRIMARY KEY); CREATE TABLE students(id INTEGER PRIMARY KEY);
          CREATE TABLE subjects(id INTEGER PRIMARY KEY); CREATE TABLE classes(id INTEGER PRIMARY KEY);
          CREATE TABLE lecturers(user_id INTEGER PRIMARY KEY);
          CREATE TABLE attendance_sessions(id INTEGER PRIMARY KEY,attendance_submitted_at TEXT);
          CREATE TABLE attendance_records(session_id INTEGER,student_id INTEGER,status TEXT,method TEXT,
            checked_at TEXT,marked_by INTEGER,updated_at TEXT,PRIMARY KEY(session_id,student_id));
          INSERT INTO attendance_sessions VALUES(1,'2026-12-01'),(2,NULL);
          INSERT INTO attendance_records VALUES(1,1,'present','manual',NULL,1,'2026-12-01'),
            (2,1,'absent','manual',NULL,1,'2026-12-02');
        """)
        upgrade(db);upgrade(db)
        self.assertEqual([r[0] for r in db.execute("SELECT status FROM attendance_records ORDER BY session_id")],["present","pending"])
        self.assertEqual([r[0] for r in db.execute("SELECT status FROM attendance_records_v5 ORDER BY session_id")],["present","absent"])
        self.assertEqual(db.execute("SELECT version FROM schema_version").fetchone()[0],6)
        db.close()

    def test_previous_schema_migrates_session_timestamps_and_timetable_index(self):
        old_path=self.temp.name+"/old.sqlite3"
        old=sqlite3.connect(old_path)
        old.execute("CREATE TABLE schema_version(version INTEGER NOT NULL)")
        old.execute("INSERT INTO schema_version VALUES (1)")
        old.execute("CREATE TABLE attendance_sessions(id INTEGER PRIMARY KEY,subject_id INTEGER NOT NULL,class_id INTEGER NOT NULL,started_at TEXT NOT NULL,status TEXT NOT NULL,created_by INTEGER NOT NULL,created_at TEXT NOT NULL)")
        old.commit();old.close()
        with patch.object(database,"DB_PATH",Path(old_path)):
            database.initialize()
            with database.connection() as db:
                columns={row["name"] for row in db.execute("PRAGMA table_info(attendance_sessions)")}
                self.assertTrue({"ended_at","attendance_submitted_at","timetable_entry_id","lecturer_user_id"}.issubset(columns))
                self.assertEqual(db.execute("SELECT version FROM schema_version").fetchone()[0],database.SCHEMA_VERSION)
                index=db.execute("SELECT sql FROM sqlite_master WHERE type='index' AND name='idx_scheduled_session_unique'").fetchone()["sql"]
                self.assertIn("substr(started_at,1,10)",index)


if __name__=="__main__":unittest.main()
