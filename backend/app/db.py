import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path


def _utc_now_iso(now: datetime | None = None) -> str:
    current = now or datetime.now(UTC)
    return current.astimezone(UTC).isoformat()


@contextmanager
def get_connection(db_path: Path) -> Iterator[sqlite3.Connection]:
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


def init_db(db_path: Path) -> None:
    """Create SQLite tables, indexes, and enable WAL mode if not already initialized."""
    with get_connection(db_path) as conn:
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
    conn: sqlite3.Connection,
    user_id: str,
    default_plan: str = "free",
) -> str:
    """Read a user's active plan tier without writing to SQLite."""
    row = conn.execute("SELECT plan FROM users WHERE id = ?", (user_id,)).fetchone()
    return str(row["plan"]) if row is not None else default_plan


def ensure_user(conn: sqlite3.Connection, user_id: str, default_plan: str = "free") -> str:
    """Ensure a user row exists and return their active plan tier."""
    conn.execute(
        "INSERT OR IGNORE INTO users (id, plan, created_at) VALUES (?, ?, ?)",
        (user_id, default_plan, _utc_now_iso()),
    )
    row = conn.execute("SELECT plan FROM users WHERE id = ?", (user_id,)).fetchone()
    return str(row["plan"]) if row is not None else default_plan


def set_user_plan(conn: sqlite3.Connection, user_id: str, plan: str) -> None:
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
    conn: sqlite3.Connection,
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


def void_request_charges(conn: sqlite3.Connection, request_id: str) -> None:
    """Zero out platform credits for a failed pipeline request whose artifacts were rolled back."""
    if not request_id:
        return
    conn.execute(
        "UPDATE usage_ledger SET credits_charged = 0 WHERE request_id = ?",
        (request_id,),
    )


def get_credit_usage(
    conn: sqlite3.Connection,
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
