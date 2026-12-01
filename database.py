import sqlite3
from datetime import datetime, timedelta

DB_NAME = "bolkar_clinic.db"

DEFAULT_DOCTORS = [
    ("Dr. Arvind Sharma", "Dentist", 500, "MDS Dental Surgery, 12 yrs exp"),
    ("Dr. Priya Verma", "General Physician", 400, "MD Internal Medicine, 9 yrs exp"),
    ("Dr. Rohan Deshmukh", "Dermatologist", 600, "MD Dermatology, 10 yrs exp"),
    ("Dr. Meera Nair", "Pediatrician", 450, "MD Pediatrics, 8 yrs exp"),
]

DAILY_SLOTS = ["10:00 AM", "10:30 AM", "11:00 AM", "11:30 AM", "04:00 PM", "04:30 PM", "05:00 PM"]


def get_connection():
    conn = sqlite3.connect(DB_NAME, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def get_date_labels():
    today = datetime.now().strftime("%Y-%m-%d")
    tomorrow = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")
    return today, tomorrow


def add_minutes_to_slot(slot_time_str, delay_mins):
    if not delay_mins:
        return slot_time_str
    try:
        dt = datetime.strptime(slot_time_str, "%I:%M %p") + timedelta(minutes=int(delay_mins))
        return dt.strftime("%I:%M %p")
    except Exception:
        return slot_time_str


def init_db():
    conn = get_connection()
    cur = conn.cursor()

    cur.execute("""
        CREATE TABLE IF NOT EXISTS doctors (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            specialty TEXT NOT NULL,
            fee INTEGER NOT NULL,
            bio TEXT,
            delay_mins INTEGER DEFAULT 0
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS slots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            doctor_id INTEGER NOT NULL,
            slot_date TEXT NOT NULL,
            slot_time TEXT NOT NULL,
            is_booked INTEGER DEFAULT 0,
            UNIQUE(doctor_id, slot_date, slot_time),
            FOREIGN KEY(doctor_id) REFERENCES doctors(id)
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS appointments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            token_code TEXT NOT NULL UNIQUE,
            doctor_id INTEGER NOT NULL,
            doctor_name TEXT NOT NULL,
            specialty TEXT NOT NULL,
            slot_date TEXT NOT NULL,
            slot_time TEXT NOT NULL,
            patient_name TEXT NOT NULL,
            patient_phone TEXT DEFAULT '',
            symptoms TEXT DEFAULT '',
            clinical_brief TEXT DEFAULT '',
            fee INTEGER NOT NULL,
            status TEXT DEFAULT 'Confirmed',
            created_at TEXT NOT NULL
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS call_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_message TEXT NOT NULL,
            detected_language TEXT,
            intent TEXT,
            tool_used TEXT,
            response_time_sec REAL DEFAULT 0.0,
            status TEXT DEFAULT 'SUCCESS',
            created_at TEXT NOT NULL
        )
    """)

    # Safe migrations for existing bolkar_clinic.db files
    doc_cols = [r[1] for r in cur.execute("PRAGMA table_info(doctors)").fetchall()]
    if "delay_mins" not in doc_cols:
        cur.execute("ALTER TABLE doctors ADD COLUMN delay_mins INTEGER DEFAULT 0")

    appt_cols = [r[1] for r in cur.execute("PRAGMA table_info(appointments)").fetchall()]
    if "clinical_brief" not in appt_cols:
        cur.execute("ALTER TABLE appointments ADD COLUMN clinical_brief TEXT DEFAULT ''")

    # Seed doctors if empty
    if cur.execute("SELECT COUNT(*) FROM doctors").fetchone()[0] == 0:
        cur.executemany(
            "INSERT INTO doctors (name, specialty, fee, bio, delay_mins) VALUES (?, ?, ?, ?, 0)",
            DEFAULT_DOCTORS,
        )

    # Seed live slots for Today & Tomorrow
    today, tomorrow = get_date_labels()
    docs = cur.execute("SELECT id, name, specialty, fee FROM doctors").fetchall()
    for doc in docs:
        for d in (today, tomorrow):
            for t in DAILY_SLOTS:
                cur.execute(
                    "INSERT OR IGNORE INTO slots (doctor_id, slot_date, slot_time, is_booked) VALUES (?, ?, ?, 0)",
                    (doc["id"], d, t),
                )

    # Seed 1 realistic pre-booked slot (Tomorrow 11:00 AM with Dr. Arvind Sharma)
    if cur.execute("SELECT COUNT(*) FROM appointments").fetchone()[0] == 0:
        sharma = cur.execute("SELECT * FROM doctors WHERE name LIKE '%Sharma%'").fetchone()
        if sharma:
            cur.execute(
                "UPDATE slots SET is_booked = 1 WHERE doctor_id = ? AND slot_date = ? AND slot_time = '11:00 AM'",
                (sharma["id"], tomorrow),
            )
            cur.execute("""
                INSERT INTO appointments (token_code, doctor_id, doctor_name, specialty, slot_date, slot_time, patient_name, patient_phone, symptoms, clinical_brief, fee, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Confirmed', ?)
            """, (
                "TKN-101",
                sharma["id"],
                sharma["name"],
                sharma["specialty"],
                tomorrow,
                "11:00 AM",
                "Rahul Mehta",
                "98260-XXXXX",
                "Routine dental scaling & sensitivity",
                "",
                sharma["fee"],
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            ))

    conn.commit()
    conn.close()


def get_all_doctors():
    conn = get_connection()
    rows = conn.execute("SELECT * FROM doctors ORDER BY id ASC").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def find_doctor(query_text):
    if not query_text:
        return None
    q = query_text.lower()
    docs = get_all_doctors()
    for d in docs:
        if any(part in q for part in d["name"].lower().split() if len(part) > 3):
            return d
        if d["specialty"].lower() in q:
            return d
    if any(k in q for k in ["tooth", "teeth", "dental", "daant", "dant", "root canal"]):
        return next((d for d in docs if "dentist" in d["specialty"].lower()), None)
    if any(k in q for k in ["skin", "acne", "rash", "hair", "derma"]):
        return next((d for d in docs if "dermatologist" in d["specialty"].lower()), None)
    if any(k in q for k in ["child", "kid", "baby", "bacha", "pediat"]):
        return next((d for d in docs if "pediatrician" in d["specialty"].lower()), None)
    if any(k in q for k in ["fever", "cold", "cough", "bukhar", "general", "physician"]):
        return next((d for d in docs if "general" in d["specialty"].lower()), None)
    return None


def resolve_date(date_hint):
    today, tomorrow = get_date_labels()
    if not date_hint:
        return tomorrow
    h = date_hint.lower().strip()
    if h in ("today", "aaj", today):
        return today
    if h in ("tomorrow", "kal", tomorrow):
        return tomorrow
    return tomorrow


def normalize_time(time_str):
    if not time_str:
        return None
    t = time_str.strip().upper().replace(".", "")
    mapping = {
        "10": "10:00 AM", "10 AM": "10:00 AM", "10:00": "10:00 AM", "10:00 AM": "10:00 AM",
        "10:30": "10:30 AM", "10:30 AM": "10:30 AM",
        "11": "11:00 AM", "11 AM": "11:00 AM", "11:00": "11:00 AM", "11:00 AM": "11:00 AM",
        "11:30": "11:30 AM", "11:30 AM": "11:30 AM",
        "4": "04:00 PM", "4 PM": "04:00 PM", "04:00 PM": "04:00 PM", "16:00": "04:00 PM",
        "4:30": "04:30 PM", "4:30 PM": "04:30 PM", "04:30 PM": "04:30 PM", "16:30": "04:30 PM",
        "5": "05:00 PM", "5 PM": "05:00 PM", "05:00 PM": "05:00 PM", "17:00": "05:00 PM",
    }
    return mapping.get(t, t if t in DAILY_SLOTS else None)


def get_open_slots(doctor_id, slot_date):
    conn = get_connection()
    rows = conn.execute(
        "SELECT slot_time FROM slots WHERE doctor_id = ? AND slot_date = ? AND is_booked = 0 ORDER BY id ASC",
        (doctor_id, slot_date),
    ).fetchall()
    conn.close()
    return [r["slot_time"] for r in rows]


def toggle_slot_block(doctor_id, slot_date, slot_time):
    """Zero-Friction Receptionist Override: 1-tap toggle to block/unblock a walk-in or emergency break slot."""
    conn = get_connection()
    cur = conn.cursor()
    row = cur.execute(
        "SELECT id, is_booked FROM slots WHERE doctor_id = ? AND slot_date = ? AND slot_time = ?",
        (doctor_id, slot_date, slot_time),
    ).fetchone()
    if not row:
        conn.close()
        return {"ok": False, "error": "Slot not found."}
    new_val = 0 if row["is_booked"] == 1 else 1
    cur.execute("UPDATE slots SET is_booked = ? WHERE id = ?", (new_val, row["id"]))
    conn.commit()
    conn.close()
    return {"ok": True, "is_booked": new_val}


def set_doctor_delay(doctor_id, delay_mins):
    """Smart Token Delay Engine: Updates doctor delay and computes adjusted arrival alerts for upcoming tokens."""
    conn = get_connection()
    cur = conn.cursor()
    doc = cur.execute("SELECT * FROM doctors WHERE id = ?", (doctor_id,)).fetchone()
    if not doc:
        conn.close()
        return {"ok": False, "error": "Doctor not found."}

    delay_val = max(0, int(delay_mins))
    cur.execute("UPDATE doctors SET delay_mins = ? WHERE id = ?", (delay_val, doctor_id))
    conn.commit()

    upcoming = cur.execute(
        "SELECT * FROM appointments WHERE doctor_id = ? AND status = 'Confirmed' ORDER BY id DESC",
        (doctor_id,),
    ).fetchall()
    alerts = []
    for a in upcoming:
        new_eta = add_minutes_to_slot(a["slot_time"], delay_val)
        alerts.append({
            "token_code": a["token_code"],
            "patient_name": a["patient_name"],
            "original_time": a["slot_time"],
            "adjusted_time": new_eta,
            "message_en": (
                f"{doc['name']} is running {delay_val} mins behind schedule; please arrive at {new_eta} instead."
                if delay_val > 0
                else f"{doc['name']} is back on schedule for your {a['slot_time']} slot."
            ),
            "message_hi": (
                f"{doc['name']} {delay_val} minute late chal rahe hain; kripya {new_eta} par pahunchein."
                if delay_val > 0
                else f"{doc['name']} samay par hain; kripya {a['slot_time']} par pahunchein."
            ),
        })
    conn.close()
    return {"ok": True, "doctor_name": doc["name"], "delay_mins": delay_val, "alerts": alerts}


def attach_clinical_brief(brief_text, token_code=None):
    """Attaches a 3-bullet Gemini OCR Clinical Brief to a specific token (or latest confirmed appointment)."""
    conn = get_connection()
    cur = conn.cursor()
    if token_code:
        appt = cur.execute("SELECT id, token_code, patient_name, doctor_name FROM appointments WHERE UPPER(token_code) = UPPER(?)", (token_code.strip(),)).fetchone()
    else:
        appt = cur.execute("SELECT id, token_code, patient_name, doctor_name FROM appointments WHERE status = 'Confirmed' ORDER BY id DESC LIMIT 1").fetchone()

    if not appt:
        conn.close()
        return None

    cur.execute("UPDATE appointments SET clinical_brief = ? WHERE id = ?", (brief_text.strip(), appt["id"]))
    conn.commit()
    linked = dict(appt)
    conn.close()
    return linked


def book_appointment_atomic(doctor_id, slot_date, slot_time, patient_name, patient_phone="", symptoms=""):
    conn = get_connection()
    cur = conn.cursor()

    doc = cur.execute("SELECT * FROM doctors WHERE id = ?", (doctor_id,)).fetchone()
    if not doc:
        conn.close()
        return {"ok": False, "error": "Doctor not found."}

    slot = cur.execute(
        "SELECT * FROM slots WHERE doctor_id = ? AND slot_date = ? AND slot_time = ?",
        (doctor_id, slot_date, slot_time),
    ).fetchone()

    if not slot or slot["is_booked"] == 1:
        open_alts = [
            r["slot_time"]
            for r in cur.execute(
                "SELECT slot_time FROM slots WHERE doctor_id = ? AND slot_date = ? AND is_booked = 0 ORDER BY id ASC",
                (doctor_id, slot_date),
            ).fetchall()
        ]
        conn.close()
        return {
            "ok": False,
            "conflict": True,
            "error": f"{slot_time} on {slot_date} is already booked/blocked for {doc['name']}.",
            "alternative_slots": open_alts,
        }

    cur.execute("UPDATE slots SET is_booked = 1 WHERE id = ?", (slot["id"],))
    next_num = 101 + cur.execute("SELECT COUNT(*) FROM appointments").fetchone()[0]
    token_code = f"TKN-{next_num}"

    cur.execute("""
        INSERT INTO appointments (token_code, doctor_id, doctor_name, specialty, slot_date, slot_time, patient_name, patient_phone, symptoms, clinical_brief, fee, status, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?, 'Confirmed', ?)
    """, (
        token_code,
        doc["id"],
        doc["name"],
        doc["specialty"],
        slot_date,
        slot_time,
        patient_name.strip(),
        patient_phone.strip(),
        symptoms.strip(),
        doc["fee"],
        datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    ))
    appt_id = cur.lastrowid
    conn.commit()
    appt = dict(cur.execute("SELECT * FROM appointments WHERE id = ?", (appt_id,)).fetchone())
    conn.close()
    return {"ok": True, "appointment": appt}


def cancel_appointment_atomic(token_or_name):
    conn = get_connection()
    cur = conn.cursor()
    q = f"%{token_or_name.strip()}%"
    appt = cur.execute("""
        SELECT * FROM appointments
        WHERE status = 'Confirmed' AND (UPPER(token_code) LIKE UPPER(?) OR LOWER(patient_name) LIKE LOWER(?))
        ORDER BY id DESC LIMIT 1
    """, (q, q)).fetchone()

    if not appt:
        conn.close()
        return {"ok": False, "error": f"No active confirmed appointment found for '{token_or_name}'."}

    cur.execute("UPDATE appointments SET status = 'Cancelled' WHERE id = ?", (appt["id"],))
    cur.execute(
        "UPDATE slots SET is_booked = 0 WHERE doctor_id = ? AND slot_date = ? AND slot_time = ?",
        (appt["doctor_id"], appt["slot_date"], appt["slot_time"]),
    )
    conn.commit()
    cancelled = dict(appt)
    cancelled["status"] = "Cancelled"
    conn.close()
    return {"ok": True, "appointment": cancelled}


def reschedule_appointment_atomic(token_or_name, new_date, new_time):
    conn = get_connection()
    cur = conn.cursor()
    q = f"%{token_or_name.strip()}%"
    appt = cur.execute("""
        SELECT * FROM appointments
        WHERE status = 'Confirmed' AND (UPPER(token_code) LIKE UPPER(?) OR LOWER(patient_name) LIKE LOWER(?))
        ORDER BY id DESC LIMIT 1
    """, (q, q)).fetchone()

    if not appt:
        conn.close()
        return {"ok": False, "error": f"No active appointment found for '{token_or_name}'."}

    new_slot = cur.execute(
        "SELECT * FROM slots WHERE doctor_id = ? AND slot_date = ? AND slot_time = ?",
        (appt["doctor_id"], new_date, new_time),
    ).fetchone()

    if not new_slot or new_slot["is_booked"] == 1:
        open_alts = [
            r["slot_time"]
            for r in cur.execute(
                "SELECT slot_time FROM slots WHERE doctor_id = ? AND slot_date = ? AND is_booked = 0 ORDER BY id ASC",
                (appt["doctor_id"], new_date),
            ).fetchall()
        ]
        conn.close()
        return {
            "ok": False,
            "conflict": True,
            "error": f"{new_time} on {new_date} is unavailable for {appt['doctor_name']}.",
            "alternative_slots": open_alts,
        }

    cur.execute(
        "UPDATE slots SET is_booked = 0 WHERE doctor_id = ? AND slot_date = ? AND slot_time = ?",
        (appt["doctor_id"], appt["slot_date"], appt["slot_time"]),
    )
    cur.execute("UPDATE slots SET is_booked = 1 WHERE id = ?", (new_slot["id"],))
    cur.execute(
        "UPDATE appointments SET slot_date = ?, slot_time = ? WHERE id = ?",
        (new_date, new_time, appt["id"]),
    )
    conn.commit()
    updated = dict(cur.execute("SELECT * FROM appointments WHERE id = ?", (appt["id"],)).fetchone())
    conn.close()
    return {"ok": True, "appointment": updated}


def get_clinic_desk_state():
    today, tomorrow = get_date_labels()
    conn = get_connection()
    docs = [dict(r) for r in conn.execute("SELECT * FROM doctors ORDER BY id ASC").fetchall()]
    delay_map = {d["id"]: int(d.get("delay_mins") or 0) for d in docs}

    for doc in docs:
        doc["delay_mins"] = delay_map[doc["id"]]
        doc["slots"] = {}
        for d in (today, tomorrow):
            rows = conn.execute(
                "SELECT slot_time, is_booked FROM slots WHERE doctor_id = ? AND slot_date = ? ORDER BY id ASC",
                (doc["id"], d),
            ).fetchall()
            doc["slots"][d] = [dict(r) for r in rows]

    appointments = [dict(r) for r in conn.execute("SELECT * FROM appointments ORDER BY id DESC").fetchall()]
    for a in appointments:
        d_mins = delay_map.get(a["doctor_id"], 0)
        a["delay_mins"] = d_mins
        a["adjusted_time"] = add_minutes_to_slot(a["slot_time"], d_mins) if (d_mins > 0 and a["status"] == "Confirmed") else a["slot_time"]

    conn.close()
    return {"today": today, "tomorrow": tomorrow, "doctors": docs, "appointments": appointments}


def log_call(user_message, detected_language, intent, tool_used, response_time_sec, status="SUCCESS"):
    conn = get_connection()
    conn.execute("""
        INSERT INTO call_logs (user_message, detected_language, intent, tool_used, response_time_sec, status, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """, (
        user_message,
        detected_language,
        intent,
        tool_used,
        round(float(response_time_sec), 2),
        status,
        datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    ))
    conn.commit()
    conn.close()


def get_metrics_summary():
    conn = get_connection()
    total = conn.execute("SELECT COUNT(*) FROM call_logs").fetchone()[0]
    success = conn.execute("SELECT COUNT(*) FROM call_logs WHERE status IN ('SUCCESS', 'INSTANT', 'FALLBACK')").fetchone()[0]
    avg_time = conn.execute("SELECT AVG(response_time_sec) FROM call_logs").fetchone()[0] or 0.0
    active_appts = conn.execute("SELECT COUNT(*) FROM appointments WHERE status = 'Confirmed'").fetchone()[0]
    recent_logs = [dict(r) for r in conn.execute("SELECT * FROM call_logs ORDER BY id DESC LIMIT 20").fetchall()]
    conn.close()
    return {
        "total_calls": total,
        "success_rate": round((success / total) * 100, 1) if total else 100.0,
        "avg_response_time": round(avg_time, 2),
        "active_appointments": active_appts,
        "recent_logs": recent_logs,
    }


if __name__ == "__main__":
    init_db()
    print("BolKar Clinic DB v3.1 Ready (1-Tap Override + Smart Delay Engine + Clinical Brief OCR)!")