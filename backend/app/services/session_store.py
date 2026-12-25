import os
import re
import shutil
import tempfile
import threading
from datetime import UTC, datetime
from pathlib import Path

from app.models.schemas import PipelineTrace, SessionInfo, StageTraceEvent

_VALID_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_LOCK_REGISTRY_GUARD = threading.Lock()
_SESSION_LOCKS: dict[str, threading.RLock] = {}


def get_session_lock(session_id: str) -> threading.RLock:
    """Return a per-session re-entrant lock protecting read-modify-write disk updates."""
    with _LOCK_REGISTRY_GUARD:
        lock = _SESSION_LOCKS.get(session_id)
        if lock is None:
            lock = threading.RLock()
            _SESSION_LOCKS[session_id] = lock
        return lock


def session_dir_for(sessions_dir: Path, session_id: str) -> Path:
    """Return the storage directory for a session, blocking traversal and drive prefixes."""
    if not session_id or not _VALID_SESSION_ID_RE.fullmatch(session_id):
        raise ValueError(f"Invalid session_id: {session_id!r}")
    base = sessions_dir.resolve()
    candidate = (base / session_id).resolve()
    if candidate == base or not candidate.is_relative_to(base):
        raise ValueError(f"Invalid session_id path: {session_id!r}")
    return sessions_dir / session_id


def _atomic_write_text(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.",
        suffix=".tmp",
        dir=str(target.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
            handle.flush()
        os.replace(tmp_path, target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def save_session(sessions_dir: Path, session: SessionInfo) -> Path:
    """Atomically persist SessionInfo to session.json inside the session folder."""
    s_dir = session_dir_for(sessions_dir, session.session_id)
    target = s_dir / "session.json"
    with get_session_lock(session.session_id):
        _atomic_write_text(target, session.model_dump_json(indent=2))
    return target


def load_session(sessions_dir: Path, session_id: str) -> SessionInfo:
    """Load SessionInfo from session.json."""
    target = session_dir_for(sessions_dir, session_id) / "session.json"
    if not target.exists():
        raise FileNotFoundError(f"Session {session_id!r} not found.")
    return SessionInfo.model_validate_json(target.read_text(encoding="utf-8"))


def update_session(sessions_dir: Path, session_id: str, **changes: object) -> SessionInfo:
    """Apply field changes to a saved session under its lock."""
    with get_session_lock(session_id):
        updated = load_session(sessions_dir, session_id).model_copy(update=changes)
        save_session(sessions_dir, updated)
        return updated


def delete_session(sessions_dir: Path, session_id: str) -> None:
    """Remove a session's directory, including page images and trace."""
    s_dir = session_dir_for(sessions_dir, session_id)
    with get_session_lock(session_id):
        shutil.rmtree(s_dir, ignore_errors=True)
    with _LOCK_REGISTRY_GUARD:
        _SESSION_LOCKS.pop(session_id, None)


def list_sessions(
    sessions_dir: Path,
    *,
    owner_user_id: str | None = None,
) -> list[SessionInfo]:
    """List saved sessions sorted newest-first, optionally scoped to an owner."""
    if not sessions_dir.exists():
        return []
    sessions: list[SessionInfo] = []
    for item in sessions_dir.iterdir():
        meta = item / "session.json"
        if item.is_dir() and meta.exists():
            sess = SessionInfo.model_validate_json(meta.read_text(encoding="utf-8"))
            if owner_user_id is not None and sess.owner_user_id != owner_user_id:
                continue
            sessions.append(sess)
    sessions.sort(key=lambda s: s.created_at, reverse=True)
    return sessions


def sanitize_session_for_client(session: SessionInfo) -> SessionInfo:
    """Redact internal server filesystem paths before returning SessionInfo over HTTP."""
    redacted_pages = [
        page.model_copy(update={"hires_path": f"page_{page.page_number:03d}_hires.png"})
        for page in session.pages
    ]
    return session.model_copy(update={"pages": redacted_pages})


def load_trace(sessions_dir: Path, session_id: str) -> PipelineTrace:
    """Load PipelineTrace from pipeline_trace.json, returning an empty trace if missing."""
    s_dir = session_dir_for(sessions_dir, session_id)
    session_file = s_dir / "session.json"
    if not session_file.exists():
        raise FileNotFoundError(f"Session {session_id!r} not found.")
    trace_file = s_dir / "pipeline_trace.json"
    if not trace_file.exists():
        return PipelineTrace(
            session_id=session_id,
            events=[],
            updated_at=datetime.now(UTC).isoformat(),
        )
    return PipelineTrace.model_validate_json(trace_file.read_text(encoding="utf-8"))


def save_trace(sessions_dir: Path, trace: PipelineTrace) -> Path:
    """Atomically persist PipelineTrace to pipeline_trace.json inside the session folder."""
    s_dir = session_dir_for(sessions_dir, trace.session_id)
    target = s_dir / "pipeline_trace.json"
    _atomic_write_text(target, trace.model_dump_json(indent=2))
    return target


def append_trace_events(
    sessions_dir: Path,
    session_id: str,
    events: list[StageTraceEvent],
) -> PipelineTrace:
    """Atomically append one or more stage events to pipeline_trace.json under session lock."""
    s_dir = session_dir_for(sessions_dir, session_id)
    session_file = s_dir / "session.json"
    if not session_file.exists():
        raise FileNotFoundError(f"Session {session_id!r} not found.")
    trace_file = s_dir / "pipeline_trace.json"
    with get_session_lock(session_id):
        if trace_file.exists():
            trace = PipelineTrace.model_validate_json(trace_file.read_text(encoding="utf-8"))
        else:
            trace = PipelineTrace(
                session_id=session_id,
                events=[],
                updated_at=datetime.now(UTC).isoformat(),
            )
        updated = trace.model_copy(
            update={
                "events": [*trace.events, *events],
                "updated_at": datetime.now(UTC).isoformat(),
            }
        )
        save_trace(sessions_dir, updated)
        return updated
