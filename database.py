import json
import sqlite3
from datetime import datetime

DB_NAME = "bolkar.db"


def get_connection():
    conn = sqlite3.connect(DB_NAME, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_connection()
    cur = conn.cursor()

    # Table 1: Saved items, shortlists, and bookings
    cur.execute("""
        CREATE TABLE IF NOT EXISTS saved_actions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            category TEXT DEFAULT 'General',
            price_info TEXT,
            decision_score INTEGER DEFAULT 0,
            source_url TEXT,
            notes TEXT,
            status TEXT DEFAULT 'Shortlisted',
            created_at TEXT NOT NULL
        )
    """)

    # Table 2: Audit log for speed, reliability, and evaluation proof
    cur.execute("""
        CREATE TABLE IF NOT EXISTS search_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_query TEXT NOT NULL,
            detected_language TEXT,
            english_search_query TEXT,
            sources_count INTEGER DEFAULT 0,
            response_time_sec REAL DEFAULT 0.0,
            status TEXT DEFAULT 'SUCCESS',
            created_at TEXT NOT NULL
        )
    """)

    # Table 3: Persistent session & multi-turn conversation memory
    cur.execute("""
        CREATE TABLE IF NOT EXISTS sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_query TEXT NOT NULL,
            category TEXT DEFAULT 'General',
            detected_language TEXT DEFAULT 'English',
            result_json TEXT NOT NULL,
            chat_history_json TEXT DEFAULT '[]',
            created_at TEXT NOT NULL
        )
    """)

    conn.commit()
    conn.close()


def save_action(title, category, price_info, decision_score, source_url, notes="", status="Shortlisted"):
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""
        INSERT INTO saved_actions (title, category, price_info, decision_score, source_url, notes, status, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        title,
        category,
        price_info,
        int(decision_score),
        source_url,
        notes,
        status,
        datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    ))
    conn.commit()
    action_id = cur.lastrowid
    conn.close()
    return action_id


def get_saved_actions():
    conn = get_connection()
    rows = conn.execute("SELECT * FROM saved_actions ORDER BY id DESC").fetchall()
    conn.close()
    return [dict(row) for row in rows]


def update_action_status(action_id, new_status):
    conn = get_connection()
    conn.execute("UPDATE saved_actions SET status = ? WHERE id = ?", (new_status, action_id))
    conn.commit()
    conn.close()


def delete_action(action_id):
    conn = get_connection()
    conn.execute("DELETE FROM saved_actions WHERE id = ?", (action_id,))
    conn.commit()
    conn.close()


def log_search(user_query, detected_language, english_search_query, sources_count, response_time_sec, status="SUCCESS"):
    conn = get_connection()
    conn.execute("""
        INSERT INTO search_logs (user_query, detected_language, english_search_query, sources_count, response_time_sec, status, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """, (
        user_query,
        detected_language,
        english_search_query,
        int(sources_count),
        round(float(response_time_sec), 2),
        status,
        datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    ))
    conn.commit()
    conn.close()


def save_session(user_query, category, detected_language, result_dict):
    conn = get_connection()
    cur = conn.cursor()
    # Store lightweight result without heavy base64 audio
    clean_result = {k: v for k, v in result_dict.items() if k != "audio_base64"}
    cur.execute("""
        INSERT INTO sessions (user_query, category, detected_language, result_json, chat_history_json, created_at)
        VALUES (?, ?, ?, ?, '[]', ?)
    """, (
        user_query,
        category,
        detected_language,
        json.dumps(clean_result, ensure_ascii=False),
        datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    ))
    conn.commit()
    session_id = cur.lastrowid
    conn.close()
    return session_id


def get_recent_sessions(limit=12):
    conn = get_connection()
    rows = conn.execute(
        "SELECT id, user_query, category, detected_language, created_at FROM sessions ORDER BY id DESC LIMIT ?",
        (limit,),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_session_by_id(session_id):
    conn = get_connection()
    row = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
    conn.close()
    if not row:
        return None
    item = dict(row)
    item["result"] = json.loads(item["result_json"])
    item["chat_history"] = json.loads(item["chat_history_json"] or "[]")
    return item


def append_session_chat(session_id, user_msg, assistant_reply, action="ANSWER"):
    if not session_id:
        return
    conn = get_connection()
    row = conn.execute("SELECT chat_history_json FROM sessions WHERE id = ?", (session_id,)).fetchone()
    if row:
        history = json.loads(row["chat_history_json"] or "[]")
        history.append({
            "user": user_msg,
            "assistant": assistant_reply,
            "action": action,
            "timestamp": datetime.now().strftime("%H:%M"),
        })
        conn.execute(
            "UPDATE sessions SET chat_history_json = ? WHERE id = ?",
            (json.dumps(history, ensure_ascii=False), session_id),
        )
        conn.commit()
    conn.close()


def get_metrics_summary():
    conn = get_connection()
    total = conn.execute("SELECT COUNT(*) FROM search_logs").fetchone()[0]
    success = conn.execute("SELECT COUNT(*) FROM search_logs WHERE status IN ('SUCCESS', 'FALLBACK')").fetchone()[0]
    avg_time = conn.execute("SELECT AVG(response_time_sec) FROM search_logs").fetchone()[0] or 0.0
    total_saved = conn.execute("SELECT COUNT(*) FROM saved_actions").fetchone()[0]
    recent_logs = [dict(r) for r in conn.execute("SELECT * FROM search_logs ORDER BY id DESC LIMIT 15").fetchall()]
    conn.close()

    success_rate = round((success / total) * 100, 1) if total > 0 else 100.0
    return {
        "total_searches": total,
        "success_rate": success_rate,
        "avg_response_time": round(avg_time, 2),
        "total_saved_actions": total_saved,
        "recent_logs": recent_logs,
    }


if __name__ == "__main__":
    init_db()
    print("Database upgraded with Persistent Session Memory!")