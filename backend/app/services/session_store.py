from pathlib import Path

from app.models.schemas import SessionInfo


def session_dir_for(sessions_dir: Path, session_id: str) -> Path:
    """Return the storage directory for a single session, validating path traversal."""
    if not session_id or "/" in session_id or "\\" in session_id or ".." in session_id:
        raise ValueError(f"Invalid session_id: {session_id!r}")
    return sessions_dir / session_id


def save_session(sessions_dir: Path, session: SessionInfo) -> Path:
    """Persist SessionInfo to session.json inside the session folder."""
    s_dir = session_dir_for(sessions_dir, session.session_id)
    s_dir.mkdir(parents=True, exist_ok=True)
    target = s_dir / "session.json"
    target.write_text(session.model_dump_json(indent=2), encoding="utf-8")
    return target


def load_session(sessions_dir: Path, session_id: str) -> SessionInfo:
    """Load SessionInfo from session.json."""
    target = session_dir_for(sessions_dir, session_id) / "session.json"
    if not target.exists():
        raise FileNotFoundError(f"Session {session_id!r} not found.")
    return SessionInfo.model_validate_json(target.read_text(encoding="utf-8"))


def list_sessions(sessions_dir: Path) -> list[SessionInfo]:
    """List saved sessions sorted newest-first by created_at."""
    if not sessions_dir.exists():
        return []
    sessions: list[SessionInfo] = []
    for item in sessions_dir.iterdir():
        meta = item / "session.json"
        if item.is_dir() and meta.exists():
            sessions.append(SessionInfo.model_validate_json(meta.read_text(encoding="utf-8")))
    sessions.sort(key=lambda s: s.created_at, reverse=True)
    return sessions
