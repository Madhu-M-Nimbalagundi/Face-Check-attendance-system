# Architecture

app/main.py serves the static browser interface and registers FastAPI routes. app/static contains HTML, CSS and JavaScript for dashboards, forms, graphs, scheduling and live camera guidance. app/security.py and app/auth_routes.py enforce login, session and authorization rules. Academic routes, timetable_routes.py, student_management.py and performance_routes.py implement scoped records and reports. app/database.py owns SQLite connections and initialization, with versioned migrations.

app/recognition.py uses the OpenCV wheel's Haar detector and LBPH histogram extraction. app/crypto.py encrypts or decrypts templates. app/checkpoint_worker.py runs configured local capture windows and app/checkpoint_auto.py governs completion-based eligibility and credit. Reviews and manual corrections are persisted with audit history. Camera hardware belongs to the local server for unattended capture; browser permission is used for browser enrollment.

The browser consumes the same-origin API. No external recognition service, model download or bundled participant images are required. A single local Uvicorn worker owns scheduling and camera lifecycle.
