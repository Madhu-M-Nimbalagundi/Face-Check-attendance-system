"""HTTP-level authorization and lifecycle tests on an isolated database."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from app import database
from app.main import app
from app.security import hash_password

class HttpSecurityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.password="Synthetic-test-password-123!"
        cls.password_hash=hash_password(cls.password)

    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        root=Path(self.temp.name)
        self.patches=[patch.object(database,"DATA_DIR",root),patch.object(database,"DB_PATH",root/"http.sqlite3"),
          patch("app.main.CheckpointWorker.start"),patch("app.main.CheckpointWorker.close")]
        for p in self.patches:p.start()
        database.initialize()
        with database.connection(immediate=True) as db:
            db.executemany("INSERT INTO users(id,email,password_hash,role,password_change_required,created_at) VALUES(?,?,?,?,?,?)",
              [(1,"admin@example.invalid",self.password_hash,"admin",0,"2026-01-01"),
               (2,"lecturer@example.invalid",self.password_hash,"lecturer",0,"2026-01-01"),
               (3,"temp@example.invalid",self.password_hash,"lecturer",1,"2026-01-01")])
            db.executemany("INSERT INTO lecturers(user_id,staff_code,full_name) VALUES(?,?,?)",[(2,"L2","Lecturer"),(3,"L3","Temporary")])
        self.client=TestClient(app,base_url="http://localhost")
        self.client.__enter__()
        self.headers={"Origin":"http://localhost"}

    def tearDown(self):
        self.client.__exit__(None,None,None)
        for p in reversed(self.patches):p.stop()
        self.temp.cleanup()

    def login(self,email,password=None):
        return self.client.post("/api/auth/login",headers=self.headers,json={"email":email,"password":password or self.password})

    def test_login_role_and_logout(self):
        self.assertEqual(self.login("admin@example.invalid").status_code,200)
        self.assertEqual(self.client.get("/api/admin/classrooms").status_code,200)
        self.assertEqual(self.client.post("/api/auth/logout",headers=self.headers).status_code,200)
        self.assertEqual(self.client.get("/api/admin/classrooms").status_code,401)
        self.assertEqual(self.login("lecturer@example.invalid").status_code,200)
        self.assertEqual(self.client.get("/api/admin/classrooms").status_code,403)
        self.assertEqual(self.client.get("/api/checkpoints/rules").status_code,403)
        self.assertEqual(self.client.get("/api/admin/configuration").status_code,403)
        self.assertEqual(self.client.post("/api/admin/configuration/types",headers=self.headers,json={"name":"Other"}).status_code,403)
        self.assertEqual(self.client.get("/api/staff/checkpoints/readiness").json(),[])
        self.assertEqual(self.client.get("/api/checkpoints/diagnostics").status_code,403)
        self.assertEqual(self.client.get("/api/checkpoints/live/frame").status_code,403)
        for path in ("live/start","live/stop","selection"):
            self.assertEqual(self.client.post("/api/checkpoints/"+path,headers=self.headers,json={}).status_code,403)
        self.assertEqual(self.client.get("/api/face-identity-reviews").status_code,403)
        self.assertEqual(self.client.post("/api/checkpoints/camera/test",headers=self.headers,json={"camera_index":0}).status_code,403)
        self.assertEqual(self.client.post("/api/checkpoints/demo-test",headers=self.headers,json={"camera_index":0,"mapping":{"subject_id":1,"class_id":1,"lecturer_user_id":2}}).status_code,403)

        self.assertEqual(self.client.get("/api/checkpoints/reviews").status_code,200)

    def test_invalid_origin_login_and_temporary_password(self):
        self.assertEqual(self.client.post("/api/auth/login",json={"email":"admin@example.invalid","password":self.password}).status_code,403)
        self.assertEqual(self.login("admin@example.invalid","incorrect").status_code,401)
        self.assertEqual(self.login("temp@example.invalid").status_code,200)
        self.assertEqual(self.client.get("/api/sessions").status_code,428)
        self.assertEqual(self.client.get("/api/checkpoints/reviews").status_code,428)

    def test_expired_and_disabled_user_sessions_are_rejected(self):
        self.assertEqual(self.login("lecturer@example.invalid").status_code,200)
        with database.connection(immediate=True) as db:
            db.execute("UPDATE login_sessions SET expires_at='2000-01-01T00:00:00+05:30' WHERE user_id=2")
        self.assertEqual(self.client.get("/api/auth/me").status_code,401)
        self.assertEqual(self.login("lecturer@example.invalid").status_code,200)
        with database.connection(immediate=True) as db:db.execute("UPDATE users SET is_active=0 WHERE id=2")
        self.assertEqual(self.client.get("/api/auth/me").status_code,401)
        self.assertEqual(self.login("lecturer@example.invalid").status_code,401)

    def test_rate_limit_reserves_slots_atomically(self):
        from concurrent.futures import ThreadPoolExecutor
        from app.security import reserve_login_attempt,LOGIN_LIMIT
        with ThreadPoolExecutor(max_workers=8) as pool:
            results=list(pool.map(lambda _:reserve_login_attempt("synthetic-fingerprint"),range(12)))
        self.assertEqual(sum(r is not None for r in results),LOGIN_LIMIT)

    def test_room_create_and_cross_origin_rejection(self):
        self.login("admin@example.invalid")
        payload={"code":"R1","name":"Room One","capacity":25}
        self.assertEqual(self.client.post("/api/admin/classrooms",headers={"Origin":"http://other.invalid"},json=payload).status_code,403)
        self.assertEqual(self.client.post("/api/admin/classrooms",headers=self.headers,json=payload).status_code,201)
        self.assertEqual(len(self.client.get("/api/admin/classrooms").json()),1)
        self.assertEqual(self.client.post("/api/admin/classrooms",headers=self.headers,json=payload).status_code,409)

if __name__=="__main__":unittest.main()
