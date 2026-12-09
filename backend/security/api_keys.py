import hashlib
import os
import secrets
import sqlite3
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

_DEFAULT_DB_PATH = os.environ.get(
    "AEMA_API_KEYS_DB",
    os.environ.get("AEMA_DB_PATH", "adaptive_memory.db"),
)


def _get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(_DEFAULT_DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS user_api_keys (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            email TEXT,
            name TEXT NOT NULL,
            key_prefix TEXT NOT NULL,
            key_hash TEXT NOT NULL UNIQUE,
            created_at REAL NOT NULL,
            last_used_at REAL,
            revoked_at REAL,
            request_count INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    try:
        conn.execute("ALTER TABLE user_api_keys ADD COLUMN request_count INTEGER NOT NULL DEFAULT 0")
    except sqlite3.OperationalError:
        pass
    conn.commit()
    return conn


def _hash_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def create_user_api_key(user_id: str, email: Optional[str], name: str) -> Dict[str, Any]:
    raw_key = f"aema_sk_{secrets.token_hex(24)}"
    key_id = str(uuid.uuid4())
    key_prefix = raw_key[:16] + "..."
    now = time.time()
    with _get_conn() as conn:
        conn.execute(
            """
            INSERT INTO user_api_keys (id, user_id, email, name, key_prefix, key_hash, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (key_id, user_id, email, name.strip() or "Default Key", key_prefix, _hash_key(raw_key), now),
        )
        conn.commit()
    return {
        "id": key_id,
        "name": name.strip() or "Default Key",
        "key_prefix": key_prefix,
        "key": raw_key,
        "created_at": now,
    }


def list_user_api_keys(user_id: str) -> List[Dict[str, Any]]:
    with _get_conn() as conn:
        rows = conn.execute(
            """
            SELECT id, name, key_prefix, created_at, last_used_at, COALESCE(request_count, 0) AS request_count
            FROM user_api_keys
            WHERE user_id = ? AND revoked_at IS NULL
            ORDER BY created_at DESC
            """,
            (user_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def revoke_user_api_key(user_id: str, key_id: str) -> bool:
    with _get_conn() as conn:
        cur = conn.execute(
            """
            UPDATE user_api_keys
            SET revoked_at = ?
            WHERE id = ? AND user_id = ? AND revoked_at IS NULL
            """,
            (time.time(), key_id, user_id),
        )
        conn.commit()
        return cur.rowcount > 0


def resolve_user_api_key(raw_key: str) -> Optional[Tuple[str, Optional[str]]]:
    if not raw_key or not raw_key.startswith("aema_sk_"):
        return None
    key_hash = _hash_key(raw_key.strip())
    with _get_conn() as conn:
        row = conn.execute(
            """
            SELECT id, user_id, email
            FROM user_api_keys
            WHERE key_hash = ? AND revoked_at IS NULL
            """,
            (key_hash,),
        ).fetchone()
        if not row:
            return None
        conn.execute(
            "UPDATE user_api_keys SET last_used_at = ?, request_count = COALESCE(request_count, 0) + 1 WHERE id = ?",
            (time.time(), row["id"]),
        )
        conn.commit()
        return str(row["user_id"]), row["email"]
