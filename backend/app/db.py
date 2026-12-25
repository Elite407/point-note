import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

# A SQLite file path, or a postgresql:// URL.
DbTarget = Path | str

_POOL_LOCK = threading.Lock()
_POOLS: dict[str, Any] = {}
_POSTGRES_READY: set[str] = set()
# Any fixed number works; it serializes table creation across instances starting together.
_SCHEMA_LOCK_ID = 407_2026


def _utc_now_iso(now: datetime | None = None) -> str:
    current = now or datetime.now(UTC)
    return current.astimezone(UTC).isoformat()


def is_postgres(target: DbTarget) -> bool:
    return isinstance(target, str) and target.startswith(("postgres://", "postgresql://"))


class _PostgresConnection:
    """Lets the SQLite-style ``?`` queries in this codebase run on psycopg."""

    def __init__(self, raw: Any) -> None:
        self._raw = raw

    def execute(self, query: str, params: tuple[Any, ...] = ()) -> Any:
        return self._raw.execute(query.replace("?", "%s"), params)


def _postgres_pool(url: str) -> Any:
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool

    with _POOL_LOCK:
        pool = _POOLS.get(url)
        if pool is None:
            pool = ConnectionPool(
                url,
                min_size=0,
                max_size=5,
                timeout=15,
                # Serverless instances get frozen, so a pooled connection may be dead on wake-up.
                check=ConnectionPool.check_connection,
                # Hosted poolers such as PgBouncer do not support prepared statements.
                kwargs={"row_factory": dict_row, "prepare_threshold": None},
                open=True,
            )
            _POOLS[url] = pool
        return pool


@contextmanager
def get_connection(target: DbTarget) -> Iterator[Any]:
    """Open a transaction on SQLite or PostgreSQL; commits on success, rolls back on error."""
    if is_postgres(target):
        with _postgres_pool(str(target)).connection() as raw:
            yield _PostgresConnection(raw)
        return
    with _sqlite_connection(Path(target)) as conn:
        yield conn


