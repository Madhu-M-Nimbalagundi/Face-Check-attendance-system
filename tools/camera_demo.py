"""Prepare and serve an isolated, real-camera demonstration.

Run from the project root. No attendance is fabricated for the scheduled window.
The generated local credentials and encryption key are private.
"""
import argparse
import contextlib
import io
import os
import secrets
from datetime import datetime
from pathlib import Path

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--laptop",action="store_true")
    parser.add_argument("--port",type=int,default=8765)
    parser.add_argument("--new",action="store_true",help="Create an isolated practice workspace")
    parser.add_argument("--workspace",type=Path,help="Reopen a specific existing local workspace")
    parser.add_argument("--no-browser",action="store_true",help="Do not open the browser after startup")
    args=parser.parse_args()
    if args.laptop:os.environ["FACE_CHECK_LAPTOP"]="1"
    import socket
    try:
        with socket.socket() as check:check.bind(("127.0.0.1",args.port))
    except OSError:parser.error("Port is already in use. Close the existing server or select another port.")
    base=(Path.cwd()/".local-demo-run").resolve()
    existing=sorted(p for p in base.glob("*") if (p/"data"/"academic.sqlite3").is_file())
    if not args.new and (args.workspace or existing):
        root=(args.workspace or existing[-1]).resolve()
        if root.parent!=base or not (root/"data"/"academic.sqlite3").is_file():
            parser.error("Select an existing demo workspace inside .local-demo-run.")
        from dotenv import dotenv_values
        key=dotenv_values(root/".env").get("FACE_ENCRYPTION_KEY")
        if not key:
            parser.error("The existing local encryption key is missing. Restore its original key.")
        configure(root,key)
        serve(root,args.port,args.no_browser)
        return
    root=Path.cwd()/".local-demo-run"/datetime.now().strftime("%Y%m%d-%H%M%S")
    root.mkdir(parents=True,exist_ok=False)
    from cryptography.fernet import Fernet
    key=Fernet.generate_key().decode()
    (root/".env").write_text("FACE_ENCRYPTION_KEY="+key+"\n",encoding="utf-8")
    configure(root,key)
    from app import database, cli
    from app.security import hash_password
    from app.timeutil import now_kolkata
    database.initialize()
    password=secrets.token_urlsafe(24)
    now=now_kolkata()
    with database.connection(immediate=True) as db:
        admin=db.execute("INSERT INTO users(email,password_hash,role,created_at) VALUES(?,?,'admin',?)",
          ("demo-admin@example.invalid",hash_password(password),now.isoformat())).lastrowid
    (root/"login.txt").write_text("Email: demo-admin@example.invalid\nPassword: "+password+"\n",encoding="utf-8")
    with contextlib.redirect_stdout(io.StringIO()):cli.seed_demo()
    serve(root,args.port,args.no_browser)

def configure(root,key):
    os.environ["ATTENDANCE_DATA_DIR"]=str(root/"data")
    os.environ["FACE_ENCRYPTION_KEY"]=key
    os.environ["CHECKPOINT_CAMERA_ENABLED"]="true"
    os.environ["CHECKPOINT_AUTO_ACCEPT"]="false"
    os.environ["CHECKPOINT_AUTO_FINALIZE"]="true"
    os.environ["SESSION_COOKIE_SECURE"]="false"
    os.environ["ATTENDANCE_DEMO_MODE"]="true"

def serve(root,port,no_browser=False):
    # Windows releases this advisory byte lock even if the process terminates.
    with (root/".server.lock").open("a+b") as handle:
        if os.name=="nt":
            import msvcrt
            handle.seek(0)
            try:msvcrt.locking(handle.fileno(),msvcrt.LK_NBLCK,1)
            except OSError:raise SystemExit("This practice workspace is already open. Use the existing browser tab.")
        run_service(root,port,no_browser)


def run_service(root,port,no_browser=False):
    print("Local attendance workspace:",root,flush=True)
    print("Private credentials:",root/"login.txt",flush=True)
    import sqlite3
    path=root/"data"/"academic.sqlite3"
    with contextlib.closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True)) as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='cameras'").fetchone():
            count=db.execute("""SELECT COUNT(*) FROM classrooms c JOIN cameras d ON d.camera_index=c.camera_index
                WHERE c.is_active AND d.active""").fetchone()[0]
            print(f"{count} active room assignments. Use Camera Management to configure or test a webcam.",flush=True)
    print("Open http://127.0.0.1:"+str(port),flush=True)
    import cv2
    if not hasattr(cv2,"face"):raise RuntimeError("OpenCV contrib is required. Install requirements.txt.")
    if not (Path(cv2.data.haarcascades)/"haarcascade_frontalface_default.xml").is_file():
        raise RuntimeError("Missing OpenCV face detector. Check requirements.txt.")
    from cryptography.fernet import Fernet
    try:Fernet(os.environ["FACE_ENCRYPTION_KEY"])
    except ValueError:raise RuntimeError("Restore the original private workspace key.") from None
    from app import practice,database
    with database.connection() as db:
        prepared=db.execute("SELECT 1 FROM audit_logs WHERE action='laptop_catalogue_v1'").fetchone()
    if prepared:os.environ['FACE_CHECK_LAPTOP']='1'
    if practice.enabled() and not prepared:practice.install()
    if not no_browser:
        import threading,time,urllib.request,webbrowser
        def open_when_ready():
            for _ in range(80):
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health",timeout=1):pass
                    webbrowser.open(f"http://127.0.0.1:{port}")
                    return
                except OSError:time.sleep(.25)
        threading.Thread(target=open_when_ready,daemon=True).start()
    import uvicorn
    uvicorn.run("app.main:app",host="127.0.0.1",port=port,workers=1)

if __name__=="__main__":main()
