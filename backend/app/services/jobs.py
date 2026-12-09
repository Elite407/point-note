import asyncio
import json
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any


@dataclass
class JobRecord:
    """In-memory progress state and event stream for a session ingestion job."""

    job_id: str
    session_id: str
    owner_user_id: str = ""
    status: str = "queued"
    events: list[dict[str, Any]] = field(default_factory=list)
    condition: asyncio.Condition = field(default_factory=asyncio.Condition)
    created_at_mono: float = field(default_factory=time.monotonic)
    completed_at_mono: float | None = None


class JobManager:
    """Tracks async ingestion jobs and broadcasts Server-Sent Events (SSE) with TTL eviction."""

    def __init__(self, *, ttl_seconds: int = 3600, max_jobs: int = 500) -> None:
        self._jobs: dict[str, JobRecord] = {}
        self._ttl_seconds = ttl_seconds
        self._max_jobs = max_jobs

    def _prune(self) -> None:
        now = time.monotonic()
        expired = [
            jid
            for jid, rec in self._jobs.items()
            if rec.completed_at_mono is not None
            and (now - rec.completed_at_mono) >= self._ttl_seconds
        ]
        for jid in expired:
            self._jobs.pop(jid, None)

        while len(self._jobs) > self._max_jobs:
            oldest_id = next(iter(self._jobs))
            self._jobs.pop(oldest_id, None)

    def create_job(self, job_id: str, session_id: str, *, owner_user_id: str = "") -> JobRecord:
        self._prune()
        record = JobRecord(job_id=job_id, session_id=session_id, owner_user_id=owner_user_id)
        self._jobs[job_id] = record
        return record

    def get_job(self, job_id: str) -> JobRecord | None:
        self._prune()
        return self._jobs.get(job_id)

    async def emit(
        self,
        job_id: str,
        *,
        event_type: str,
        message: str,
        status: str | None = None,
        data: dict[str, Any] | None = None,
    ) -> None:
        record = self._jobs.get(job_id)
        if record is None:
            return
        payload = {
            "event": event_type,
            "job_id": job_id,
            "session_id": record.session_id,
            "message": message,
            "timestamp": datetime.now(UTC).isoformat(),
            "data": data or {},
        }
        async with record.condition:
            if status is not None:
                record.status = status
                if status in ("completed", "failed"):
                    record.completed_at_mono = time.monotonic()
            record.events.append(payload)
            record.condition.notify_all()

    async def stream_events(
        self,
        job_id: str,
        *,
        heartbeat_seconds: float = 15.0,
    ) -> AsyncIterator[str]:
        """Yield SSE-formatted events until terminal state, emitting keepalives if idle."""
        record = self._jobs.get(job_id)
        if record is None:
            return

        cursor = 0
        while True:
            timed_out = False
            async with record.condition:
                while cursor >= len(record.events) and record.status not in ("completed", "failed"):
                    try:
                        await asyncio.wait_for(
                            record.condition.wait(),
                            timeout=heartbeat_seconds,
                        )
                    except TimeoutError:
                        timed_out = True
                        break
                pending = list(record.events[cursor:])
                cursor = len(record.events)
                is_terminal = record.status in ("completed", "failed")

            if timed_out and not pending and not is_terminal:
                yield ": keepalive\n\n"
                continue

            for item in pending:
                yield f"event: {item['event']}\ndata: {json.dumps(item)}\n\n"

            if is_terminal and cursor >= len(record.events):
                break
