"""Read-only execution-event HTTP API (task/run/event queries + SSE).

Mounted onto the existing FastAPI ``app`` in ``drx/api.py``. Read-only: no
endpoint mutates or deletes events, and none drives execution / bypasses the
Gate state machine.
"""

import asyncio
import json
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select

from drx.audit.events import EventLogger
from drx.models.event import EventRecord
from drx.models.run import RunRecord
from drx.models.task import TaskRecord

router = APIRouter()


def _session() -> Any:
    from drx.storage.database import SessionLocal
    return SessionLocal()


def _query_events(
    *, run_id: str | None = None, task_id: str | None = None,
    after_seq: int = 0, limit: int = 200,
) -> list[dict[str, Any]]:
    limit = max(1, min(int(limit), 500))
    session = _session()
    try:
        stmt = select(EventRecord).where(EventRecord.seq > int(after_seq))
        if run_id is not None:
            stmt = stmt.where(EventRecord.run_id == run_id)
        if task_id is not None:
            stmt = stmt.where(EventRecord.task_id == task_id)
        stmt = stmt.order_by(EventRecord.seq.asc()).limit(limit)
        rows = session.execute(stmt).scalars().all()
        return [EventLogger._to_dict(row) for row in rows]
    finally:
        session.close()


@router.get("/api/v1/tasks")
def list_tasks(status: str | None = None, limit: int = 50) -> dict[str, Any]:
    session = _session()
    try:
        stmt = select(TaskRecord)
        if status is not None:
            stmt = stmt.where(TaskRecord.status == status)
        rows = session.execute(stmt.limit(max(1, min(int(limit), 500)))).scalars().all()
        return {
            "tasks": [
                {
                    "id": row.id,
                    "title": row.title,
                    "status": row.status,
                    "requirement_id": row.requirement_id,
                }
                for row in rows
            ]
        }
    finally:
        session.close()


@router.get("/api/v1/tasks/{task_id}")
def get_task(task_id: str) -> dict[str, Any]:
    session = _session()
    try:
        row = session.get(TaskRecord, task_id)
        if row is None:
            raise HTTPException(status_code=404, detail="task not found")
        return {
            "id": row.id,
            "title": row.title,
            "status": row.status,
            "requirement_id": row.requirement_id,
            "objective": row.objective,
        }
    finally:
        session.close()


@router.get("/api/v1/runs")
def list_runs(task_id: str | None = None, limit: int = 50) -> dict[str, Any]:
    session = _session()
    try:
        stmt = select(RunRecord)
        if task_id is not None:
            stmt = stmt.where(RunRecord.task_id == task_id)
        rows = session.execute(stmt.limit(max(1, min(int(limit), 500)))).scalars().all()
        return {
            "runs": [
                {
                    "id": row.id,
                    "task_id": row.task_id,
                    "status": row.status,
                    "runtime_id": row.runtime_id,
                    "model": row.model,
                }
                for row in rows
            ]
        }
    finally:
        session.close()


@router.get("/api/v1/runs/{run_id}")
def get_run(run_id: str) -> dict[str, Any]:
    session = _session()
    try:
        row = session.get(RunRecord, run_id)
        if row is None:
            raise HTTPException(status_code=404, detail="run not found")
        return {
            "id": row.id,
            "task_id": row.task_id,
            "status": row.status,
            "runtime_id": row.runtime_id,
            "model": row.model,
            "failure_reason": row.failure_reason,
            "verification_digest": "",
        }
    finally:
        session.close()


@router.get("/api/v1/runs/{run_id}/events")
def run_events(run_id: str, after_seq: int = 0, limit: int = 200) -> dict[str, Any]:
    events = _query_events(run_id=run_id, after_seq=after_seq, limit=limit)
    next_seq = events[-1]["seq"] if events else int(after_seq)
    return {"events": events, "next_seq": next_seq}


@router.get("/api/v1/tasks/{task_id}/events")
def task_events(task_id: str, after_seq: int = 0, limit: int = 200) -> dict[str, Any]:
    events = _query_events(task_id=task_id, after_seq=after_seq, limit=limit)
    next_seq = events[-1]["seq"] if events else int(after_seq)
    return {"events": events, "next_seq": next_seq}


@router.get("/api/v1/events/stream")
async def events_stream(
    request: Request, run_id: str, after_seq: int = 0
) -> StreamingResponse:
    last = int(after_seq)
    last_id = request.headers.get("last-event-id")
    if last_id and last_id.isdigit():
        last = max(last, int(last_id))

    async def generate() -> Any:
        nonlocal last
        idle = 0
        while True:
            if await request.is_disconnected():
                break
            items = _query_events(run_id=run_id, after_seq=last, limit=200)
            for event in items:
                last = event["seq"]
                data = json.dumps(event, ensure_ascii=False)
                yield f"id: {last}\nevent: {event['event_type']}\ndata: {data}\n\n"
            if items:
                idle = 0
            else:
                idle += 1
            if idle >= 10:  # 5s idle: close so the client can reconnect
                break
            await asyncio.sleep(0.5)

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def register_event_routes(app: Any) -> None:
    app.include_router(router)