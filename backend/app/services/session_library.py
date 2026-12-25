"""Where finished study sessions live long-term.

The pipeline always works on files in ``sessions_dir``. ``SessionLibrary`` treats those files as
the permanent copy. ``PostgresSessionLibrary`` also keeps a copy in PostgreSQL, so a serverless
instance with an empty disk can restore a session another instance created.
"""

import io
from datetime import UTC, datetime
from pathlib import Path

from PIL import Image

from app.config import Settings
from app.db import get_connection
from app.models.schemas import SessionInfo
from app.services.session_store import (
    delete_session,
    get_session_lock,
    list_sessions,
    session_dir_for,
    update_session,
)

_SESSION_FILE = "session.json"
_TRACE_FILE = "pipeline_trace.json"
_VERSION_FILE = ".library_version"
_JPEG_QUALITY = 90


class SessionLibrary:
    """Local-disk library used in development and Docker."""

    def __init__(self, sessions_dir: Path) -> None:
        self.sessions_dir = sessions_dir

    def list(self, owner_user_id: str) -> list[SessionInfo]:
        return list_sessions(self.sessions_dir, owner_user_id=owner_user_id)

    def update(self, session_id: str, **changes: object) -> SessionInfo:
        return update_session(self.sessions_dir, session_id, **changes)

    def delete(self, session_id: str) -> None:
        delete_session(self.sessions_dir, session_id)

    def pull(self, session_id: str) -> bool:
        """Bring the local copy up to date; return True if local files changed."""
        return False

    def push(self, session_id: str, *, include_pages: bool = False) -> None:
        """Save local changes to permanent storage."""


class PostgresSessionLibrary(SessionLibrary):
    """Keeps sessions in PostgreSQL and uses the local directory as a working copy."""

    def __init__(self, sessions_dir: Path, database_url: str) -> None:
        super().__init__(sessions_dir)
        self.database_url = database_url

    def list(self, owner_user_id: str) -> list[SessionInfo]:
        with get_connection(self.database_url) as conn:
            rows = conn.execute(
                "SELECT body FROM study_sessions WHERE owner_user_id = ? ORDER BY created_at DESC",
                (owner_user_id,),
            ).fetchall()
        return [SessionInfo.model_validate_json(row["body"]) for row in rows]

    def update(self, session_id: str, **changes: object) -> SessionInfo:
        with get_connection(self.database_url) as conn:
            row = conn.execute(
                "SELECT body FROM study_sessions WHERE session_id = ? FOR UPDATE", (session_id,)
            ).fetchone()
            if row is None:
                raise FileNotFoundError(f"Session {session_id!r} not found.")
            updated = SessionInfo.model_validate_json(row["body"]).model_copy(update=changes)
            conn.execute(
                "UPDATE study_sessions SET owner_user_id = ?, body = ?, version = version + 1 "
                "WHERE session_id = ?",
                (updated.owner_user_id, updated.model_dump_json(), session_id),
            )
        if (session_dir_for(self.sessions_dir, session_id) / _VERSION_FILE).exists():
            self.pull(session_id)
        return updated

    def delete(self, session_id: str) -> None:
        with get_connection(self.database_url) as conn:
            conn.execute("DELETE FROM study_sessions WHERE session_id = ?", (session_id,))
        super().delete(session_id)

    def pull(self, session_id: str) -> bool:
        s_dir = session_dir_for(self.sessions_dir, session_id)
        marker = s_dir / _VERSION_FILE
        with get_session_lock(session_id):
            local_version = marker.read_text(encoding="utf-8") if marker.exists() else ""
            with get_connection(self.database_url) as conn:
                row = conn.execute(
                    "SELECT version FROM study_sessions WHERE session_id = ?", (session_id,)
                ).fetchone()
                if row is None:
                    if local_version:  # Deleted by another instance.
                        delete_session(self.sessions_dir, session_id)
                    return bool(local_version)
                if str(row["version"]) == local_version:
                    return False

                row = conn.execute(
                    "SELECT version, body, trace FROM study_sessions WHERE session_id = ?",
                    (session_id,),
                ).fetchone()
                pages = []
                if not local_version:
                    pages = conn.execute(
                        "SELECT filename, content FROM session_pages WHERE session_id = ?",
                        (session_id,),
                    ).fetchall()

            if row is None:
                return False
            s_dir.mkdir(parents=True, exist_ok=True)
            for page in pages:
                _write_page(s_dir / str(page["filename"]), bytes(page["content"]))
            (s_dir / _SESSION_FILE).write_text(row["body"], encoding="utf-8")
            if row["trace"]:
                (s_dir / _TRACE_FILE).write_text(row["trace"], encoding="utf-8")
            marker.write_text(str(row["version"]), encoding="utf-8")
            return True

    def push(self, session_id: str, *, include_pages: bool = False) -> None:
        s_dir = session_dir_for(self.sessions_dir, session_id)
        with get_session_lock(session_id):
            body = (s_dir / _SESSION_FILE).read_text(encoding="utf-8")
            trace_file = s_dir / _TRACE_FILE
            trace = trace_file.read_text(encoding="utf-8") if trace_file.exists() else ""
            session = SessionInfo.model_validate_json(body)
            pages = (
                [(p.name, _pack_page(p)) for p in sorted(s_dir.glob("page_*.png"))]
                if include_pages
                else []
            )
            with get_connection(self.database_url) as conn:
                if include_pages:
                    row = conn.execute(
                        """
                        INSERT INTO study_sessions
                            (session_id, owner_user_id, created_at, body, trace, version)
                        VALUES (?, ?, ?, ?, ?, 1)
                        ON CONFLICT (session_id) DO UPDATE SET
                            body = excluded.body,
                            trace = excluded.trace,
                            version = study_sessions.version + 1
                        RETURNING version
                        """,
                        (session_id, session.owner_user_id, session.created_at, body, trace),
                    ).fetchone()
                else:
                    # An UPDATE, so work that finishes after a delete cannot bring it back.
                    row = conn.execute(
                        "UPDATE study_sessions SET body = ?, trace = ?, version = version + 1 "
                        "WHERE session_id = ? RETURNING version",
                        (body, trace, session_id),
                    ).fetchone()
                for filename, content in pages:
                    conn.execute(
                        """
                        INSERT INTO session_pages (session_id, filename, content, created_at)
                        VALUES (?, ?, ?, ?)
                        ON CONFLICT (session_id, filename) DO UPDATE SET content = excluded.content
                        """,
                        (session_id, filename, content, datetime.now(UTC).isoformat()),
                    )
            if row is not None:
                (s_dir / _VERSION_FILE).write_text(str(row["version"]), encoding="utf-8")


def _pack_page(path: Path) -> bytes:
    """Compress photo-like pages to JPEG; keep the tiny black-and-white ink mask as is."""
    if path.name.endswith("_ink_mask.png"):
        return path.read_bytes()
    buffer = io.BytesIO()
    with Image.open(path) as img:
        img.convert("RGB").save(buffer, format="JPEG", quality=_JPEG_QUALITY)
    return buffer.getvalue()


def _write_page(target: Path, content: bytes) -> None:
    if target.name.endswith("_ink_mask.png"):
        target.write_bytes(content)
        return
    with Image.open(io.BytesIO(content)) as img:
        img.save(target, format="PNG", compress_level=1)


def create_session_library(settings: Settings) -> SessionLibrary:
    if settings.database_url:
        return PostgresSessionLibrary(settings.sessions_dir, settings.database_url)
    return SessionLibrary(settings.sessions_dir)
