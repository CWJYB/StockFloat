"""SQLite 行情缓存：断网或接口失败时提供带状态标记的最后有效数据。"""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from utils.paths import cache_db_path


class Cache:
    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = Path(path) if path else cache_db_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS cache_entries (
                key TEXT PRIMARY KEY,
                payload TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        self._conn.commit()

    def put(self, key: str, payload: Any, updated_at: Optional[datetime] = None) -> None:
        stamp = (updated_at or datetime.now()).isoformat(timespec="seconds")
        text = json.dumps(payload, ensure_ascii=False)
        with self._lock:
            self._conn.execute(
                "REPLACE INTO cache_entries(key, payload, updated_at) VALUES (?, ?, ?)",
                (key, text, stamp),
            )
            self._conn.commit()

    def get(self, key: str) -> Optional[Tuple[Dict[str, Any], datetime]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT payload, updated_at FROM cache_entries WHERE key = ?", (key,)
            ).fetchone()
        if not row:
            return None
        try:
            payload = json.loads(row[0])
        except (TypeError, ValueError):
            return None
        try:
            stamp = datetime.fromisoformat(row[1])
        except ValueError:
            stamp = datetime.now()
        return payload, stamp

    def delete(self, key: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM cache_entries WHERE key = ?", (key,))
            self._conn.commit()

    def prune(self, days: int = 7) -> int:
        cutoff = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM cache_entries WHERE updated_at < ?", (cutoff,)
            )
            self._conn.commit()
            return cursor.rowcount

    def clear(self) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM cache_entries")
            self._conn.commit()
            self._conn.execute("VACUUM")

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except sqlite3.Error:
                pass


def cache_age_seconds(updated_at: datetime) -> float:
    now = datetime.now()
    if updated_at.tzinfo is not None:
        updated_at = updated_at.astimezone(timezone.utc).replace(tzinfo=None)
    return max(0.0, (now - updated_at).total_seconds())
