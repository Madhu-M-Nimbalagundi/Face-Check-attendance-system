# Windows setup

Follow the PowerShell commands in [README.md](../README.md) from the project directory. An isolated virtual environment avoids system-wide packages. Activation is optional because the startup commands call the environment's Python directly. Copy .env.example only if .env does not already exist.

| Symptom | Check |
| --- | --- |
| Missing dependency | Run the project's Python with -m pip install -r requirements.txt and -m pip check. |
| Login rejected | Create the initial admin once, or privately reset an existing account with python -m app.cli set-password --email YOUR_EMAIL. |
| Port in use | Stop the previous local instance or choose a different localhost port. |
| Enrollment disabled | Generate a local Fernet key and restart after adding it to .env. |
| Camera unavailable | Close other camera users, check permission and select the actual configured device in diagnostics. |
| No attendance credit | Inspect checkpoint completion, timing, class mapping, eligibility, review state and report filters. |
| Database migration | Start with the correct ATTENDANCE_DATA_DIR and preserve its backup and matching key. |

For optional laptop practice only, python -m tools.camera_demo --laptop --new prepares a private isolated fixture, enables the local camera intentionally and creates a local credentials file. Never publish this workspace. Use normal startup for empty or real academic databases.
