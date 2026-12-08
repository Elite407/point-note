import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any


@dataclass
class JobRecord:
    """In-memory progress state and event stream for a session ingestion job."""

    job_id: str
    session_id: str
    status: str = "queued"
    events: list[dict[str, Any]] = field(default_factory=list)
    condition: asyncio.Condition = field(default_factory=asyncio.Condition)


class JobManager:
    """Tracks async ingestion jobs and broadcasts Server-Sent Events (SSE)."""

    def __init__(self) -> None:
        self._jobs: dict[str, JobRecord] = {}

    def create_job(self, job_id: str, session_id: str) -> JobRecord:
        record = JobRecord(job_id=job_id, session_id=session_id)
        self._jobs[job_id] = record
        return record

    def get_job(self, job_id: str) -> JobRecord | None:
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
            record.events.append(payload)
            record.condition.notify_all()

    async def stream_events(self, job_id: str) -> AsyncIterator[str]:
        """Yield SSE-formatted event lines until the job reaches a terminal state."""
        record = self._jobs.get(job_id)
        if record is None:
            return

        cursor = 0
        while True:
            async with record.condition:
                while cursor >= len(record.events) and record.status not in ("completed", "failed"):
                    await record.condition.wait()
                pending = list(record.events[cursor:])
                cursor = len(record.events)
                is_terminal = record.status in ("completed", "failed")

            for item in pending:
                yield f"event: {item['event']}\ndata: {json.dumps(item)}\n\n"

            if is_terminal and cursor >= len(record.events):
                break
