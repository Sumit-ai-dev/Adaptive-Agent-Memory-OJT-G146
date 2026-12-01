"""
Dual-Engine Memory Persistence Layer.
Implements SQLiteMemoryStore for zero-dependency reproducible offline benchmarking,
and SupabaseMemoryStore for production PostgreSQL pgvector cloud serving.
"""

from abc import ABC, abstractmethod
from datetime import datetime, timezone
import json
import logging
import os
import sqlite3
from typing import Any, Dict, List, Optional, Tuple
from uuid import uuid4
import httpx
import numpy as np

try:
    import asyncpg
    from pgvector.asyncpg import register_vector
    HAS_POSTGRES = True
except ImportError:
    asyncpg = None
    register_vector = None
    HAS_POSTGRES = False

from ai_service.config import settings
from ai_service.tools.evaluator import EvaluationOutcome
from ai_service.trust_math import calculate_probation_quota, should_quarantine
from models.domain import ExperienceStatus, TaskDomain
from models.experience import Experience, TrustHistoryRecord, utc_now_iso

logger = logging.getLogger("ai_service.memory.store")


class BaseMemoryStore(ABC):
    """
    Abstract interface for Experience persistence.
    """

    @abstractmethod
    async def add_experience(self, exp: Experience) -> str:
        pass

    @abstractmethod
    async def get_experience(self, experience_id: str) -> Optional[Experience]:
        pass

    @abstractmethod
    async def update_trust(
        self,
        experience_id: str,
        new_trust: float,
        reason: Optional[str] = None,
        execution_id: Optional[str] = None,
        status: Optional[str] = None,
        binary_outcome: Optional[int] = None,
    ) -> TrustHistoryRecord:
        """
        F3: `binary_outcome` is the evaluator-produced task outcome (0 or 1).

        When supplied, this call counts as ONE task-level observation and increments
        `uses_count` plus exactly one of `successes_count` / `failures_count`.
        When None, the call is an administrative adjustment (e.g. manual deletion),
        not an observation, and no counter is touched.
        """
        pass

    @abstractmethod
    async def admin_recover_to_probation(
        self,
        experience_id: str,
        reason: str,
        actor_id: str = "system:admin_api_key",
        client_ref: Optional[str] = None,
    ) -> Experience:
        """
        Safely transitions an experience from DEPRECATED to CANDIDATE probation.
        Preserves all historical failure, success, and uses counters.
        """
        pass

    @abstractmethod
    async def record_probationary_probe(
        self,
        experience_id: str,
        outcome: EvaluationOutcome,
        execution_id: str,
        task_fingerprint: str,
        actor_id: str = "system:admin_api_key",
        client_ref: Optional[str] = None,
    ) -> Tuple[Experience, TrustHistoryRecord]:
        """
        Atomically evaluates and persists an isolated probationary validation probe.
        Enforces fingerprint and execution-id idempotency.
        """
        pass

    @abstractmethod
    async def list_experiences(
        self,
        domain: Optional[TaskDomain] = None,
        status: Optional[ExperienceStatus] = None,
        min_trust: Optional[float] = None,
        user_id: Optional[str] = None,
        exact_user_match: bool = False,
    ) -> List[Experience]:
        pass

    @abstractmethod
    async def search_similar(
        self,
        query_embedding: List[float],
        domain: Optional[TaskDomain] = None,
        top_k: int = 5,
        user_id: Optional[str] = None,
        exact_user_match: bool = False,
    ) -> List[Tuple[Experience, float]]:
        """
        Returns list of (Experience, cosine_similarity) tuples.
        """
        pass

    async def reembed_stale_hash_vectors(self) -> int:
        """Re-embed stored memories that still carry offline hash vectors when neural model is active."""
        return 0

    async def delete_experience(self, experience_id: str) -> bool:
        """Hard-delete an experience record (for GDPR/PII compliance)."""
        raise NotImplementedError("delete_experience is not implemented on this store.")

    # ─── Execution Trace Persistence ─────────────────────────────────────────

    def _ensure_in_memory_executions(self) -> None:
        if not hasattr(self, "_executions_cache"):
            self._executions_cache: Dict[str, Any] = {}

    async def save_execution(self, execution: Any) -> None:
        """Persist a task execution record to durable storage or fallback cache."""
        self._ensure_in_memory_executions()
        self._executions_cache[execution.id] = execution

    async def get_execution(self, execution_id: str) -> Optional[Any]:
        """Fetch a specific execution trace by ID."""
        self._ensure_in_memory_executions()
        return self._executions_cache.get(execution_id)

    async def list_executions(
        self,
        domain: Optional[str] = None,
        memory_mode: Optional[str] = None,
        session_id: Optional[str] = None,
        user_id: Optional[str] = None,
        unauthenticated_only: bool = False,
        limit: int = 20,
        offset: int = 0,
    ) -> Tuple[int, List[Any]]:
        """List paginated execution records with multi-tenant filtering."""
        self._ensure_in_memory_executions()
        items = list(self._executions_cache.values())
        filtered = []
        for ex in items:
            ex_domain = getattr(getattr(ex, "task_domain", None), "value", str(getattr(ex, "task_domain", "")))
            ex_mode = getattr(getattr(ex, "memory_mode", None), "value", str(getattr(ex, "memory_mode", "")))
            if domain and domain != "all" and ex_domain != domain:
                continue
            if memory_mode and memory_mode != "all" and ex_mode != memory_mode:
                continue
            if session_id and getattr(ex, "session_id", None) != session_id:
                continue
            if user_id and getattr(ex, "user_id", None) != user_id:
                continue
            if unauthenticated_only and (getattr(ex, "user_id", None) is not None and getattr(ex, "user_id", None) != "anonymous"):
                continue
            filtered.append(ex)
        return len(filtered), filtered[offset : offset + limit]

    async def list_sessions(
        self,
        user_id: Optional[str] = None,
        unauthenticated_only: bool = False,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        """List distinct conversational sessions."""
        self._ensure_in_memory_executions()
        seen: Dict[str, Dict[str, Any]] = {}
        for ex in self._executions_cache.values():
            if user_id and getattr(ex, "user_id", None) != user_id:
                continue
            if unauthenticated_only and (getattr(ex, "user_id", None) is not None and getattr(ex, "user_id", None) != "anonymous"):
                continue
            sid = getattr(ex, "session_id", None)
            if sid and sid not in seen:
                seen[sid] = {
                    "sessionId": sid,
                    "title": (getattr(ex, "task_input", "") or "New Conversation")[:60],
                    "lastActive": str(getattr(ex, "created_at", "")),
                    "turnCount": 1,
                }
            elif sid:
                seen[sid]["turnCount"] += 1
        return list(seen.values())[:limit]

    async def clear_executions(self) -> int:
        """Clear execution trace records."""
        self._ensure_in_memory_executions()
        count = len(self._executions_cache)
        self._executions_cache.clear()
        return count

    def _ensure_in_memory_conversations(self) -> None:
        if not hasattr(self, "_conversations_cache"):
            self._conversations_cache: Dict[str, Any] = {}
        if not hasattr(self, "_messages_cache"):
            self._messages_cache: Dict[str, List[Any]] = {}

    async def create_conversation(self, conv: Any) -> Any:
        self._ensure_in_memory_conversations()
        if conv.id in self._conversations_cache:
            raise ValueError(f"Conversation with id '{conv.id}' already exists")
        self._conversations_cache[conv.id] = conv
        return conv

    async def get_conversation(self, conv_id: str, user_id: Optional[str] = None) -> Optional[Any]:
        self._ensure_in_memory_conversations()
        conv = self._conversations_cache.get(conv_id)
        if conv and user_id and getattr(conv, "user_id", None) != user_id:
            return None
        return conv

    async def list_conversations(
        self,
        user_id: Optional[str] = None,
        unauthenticated_only: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> Tuple[int, List[Any]]:
        self._ensure_in_memory_conversations()
        items = list(self._conversations_cache.values())
        filtered = []
        for c in items:
            c_uid = getattr(c, "user_id", None)
            if user_id and c_uid != user_id:
                continue
            if unauthenticated_only and c_uid is not None and c_uid != "anonymous":
                continue
            filtered.append(c)
        filtered.sort(key=lambda x: (getattr(x, "is_pinned", False), str(getattr(x, "updated_at", ""))), reverse=True)
        return len(filtered), filtered[offset : offset + limit]

    async def update_conversation(
        self,
        conv_id: str,
        user_id: Optional[str] = None,
        title: Optional[str] = None,
        is_pinned: Optional[bool] = None,
    ) -> Optional[Any]:
        self._ensure_in_memory_conversations()
        conv = await self.get_conversation(conv_id, user_id=user_id)
        if not conv:
            return None
        if title is not None:
            conv.title = title
        if is_pinned is not None:
            conv.is_pinned = is_pinned
        conv.updated_at = datetime.now(timezone.utc)
        return conv

    async def delete_conversation(self, conv_id: str, user_id: Optional[str] = None) -> bool:
        self._ensure_in_memory_conversations()
        conv = await self.get_conversation(conv_id, user_id=user_id)
        if not conv:
            return False
        self._conversations_cache.pop(conv_id, None)
        self._messages_cache.pop(conv_id, None)
        return True

    async def add_conversation_message(self, msg: Any) -> Any:
        self._ensure_in_memory_conversations()
        cid = getattr(msg, "conversation_id", "")
        if cid not in self._messages_cache:
            self._messages_cache[cid] = []
        self._messages_cache[cid].append(msg)
        if cid in self._conversations_cache:
            conv = self._conversations_cache[cid]
            conv.message_count = len(self._messages_cache[cid])
            conv.updated_at = datetime.now(timezone.utc)
        return msg

    async def get_conversation_messages(self, conv_id: str, user_id: Optional[str] = None) -> List[Any]:
        self._ensure_in_memory_conversations()
        conv = await self.get_conversation(conv_id, user_id=user_id)
        if not conv:
            return []
        return list(self._messages_cache.get(conv_id, []))

    async def clear_conversations(self, user_id: Optional[str] = None) -> int:
        self._ensure_in_memory_conversations()
        if user_id:
            to_del = [cid for cid, c in self._conversations_cache.items() if getattr(c, "user_id", None) == user_id]
            for cid in to_del:
                self._conversations_cache.pop(cid, None)
                self._messages_cache.pop(cid, None)
            return len(to_del)
        count = len(self._conversations_cache)
        self._conversations_cache.clear()
        self._messages_cache.clear()
        return count


class SQLiteMemoryStore(BaseMemoryStore):
    """
    SQLite-backed local vector store. Zero cloud infrastructure required.
    Uses numpy for vectorized cosine similarity search over stored embeddings.
    """

    def __init__(self, db_path: Optional[str] = None, auto_seed: bool = False):
        self.db_path = db_path or settings.SQLITE_DB_PATH
        self.auto_seed = auto_seed
        os.makedirs(os.path.dirname(os.path.abspath(self.db_path)), exist_ok=True)
        self._init_tables()

    def _get_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _get_write_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, isolation_level=None, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 30000")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _init_tables(self) -> None:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS experiences (
                    id TEXT PRIMARY KEY,
                    user_id TEXT,
                    task_domain TEXT NOT NULL,
                    trigger_condition TEXT NOT NULL,
                    strategy_lesson TEXT NOT NULL,
                    pitfall TEXT,
                    confidence REAL NOT NULL DEFAULT 0.85,
                    trust_score REAL NOT NULL DEFAULT 0.75,
                    uses_count INTEGER NOT NULL DEFAULT 0,
                    successes_count INTEGER NOT NULL DEFAULT 0,
                    failures_count INTEGER NOT NULL DEFAULT 0,
                    probation_successes INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'active',
                    embedding TEXT,
                    source_task_id TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            """)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS trust_history (
                    id TEXT PRIMARY KEY,
                    experience_id TEXT NOT NULL,
                    execution_id TEXT,
                    old_trust REAL NOT NULL,
                    new_trust REAL NOT NULL,
                    delta REAL NOT NULL,
                    reason TEXT,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(experience_id) REFERENCES experiences(id)
                )
            """)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS probation_task_fingerprints (
                    id TEXT PRIMARY KEY,
                    experience_id TEXT NOT NULL,
                    execution_id TEXT NOT NULL UNIQUE,
                    fingerprint TEXT NOT NULL,
                    outcome_reward REAL NOT NULL,
                    is_success INTEGER NOT NULL,
                    actor_id TEXT NOT NULL,
                    client_ref TEXT,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(experience_id) REFERENCES experiences(id),
                    UNIQUE(experience_id, fingerprint)
                )
            """)
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_exp_domain_status ON experiences(task_domain, status)")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_exp_trust ON experiences(trust_score DESC)")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_probation_fp ON probation_task_fingerprints(experience_id, fingerprint)")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_probation_exec ON probation_task_fingerprints(execution_id)")

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS task_executions (
                    id TEXT PRIMARY KEY,
                    session_id TEXT,
                    user_id TEXT,
                    task_input TEXT NOT NULL,
                    task_domain TEXT NOT NULL,
                    memory_mode TEXT NOT NULL,
                    memory_enabled INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL DEFAULT 'completed',
                    outcome_score REAL,
                    latency_ms INTEGER DEFAULT 0,
                    tokens_used INTEGER DEFAULT 0,
                    new_experience_created INTEGER DEFAULT 0,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT (datetime('now'))
                )
            """)

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS conversations (
                    id TEXT PRIMARY KEY,
                    user_id TEXT,
                    title TEXT NOT NULL DEFAULT 'New Conversation',
                    is_pinned INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL DEFAULT (datetime('now')),
                    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
                )
            """)
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_conv_user ON conversations(user_id)")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_conv_pinned ON conversations(is_pinned, updated_at DESC)")

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS conversation_messages (
                    id TEXT PRIMARY KEY,
                    conversation_id TEXT NOT NULL,
                    user_id TEXT,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT (datetime('now')),
                    FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
                )
            """)
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_conv_msg_conv ON conversation_messages(conversation_id, created_at ASC)")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_conv_msg_user ON conversation_messages(user_id)")

            # Idempotent migration for existing SQLite databases
            cursor.execute("PRAGMA table_info(experiences)")
            columns = [col[1] for col in cursor.fetchall()]
            if "probation_successes" not in columns:
                cursor.execute("ALTER TABLE experiences ADD COLUMN probation_successes INTEGER NOT NULL DEFAULT 0")

            cursor.execute("PRAGMA table_info(task_executions)")
            exec_cols = [c[1] for c in cursor.fetchall()]
            if "session_id" not in exec_cols:
                try:
                    cursor.execute("ALTER TABLE task_executions ADD COLUMN session_id TEXT")
                except Exception:
                    pass
            if "user_id" not in exec_cols:
                try:
                    cursor.execute("ALTER TABLE task_executions ADD COLUMN user_id TEXT")
                except Exception:
                    pass

            cursor.execute("CREATE INDEX IF NOT EXISTS idx_task_exec_user ON task_executions(user_id)")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_task_exec_session ON task_executions(session_id)")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_task_exec_created ON task_executions(created_at DESC)")

            conn.commit()
            if self.auto_seed:
                self._seed_default_experiences(conn)

    def _seed_default_experiences(self, conn: sqlite3.Connection) -> None:
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM experiences WHERE id = 'exp-coding-001'")
        if cursor.fetchone()[0] > 0:
            return

        seeds = [
            (
                "exp-coding-001", None, "coding",
                "Recursive depth calculation in deeply nested tree structures",
                "Use iterative traversal with an explicit deque/stack to prevent RecursionError on deep trees",
                "Do not use default sys.setrecursionlimit above 5000 due to OS C-stack overflow risks",
                0.92, 0.88, 45, 42, 3, "active", None, None, "2026-08-20T14:20:00Z", "2026-09-08T11:45:00Z"
            ),
            (
                "exp-research-002", None, "research",
                "Multi-source factual claims in academic literature",
                "Cross-reference claims across at least 2 independent peer-reviewed primary citations before synthesizing conclusions",
                "Do not cite single secondary review summaries when empirical rate estimates diverge significantly",
                0.90, 0.94, 120, 114, 6, "active", None, None, "2026-08-15T10:00:00Z", "2026-09-09T18:30:00Z"
            ),
            (
                "exp-analysis-003", None, "analysis",
                "Time series financial forecasting with missing date intervals",
                "Resample time series with forward-fill strictly up to 2 intervals, then flag remaining gaps as NaN",
                "Do not apply linear interpolation across market holiday boundary discontinuities",
                0.85, 0.82, 30, 26, 4, "active", None, None, "2026-08-28T09:15:00Z", "2026-09-07T16:10:00Z"
            ),
            (
                "exp-candidate-004", None, "coding",
                "High-concurrency async SQLite connection pooling",
                "Enable WAL mode and use a dedicated write queue with short exponential backoffs",
                "Do not share raw SQLite connection objects across asyncio thread boundaries",
                0.80, 0.50, 5, 4, 1, "candidate", None, None, "2026-09-01T12:00:00Z", "2026-09-10T14:00:00Z"
            ),
            (
                "exp-deprecated-005", None, "coding",
                "HTML parsing from unstructured web pages",
                "Use complex regular expressions to extract nested div contents",
                "Regex parsing fails catastrophically on malformed or non-compliant HTML trees",
                0.30, 0.22, 18, 2, 16, "deprecated", None, None, "2026-08-10T08:00:00Z", "2026-09-10T20:15:00Z"
            ),
        ]

        try:
            from ai_service.embedder import local_embedder
        except Exception:
            local_embedder = None

        for item in seeds:
            id_, uid, domain, trig, strat, pit, conf, trust, uses, succ, fail, stat, emb, src, cat, uat = item
            if local_embedder is not None:
                try:
                    vec = local_embedder.embed_text(trig)
                    emb = json.dumps(vec)
                except Exception:
                    emb = None
            cursor.execute("""
                INSERT OR IGNORE INTO experiences (
                    id, user_id, task_domain, trigger_condition, strategy_lesson, pitfall,
                    confidence, trust_score, uses_count, successes_count, failures_count,
                    probation_successes, status, embedding, source_task_id, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?)
            """, (id_, uid, domain, trig, strat, pit, conf, trust, uses, succ, fail, stat, emb, src, cat, uat))
        conn.commit()

    async def add_experience(self, exp: Experience) -> str:
        # P0-3: Nothing in the pipeline previously populated `Experience.embedding`,
        # so every stored memory scored cosine 0.0 and was unreachable by retrieval.
        # Compute the embedding here -- the single write chokepoint for the store --
        # from `trigger_condition`, which is the field the retrieval query is matched
        # against. An explicitly supplied embedding is never overwritten.
        if exp.embedding is None:
            from ai_service.embedder import local_embedder

            exp.embedding = local_embedder.embed_text(exp.trigger_condition or "")

        with self._get_connection() as conn:
            cursor = conn.cursor()
            embedding_json = json.dumps(exp.embedding) if exp.embedding is not None else None
            prob_successes = getattr(exp, "probation_successes", 0)
            cursor.execute("""
                INSERT OR REPLACE INTO experiences (
                    id, user_id, task_domain, trigger_condition, strategy_lesson, pitfall,
                    confidence, trust_score, uses_count, successes_count, failures_count,
                    probation_successes, status, embedding, source_task_id, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                exp.id, exp.user_id, exp.task_domain.value if isinstance(exp.task_domain, TaskDomain) else exp.task_domain,
                exp.trigger_condition, exp.strategy_lesson, exp.pitfall,
                exp.confidence, exp.trust_score, exp.uses_count, exp.successes_count, exp.failures_count,
                prob_successes,
                exp.status.value if isinstance(exp.status, ExperienceStatus) else exp.status,
                embedding_json, exp.source_task_id, exp.created_at, exp.updated_at,
            ))
            conn.commit()
            return exp.id

    async def get_experience(self, experience_id: str) -> Optional[Experience]:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM experiences WHERE id = ?", (experience_id,))
            row = cursor.fetchone()
            if not row:
                return None
            return self._row_to_experience(row)

    async def update_trust(
        self,
        experience_id: str,
        new_trust: float,
        reason: Optional[str] = None,
        execution_id: Optional[str] = None,
        status: Optional[str] = None,
        binary_outcome: Optional[int] = None,
    ) -> TrustHistoryRecord:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT trust_score, successes_count, failures_count, uses_count, status, probation_successes FROM experiences WHERE id = ?", (experience_id,))
            row = cursor.fetchone()
            if not row:
                raise ValueError(f"Experience '{experience_id}' not found.")

            old_trust = float(row["trust_score"])
            delta = float(new_trust - old_trust)
            current_status = row["status"]

            if status is not None:
                new_status = status
            elif new_trust < settings.THETA_CUTOFF:
                new_status = ExperienceStatus.DEPRECATED.value
            elif current_status == ExperienceStatus.CANDIDATE.value and new_trust >= settings.RELIABILITY_THRESHOLD:
                quota = calculate_probation_quota(int(row["failures_count"]))
                cur_probation = int(row["probation_successes"]) if "probation_successes" in row.keys() else 0
                calc_successes = int(row["successes_count"]) + (1 if binary_outcome == 1 else 0)
                calc_failures = int(row["failures_count"]) + (1 if binary_outcome == 0 else 0)
                if (cur_probation >= quota and
                    not should_quarantine(calc_successes, calc_failures, gamma=settings.QUARANTINE_GAMMA, threshold=settings.RELIABILITY_THRESHOLD)):
                    new_status = ExperienceStatus.ACTIVE.value
                else:
                    new_status = ExperienceStatus.CANDIDATE.value
            else:
                new_status = current_status

            # Enforce state machine transitions:
            # 1. Reject direct DEPRECATED -> ACTIVE transitions
            if current_status == ExperienceStatus.DEPRECATED.value and new_status == ExperienceStatus.ACTIVE.value:
                raise ValueError(
                    f"Invalid state transition: Cannot transition directly from {current_status} to {new_status}. "
                    f"DEPRECATED experiences must transition through CANDIDATE probation first."
                )

            # 2. Promote candidate only when quota is met, trust >= 0.70, and quarantine permits retrieval
            if current_status == ExperienceStatus.CANDIDATE.value and new_status == ExperienceStatus.ACTIVE.value:
                quota = calculate_probation_quota(int(row["failures_count"]))
                cur_probation = int(row["probation_successes"]) if "probation_successes" in row.keys() else 0
                calc_successes = int(row["successes_count"]) + (1 if binary_outcome == 1 else 0)
                calc_failures = int(row["failures_count"]) + (1 if binary_outcome == 0 else 0)
                if cur_probation < quota:
                    raise ValueError(
                        f"Cannot promote CANDIDATE '{experience_id}' to ACTIVE: probation quota not met "
                        f"({cur_probation}/{quota} verified probationary successes)."
                    )
                if new_trust < settings.RELIABILITY_THRESHOLD:
                    raise ValueError(
                        f"Cannot promote CANDIDATE '{experience_id}' to ACTIVE: trust score {new_trust:.4f} "
                        f"is below reliability threshold {settings.RELIABILITY_THRESHOLD:.2f}."
                    )
                if should_quarantine(calc_successes, calc_failures, gamma=settings.QUARANTINE_GAMMA, threshold=settings.RELIABILITY_THRESHOLD):
                    raise ValueError(
                        f"Cannot promote CANDIDATE '{experience_id}' to ACTIVE: Bayesian quarantine policy forbids promotion."
                    )

            if binary_outcome is None:
                uses_inc = 0
                success_inc = 0
                failure_inc = 0
            else:
                outcome = int(binary_outcome)
                if outcome not in (0, 1):
                    raise ValueError(f"binary_outcome must be 0 or 1, got {binary_outcome!r}")
                uses_inc = 1
                success_inc = 1 if outcome == 1 else 0
                failure_inc = 1 - success_inc

            now = utc_now_iso()

            cursor.execute("""
                UPDATE experiences SET
                    trust_score = ?,
                    status = ?,
                    uses_count = uses_count + ?,
                    successes_count = successes_count + ?,
                    failures_count = failures_count + ?,
                    updated_at = ?
                WHERE id = ?
            """, (new_trust, new_status, uses_inc, success_inc, failure_inc, now, experience_id))

            record = TrustHistoryRecord(
                experience_id=experience_id,
                execution_id=execution_id,
                old_trust=old_trust,
                new_trust=new_trust,
                delta=delta,
                reason=reason,
                created_at=now,
            )

            cursor.execute("""
                INSERT INTO trust_history (id, experience_id, execution_id, old_trust, new_trust, delta, reason, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                record.id, record.experience_id, record.execution_id,
                record.old_trust, record.new_trust, record.delta,
                record.reason, record.created_at,
            ))
            conn.commit()
            return record

    async def admin_recover_to_probation(
        self,
        experience_id: str,
        reason: str,
        actor_id: str = "system:admin_api_key",
        client_ref: Optional[str] = None,
    ) -> Experience:
        if not reason or len(reason.strip()) < 15:
            raise ValueError("A meaningful audit reason of at least 15 characters is required for recovery.")

        conn = self._get_write_connection()
        try:
            conn.execute("BEGIN IMMEDIATE")
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM experiences WHERE id = ?", (experience_id,))
            row = cursor.fetchone()
            if not row:
                raise ValueError(f"Experience '{experience_id}' not found.")

            current_status = row["status"]
            if current_status != ExperienceStatus.DEPRECATED.value:
                raise ValueError(
                    f"Experience '{experience_id}' is in status '{current_status}'. "
                    f"Only DEPRECATED memories can be recovered to CANDIDATE probation."
                )

            now = utc_now_iso()
            cursor.execute("""
                UPDATE experiences SET
                    status = ?,
                    probation_successes = 0,
                    updated_at = ?
                WHERE id = ?
            """, (ExperienceStatus.CANDIDATE.value, now, experience_id))

            old_trust = float(row["trust_score"])
            audit_reason = f"Administrative recovery to probation by {actor_id}: {reason.strip()}"
            if client_ref:
                audit_reason += f" [CLIENT_REF: {client_ref.strip()}]"

            rec_id = str(uuid4())
            cursor.execute("""
                INSERT INTO trust_history (id, experience_id, execution_id, old_trust, new_trust, delta, reason, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (rec_id, experience_id, f"admin_rec_{uuid4().hex[:8]}", old_trust, old_trust, 0.0, audit_reason, now))

            cursor.execute("SELECT * FROM experiences WHERE id = ?", (experience_id,))
            updated_row = cursor.fetchone()
            result_exp = self._row_to_experience(updated_row)
            conn.execute("COMMIT")
            return result_exp
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except Exception as rb_err:
                logger.warning(f"Rollback failed: {rb_err}")
            raise
        finally:
            conn.close()

    async def record_probationary_probe(
        self,
        experience_id: str,
        outcome: EvaluationOutcome,
        execution_id: str,
        task_fingerprint: str,
        actor_id: str = "system:admin_api_key",
        client_ref: Optional[str] = None,
    ) -> Tuple[Experience, TrustHistoryRecord]:
        conn = self._get_write_connection()
        try:
            conn.execute("BEGIN IMMEDIATE")
            cursor = conn.cursor()

            # 1. Idempotency checks
            cursor.execute("SELECT id FROM probation_task_fingerprints WHERE execution_id = ?", (execution_id,))
            if cursor.fetchone():
                raise ValueError(f"Duplicate execution ID '{execution_id}': cannot process probe twice.")

            cursor.execute("SELECT id FROM trust_history WHERE execution_id = ?", (execution_id,))
            if cursor.fetchone():
                raise ValueError(f"Duplicate execution ID '{execution_id}': cannot process probe twice.")

            cursor.execute(
                "SELECT id FROM probation_task_fingerprints WHERE experience_id = ? AND fingerprint = ?",
                (experience_id, task_fingerprint),
            )
            if cursor.fetchone():
                raise ValueError(
                    f"Duplicate task fingerprint '{task_fingerprint}' for experience '{experience_id}'. "
                    f"Repeated probe cannot mutate counters or increment probation quota."
                )

            # 2. Fetch experience
            cursor.execute("SELECT * FROM experiences WHERE id = ?", (experience_id,))
            row = cursor.fetchone()
            if not row:
                raise ValueError(f"Experience '{experience_id}' not found.")

            if row["status"] != ExperienceStatus.CANDIDATE.value:
                raise ValueError(
                    f"Experience '{experience_id}' is in status '{row['status']}'. "
                    f"Only CANDIDATE memories can undergo probationary validation."
                )

            old_trust = float(row["trust_score"])
            cur_uses = int(row["uses_count"])
            cur_successes = int(row["successes_count"])
            cur_failures = int(row["failures_count"])
            cur_probation = int(row["probation_successes"]) if "probation_successes" in row.keys() else 0

            # 3. Classify outcome
            details = outcome.details or {}
            is_inconclusive = (
                details.get("status") == "inconclusive"
                or details.get("error") in ("missing_test_code", "harness_error", "infrastructure_error", "invalid_setup", "provider_error")
                or (bool(outcome.reason) and outcome.reason.strip().lower().startswith("inconclusive"))
            )

            now = utc_now_iso()
            if is_inconclusive:
                new_trust = old_trust
                delta = 0.0
                new_status = ExperienceStatus.CANDIDATE.value
                uses_inc = 0
                success_inc = 0
                failure_inc = 0
                prob_inc = 0
                audit_reason = f"Inconclusive probe evaluation ({details.get('error', 'unverified')}): trust and counters preserved"
            elif outcome.is_success:
                new_trust = round((settings.ALPHA_SUCCESS * old_trust) + ((1.0 - settings.ALPHA_SUCCESS) * 1.0), 4)
                delta = round(new_trust - old_trust, 4)
                uses_inc = 1
                success_inc = 1
                failure_inc = 0
                prob_inc = 1
                new_probation = cur_probation + prob_inc
                new_successes = cur_successes + success_inc

                quota = calculate_probation_quota(cur_failures)
                is_quota_met = new_probation >= quota
                is_trust_admissible = new_trust >= settings.RELIABILITY_THRESHOLD
                is_quarantine_permitted = not should_quarantine(
                    new_successes,
                    cur_failures,
                    gamma=settings.QUARANTINE_GAMMA,
                    threshold=settings.RELIABILITY_THRESHOLD,
                )

                if is_quota_met and is_trust_admissible and is_quarantine_permitted:
                    new_status = ExperienceStatus.ACTIVE.value
                    audit_reason = (
                        f"Probation verified success (R={outcome.reward:.2f}): promoted to ACTIVE "
                        f"(quota {new_probation}/{quota} met, trust {new_trust:.4f} >= {settings.RELIABILITY_THRESHOLD:.2f})"
                    )
                else:
                    new_status = ExperienceStatus.CANDIDATE.value
                    reasons = []
                    if not is_quota_met:
                        reasons.append(f"quota {new_probation}/{quota}")
                    if not is_trust_admissible:
                        reasons.append(f"trust {new_trust:.4f} < {settings.RELIABILITY_THRESHOLD:.2f}")
                    if not is_quarantine_permitted:
                        reasons.append("quarantine policy")
                    audit_reason = (
                        f"Probation verified success (R={outcome.reward:.2f}): retained in CANDIDATE "
                        f"({', '.join(reasons)})"
                    )
            else:
                new_trust = round(settings.BETA_FAILURE * old_trust, 4)
                delta = round(new_trust - old_trust, 4)
                new_status = ExperienceStatus.DEPRECATED.value
                uses_inc = 1
                success_inc = 0
                failure_inc = 1
                prob_inc = 0
                audit_reason = f"Probation verified failure ({outcome.reason}): revoked to DEPRECATED"

            if client_ref:
                audit_reason += f" [CLIENT_REF: {client_ref.strip()}]"

            # 4. Atomically persist experience updates
            cursor.execute("""
                UPDATE experiences SET
                    trust_score = ?,
                    status = ?,
                    uses_count = uses_count + ?,
                    successes_count = successes_count + ?,
                    failures_count = failures_count + ?,
                    probation_successes = probation_successes + ?,
                    updated_at = ?
                WHERE id = ?
            """, (new_trust, new_status, uses_inc, success_inc, failure_inc, prob_inc, now, experience_id))

            # 5. Idempotently record fingerprint for verified observations (success or failure)
            if not is_inconclusive:
                fp_id = str(uuid4())
                cursor.execute("""
                    INSERT INTO probation_task_fingerprints (
                        id, experience_id, execution_id, fingerprint, outcome_reward,
                        is_success, actor_id, client_ref, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    fp_id, experience_id, execution_id, task_fingerprint,
                    float(outcome.reward), 1 if outcome.is_success else 0,
                    actor_id, client_ref, now
                ))

            # 6. Append trust history ledger
            history_record = TrustHistoryRecord(
                experience_id=experience_id,
                execution_id=execution_id,
                old_trust=old_trust,
                new_trust=new_trust,
                delta=delta,
                reason=audit_reason,
                created_at=now,
            )
            cursor.execute("""
                INSERT INTO trust_history (id, experience_id, execution_id, old_trust, new_trust, delta, reason, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                history_record.id, history_record.experience_id, history_record.execution_id,
                history_record.old_trust, history_record.new_trust, history_record.delta,
                history_record.reason, history_record.created_at
            ))

            cursor.execute("SELECT * FROM experiences WHERE id = ?", (experience_id,))
            updated_exp_row = cursor.fetchone()
            result_exp = self._row_to_experience(updated_exp_row)
            conn.execute("COMMIT")
            return result_exp, history_record
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except Exception as rb_err:
                logger.warning(f"Rollback failed: {rb_err}")
            raise
        finally:
            conn.close()

    async def list_experiences(
        self,
        domain: Optional[TaskDomain] = None,
        status: Optional[ExperienceStatus] = None,
        min_trust: Optional[float] = None,
        user_id: Optional[str] = None,
        exact_user_match: bool = False,
    ) -> List[Experience]:
        query = "SELECT * FROM experiences WHERE 1=1"
        params: List[Any] = []
        if domain:
            query += " AND task_domain = ?"
            params.append(domain.value if isinstance(domain, TaskDomain) else domain)
        if status:
            query += " AND status = ?"
            params.append(status.value if isinstance(status, ExperienceStatus) else status)
        if min_trust is not None:
            query += " AND trust_score >= ?"
            params.append(min_trust)
        if user_id is not None:
            if exact_user_match:
                query += " AND user_id = ?"
            else:
                query += " AND (user_id = ? OR user_id IS NULL)"
            params.append(user_id)
        query += " ORDER BY trust_score DESC, updated_at DESC"

        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(query, params)
            return [self._row_to_experience(r) for r in cursor.fetchall()]

    async def search_similar(
        self,
        query_embedding: List[float],
        domain: Optional[TaskDomain] = None,
        top_k: int = 5,
        user_id: Optional[str] = None,
        exact_user_match: bool = False,
    ) -> List[Tuple[Experience, float]]:
        experiences = await self.list_experiences(
            domain=domain,
            user_id=user_id,
            exact_user_match=exact_user_match,
        )
        if not experiences:
            return []

        from ai_service.embedder import local_embedder

        q_vec = np.array(query_embedding, dtype=np.float32)
        q_norm = np.linalg.norm(q_vec)
        if q_norm < 1e-6:
            return [(e, 0.0) for e in experiences[:top_k]]

        scored: List[Tuple[Experience, float]] = []
        for exp in experiences:
            if not exp.embedding:
                try:
                    exp.embedding = local_embedder.embed_text(exp.trigger_condition or "")
                    with self._get_connection() as conn:
                        conn.execute("UPDATE experiences SET embedding = ? WHERE id = ?", (json.dumps(exp.embedding), exp.id))
                        conn.commit()
                except Exception:
                    scored.append((exp, 0.0))
                    continue

            # Self-healing: if neural model is active but memory has offline hash embedding, re-align
            if local_embedder._model is not None and exp.trigger_condition:
                try:
                    h_vec = np.array(local_embedder._deterministic_hash_vector(exp.trigger_condition), dtype=np.float32)
                    if np.linalg.norm(np.array(exp.embedding, dtype=np.float32) - h_vec) < 1e-4:
                        exp.embedding = local_embedder.embed_text(exp.trigger_condition)
                        with self._get_connection() as conn:
                            conn.execute("UPDATE experiences SET embedding = ? WHERE id = ?", (json.dumps(exp.embedding), exp.id))
                            conn.commit()
                except Exception:
                    pass

            e_vec = np.array(exp.embedding, dtype=np.float32)
            e_norm = np.linalg.norm(e_vec)
            if e_norm < 1e-6:
                scored.append((exp, 0.0))
                continue
            sim = float(np.dot(q_vec, e_vec) / (q_norm * e_norm))
            scored.append((exp, sim))

        scored.sort(key=lambda x: x[1], reverse=True)
        return scored[:top_k]

    async def reembed_stale_hash_vectors(self) -> int:
        """
        Startup migration: if the neural embedding model is active, re-embed any persisted
        experiences whose stored vector is missing or matches the offline hash fallback.
        Ensures /api/memories/retrieve and /api/memories/search (which use list_experiences)
        compare neural query vectors against neural stored vectors.
        """
        from ai_service.embedder import local_embedder

        if local_embedder._model is None and not local_embedder._load_attempted:
            local_embedder._load_model()

        if local_embedder._model is None:
            return 0

        experiences = await self.list_experiences()
        updates: List[Tuple[str, str]] = []
        for exp in experiences:
            if not exp.trigger_condition:
                continue
            needs_reembed = not exp.embedding
            if not needs_reembed:
                try:
                    h_vec = np.array(
                        local_embedder._deterministic_hash_vector(exp.trigger_condition),
                        dtype=np.float32,
                    )
                    stored_vec = np.array(exp.embedding, dtype=np.float32)
                    if stored_vec.shape != h_vec.shape or np.linalg.norm(stored_vec - h_vec) < 1e-4:
                        needs_reembed = True
                except Exception:
                    needs_reembed = True
            if needs_reembed:
                try:
                    new_emb = local_embedder.embed_text(exp.trigger_condition)
                    updates.append((json.dumps(new_emb), exp.id))
                except Exception as e:
                    logger.warning(f"Failed to re-embed experience {exp.id}: {e}")

        if updates:
            with self._get_write_connection() as conn:
                conn.executemany("UPDATE experiences SET embedding = ? WHERE id = ?", updates)
                conn.commit()
            logger.info(f"Re-embedded {len(updates)} persisted experiences with neural embeddings.")

        return len(updates)

    async def delete_experience(self, experience_id: str) -> bool:
        with self._get_write_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("BEGIN IMMEDIATE")
            try:
                cursor.execute("DELETE FROM probation_task_fingerprints WHERE experience_id = ?", (experience_id,))
                cursor.execute("DELETE FROM trust_history WHERE experience_id = ?", (experience_id,))
                cursor.execute("DELETE FROM experiences WHERE id = ?", (experience_id,))
                deleted = cursor.rowcount > 0
                cursor.execute("COMMIT")
                return deleted
            except Exception:
                cursor.execute("ROLLBACK")
                raise

    def _row_to_experience(self, row: sqlite3.Row) -> Experience:
        embedding = json.loads(row["embedding"]) if row["embedding"] else None
        prob_successes = int(row["probation_successes"]) if "probation_successes" in row.keys() else 0
        return Experience(
            id=row["id"],
            user_id=row["user_id"],
            task_domain=TaskDomain(row["task_domain"]) if row["task_domain"] in [d.value for d in TaskDomain] else TaskDomain.GENERAL,
            trigger_condition=row["trigger_condition"],
            strategy_lesson=row["strategy_lesson"],
            pitfall=row["pitfall"],
            confidence=float(row["confidence"]),
            trust_score=float(row["trust_score"]),
            uses_count=int(row["uses_count"]),
            successes_count=int(row["successes_count"]),
            failures_count=int(row["failures_count"]),
            probation_successes=prob_successes,
            status=ExperienceStatus(row["status"]) if row["status"] in [s.value for s in ExperienceStatus] else ExperienceStatus.ACTIVE,
            embedding=embedding,
            source_task_id=row["source_task_id"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    async def save_execution(self, execution: Any) -> None:
        """Persist a TaskExecution record into SQLite and memory cache."""
        await super().save_execution(execution)
        try:
            payload = (
                execution.model_dump_json(by_alias=True)
                if hasattr(execution, "model_dump_json")
                else json.dumps(execution)
            )
            created_val = getattr(execution, "created_at", None)
            created_str = (
                created_val.isoformat()
                if hasattr(created_val, "isoformat")
                else (str(created_val) if created_val else datetime.utcnow().isoformat())
            )
            with self._get_write_connection() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    """
                    INSERT OR REPLACE INTO task_executions (
                        id, session_id, user_id, task_input, task_domain, memory_mode, memory_enabled,
                        status, outcome_score, latency_ms, tokens_used,
                        new_experience_created, payload_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        getattr(execution, "id", None) or getattr(execution, "execution_id", ""),
                        getattr(execution, "session_id", None),
                        getattr(execution, "user_id", None),
                        (getattr(execution, "task_input", "") or "")[:500],
                        getattr(getattr(execution, "task_domain", None), "value", str(getattr(execution, "task_domain", ""))),
                        getattr(getattr(execution, "memory_mode", None), "value", str(getattr(execution, "memory_mode", ""))),
                        int(getattr(execution, "memory_enabled", True)),
                        getattr(getattr(execution, "status", None), "value", str(getattr(execution, "status", "completed"))),
                        getattr(execution, "outcome_score", None),
                        getattr(execution, "latency_ms", 0),
                        getattr(execution, "tokens_used", 0),
                        int(getattr(execution, "new_experience_created", False)),
                        payload,
                        created_str,
                    ),
                )
                conn.commit()
        except Exception as exc:
            logger.warning(f"Could not persist execution {getattr(execution, 'id', '')} to SQLite: {exc}")
            raise

    async def get_execution(self, execution_id: str) -> Optional[Any]:
        """Fetch a specific execution trace by ID from SQLite."""
        try:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute("SELECT payload_json FROM task_executions WHERE id = ?", (execution_id,))
                row = cursor.fetchone()
                if row:
                    from models.task import TaskExecution
                    return TaskExecution.model_validate_json(row[0])
        except Exception as exc:
            logger.warning(f"SQLite lookup failed for execution {execution_id}: {exc}")
        return await super().get_execution(execution_id)

    async def list_executions(
        self,
        domain: Optional[str] = None,
        memory_mode: Optional[str] = None,
        session_id: Optional[str] = None,
        user_id: Optional[str] = None,
        unauthenticated_only: bool = False,
        limit: int = 20,
        offset: int = 0,
    ) -> Tuple[int, List[Any]]:
        try:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                where_clauses: List[str] = []
                params: List[Any] = []
                if domain and domain != "all":
                    where_clauses.append("task_domain = ?")
                    params.append(domain)
                if memory_mode and memory_mode != "all":
                    where_clauses.append("memory_mode = ?")
                    params.append(memory_mode)
                if session_id:
                    where_clauses.append("session_id = ?")
                    params.append(session_id)
                if user_id:
                    where_clauses.append("user_id = ?")
                    params.append(user_id)
                elif unauthenticated_only:
                    where_clauses.append("(user_id IS NULL OR user_id = 'anonymous')")

                base_count = "SELECT COUNT(*) FROM task_executions"
                base_select = "SELECT payload_json FROM task_executions"
                if where_clauses:
                    filter_str = " WHERE " + " AND ".join(where_clauses)
                    count_sql = base_count + filter_str
                    select_sql = base_select + filter_str + " ORDER BY created_at DESC LIMIT ? OFFSET ?"
                else:
                    count_sql = base_count
                    select_sql = base_select + " ORDER BY created_at DESC LIMIT ? OFFSET ?"

                cursor.execute(count_sql, params)
                total = cursor.fetchone()[0]
                cursor.execute(select_sql, params + [limit, offset])
                rows = cursor.fetchall()

                from models.task import TaskExecution
                items: List[Any] = []
                for (payload_json,) in rows:
                    try:
                        items.append(TaskExecution.model_validate_json(payload_json))
                    except Exception as exc:
                        logger.warning(f"Could not deserialize execution row: {exc}")
                return total, items
        except Exception as exc:
            logger.warning(f"SQLite list_executions failed: {exc}")
            return await super().list_executions(domain, memory_mode, session_id, user_id, unauthenticated_only, limit, offset)

    async def list_sessions(
        self,
        user_id: Optional[str] = None,
        unauthenticated_only: bool = False,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        try:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                if user_id:
                    cursor.execute(
                        """
                        SELECT t1.session_id,
                               (SELECT t2.task_input FROM task_executions t2 WHERE t2.session_id = t1.session_id ORDER BY t2.created_at ASC LIMIT 1) as title,
                               MAX(t1.created_at) as last_active,
                               COUNT(*) as turn_count
                        FROM task_executions t1
                        WHERE t1.session_id IS NOT NULL AND t1.session_id != '' AND t1.user_id = ?
                        GROUP BY t1.session_id
                        ORDER BY last_active DESC
                        LIMIT ?
                        """,
                        (user_id, limit),
                    )
                elif unauthenticated_only:
                    cursor.execute(
                        """
                        SELECT t1.session_id,
                               (SELECT t2.task_input FROM task_executions t2 WHERE t2.session_id = t1.session_id ORDER BY t2.created_at ASC LIMIT 1) as title,
                               MAX(t1.created_at) as last_active,
                               COUNT(*) as turn_count
                        FROM task_executions t1
                        WHERE t1.session_id IS NOT NULL AND t1.session_id != '' AND (t1.user_id IS NULL OR t1.user_id = 'anonymous')
                        GROUP BY t1.session_id
                        ORDER BY last_active DESC
                        LIMIT ?
                        """,
                        (limit,),
                    )
                else:
                    cursor.execute(
                        """
                        SELECT t1.session_id,
                               (SELECT t2.task_input FROM task_executions t2 WHERE t2.session_id = t1.session_id ORDER BY t2.created_at ASC LIMIT 1) as title,
                               MAX(t1.created_at) as last_active,
                               COUNT(*) as turn_count
                        FROM task_executions t1
                        WHERE t1.session_id IS NOT NULL AND t1.session_id != ''
                        GROUP BY t1.session_id
                        ORDER BY last_active DESC
                        LIMIT ?
                        """,
                        (limit,),
                    )
                rows = cursor.fetchall()
                sessions = []
                for row in rows:
                    sessions.append({
                        "sessionId": row[0],
                        "title": (row[1] or "New Conversation")[:60],
                        "lastActive": str(row[2]),
                        "turnCount": row[3],
                    })
                return sessions
        except Exception as exc:
            logger.warning(f"SQLite list_sessions failed: {exc}")
            return await super().list_sessions(user_id, unauthenticated_only, limit)

    async def clear_executions(self) -> int:
        await super().clear_executions()
        try:
            with self._get_write_connection() as conn:
                cursor = conn.cursor()
                cursor.execute("SELECT COUNT(*) FROM task_executions")
                count = cursor.fetchone()[0]
                cursor.execute("DELETE FROM task_executions")
                conn.commit()
                return count
        except Exception as exc:
            logger.warning(f"SQLite clear_executions failed: {exc}")
            return 0

    async def create_conversation(self, conv: Any) -> Any:
        await super().create_conversation(conv)
        try:
            c_at = getattr(conv, "created_at", None)
            c_str = c_at.isoformat() if hasattr(c_at, "isoformat") else (str(c_at) if c_at else datetime.now(timezone.utc).isoformat())
            u_at = getattr(conv, "updated_at", None)
            u_str = u_at.isoformat() if hasattr(u_at, "isoformat") else (str(u_at) if u_at else datetime.now(timezone.utc).isoformat())
            with self._get_write_connection() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    """
                    INSERT INTO conversations (
                        id, user_id, title, is_pinned, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        getattr(conv, "id", ""),
                        getattr(conv, "user_id", None),
                        getattr(conv, "title", "New Conversation"),
                        1 if getattr(conv, "is_pinned", False) else 0,
                        c_str,
                        u_str,
                    ),
                )
                conn.commit()
        except Exception as exc:
            logger.warning(f"SQLite create_conversation failed: {exc}")
            raise
        return conv

    async def get_conversation(self, conv_id: str, user_id: Optional[str] = None) -> Optional[Any]:
        try:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    """
                    SELECT c.id, c.user_id, c.title, c.is_pinned, c.created_at, c.updated_at,
                           (SELECT COUNT(*) FROM conversation_messages m WHERE m.conversation_id = c.id) as message_count
                    FROM conversations c
                    WHERE c.id = ?
                    """,
                    (conv_id,),
                )
                row = cursor.fetchone()
                if not row:
                    return None
                conv_uid = row[1]
                if user_id and conv_uid != user_id:
                    return None
                from models.conversation import Conversation
                return Conversation(
                    id=row[0],
                    user_id=row[1],
                    title=row[2],
                    is_pinned=bool(row[3]),
                    created_at=row[4],
                    updated_at=row[5],
                    message_count=row[6],
                )
        except Exception as exc:
            logger.warning(f"SQLite get_conversation failed: {exc}")
            return await super().get_conversation(conv_id, user_id=user_id)

    async def list_conversations(
        self,
        user_id: Optional[str] = None,
        unauthenticated_only: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> Tuple[int, List[Any]]:
        try:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                where_clauses: List[str] = []
                params: List[Any] = []
                if user_id:
                    where_clauses.append("c.user_id = ?")
                    params.append(user_id)
                elif unauthenticated_only:
                    where_clauses.append("(c.user_id IS NULL OR c.user_id = 'anonymous')")

                where_sql = (" WHERE " + " AND ".join(where_clauses)) if where_clauses else ""
                count_sql = f"SELECT COUNT(*) FROM conversations c {where_sql}"
                cursor.execute(count_sql, params)
                total = cursor.fetchone()[0]

                select_sql = f"""
                    SELECT c.id, c.user_id, c.title, c.is_pinned, c.created_at, c.updated_at,
                           (SELECT COUNT(*) FROM conversation_messages m WHERE m.conversation_id = c.id) as message_count
                    FROM conversations c
                    {where_sql}
                    ORDER BY c.is_pinned DESC, c.updated_at DESC
                    LIMIT ? OFFSET ?
                """
                cursor.execute(select_sql, params + [limit, offset])
                rows = cursor.fetchall()
                from models.conversation import Conversation
                items = [
                    Conversation(
                        id=r[0],
                        user_id=r[1],
                        title=r[2],
                        is_pinned=bool(r[3]),
                        created_at=r[4],
                        updated_at=r[5],
                        message_count=r[6],
                    )
                    for r in rows
                ]
                return total, items
        except Exception as exc:
            logger.warning(f"SQLite list_conversations failed: {exc}")
            return await super().list_conversations(user_id, unauthenticated_only, limit, offset)

    async def update_conversation(
        self,
        conv_id: str,
        user_id: Optional[str] = None,
        title: Optional[str] = None,
        is_pinned: Optional[bool] = None,
    ) -> Optional[Any]:
        existing = await self.get_conversation(conv_id, user_id=user_id)
        if not existing:
            return None
        await super().update_conversation(conv_id, user_id=user_id, title=title, is_pinned=is_pinned)
        try:
            now_iso = datetime.now(timezone.utc).isoformat()
            new_title = title if title is not None else existing.title
            new_pinned = 1 if (is_pinned if is_pinned is not None else existing.is_pinned) else 0
            with self._get_write_connection() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    """
                    UPDATE conversations
                    SET title = ?, is_pinned = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (new_title, new_pinned, now_iso, conv_id),
                )
                conn.commit()
            return await self.get_conversation(conv_id, user_id=user_id)
        except Exception as exc:
            logger.warning(f"SQLite update_conversation failed: {exc}")
            raise

    async def delete_conversation(self, conv_id: str, user_id: Optional[str] = None) -> bool:
        existing = await self.get_conversation(conv_id, user_id=user_id)
        if not existing:
            return False
        await super().delete_conversation(conv_id, user_id=user_id)
        try:
            with self._get_write_connection() as conn:
                cursor = conn.cursor()
                cursor.execute("DELETE FROM conversation_messages WHERE conversation_id = ?", (conv_id,))
                cursor.execute("DELETE FROM conversations WHERE id = ?", (conv_id,))
                conn.commit()
            return True
        except Exception as exc:
            logger.warning(f"SQLite delete_conversation failed: {exc}")
            raise

    async def add_conversation_message(self, msg: Any) -> Any:
        await super().add_conversation_message(msg)
        try:
            c_at = getattr(msg, "created_at", None)
            c_str = c_at.isoformat() if hasattr(c_at, "isoformat") else (str(c_at) if c_at else datetime.now(timezone.utc).isoformat())
            cid = getattr(msg, "conversation_id", "")
            with self._get_write_connection() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    """
                    INSERT INTO conversation_messages (
                        id, conversation_id, user_id, role, content, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        getattr(msg, "id", ""),
                        cid,
                        getattr(msg, "user_id", None),
                        getattr(msg, "role", "user"),
                        getattr(msg, "content", ""),
                        c_str,
                    ),
                )
                cursor.execute(
                    "UPDATE conversations SET updated_at = ? WHERE id = ?",
                    (c_str, cid),
                )
                conn.commit()
        except Exception as exc:
            logger.warning(f"SQLite add_conversation_message failed: {exc}")
            raise
        return msg

    async def get_conversation_messages(self, conv_id: str, user_id: Optional[str] = None) -> List[Any]:
        existing = await self.get_conversation(conv_id, user_id=user_id)
        if not existing:
            return []
        try:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    """
                    SELECT id, conversation_id, user_id, role, content, created_at
                    FROM conversation_messages
                    WHERE conversation_id = ?
                    ORDER BY created_at ASC
                    """,
                    (conv_id,),
                )
                rows = cursor.fetchall()
                from models.conversation import ConversationMessage
                return [
                    ConversationMessage(
                        id=r[0],
                        conversation_id=r[1],
                        user_id=r[2],
                        role=r[3],
                        content=r[4],
                        created_at=r[5],
                    )
                    for r in rows
                ]
        except Exception as exc:
            logger.warning(f"SQLite get_conversation_messages failed: {exc}")
            return await super().get_conversation_messages(conv_id, user_id=user_id)

    async def clear_conversations(self, user_id: Optional[str] = None) -> int:
        await super().clear_conversations(user_id=user_id)
        try:
            with self._get_write_connection() as conn:
                cursor = conn.cursor()
                if user_id:
                    cursor.execute(
                        """
                        DELETE FROM conversation_messages
                        WHERE user_id = ? OR conversation_id IN (SELECT id FROM conversations WHERE user_id = ?)
                        """,
                        (user_id, user_id),
                    )
                    cursor.execute("SELECT COUNT(*) FROM conversations WHERE user_id = ?", (user_id,))
                    count = cursor.fetchone()[0]
                    cursor.execute("DELETE FROM conversations WHERE user_id = ?", (user_id,))
                else:
                    cursor.execute("DELETE FROM conversation_messages")
                    cursor.execute("SELECT COUNT(*) FROM conversations")
                    count = cursor.fetchone()[0]
                    cursor.execute("DELETE FROM conversations")
                conn.commit()
                return count
        except Exception as exc:
            logger.warning(f"SQLite clear_conversations failed: {exc}")
            return 0


class PostgresMemoryStore(BaseMemoryStore):
    """
    Production-grade PostgreSQL memory store with native pgvector HNSW indexing.
    Connects via asyncpg and performs sub-millisecond semantic retrieval using (<=>).
    """

    def __init__(
        self,
        database_url: Optional[str] = None,
        auto_seed: bool = False,
        pool: Optional[Any] = None,
    ):
        if not HAS_POSTGRES:
            raise RuntimeError(
                "PostgreSQL support requires 'asyncpg' and 'pgvector'. "
                "Install them with `pip install asyncpg pgvector`."
            )
        self.database_url = database_url or settings.DATABASE_URL or os.getenv("DATABASE_URL")
        self.auto_seed = auto_seed
        self._pool = pool
        self._initialized = False

    async def _get_pool(self) -> Any:
        if self._pool is None:
            if not self.database_url:
                raise ValueError("PostgresMemoryStore requires a valid database_url or DATABASE_URL env var")

            # Pre-create vector extension on a dedicated bootstrap connection before pool creation.
            # This ensures pg_type contains public.vector when pool init registers the codec.
            try:
                init_conn = await asyncpg.connect(self.database_url)
                try:
                    await init_conn.execute("CREATE EXTENSION IF NOT EXISTS vector;")
                finally:
                    await init_conn.close()
            except Exception as e:
                logger.warning(f"Could not bootstrap vector extension on standalone connection: {e}")

            async def init_connection(conn):
                try:
                    await conn.execute("CREATE EXTENSION IF NOT EXISTS vector;")
                except Exception:
                    pass
                if register_vector:
                    try:
                        await register_vector(conn)
                    except Exception as ve:
                        logger.warning(f"Could not register vector codec on connection: {ve}")

            self._pool = await asyncpg.create_pool(
                dsn=self.database_url,
                init=init_connection,
                min_size=1,
                max_size=10,
            )
        if not self._initialized:
            await self.init_db()
            self._initialized = True
        return self._pool

    async def init_db(self) -> None:
        """Initializes pgvector extension, schema tables, and HNSW cosine index."""
        if self._pool is None:
            return
        async with self._pool.acquire() as conn:
            await conn.execute("CREATE EXTENSION IF NOT EXISTS vector;")
            if register_vector:
                try:
                    await register_vector(conn)
                except Exception:
                    pass
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS experiences (
                    id TEXT PRIMARY KEY,
                    user_id TEXT,
                    task_domain TEXT NOT NULL,
                    trigger_condition TEXT NOT NULL,
                    strategy_lesson TEXT NOT NULL,
                    pitfall TEXT,
                    confidence DOUBLE PRECISION NOT NULL DEFAULT 0.85,
                    trust_score DOUBLE PRECISION NOT NULL DEFAULT 0.75,
                    uses_count INTEGER NOT NULL DEFAULT 0,
                    successes_count INTEGER NOT NULL DEFAULT 0,
                    failures_count INTEGER NOT NULL DEFAULT 0,
                    probation_successes INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'active',
                    embedding vector(384),
                    source_task_id TEXT,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
            """)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS trust_history (
                    id TEXT PRIMARY KEY,
                    experience_id TEXT NOT NULL REFERENCES experiences(id) ON DELETE CASCADE,
                    execution_id TEXT,
                    old_trust DOUBLE PRECISION NOT NULL,
                    new_trust DOUBLE PRECISION NOT NULL,
                    delta DOUBLE PRECISION NOT NULL,
                    reason TEXT,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
            """)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS probation_task_fingerprints (
                    id TEXT PRIMARY KEY,
                    experience_id TEXT NOT NULL REFERENCES experiences(id) ON DELETE CASCADE,
                    execution_id TEXT NOT NULL UNIQUE,
                    fingerprint TEXT NOT NULL,
                    outcome_reward DOUBLE PRECISION NOT NULL,
                    is_success INTEGER NOT NULL,
                    actor_id TEXT NOT NULL,
                    client_ref TEXT,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    UNIQUE(experience_id, fingerprint)
                );
            """)
            await conn.execute("CREATE INDEX IF NOT EXISTS idx_pg_exp_domain_status ON experiences(task_domain, status);")
            await conn.execute("CREATE INDEX IF NOT EXISTS idx_pg_exp_trust ON experiences(trust_score DESC);")
            await conn.execute("CREATE INDEX IF NOT EXISTS idx_pg_probation_fp ON probation_task_fingerprints(experience_id, fingerprint);")
            await conn.execute("CREATE INDEX IF NOT EXISTS idx_pg_probation_exec ON probation_task_fingerprints(execution_id);")

            # Idempotent migration for existing PostgreSQL databases
            await conn.execute("ALTER TABLE experiences ADD COLUMN IF NOT EXISTS probation_successes INTEGER NOT NULL DEFAULT 0;")

            await conn.execute("""
                CREATE TABLE IF NOT EXISTS task_executions (
                    id TEXT PRIMARY KEY,
                    session_id TEXT,
                    user_id TEXT,
                    task_input TEXT NOT NULL,
                    task_domain TEXT NOT NULL,
                    memory_mode TEXT NOT NULL,
                    memory_enabled INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL DEFAULT 'completed',
                    outcome_score DOUBLE PRECISION,
                    latency_ms INTEGER DEFAULT 0,
                    tokens_used INTEGER DEFAULT 0,
                    new_experience_created INTEGER DEFAULT 0,
                    payload_json TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
            """)
            await conn.execute("CREATE INDEX IF NOT EXISTS idx_pg_task_exec_user ON task_executions(user_id);")
            await conn.execute("CREATE INDEX IF NOT EXISTS idx_pg_task_exec_session ON task_executions(session_id);")
            await conn.execute("CREATE INDEX IF NOT EXISTS idx_pg_task_exec_created ON task_executions(created_at DESC);")

            await conn.execute("""
                CREATE TABLE IF NOT EXISTS conversations (
                    id TEXT PRIMARY KEY,
                    user_id TEXT,
                    title TEXT NOT NULL DEFAULT 'New Conversation',
                    is_pinned BOOLEAN NOT NULL DEFAULT FALSE,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
            """)
            await conn.execute("CREATE INDEX IF NOT EXISTS idx_pg_conv_user ON conversations(user_id);")
            await conn.execute("CREATE INDEX IF NOT EXISTS idx_pg_conv_pinned ON conversations(is_pinned, updated_at DESC);")

            await conn.execute("""
                CREATE TABLE IF NOT EXISTS conversation_messages (
                    id TEXT PRIMARY KEY,
                    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                    user_id TEXT,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
            """)
            await conn.execute("CREATE INDEX IF NOT EXISTS idx_pg_conv_msg_conv ON conversation_messages(conversation_id, created_at ASC);")
            await conn.execute("CREATE INDEX IF NOT EXISTS idx_pg_conv_msg_user ON conversation_messages(user_id);")

            try:
                await conn.execute("""
                    CREATE INDEX IF NOT EXISTS idx_pg_exp_embedding ON experiences
                    USING hnsw (embedding vector_cosine_ops)
                    WITH (m = 16, ef_construction = 64);
                """)
            except Exception as e:
                logger.warning(f"Could not build HNSW index (fallback to exact search): {e}")

            if self.auto_seed:
                await self._seed_default_experiences(conn)

    async def _seed_default_experiences(self, conn: Any) -> None:
        count = await conn.fetchval("SELECT COUNT(*) FROM experiences WHERE id = 'exp-coding-001'")
        if count and count > 0:
            return

        seeds = [
            (
                "exp-coding-001", None, "coding",
                "Recursive depth calculation in deeply nested tree structures",
                "Use iterative traversal with an explicit deque/stack to prevent RecursionError on deep trees",
                "Do not use default sys.setrecursionlimit above 5000 due to OS C-stack overflow risks",
                0.92, 0.88, 45, 42, 3, "active", None, None,
            ),
            (
                "exp-research-002", None, "research",
                "Multi-source factual claims in academic literature",
                "Cross-reference claims across at least 2 independent peer-reviewed primary citations before synthesizing conclusions",
                "Do not cite single secondary review summaries when empirical rate estimates diverge significantly",
                0.90, 0.94, 120, 114, 6, "active", None, None,
            ),
            (
                "exp-analysis-003", None, "analysis",
                "Time series financial forecasting with missing date intervals",
                "Resample time series with forward-fill strictly up to 2 intervals, then flag remaining gaps as NaN",
                "Do not apply linear interpolation across market holiday boundary discontinuities",
                0.85, 0.82, 30, 26, 4, "active", None, None,
            ),
            (
                "exp-candidate-004", None, "coding",
                "High-concurrency async SQLite connection pooling",
                "Enable WAL mode and use a dedicated write queue with short exponential backoffs",
                "Do not share raw SQLite connection objects across asyncio thread boundaries",
                0.80, 0.50, 5, 4, 1, "candidate", None, None,
            ),
            (
                "exp-deprecated-005", None, "coding",
                "HTML parsing from unstructured web pages",
                "Use complex regular expressions to extract nested div contents",
                "Regex parsing fails catastrophically on malformed or non-compliant HTML trees",
                0.30, 0.22, 18, 2, 16, "deprecated", None, None,
            ),
        ]

        try:
            from ai_service.embedder import local_embedder
        except Exception:
            local_embedder = None

        now = datetime.now(timezone.utc)
        if register_vector:
            try:
                await register_vector(conn)
            except Exception:
                pass
        for item in seeds:
            id_, uid, domain, trig, strat, pit, conf, trust, uses, succ, fail, stat, emb, src = item
            if local_embedder is not None and emb is None:
                try:
                    emb = local_embedder.embed_text(trig)
                except Exception:
                    emb = None
            await conn.execute("""
                INSERT INTO experiences (
                    id, user_id, task_domain, trigger_condition, strategy_lesson, pitfall,
                    confidence, trust_score, uses_count, successes_count, failures_count,
                    probation_successes, status, embedding, source_task_id, created_at, updated_at
                ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, 0, $12, $13, $14, $15, $16)
                ON CONFLICT (id) DO NOTHING;
            """, id_, uid, domain, trig, strat, pit, conf, trust, uses, succ, fail, stat, emb, src, now, now)

    def _record_to_experience(self, row: Any) -> Experience:
        emb = row["embedding"]
        emb_list = None
        if emb is not None:
            if hasattr(emb, "to_list"):
                emb_list = [float(x) for x in emb.to_list()]
            elif hasattr(emb, "tolist"):
                emb_list = [float(x) for x in emb.tolist()]
            elif isinstance(emb, (list, tuple)):
                emb_list = [float(x) for x in emb]
            elif isinstance(emb, str):
                try:
                    emb_list = json.loads(emb)
                except Exception:
                    raw = emb.strip().lstrip("[").rstrip("]")
                    emb_list = [float(x.strip()) for x in raw.split(",") if x.strip()]
            else:
                try:
                    emb_list = [float(x) for x in emb]
                except Exception:
                    emb_list = None

        prob_successes = int(row["probation_successes"]) if "probation_successes" in row else 0

        return Experience(
            id=row["id"],
            user_id=row["user_id"],
            task_domain=TaskDomain(row["task_domain"]) if row["task_domain"] in [d.value for d in TaskDomain] else TaskDomain.GENERAL,
            trigger_condition=row["trigger_condition"],
            strategy_lesson=row["strategy_lesson"],
            pitfall=row["pitfall"],
            confidence=float(row["confidence"]),
            trust_score=float(row["trust_score"]),
            uses_count=int(row["uses_count"]),
            successes_count=int(row["successes_count"]),
            failures_count=int(row["failures_count"]),
            probation_successes=prob_successes,
            status=ExperienceStatus(row["status"]) if row["status"] in [s.value for s in ExperienceStatus] else ExperienceStatus.ACTIVE,
            embedding=emb_list,
            source_task_id=row["source_task_id"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    async def save_execution(self, execution: Any) -> None:
        """Persist a TaskExecution record into PostgreSQL."""
        await super().save_execution(execution)
        pool = await self._get_pool()
        try:
            payload = (
                execution.model_dump_json(by_alias=True)
                if hasattr(execution, "model_dump_json")
                else json.dumps(execution)
            )
            async with pool.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO task_executions (
                        id, session_id, user_id, task_input, task_domain, memory_mode, memory_enabled,
                        status, outcome_score, latency_ms, tokens_used,
                        new_experience_created, payload_json, created_at
                    ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, NOW())
                    ON CONFLICT (id) DO UPDATE SET
                        session_id = EXCLUDED.session_id,
                        user_id = EXCLUDED.user_id,
                        task_input = EXCLUDED.task_input,
                        task_domain = EXCLUDED.task_domain,
                        memory_mode = EXCLUDED.memory_mode,
                        memory_enabled = EXCLUDED.memory_enabled,
                        status = EXCLUDED.status,
                        outcome_score = EXCLUDED.outcome_score,
                        latency_ms = EXCLUDED.latency_ms,
                        tokens_used = EXCLUDED.tokens_used,
                        new_experience_created = EXCLUDED.new_experience_created,
                        payload_json = EXCLUDED.payload_json;
                    """,
                    getattr(execution, "id", None) or getattr(execution, "execution_id", ""),
                    getattr(execution, "session_id", None),
                    getattr(execution, "user_id", None),
                    (getattr(execution, "task_input", "") or "")[:500],
                    getattr(getattr(execution, "task_domain", None), "value", str(getattr(execution, "task_domain", ""))),
                    getattr(getattr(execution, "memory_mode", None), "value", str(getattr(execution, "memory_mode", ""))),
                    int(getattr(execution, "memory_enabled", True)),
                    getattr(getattr(execution, "status", None), "value", str(getattr(execution, "status", "completed"))),
                    getattr(execution, "outcome_score", None),
                    getattr(execution, "latency_ms", 0),
                    getattr(execution, "tokens_used", 0),
                    int(getattr(execution, "new_experience_created", False)),
                    payload,
                )
        except Exception as exc:
            logger.warning(f"Could not persist execution {getattr(execution, 'id', '')} to PostgreSQL: {exc}")
            raise

    async def get_execution(self, execution_id: str) -> Optional[Any]:
        """Fetch a specific execution trace by ID from PostgreSQL."""
        pool = await self._get_pool()
        try:
            async with pool.acquire() as conn:
                row = await conn.fetchrow("SELECT payload_json FROM task_executions WHERE id = $1", execution_id)
                if row:
                    from models.task import TaskExecution
                    return TaskExecution.model_validate_json(row["payload_json"])
        except Exception as exc:
            logger.warning(f"PostgreSQL lookup failed for execution {execution_id}: {exc}")
        return await super().get_execution(execution_id)

    async def list_executions(
        self,
        domain: Optional[str] = None,
        memory_mode: Optional[str] = None,
        session_id: Optional[str] = None,
        user_id: Optional[str] = None,
        unauthenticated_only: bool = False,
        limit: int = 20,
        offset: int = 0,
    ) -> Tuple[int, List[Any]]:
        pool = await self._get_pool()
        try:
            async with pool.acquire() as conn:
                where_clauses: List[str] = []
                params: List[Any] = []
                idx = 1
                if domain and domain != "all":
                    where_clauses.append(f"task_domain = ${idx}")
                    params.append(domain)
                    idx += 1
                if memory_mode and memory_mode != "all":
                    where_clauses.append(f"memory_mode = ${idx}")
                    params.append(memory_mode)
                    idx += 1
                if session_id:
                    where_clauses.append(f"session_id = ${idx}")
                    params.append(session_id)
                    idx += 1
                if user_id:
                    where_clauses.append(f"user_id = ${idx}")
                    params.append(user_id)
                    idx += 1
                elif unauthenticated_only:
                    where_clauses.append("(user_id IS NULL OR user_id = 'anonymous')")

                base_count = "SELECT COUNT(*) FROM task_executions"
                base_select = "SELECT payload_json FROM task_executions"
                if where_clauses:
                    filter_str = " WHERE " + " AND ".join(where_clauses)
                    count_sql = base_count + filter_str
                    select_sql = base_select + filter_str + f" ORDER BY created_at DESC LIMIT ${idx} OFFSET ${idx + 1}"
                else:
                    count_sql = base_count
                    select_sql = base_select + f" ORDER BY created_at DESC LIMIT ${idx} OFFSET ${idx + 1}"

                total = await conn.fetchval(count_sql, *params) or 0
                rows = await conn.fetch(select_sql, *params, limit, offset)

                from models.task import TaskExecution
                items: List[Any] = []
                for r in rows:
                    try:
                        items.append(TaskExecution.model_validate_json(r["payload_json"]))
                    except Exception as exc:
                        logger.warning(f"Could not deserialize execution row: {exc}")
                return total, items
        except Exception as exc:
            logger.warning(f"PostgreSQL list_executions failed: {exc}")
            return await super().list_executions(domain, memory_mode, session_id, user_id, unauthenticated_only, limit, offset)

    async def list_sessions(
        self,
        user_id: Optional[str] = None,
        unauthenticated_only: bool = False,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        pool = await self._get_pool()
        try:
            async with pool.acquire() as conn:
                if user_id:
                    rows = await conn.fetch(
                        """
                        SELECT t1.session_id,
                               (SELECT t2.task_input FROM task_executions t2 WHERE t2.session_id = t1.session_id ORDER BY t2.created_at ASC LIMIT 1) as title,
                               MAX(t1.created_at) as last_active,
                               COUNT(*) as turn_count
                        FROM task_executions t1
                        WHERE t1.session_id IS NOT NULL AND t1.session_id != '' AND t1.user_id = $1
                        GROUP BY t1.session_id
                        ORDER BY last_active DESC
                        LIMIT $2
                        """,
                        user_id,
                        limit,
                    )
                elif unauthenticated_only:
                    rows = await conn.fetch(
                        """
                        SELECT t1.session_id,
                               (SELECT t2.task_input FROM task_executions t2 WHERE t2.session_id = t1.session_id ORDER BY t2.created_at ASC LIMIT 1) as title,
                               MAX(t1.created_at) as last_active,
                               COUNT(*) as turn_count
                        FROM task_executions t1
                        WHERE t1.session_id IS NOT NULL AND t1.session_id != '' AND (t1.user_id IS NULL OR t1.user_id = 'anonymous')
                        GROUP BY t1.session_id
                        ORDER BY last_active DESC
                        LIMIT $1
                        """,
                        limit,
                    )
                else:
                    rows = await conn.fetch(
                        """
                        SELECT t1.session_id,
                               (SELECT t2.task_input FROM task_executions t2 WHERE t2.session_id = t1.session_id ORDER BY t2.created_at ASC LIMIT 1) as title,
                               MAX(t1.created_at) as last_active,
                               COUNT(*) as turn_count
                        FROM task_executions t1
                        WHERE t1.session_id IS NOT NULL AND t1.session_id != ''
                        GROUP BY t1.session_id
                        ORDER BY last_active DESC
                        LIMIT $1
                        """,
                        limit,
                    )
                sessions = []
                for r in rows:
                    title_val = r["title"] if "title" in r else r.get("task_input", "New Conversation")
                    sessions.append({
                        "sessionId": r["session_id"],
                        "title": (title_val or "New Conversation")[:60],
                        "lastActive": str(r["last_active"]),
                        "turnCount": r["turn_count"],
                    })
                return sessions
        except Exception as exc:
            logger.warning(f"PostgreSQL list_sessions failed: {exc}")
            return await super().list_sessions(user_id, unauthenticated_only, limit)

    async def clear_executions(self) -> int:
        await super().clear_executions()
        pool = await self._get_pool()
        try:
            async with pool.acquire() as conn:
                val = await conn.fetchval("SELECT COUNT(*) FROM task_executions")
                await conn.execute("DELETE FROM task_executions")
                return val or 0
        except Exception as exc:
            logger.warning(f"PostgreSQL clear_executions failed: {exc}")
            return 0

    async def create_conversation(self, conv: Any) -> Any:
        await super().create_conversation(conv)
        pool = await self._get_pool()
        try:
            async with pool.acquire() as conn:
                c_at = getattr(conv, "created_at", None) or datetime.now(timezone.utc)
                u_at = getattr(conv, "updated_at", None) or datetime.now(timezone.utc)
                await conn.execute(
                    """
                    INSERT INTO conversations (id, user_id, title, is_pinned, created_at, updated_at)
                    VALUES ($1, $2, $3, $4, $5, $6)
                    """,
                    getattr(conv, "id", ""),
                    getattr(conv, "user_id", None),
                    getattr(conv, "title", "New Conversation"),
                    bool(getattr(conv, "is_pinned", False)),
                    c_at,
                    u_at,
                )
        except Exception as exc:
            logger.warning(f"PostgreSQL create_conversation failed: {exc}")
            raise
        return conv

    async def get_conversation(self, conv_id: str, user_id: Optional[str] = None) -> Optional[Any]:
        pool = await self._get_pool()
        try:
            async with pool.acquire() as conn:
                row = await conn.fetchrow(
                    """
                    SELECT c.id, c.user_id, c.title, c.is_pinned, c.created_at, c.updated_at,
                           (SELECT COUNT(*) FROM conversation_messages m WHERE m.conversation_id = c.id) as message_count
                    FROM conversations c
                    WHERE c.id = $1
                    """,
                    conv_id,
                )
                if not row:
                    return None
                conv_uid = row["user_id"]
                if user_id and conv_uid != user_id:
                    return None
                from models.conversation import Conversation
                return Conversation(
                    id=row["id"],
                    user_id=row["user_id"],
                    title=row["title"],
                    is_pinned=bool(row["is_pinned"]),
                    created_at=row["created_at"],
                    updated_at=row["updated_at"],
                    message_count=row["message_count"],
                )
        except Exception as exc:
            logger.warning(f"PostgreSQL get_conversation failed: {exc}")
            return await super().get_conversation(conv_id, user_id=user_id)

    async def list_conversations(
        self,
        user_id: Optional[str] = None,
        unauthenticated_only: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> Tuple[int, List[Any]]:
        pool = await self._get_pool()
        try:
            async with pool.acquire() as conn:
                where_clauses: List[str] = []
                params: List[Any] = []
                idx = 1
                if user_id:
                    where_clauses.append(f"c.user_id = ${idx}")
                    params.append(user_id)
                    idx += 1
                elif unauthenticated_only:
                    where_clauses.append("(c.user_id IS NULL OR c.user_id = 'anonymous')")

                where_sql = (" WHERE " + " AND ".join(where_clauses)) if where_clauses else ""
                count_sql = f"SELECT COUNT(*) FROM conversations c {where_sql}"
                total = await conn.fetchval(count_sql, *params) or 0

                select_sql = f"""
                    SELECT c.id, c.user_id, c.title, c.is_pinned, c.created_at, c.updated_at,
                           (SELECT COUNT(*) FROM conversation_messages m WHERE m.conversation_id = c.id) as message_count
                    FROM conversations c
                    {where_sql}
                    ORDER BY c.is_pinned DESC, c.updated_at DESC
                    LIMIT ${idx} OFFSET ${idx + 1}
                """
                rows = await conn.fetch(select_sql, *params, limit, offset)
                from models.conversation import Conversation
                items = [
                    Conversation(
                        id=r["id"],
                        user_id=r["user_id"],
                        title=r["title"],
                        is_pinned=bool(r["is_pinned"]),
                        created_at=r["created_at"],
                        updated_at=r["updated_at"],
                        message_count=r["message_count"],
                    )
                    for r in rows
                ]
                return total, items
        except Exception as exc:
            logger.warning(f"PostgreSQL list_conversations failed: {exc}")
            return await super().list_conversations(user_id, unauthenticated_only, limit, offset)

    async def update_conversation(
        self,
        conv_id: str,
        user_id: Optional[str] = None,
        title: Optional[str] = None,
        is_pinned: Optional[bool] = None,
    ) -> Optional[Any]:
        existing = await self.get_conversation(conv_id, user_id=user_id)
        if not existing:
            return None
        await super().update_conversation(conv_id, user_id=user_id, title=title, is_pinned=is_pinned)
        pool = await self._get_pool()
        try:
            now_dt = datetime.now(timezone.utc)
            new_title = title if title is not None else existing.title
            new_pinned = is_pinned if is_pinned is not None else existing.is_pinned
            async with pool.acquire() as conn:
                await conn.execute(
                    """
                    UPDATE conversations
                    SET title = $1, is_pinned = $2, updated_at = $3
                    WHERE id = $4
                    """,
                    new_title,
                    new_pinned,
                    now_dt,
                    conv_id,
                )
            return await self.get_conversation(conv_id, user_id=user_id)
        except Exception as exc:
            logger.warning(f"PostgreSQL update_conversation failed: {exc}")
            raise

    async def delete_conversation(self, conv_id: str, user_id: Optional[str] = None) -> bool:
        existing = await self.get_conversation(conv_id, user_id=user_id)
        if not existing:
            return False
        await super().delete_conversation(conv_id, user_id=user_id)
        pool = await self._get_pool()
        try:
            async with pool.acquire() as conn:
                await conn.execute("DELETE FROM conversation_messages WHERE conversation_id = $1", conv_id)
                res = await conn.execute("DELETE FROM conversations WHERE id = $1", conv_id)
                return not res.endswith(" 0")
        except Exception as exc:
            logger.warning(f"PostgreSQL delete_conversation failed: {exc}")
            raise

    async def add_conversation_message(self, msg: Any) -> Any:
        await super().add_conversation_message(msg)
        pool = await self._get_pool()
        try:
            c_at = getattr(msg, "created_at", None) or datetime.now(timezone.utc)
            cid = getattr(msg, "conversation_id", "")
            async with pool.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO conversation_messages (id, conversation_id, user_id, role, content, created_at)
                    VALUES ($1, $2, $3, $4, $5, $6)
                    """,
                    getattr(msg, "id", ""),
                    cid,
                    getattr(msg, "user_id", None),
                    getattr(msg, "role", "user"),
                    getattr(msg, "content", ""),
                    c_at,
                )
                await conn.execute(
                    "UPDATE conversations SET updated_at = $1 WHERE id = $2",
                    c_at,
                    cid,
                )
        except Exception as exc:
            logger.warning(f"PostgreSQL add_conversation_message failed: {exc}")
            raise
        return msg

    async def get_conversation_messages(self, conv_id: str, user_id: Optional[str] = None) -> List[Any]:
        existing = await self.get_conversation(conv_id, user_id=user_id)
        if not existing:
            return []
        pool = await self._get_pool()
        try:
            async with pool.acquire() as conn:
                rows = await conn.fetch(
                    """
                    SELECT id, conversation_id, user_id, role, content, created_at
                    FROM conversation_messages
                    WHERE conversation_id = $1
                    ORDER BY created_at ASC
                    """,
                    conv_id,
                )
                from models.conversation import ConversationMessage
                return [
                    ConversationMessage(
                        id=r["id"],
                        conversation_id=r["conversation_id"],
                        user_id=r["user_id"],
                        role=r["role"],
                        content=r["content"],
                        created_at=r["created_at"],
                    )
                    for r in rows
                ]
        except Exception as exc:
            logger.warning(f"PostgreSQL get_conversation_messages failed: {exc}")
            return await super().get_conversation_messages(conv_id, user_id=user_id)

    async def clear_conversations(self, user_id: Optional[str] = None) -> int:
        await super().clear_conversations(user_id=user_id)
        pool = await self._get_pool()
        try:
            async with pool.acquire() as conn:
                if user_id:
                    await conn.execute(
                        """
                        DELETE FROM conversation_messages
                        WHERE user_id = $1 OR conversation_id IN (SELECT id FROM conversations WHERE user_id = $1)
                        """,
                        user_id,
                    )
                    count = await conn.fetchval("SELECT COUNT(*) FROM conversations WHERE user_id = $1", user_id)
                    await conn.execute("DELETE FROM conversations WHERE user_id = $1", user_id)
                    return count or 0
                else:
                    await conn.execute("DELETE FROM conversation_messages")
                    count = await conn.fetchval("SELECT COUNT(*) FROM conversations")
                    await conn.execute("DELETE FROM conversations")
                    return count or 0
        except Exception as exc:
            logger.warning(f"PostgreSQL clear_conversations failed: {exc}")
            return 0

    async def add_experience(self, exp: Experience) -> str:
        if exp.embedding is None:
            from ai_service.embedder import local_embedder
            exp.embedding = local_embedder.embed_text(exp.trigger_condition or "")

        pool = await self._get_pool()
        domain_val = exp.task_domain.value if isinstance(exp.task_domain, TaskDomain) else str(exp.task_domain)
        status_val = exp.status.value if isinstance(exp.status, ExperienceStatus) else str(exp.status)
        created_at = exp.created_at if isinstance(exp.created_at, datetime) else datetime.now(timezone.utc)
        updated_at = exp.updated_at if isinstance(exp.updated_at, datetime) else datetime.now(timezone.utc)
        prob_successes = getattr(exp, "probation_successes", 0)

        async with pool.acquire() as conn:
            if register_vector:
                try:
                    await register_vector(conn)
                except Exception:
                    pass
            await conn.execute("""
                INSERT INTO experiences (
                    id, user_id, task_domain, trigger_condition, strategy_lesson, pitfall,
                    confidence, trust_score, uses_count, successes_count, failures_count,
                    probation_successes, status, embedding, source_task_id, created_at, updated_at
                ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17)
                ON CONFLICT (id) DO UPDATE SET
                    trigger_condition = EXCLUDED.trigger_condition,
                    strategy_lesson = EXCLUDED.strategy_lesson,
                    pitfall = EXCLUDED.pitfall,
                    confidence = EXCLUDED.confidence,
                    trust_score = EXCLUDED.trust_score,
                    probation_successes = EXCLUDED.probation_successes,
                    status = EXCLUDED.status,
                    embedding = EXCLUDED.embedding,
                    updated_at = EXCLUDED.updated_at;
            """,
                exp.id, exp.user_id, domain_val, exp.trigger_condition, exp.strategy_lesson, exp.pitfall,
                float(exp.confidence), float(exp.trust_score), int(exp.uses_count), int(exp.successes_count),
                int(exp.failures_count), prob_successes, status_val, exp.embedding, exp.source_task_id, created_at, updated_at
            )
        return exp.id

    async def get_experience(self, experience_id: str) -> Optional[Experience]:
        pool = await self._get_pool()
        async with pool.acquire() as conn:
            if register_vector:
                try:
                    await register_vector(conn)
                except Exception:
                    pass
            row = await conn.fetchrow("SELECT * FROM experiences WHERE id = $1", experience_id)
            return self._record_to_experience(row) if row else None

    async def update_trust(
        self,
        experience_id: str,
        new_trust: float,
        reason: Optional[str] = None,
        execution_id: Optional[str] = None,
        status: Optional[str] = None,
        binary_outcome: Optional[int] = None,
    ) -> TrustHistoryRecord:
        pool = await self._get_pool()
        now = datetime.now(timezone.utc)

        async with pool.acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow(
                    "SELECT trust_score, status, uses_count, successes_count, failures_count, probation_successes FROM experiences WHERE id = $1 FOR UPDATE",
                    experience_id
                )
                if not row:
                    raise ValueError(f"Experience not found: {experience_id}")

                old_trust = float(row["trust_score"])
                new_trust = max(0.0, min(1.0, float(new_trust)))
                delta = new_trust - old_trust
                current_status = row["status"]
                new_status = status or current_status

                # Enforce state machine transitions:
                # 1. Reject direct DEPRECATED -> ACTIVE transitions
                if current_status == ExperienceStatus.DEPRECATED.value and new_status == ExperienceStatus.ACTIVE.value:
                    raise ValueError(
                        f"Invalid state transition: Cannot transition directly from {current_status} to {new_status}. "
                        f"DEPRECATED experiences must transition through CANDIDATE probation first."
                    )

                # 2. Promote candidate only when quota is met, trust >= 0.70, and quarantine permits retrieval
                if current_status == ExperienceStatus.CANDIDATE.value and new_status == ExperienceStatus.ACTIVE.value:
                    quota = calculate_probation_quota(int(row["failures_count"]))
                    cur_probation = int(row["probation_successes"]) if "probation_successes" in row else 0
                    calc_successes = int(row["successes_count"]) + (1 if binary_outcome == 1 else 0)
                    calc_failures = int(row["failures_count"]) + (1 if binary_outcome == 0 else 0)
                    if cur_probation < quota:
                        raise ValueError(
                            f"Cannot promote CANDIDATE '{experience_id}' to ACTIVE: probation quota not met ({cur_probation}/{quota})."
                        )
                    if new_trust < settings.RELIABILITY_THRESHOLD:
                        raise ValueError(
                            f"Cannot promote CANDIDATE '{experience_id}' to ACTIVE: trust score {new_trust:.4f} < {settings.RELIABILITY_THRESHOLD:.2f}."
                        )
                    if should_quarantine(calc_successes, calc_failures, gamma=settings.QUARANTINE_GAMMA, threshold=settings.RELIABILITY_THRESHOLD):
                        raise ValueError(
                            f"Cannot promote CANDIDATE '{experience_id}' to ACTIVE: Bayesian quarantine policy forbids promotion."
                        )

                uses_inc = 1 if binary_outcome is not None else 0
                success_inc = 1 if binary_outcome == 1 else 0
                failure_inc = 1 if binary_outcome == 0 else 0

                await conn.execute("""
                    UPDATE experiences SET
                        trust_score = $1,
                        status = $2,
                        uses_count = uses_count + $3,
                        successes_count = successes_count + $4,
                        failures_count = failures_count + $5,
                        updated_at = $6
                    WHERE id = $7
                """, new_trust, new_status, uses_inc, success_inc, failure_inc, now, experience_id)

                rec_id = str(uuid4())
                await conn.execute("""
                    INSERT INTO trust_history (id, experience_id, execution_id, old_trust, new_trust, delta, reason, created_at)
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                """, rec_id, experience_id, execution_id, old_trust, new_trust, delta, reason, now)

                return TrustHistoryRecord(
                    id=rec_id,
                    experience_id=experience_id,
                    execution_id=execution_id,
                    old_trust=old_trust,
                    new_trust=new_trust,
                    delta=delta,
                    reason=reason,
                    created_at=now.isoformat(),
                )

    async def admin_recover_to_probation(
        self,
        experience_id: str,
        reason: str,
        actor_id: str = "system:admin_api_key",
        client_ref: Optional[str] = None,
    ) -> Experience:
        if not reason or len(reason.strip()) < 15:
            raise ValueError("A meaningful audit reason of at least 15 characters is required for recovery.")

        pool = await self._get_pool()
        now = datetime.now(timezone.utc)
        async with pool.acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow(
                    "SELECT * FROM experiences WHERE id = $1 FOR UPDATE",
                    experience_id,
                )
                if not row:
                    raise ValueError(f"Experience '{experience_id}' not found.")

                current_status = row["status"]
                if current_status != ExperienceStatus.DEPRECATED.value:
                    raise ValueError(
                        f"Experience '{experience_id}' is in status '{current_status}'. "
                        f"Only DEPRECATED memories can be recovered to CANDIDATE probation."
                    )

                await conn.execute("""
                    UPDATE experiences SET
                        status = $1,
                        probation_successes = 0,
                        updated_at = $2
                    WHERE id = $3
                """, ExperienceStatus.CANDIDATE.value, now, experience_id)

                old_trust = float(row["trust_score"])
                audit_reason = f"Administrative recovery to probation by {actor_id}: {reason.strip()}"
                if client_ref:
                    audit_reason += f" [CLIENT_REF: {client_ref.strip()}]"

                rec_id = str(uuid4())
                await conn.execute("""
                    INSERT INTO trust_history (id, experience_id, execution_id, old_trust, new_trust, delta, reason, created_at)
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                """, rec_id, experience_id, f"admin_rec_{uuid4().hex[:8]}", old_trust, old_trust, 0.0, audit_reason, now)

                updated_row = await conn.fetchrow("SELECT * FROM experiences WHERE id = $1", experience_id)
                return self._record_to_experience(updated_row)

    async def record_probationary_probe(
        self,
        experience_id: str,
        outcome: EvaluationOutcome,
        execution_id: str,
        task_fingerprint: str,
        actor_id: str = "system:admin_api_key",
        client_ref: Optional[str] = None,
    ) -> Tuple[Experience, TrustHistoryRecord]:
        pool = await self._get_pool()
        now = datetime.now(timezone.utc)
        async with pool.acquire() as conn:
            async with conn.transaction():
                # 1. Idempotency checks
                existing_exec = await conn.fetchrow(
                    "SELECT id FROM probation_task_fingerprints WHERE execution_id = $1",
                    execution_id,
                )
                if existing_exec:
                    raise ValueError(f"Duplicate execution ID '{execution_id}': cannot process probe twice.")

                existing_hist = await conn.fetchrow(
                    "SELECT id FROM trust_history WHERE execution_id = $1",
                    execution_id,
                )
                if existing_hist:
                    raise ValueError(f"Duplicate execution ID '{execution_id}': cannot process probe twice.")

                existing_fp = await conn.fetchrow(
                    "SELECT id FROM probation_task_fingerprints WHERE experience_id = $1 AND fingerprint = $2",
                    experience_id, task_fingerprint,
                )
                if existing_fp:
                    raise ValueError(
                        f"Duplicate task fingerprint '{task_fingerprint}' for experience '{experience_id}'. "
                        f"Repeated probe cannot mutate counters or increment probation quota."
                    )

                # 2. Row locking
                row = await conn.fetchrow(
                    "SELECT * FROM experiences WHERE id = $1 FOR UPDATE",
                    experience_id,
                )
                if not row:
                    raise ValueError(f"Experience '{experience_id}' not found.")

                if row["status"] != ExperienceStatus.CANDIDATE.value:
                    raise ValueError(
                        f"Experience '{experience_id}' is in status '{row['status']}'. "
                        f"Only CANDIDATE memories can undergo probationary validation."
                    )

                old_trust = float(row["trust_score"])
                cur_uses = int(row["uses_count"])
                cur_successes = int(row["successes_count"])
                cur_failures = int(row["failures_count"])
                cur_probation = int(row.get("probation_successes") or 0)

                # 3. Classify outcome
                details = outcome.details or {}
                is_inconclusive = (
                    details.get("status") == "inconclusive"
                    or details.get("error") in ("missing_test_code", "harness_error", "infrastructure_error", "invalid_setup", "provider_error")
                    or (bool(outcome.reason) and outcome.reason.strip().lower().startswith("inconclusive"))
                )

                if is_inconclusive:
                    new_trust = old_trust
                    delta = 0.0
                    new_status = ExperienceStatus.CANDIDATE.value
                    uses_inc = 0
                    success_inc = 0
                    failure_inc = 0
                    prob_inc = 0
                    audit_reason = f"Inconclusive probe evaluation ({details.get('error', 'unverified')}): trust and counters preserved"
                elif outcome.is_success:
                    new_trust = round((settings.ALPHA_SUCCESS * old_trust) + ((1.0 - settings.ALPHA_SUCCESS) * 1.0), 4)
                    delta = round(new_trust - old_trust, 4)
                    uses_inc = 1
                    success_inc = 1
                    failure_inc = 0
                    prob_inc = 1
                    new_probation = cur_probation + prob_inc
                    new_successes = cur_successes + success_inc

                    quota = calculate_probation_quota(cur_failures)
                    is_quota_met = new_probation >= quota
                    is_trust_admissible = new_trust >= settings.RELIABILITY_THRESHOLD
                    is_quarantine_permitted = not should_quarantine(
                        new_successes,
                        cur_failures,
                        gamma=settings.QUARANTINE_GAMMA,
                        threshold=settings.RELIABILITY_THRESHOLD,
                    )

                    if is_quota_met and is_trust_admissible and is_quarantine_permitted:
                        new_status = ExperienceStatus.ACTIVE.value
                        audit_reason = (
                            f"Probation verified success (R={outcome.reward:.2f}): promoted to ACTIVE "
                            f"(quota {new_probation}/{quota} met, trust {new_trust:.4f} >= {settings.RELIABILITY_THRESHOLD:.2f})"
                        )
                    else:
                        new_status = ExperienceStatus.CANDIDATE.value
                        reasons = []
                        if not is_quota_met:
                            reasons.append(f"quota {new_probation}/{quota}")
                        if not is_trust_admissible:
                            reasons.append(f"trust {new_trust:.4f} < {settings.RELIABILITY_THRESHOLD:.2f}")
                        if not is_quarantine_permitted:
                            reasons.append("quarantine policy")
                        audit_reason = (
                            f"Probation verified success (R={outcome.reward:.2f}): retained in CANDIDATE "
                            f"({', '.join(reasons)})"
                        )
                else:
                    new_trust = round(settings.BETA_FAILURE * old_trust, 4)
                    delta = round(new_trust - old_trust, 4)
                    new_status = ExperienceStatus.DEPRECATED.value
                    uses_inc = 1
                    success_inc = 0
                    failure_inc = 1
                    prob_inc = 0
                    audit_reason = f"Probation verified failure ({outcome.reason}): revoked to DEPRECATED"

                if client_ref:
                    audit_reason += f" [CLIENT_REF: {client_ref.strip()}]"

                # 4. Update experiences
                await conn.execute("""
                    UPDATE experiences SET
                        trust_score = $1,
                        status = $2,
                        uses_count = uses_count + $3,
                        successes_count = successes_count + $4,
                        failures_count = failures_count + $5,
                        probation_successes = probation_successes + $6,
                        updated_at = $7
                    WHERE id = $8
                """, new_trust, new_status, uses_inc, success_inc, failure_inc, prob_inc, now, experience_id)

                # 5. Idempotently record fingerprint
                if not is_inconclusive:
                    fp_id = str(uuid4())
                    await conn.execute("""
                        INSERT INTO probation_task_fingerprints (
                            id, experience_id, execution_id, fingerprint, outcome_reward,
                            is_success, actor_id, client_ref, created_at
                        ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
                    """, fp_id, experience_id, execution_id, task_fingerprint, float(outcome.reward), 1 if outcome.is_success else 0, actor_id, client_ref, now)

                # 6. Append trust history
                rec_id = str(uuid4())
                await conn.execute("""
                    INSERT INTO trust_history (id, experience_id, execution_id, old_trust, new_trust, delta, reason, created_at)
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                """, rec_id, experience_id, execution_id, old_trust, new_trust, delta, audit_reason, now)

                updated_row = await conn.fetchrow("SELECT * FROM experiences WHERE id = $1", experience_id)
                rec = TrustHistoryRecord(
                    id=rec_id,
                    experience_id=experience_id,
                    execution_id=execution_id,
                    old_trust=old_trust,
                    new_trust=new_trust,
                    delta=delta,
                    reason=audit_reason,
                    created_at=now.isoformat(),
                )
                return self._record_to_experience(updated_row), rec

    async def list_experiences(
        self,
        domain: Optional[TaskDomain] = None,
        status: Optional[ExperienceStatus] = None,
        min_trust: Optional[float] = None,
        user_id: Optional[str] = None,
        exact_user_match: bool = False,
    ) -> List[Experience]:
        pool = await self._get_pool()
        query = "SELECT * FROM experiences WHERE 1=1"
        params: List[Any] = []
        param_idx = 1

        if domain:
            query += f" AND task_domain = ${param_idx}"
            params.append(domain.value if isinstance(domain, TaskDomain) else domain)
            param_idx += 1
        if status:
            query += f" AND status = ${param_idx}"
            params.append(status.value if isinstance(status, ExperienceStatus) else status)
            param_idx += 1
        if min_trust is not None:
            query += f" AND trust_score >= ${param_idx}"
            params.append(min_trust)
            param_idx += 1
        if user_id is not None:
            if exact_user_match:
                query += f" AND user_id = ${param_idx}"
            else:
                query += f" AND (user_id = ${param_idx} OR user_id IS NULL)"
            params.append(user_id)
            param_idx += 1

        query += " ORDER BY trust_score DESC, updated_at DESC"
        async with pool.acquire() as conn:
            if register_vector:
                try:
                    await register_vector(conn)
                except Exception:
                    pass
            rows = await conn.fetch(query, *params)
            return [self._record_to_experience(r) for r in rows]

    async def search_similar(
        self,
        query_embedding: List[float],
        domain: Optional[TaskDomain] = None,
        top_k: int = 5,
        user_id: Optional[str] = None,
        exact_user_match: bool = False,
    ) -> List[Tuple[Experience, float]]:
        pool = await self._get_pool()
        domain_val = domain.value if isinstance(domain, TaskDomain) else domain

        async with pool.acquire() as conn:
            if register_vector:
                try:
                    await register_vector(conn)
                except Exception:
                    pass
            user_clause = "($4::text IS NULL OR user_id = $4)" if exact_user_match else "($4::text IS NULL OR user_id = $4 OR user_id IS NULL)"
            query = f"""
                SELECT id, user_id, task_domain, trigger_condition, strategy_lesson, pitfall,
                       confidence, trust_score, uses_count, successes_count, failures_count,
                       status, embedding, source_task_id, created_at, updated_at,
                       1 - (embedding <=> $1) AS similarity
                FROM experiences
                WHERE status = 'active'
                  AND ($2::text IS NULL OR task_domain = $2)
                  AND {user_clause}
                  AND embedding IS NOT NULL
                ORDER BY similarity DESC
                LIMIT $3;
            """
            rows = await conn.fetch(query, query_embedding, domain_val, top_k, user_id)
            results = []
            for r in rows:
                exp = self._record_to_experience(r)
                sim = max(0.0, min(1.0, float(r["similarity"]))) if r["similarity"] is not None else 0.0
                results.append((exp, sim))
            return results

    async def delete_experience(self, experience_id: str) -> bool:
        pool = await self._get_pool()
        async with pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute("DELETE FROM probation_task_fingerprints WHERE experience_id = $1", experience_id)
                await conn.execute("DELETE FROM trust_history WHERE experience_id = $1", experience_id)
                res = await conn.execute("DELETE FROM experiences WHERE id = $1", experience_id)
                return not res.endswith(" 0")

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None


class SupabaseMemoryStore(BaseMemoryStore):
    """
    Cloud-hosted Supabase memory store communicating over PostgREST HTTP RPC.
    Executes remote vector similarity via the match_experiences() stored procedure.
    """

    def __init__(
        self,
        url: Optional[str] = None,
        anon_key: Optional[str] = None,
        service_role_key: Optional[str] = None,
        auto_seed: bool = False,
    ):
        self.url = (url or settings.SUPABASE_URL or "").rstrip("/")
        self.anon_key = anon_key or settings.SUPABASE_ANON_KEY or ""
        self.service_role_key = service_role_key or settings.SUPABASE_SERVICE_ROLE_KEY or ""
        self.auto_seed = auto_seed

        if not self.url or not self.anon_key:
            raise ValueError("SupabaseMemoryStore requires SUPABASE_URL and SUPABASE_ANON_KEY")

    def _headers(self) -> Dict[str, str]:
        key = self.service_role_key or self.anon_key
        return {
            "apikey": self.anon_key,
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "Prefer": "return=representation",
        }

    async def add_experience(self, exp: Experience) -> str:
        if exp.embedding is None:
            from ai_service.embedder import local_embedder
            exp.embedding = local_embedder.embed_text(exp.trigger_condition or "")

        payload = {
            "id": exp.id,
            "user_id": exp.user_id,
            "task_domain": exp.task_domain.value if isinstance(exp.task_domain, TaskDomain) else str(exp.task_domain),
            "trigger_condition": exp.trigger_condition,
            "strategy_lesson": exp.strategyLesson if hasattr(exp, "strategyLesson") else exp.strategy_lesson,
            "pitfall": exp.pitfall,
            "confidence": float(exp.confidence),
            "trust_score": float(exp.trust_score),
            "uses_count": int(exp.uses_count),
            "successes_count": int(exp.successes_count),
            "failures_count": int(exp.failures_count),
            "status": exp.status.value if isinstance(exp.status, ExperienceStatus) else str(exp.status),
            "embedding": exp.embedding,
            "source_task_id": exp.source_task_id,
        }

        async with httpx.AsyncClient(base_url=self.url, headers=self._headers(), timeout=15.0) as client:
            resp = await client.post("/rest/v1/experiences", json=payload)
            resp.raise_for_status()
            return exp.id

    async def get_experience(self, experience_id: str) -> Optional[Experience]:
        async with httpx.AsyncClient(base_url=self.url, headers=self._headers(), timeout=15.0) as client:
            resp = await client.get(f"/rest/v1/experiences?id=eq.{experience_id}")
            if resp.status_code == 200 and resp.json():
                return self._dict_to_experience(resp.json()[0])
            return None

    async def update_trust(
        self,
        experience_id: str,
        new_trust: float,
        reason: Optional[str] = None,
        execution_id: Optional[str] = None,
        status: Optional[str] = None,
        binary_outcome: Optional[int] = None,
    ) -> TrustHistoryRecord:
        exp = await self.get_experience(experience_id)
        if not exp:
            raise ValueError(f"Experience not found: {experience_id}")

        old_trust = float(exp.trust_score)
        new_trust = max(0.0, min(1.0, float(new_trust)))
        delta = new_trust - old_trust
        new_status = status or exp.status.value if hasattr(exp.status, "value") else str(exp.status)

        uses_inc = 1 if binary_outcome is not None else 0
        success_inc = 1 if binary_outcome == 1 else 0
        failure_inc = 1 if binary_outcome == 0 else 0

        now = utc_now_iso()
        patch_payload = {
            "trust_score": new_trust,
            "status": new_status,
            "uses_count": exp.uses_count + uses_inc,
            "successes_count": exp.successes_count + success_inc,
            "failures_count": exp.failures_count + failure_inc,
            "updated_at": now,
        }

        async with httpx.AsyncClient(base_url=self.url, headers=self._headers(), timeout=15.0) as client:
            resp = await client.patch(f"/rest/v1/experiences?id=eq.{experience_id}", json=patch_payload)
            resp.raise_for_status()

            rec = TrustHistoryRecord(
                experience_id=experience_id,
                execution_id=execution_id,
                old_trust=old_trust,
                new_trust=new_trust,
                delta=delta,
                reason=reason,
                created_at=now,
            )
            await client.post("/rest/v1/trust_history", json={
                "id": rec.id,
                "experience_id": rec.experience_id,
                "execution_id": rec.execution_id,
                "old_trust": rec.old_trust,
                "new_trust": rec.new_trust,
                "delta": rec.delta,
                "reason": rec.reason,
                "created_at": rec.created_at,
            })
            return rec

    async def admin_recover_to_probation(
        self,
        experience_id: str,
        reason: str,
        actor_id: str = "system:admin_api_key",
        client_ref: Optional[str] = None,
    ) -> Experience:
        exp = await self.get_experience(experience_id)
        if not exp:
            raise ValueError(f"Experience '{experience_id}' not found.")
        if exp.status != ExperienceStatus.DEPRECATED:
            raise ValueError(
                f"Experience '{experience_id}' is in status '{exp.status.value}'. "
                f"Only DEPRECATED memories can be recovered to CANDIDATE probation."
            )
        audit_reason = f"Administrative recovery to probation by {actor_id}: {reason.strip()}"
        if client_ref:
            audit_reason += f" [CLIENT_REF: {client_ref.strip()}]"

        await self.update_trust(
            experience_id=experience_id,
            new_trust=exp.trust_score,
            status=ExperienceStatus.CANDIDATE.value,
            reason=audit_reason,
        )
        updated = await self.get_experience(experience_id)
        return updated or exp

    async def record_probationary_probe(
        self,
        experience_id: str,
        outcome: EvaluationOutcome,
        execution_id: str,
        task_fingerprint: str,
        actor_id: str = "system:admin_api_key",
        client_ref: Optional[str] = None,
    ) -> Tuple[Experience, TrustHistoryRecord]:
        raise NotImplementedError("Probationary probes on Supabase require server-side RPC transaction.")

    async def list_experiences(
        self,
        domain: Optional[TaskDomain] = None,
        status: Optional[ExperienceStatus] = None,
        min_trust: Optional[float] = None,
        user_id: Optional[str] = None,
        exact_user_match: bool = False,
    ) -> List[Experience]:
        params = ["select=*"]
        if domain:
            params.append(f"task_domain=eq.{domain.value if isinstance(domain, TaskDomain) else domain}")
        if status:
            params.append(f"status=eq.{status.value if isinstance(status, ExperienceStatus) else status}")
        if min_trust is not None:
            params.append(f"trust_score=gte.{min_trust}")
        if user_id is not None:
            if exact_user_match:
                params.append(f"user_id=eq.{user_id}")
            else:
                params.append(f"or=(user_id.eq.{user_id},user_id.is.null)")
        params.append("order=trust_score.desc,updated_at.desc")

        url = f"/rest/v1/experiences?{'&'.join(params)}"
        async with httpx.AsyncClient(base_url=self.url, headers=self._headers(), timeout=15.0) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            return [self._dict_to_experience(d) for d in resp.json()]

    async def search_similar(
        self,
        query_embedding: List[float],
        domain: Optional[TaskDomain] = None,
        top_k: int = 5,
        user_id: Optional[str] = None,
        exact_user_match: bool = False,
    ) -> List[Tuple[Experience, float]]:
        domain_val = (domain.value if isinstance(domain, TaskDomain) else domain) if domain else None
        rpc_payload = {
            "query_embedding": query_embedding,
            "match_threshold": 0.0,
            "match_count": top_k * 4 if user_id else top_k,
            "filter_domain": domain_val,
        }

        async with httpx.AsyncClient(base_url=self.url, headers=self._headers(), timeout=15.0) as client:
            try:
                resp = await client.post("/rest/v1/rpc/match_experiences", json=rpc_payload)
                if resp.status_code == 200:
                    rows = resp.json()
                    results = []
                    for r in rows:
                        exp = self._dict_to_experience(r)
                        if user_id is not None:
                            if exact_user_match and exp.user_id != user_id:
                                continue
                            elif not exact_user_match and exp.user_id != user_id and exp.user_id is not None:
                                continue
                        sim = float(r.get("similarity", 0.0))
                        results.append((exp, sim))
                        if len(results) >= top_k:
                            break
                    # If tenant-scoped search found top_k or RPC wasn't truncated, return
                    if user_id is None or len(results) >= top_k or len(rows) < (top_k * 4):
                        return results
            except Exception as e:
                logger.warning(f"Supabase RPC match_experiences call failed ({e}); falling back to client-side cosine")

        # Resilient fallback: list and compute cosine similarity
        all_exps = await self.list_experiences(
            domain=domain,
            user_id=user_id,
            exact_user_match=exact_user_match,
        )
        q_vec = np.array(query_embedding, dtype=np.float32)
        q_norm = np.linalg.norm(q_vec)
        if q_norm < 1e-6:
            return [(e, 0.0) for e in all_exps[:top_k]]

        scored = []
        for exp in all_exps:
            if not exp.embedding:
                continue
            e_vec = np.array(exp.embedding, dtype=np.float32)
            e_norm = np.linalg.norm(e_vec)
            if e_norm < 1e-6:
                continue
            sim = float(np.dot(q_vec, e_vec) / (q_norm * e_norm))
            scored.append((exp, max(0.0, min(1.0, sim))))
        scored.sort(key=lambda x: x[1], reverse=True)
        return scored[:top_k]

    async def delete_experience(self, experience_id: str) -> bool:
        async with httpx.AsyncClient(base_url=self.url, headers=self._headers(), timeout=15.0) as client:
            resp = await client.delete(f"/rest/v1/experiences?id=eq.{experience_id}")
            resp.raise_for_status()
            return True

    def _dict_to_experience(self, d: Dict[str, Any]) -> Experience:
        return Experience(
            id=d["id"],
            user_id=d.get("user_id"),
            task_domain=TaskDomain(d["task_domain"]) if d.get("task_domain") in [x.value for x in TaskDomain] else TaskDomain.GENERAL,
            trigger_condition=d["trigger_condition"],
            strategy_lesson=d["strategy_lesson"],
            pitfall=d.get("pitfall"),
            confidence=float(d.get("confidence", 0.85)),
            trust_score=float(d.get("trust_score", 0.75)),
            uses_count=int(d.get("uses_count", 0)),
            successes_count=int(d.get("successes_count", 0)),
            failures_count=int(d.get("failures_count", 0)),
            probation_successes=int(d.get("probation_successes", 0)),
            status=ExperienceStatus(d.get("status", "active")),
            embedding=d.get("embedding"),
            source_task_id=d.get("source_task_id"),
            created_at=d.get("created_at") or utc_now_iso(),
            updated_at=d.get("updated_at") or utc_now_iso(),
        )


def get_memory_store(
    engine: Optional[str] = None,
    db_path: Optional[str] = None,
    database_url: Optional[str] = None,
    supabase_url: Optional[str] = None,
    supabase_key: Optional[str] = None,
    auto_seed: bool = True,
) -> BaseMemoryStore:
    """
    Factory creating the configured persistent memory store:
    - 'postgres' -> PostgresMemoryStore (asyncpg + pgvector HNSW)
    - 'supabase' -> SupabaseMemoryStore (PostgREST + RPC)
    - 'sqlite' (or default) -> SQLiteMemoryStore (local WAL + numpy)
    """
    selected_engine = (engine or settings.STORAGE_ENGINE or "sqlite").lower()

    if selected_engine in ("postgres", "postgresql"):
        url = database_url or settings.DATABASE_URL
        if url and HAS_POSTGRES:
            return PostgresMemoryStore(database_url=url, auto_seed=auto_seed)
        if not HAS_POSTGRES:
            logger.warning("PostgreSQL engine requested but asyncpg/pgvector not installed; falling back to SQLite")
        else:
            logger.warning("PostgreSQL engine requested but no DATABASE_URL provided; falling back to SQLite")

    if selected_engine == "supabase":
        url = supabase_url or settings.SUPABASE_URL
        key = supabase_key or settings.SUPABASE_ANON_KEY or settings.SUPABASE_SERVICE_ROLE_KEY
        if url and key:
            return SupabaseMemoryStore(url=url, anon_key=key, auto_seed=auto_seed)
        logger.warning("Supabase engine requested but SUPABASE_URL / key missing; falling back to SQLite")

    return SQLiteMemoryStore(db_path=db_path or settings.SQLITE_DB_PATH, auto_seed=auto_seed)


# Global default store instance (lazy / side-effect-free on empty directories)
memory_store = get_memory_store(auto_seed=False)
get_store = get_memory_store