@contextmanager
def _sqlite_connection(db_path: Path) -> Iterator[sqlite3.Connection]:
    """Open a SQLite connection with foreign keys, WAL-compatible busy wait, and Row factory."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 30000;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


_POSTGRES_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS users (
        id TEXT PRIMARY KEY,
        plan TEXT NOT NULL DEFAULT 'free',
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS byok_keys (
        user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
        encrypted_key TEXT NOT NULL,
        key_hint TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    # Timestamps are ISO text compared as strings; "C" keeps that a plain byte comparison.
    """
    CREATE TABLE IF NOT EXISTS usage_ledger (
        id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        session_id TEXT,
        request_id TEXT,
        stage TEXT NOT NULL,
        key_mode TEXT NOT NULL,
        model TEXT NOT NULL,
        prompt_tokens INTEGER NOT NULL DEFAULT 0,
        candidates_tokens INTEGER NOT NULL DEFAULT 0,
        cached_tokens INTEGER NOT NULL DEFAULT 0,
        credits_charged INTEGER NOT NULL DEFAULT 0,
        created_at TEXT COLLATE "C" NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS accounts (
        user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
        email TEXT NOT NULL UNIQUE,
        display_name TEXT NOT NULL DEFAULT '',
        password_hash TEXT,
        google_sub TEXT UNIQUE,
        token_version INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS study_sessions (
        session_id TEXT PRIMARY KEY,
        owner_user_id TEXT NOT NULL,
        created_at TEXT COLLATE "C" NOT NULL,
        body TEXT NOT NULL,
        trace TEXT NOT NULL DEFAULT '',
        version INTEGER NOT NULL DEFAULT 1
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS session_pages (
        session_id TEXT NOT NULL REFERENCES study_sessions(session_id) ON DELETE CASCADE,
        filename TEXT NOT NULL,
        content BYTEA NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (session_id, filename)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_usage_user_created ON usage_ledger (user_id, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_usage_user_session "
    "ON usage_ledger (user_id, session_id, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_usage_request_id ON usage_ledger (request_id)",
    "CREATE INDEX IF NOT EXISTS idx_sessions_owner ON study_sessions (owner_user_id, created_at)",
)


def _init_postgres(url: str) -> None:
    if url in _POSTGRES_READY:
        return
    with get_connection(url) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(?)", (_SCHEMA_LOCK_ID,))
        for statement in _POSTGRES_SCHEMA:
            conn.execute(statement)
    _POSTGRES_READY.add(url)


def init_db(target: DbTarget) -> None:
    """Create tables and indexes if missing; SQLite also gets WAL mode."""
    if is_postgres(target):
        _init_postgres(str(target))
        return
    db_path = Path(target)
    with _sqlite_connection(db_path) as conn:
        if str(db_path) != ":memory:":
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA synchronous = NORMAL;")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                plan TEXT NOT NULL DEFAULT 'free',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS byok_keys (
                user_id TEXT PRIMARY KEY,
                encrypted_key TEXT NOT NULL,
                key_hint TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS usage_ledger (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                session_id TEXT,
                request_id TEXT,
                stage TEXT NOT NULL,
                key_mode TEXT NOT NULL,
                model TEXT NOT NULL,
                prompt_tokens INTEGER NOT NULL DEFAULT 0,
                candidates_tokens INTEGER NOT NULL DEFAULT 0,
                cached_tokens INTEGER NOT NULL DEFAULT 0,
                credits_charged INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS accounts (
                user_id TEXT PRIMARY KEY,
                email TEXT NOT NULL UNIQUE,
                display_name TEXT NOT NULL DEFAULT '',
                password_hash TEXT,
                google_sub TEXT UNIQUE,
                token_version INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_usage_user_created
                ON usage_ledger (user_id, created_at);

            CREATE INDEX IF NOT EXISTS idx_usage_user_session
                ON usage_ledger (user_id, session_id, created_at);
            """
        )
        cols = {
            str(row["name"])
            for row in conn.execute("PRAGMA table_info(usage_ledger)").fetchall()
        }
        if "request_id" not in cols:
            conn.execute("ALTER TABLE usage_ledger ADD COLUMN request_id TEXT;")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_usage_request_id ON usage_ledger (request_id);"
        )


def get_user_plan_readonly(
    conn: Any,
    user_id: str,
    default_plan: str = "free",
) -> str:
    """Read a user's active plan tier without writing to the database."""
    row = conn.execute("SELECT plan FROM users WHERE id = ?", (user_id,)).fetchone()
    return str(row["plan"]) if row is not None else default_plan


def ensure_user(conn: Any, user_id: str, default_plan: str = "free") -> str:
    """Ensure a user row exists and return their active plan tier."""
    conn.execute(
        "INSERT INTO users (id, plan, created_at) VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
        (user_id, default_plan, _utc_now_iso()),
    )
    row = conn.execute("SELECT plan FROM users WHERE id = ?", (user_id,)).fetchone()
    return str(row["plan"]) if row is not None else default_plan


def set_user_plan(conn: Any, user_id: str, plan: str) -> None:
    """Insert or update a user's active plan tier."""
    conn.execute(
        """
        INSERT INTO users (id, plan, created_at)
        VALUES (?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET plan = excluded.plan
        """,
        (user_id, plan, _utc_now_iso()),
    )


def record_usage(
    conn: Any,
    *,
    user_id: str,
    session_id: str | None,
    stage: str,
    key_mode: str,
    model: str,
    prompt_tokens: int,
    candidates_tokens: int,
    cached_tokens: int,
    credits_charged: int,
    request_id: str | None = None,
    created_at: datetime | None = None,
) -> None:
    """Insert an immutable usage record into usage_ledger."""
    ensure_user(conn, user_id)
    conn.execute(
        """
        INSERT INTO usage_ledger (
            user_id, session_id, request_id, stage, key_mode, model,
            prompt_tokens, candidates_tokens, cached_tokens, credits_charged, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            user_id,
            session_id,
            request_id,
            stage,
            key_mode,
            model,
            prompt_tokens,
            candidates_tokens,
            cached_tokens,
            credits_charged,
            _utc_now_iso(created_at),
        ),
    )


def void_request_charges(conn: Any, request_id: str) -> None:
    """Zero out platform credits for a failed pipeline request whose artifacts were rolled back."""
    if not request_id:
        return
    conn.execute(
        "UPDATE usage_ledger SET credits_charged = 0 WHERE request_id = ?",
        (request_id,),
    )


def get_credit_usage(
    conn: Any,
    user_id: str,
    session_id: str | None = None,
    now: datetime | None = None,
) -> tuple[int, int, int]:
    """Return (session_used, daily_used, weekly_used) platform credits for a user."""
    current = (now or datetime.now(UTC)).astimezone(UTC)
    day_cutoff = (current - timedelta(hours=24)).isoformat()
    week_cutoff = (current - timedelta(days=7)).isoformat()

    daily_row = conn.execute(
        """
        SELECT COALESCE(SUM(credits_charged), 0) AS total
        FROM usage_ledger
        WHERE user_id = ? AND key_mode = 'platform' AND created_at >= ?
        """,
        (user_id, day_cutoff),
    ).fetchone()

    weekly_row = conn.execute(
        """
        SELECT COALESCE(SUM(credits_charged), 0) AS total
        FROM usage_ledger
        WHERE user_id = ? AND key_mode = 'platform' AND created_at >= ?
        """,
        (user_id, week_cutoff),
    ).fetchone()

    session_used = 0
    if session_id:
        session_row = conn.execute(
            """
            SELECT COALESCE(SUM(credits_charged), 0) AS total
            FROM usage_ledger
            WHERE user_id = ? AND session_id = ? AND key_mode = 'platform'
            """,
            (user_id, session_id),
        ).fetchone()
        session_used = int(session_row["total"]) if session_row else 0

    daily_used = int(daily_row["total"]) if daily_row else 0
    weekly_used = int(weekly_row["total"]) if weekly_row else 0
    return session_used, daily_used, weekly_used
