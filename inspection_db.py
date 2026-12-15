"""SQLite 검사 이력 저장 및 화면 조회."""

from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import sqlite3

DB_PATH = Path(__file__).resolve().parent / "inspection_history.db"


def init_db():
    """DB가 없으면 생성하고, 기존 기록은 유지한다."""
    with closing(sqlite3.connect(DB_PATH)) as conn, conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS inspection_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                inspected_at TEXT NOT NULL,
                final_status TEXT NOT NULL,
                orientation INTEGER NOT NULL,
                parts_json TEXT NOT NULL
            )
        """)
    print("SQLite 데이터베이스 준비 완료")


def save_inspection(final_status, orientation, parts):
    """확정된 PASS/FAIL 결과 한 건을 저장하고 기록 번호를 반환한다."""
    if final_status not in ("PASS", "FAIL"):
        return None

    values = (
        datetime.now().astimezone().isoformat(timespec="seconds"),
        final_status,
        orientation,
        json.dumps(parts, ensure_ascii=False),
    )
    with closing(sqlite3.connect(DB_PATH)) as conn, conn:
        cursor = conn.execute("""
            INSERT INTO inspection_logs
                (inspected_at, final_status, orientation, parts_json)
            VALUES (?, ?, ?, ?)
        """, values)
        return cursor.lastrowid


def get_history(limit=30):
    """최근 검사 목록과 전체 PASS/FAIL 통계를 반환한다."""
    with closing(sqlite3.connect(DB_PATH)) as conn:
        records = conn.execute("""
            SELECT id, inspected_at, final_status, orientation, parts_json
            FROM inspection_logs ORDER BY id DESC LIMIT ?
        """, (limit,)).fetchall()
        total, passed, failed = conn.execute("""
            SELECT COUNT(*),
                   COALESCE(SUM(final_status = 'PASS'), 0),
                   COALESCE(SUM(final_status = 'FAIL'), 0)
            FROM inspection_logs
        """).fetchone()

    rows = []
    for record_id, inspected_at, status, direction, parts_json in records:
        parts = json.loads(parts_json)
        failed_parts = [name for name, info in parts.items() if info.get("status") == "FAIL"]
        rows.append({
            "id": record_id,
            "time": inspected_at,
            "status": status,
            "direction": direction,
            "failed_parts": ", ".join(failed_parts) or "-",
        })
    return rows, {"total": total, "passed": passed, "failed": failed}
