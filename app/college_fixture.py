"""Fictional Indian college fixtures. Seed only a new isolated academic workspace."""
from datetime import timedelta
import secrets
from . import database, timetable_routes as tt
from .security import hash_password
from .timeutil import now_kolkata
from .migrations_v7 import ensure_room
DEPTS = [('CSE', 'Computer Science and Engineering', 1, ['Python Programming', 'Database Management Systems', 'Data Structures']), ('ISE', 'Information Science and Engineering', 3, ['Computer Networks', 'Operating Systems', 'Java Programming']), ('ECE', 'Electronics and Communication Engineering', 5, ['Digital Signal Processing', 'Microcontrollers', 'Embedded Systems']), ('AIML', 'Artificial Intelligence and Machine Learning', 7, ['Machine Learning', 'Cloud Computing', 'Artificial Intelligence'])]
FACULTY = ['Dr. Vinay Kulkarni', 'Prof. Shreya Patil', 'Dr. Rajesh Kumar', 'Prof. Priya Rao', 'Dr. Anil Desai', 'Prof. Nandini Bhat', 'Dr. Farah Khan', 'Prof. Kiran Murthy']
NAMES = 'Aarav Kulkarni|Ananya Patil|Karthik Hegde|Sneha Joshi|Rohan Desai|Kavya Rao|Aditya Naik|Pooja Shetty|Rahul Gowda|Meghana Bhat|Sanjay Iyer|Ishita Jain|Vivek Menon|Anjali Nair|Abhay Kamath|Nisha Sharma|Arjun Prasad|Anusha Reddy|Yash Verma|Deepa Singh|Pranav Joshi|Aditi Nayak|Harish Kumar|Zoya Shaikh|Sahil Das|Neha Kulkarni|Manish Babu|Riya Shah|Akash Puranik|Divya Pai|Sagar Rao|Simran Kaur|Naveen Rao|Tanvi Hegde|Aravind Pai|Lakshmi Bhat|Imran Syed|Rohit Jain|Shruti Rao|Vani Shetty'.split('|')

def install():
    now = now_kolkata()
    stamp = now.isoformat(timespec='seconds')
    with database.connection(immediate=True) as db:
        if db.execute("SELECT 1 FROM audit_logs WHERE action='college_fixture_v1'").fetchone():
            return
        admin = db.execute("SELECT id FROM users WHERE role='admin' ORDER BY id LIMIT 1").fetchone()
        if not admin:
            raise ValueError('Create an administrator first.')
        if db.execute('SELECT 1 FROM departments').fetchone():
            raise ValueError('Use an empty isolated academic workspace.')
        student_count = 0
        for idx, (code, name, sem, titles) in enumerate(DEPTS):
            dep = db.execute('INSERT INTO departments(code,name) VALUES(?,?)', (code, name)).lastrowid
            faculty = []
            for j in range(2):
                num = idx * 2 + j
                uid = db.execute("INSERT INTO users(email,password_hash,role,created_at,password_change_required)\n                        VALUES(?,?,'lecturer',?,1)", (f'faculty{num + 1:02}@example.invalid', hash_password(secrets.token_urlsafe(32)), stamp)).lastrowid
                db.execute('INSERT INTO lecturers VALUES(?,?,?)', (uid, code + '-0' + str(j + 1), FACULTY[num]))
                faculty.append(uid)
            subjects = []
            for j, title in enumerate(titles):
                key = f'{code}{sem}0{j + 1}'
                sid = db.execute('INSERT INTO subjects(subject_code,name,department_id,semester) VALUES(?,?,?,?)', (key, title, dep, sem)).lastrowid
                subjects.append(sid)
            for section in ('A', 'B'):
                class_code = f'{code}-{sem}{section}'
                class_name = f'{code} · Semester {sem} · Section {section}'
                cls = db.execute("INSERT INTO classes(code,name,department_id,semester,academic_year) VALUES(?,?,?,?,'2026-27')", (class_code, class_name, dep, sem)).lastrowid
                room = f"{code} {sem}0{(1 if section == 'A' else 2)}"
                ensure_room(db, room)
                for j, sid in enumerate(subjects):
                    teacher = faculty[0 if j < 2 else 1]
                    db.execute('INSERT OR IGNORE INTO lecturer_subject_assignments(lecturer_user_id,subject_id,class_id) VALUES(?,?,?)', (teacher, sid, cls))
                    hour = (9 if section == 'A' else 13) + j
                    t = tt.TimetableIn(subject_id=sid, class_id=cls, lecturer_user_id=teacher, classroom=room, day_of_week=idx, start_time=f'{hour:02}:00', end_time=f'{hour:02}:50', effective_from=now.date() + timedelta(days=1), effective_until=now.date() + timedelta(days=84))
                    tt.insert_entry(db, t, {'id': admin[0]}, stamp)
                count = 6 if idx == 0 and section == 'A' else 4 if idx == 0 else 5
                for k in range(count):
                    roll = f"1FC{26 - sem // 2}{['CS', 'IS', 'EC', 'AI'][idx]}{(0 if section == 'A' else 60) + k + 1:03}"
                    person = NAMES[student_count]
                    student_count += 1
                    st = db.execute('INSERT INTO students(roll_number,full_name,department_id,class_id,created_at) VALUES(?,?,?,?,?)', (roll, person, dep, cls, stamp)).lastrowid
                    for sid in subjects:
                        if not db.execute('SELECT 1 FROM subject_enrollments WHERE student_id=? AND subject_id=?', (st, sid)).fetchone():
                            db.execute('INSERT INTO subject_enrollments(student_id,subject_id,enrolled_from) VALUES(?,?,?)', (st, sid, now.date().isoformat()))
        database.audit(db, None, 'college_fixture_v1', 'workspace', None, {'fictional_students': student_count, 'fictional_lecturers': 8})
        if db.execute('PRAGMA foreign_key_check').fetchone():
            raise ValueError('Invalid relationship. Transaction rolled back.')
