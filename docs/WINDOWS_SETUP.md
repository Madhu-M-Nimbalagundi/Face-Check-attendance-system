# Windows setup

## Requirements

- Windows 10 or 11
- Python 3.11–3.13 (64-bit)
- A current Chrome or Edge browser; a webcam is optional except when testing face enrollment/matching

## Install and launch

Open PowerShell in the `face-check-attendance-system` project folder:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements-lock.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

The lockfile records the tested Python 3.13.15 Windows x64 environment. For another supported Python/platform combination, use `requirements.txt` and run the test suite before deployment.

Edit `.env` before enrolling any face. Run the key command and copy its output to the `FACE_ENCRYPTION_KEY` setting. Keep the key private and separately backed up; losing it makes stored biometric templates unrecoverable.

```powershell
python -m app.cli new-face-key
```

Create an administrator interactively and start the single application server:

```powershell
python -m app.cli create-admin --email admin@your-institution.edu
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000). The server hosts both the browser interface and API. Stop it with `Ctrl+C`.

## Without activating the environment

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m app.cli create-admin --email admin@your-institution.edu
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

## Demo and tests

After creating the admin account, run `python -m app.cli seed-demo` to add fictional academic data and a temporary lecturer account. The command prints its one-time password; change it at first login. Run tests with:

```powershell
python -m pip install -r requirements-dev.txt
python -m unittest discover -s tests -v
```

The demo database, encryption key and credentials must never be copied into a public release. Databases are stored under `var/` by default; set `ATTENDANCE_DATA_DIR` to a separate folder before launch to move local data.

## Camera and privacy

Camera access is requested after a user explicitly starts enrollment or scanning. Use informed consent and a local `localhost` URL. Camera frames are not retained; an encrypted LBPH histogram template is stored in SQLite. The database file itself is not encrypted. Manual attendance remains available. Recognition is a convenience aid and needs local camera testing before relying on it.

For HTTPS deployment set `SESSION_COOKIE_SECURE=true` and provide TLS, private key management, protected backups and an institution-approved retention policy. This project has not undergone production security or biometric compliance review.
