"""P1 event infrastructure tests (TEST_FIXTURE).

All events here use source=TEST_FIXTURE and an isolated temporary SQLite DB; they
must never enter the production task records.
"""

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from drx.agent.coding_actions import CodingAction, CodingActionProtocol
from drx.audit.events import EventLogger, EventPersistenceError
from drx.models.event import EventRecord
from drx.storage.database import create_database


@pytest.fixture()
def temp_db(tmp_path):
    db_path = tmp_path / "events-fixture.sqlite"
    engine = create_engine(
        f"sqlite:///{db_path.as_posix()}",
        future=True,
        connect_args={"timeout": 30},
    )
    create_database(bind=engine)
    session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    return {"engine": engine, "Session": session}


@pytest.fixture()
def logger(temp_db):
    return EventLogger(session_factory=temp_db["Session"])


def _rows(temp_db):
    session = temp_db["Session"]()
    try:
        return list(session.execute(select(EventRecord).order_by(EventRecord.seq)).scalars())
    finally:
        session.close()


def test_01_event_persisted_with_fields(logger, temp_db):
    ev = logger.append(
        event_type="task.created", source="TEST_FIXTURE",
        task_id="fx-task", run_id="fx-run", action_id="fx-act", payload={"k": "v"},
    )
    assert ev["event_id"] and isinstance(ev["seq"], int) and ev["seq"] >= 1
    for key in ("occurred_at", "recorded_at", "previous_digest", "event_digest", "source"):
        assert ev[key] is not None
    rows = _rows(temp_db)
    assert len(rows) == 1
    assert rows[0].event_type == "task.created"
    assert rows[0].payload_json


def test_02_seq_strictly_increasing(logger, temp_db):
    seqs = [logger.append(event_type="fx.seq", source="TEST_FIXTURE")["seq"] for _ in range(3)]
    assert seqs == sorted(seqs)
    assert len(set(seqs)) == 3
    assert seqs[1] > seqs[0] and seqs[2] > seqs[1]


def test_03_concurrent_unique_seq(logger, temp_db):
    def emit(i):
        return logger.append(event_type="fx.concurrent", source="TEST_FIXTURE", payload={"i": i})

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(emit, range(40)))
    seqs = [r["seq"] for r in results]
    assert len(seqs) == 40
    assert len(set(seqs)) == 40  # no duplicate sequence under concurrency


def test_04_idempotent_event_id(logger, temp_db):
    first = logger.append(event_type="fx.idem", source="TEST_FIXTURE", event_id="fixed-event-id-1")
    second = logger.append(event_type="fx.idem", source="TEST_FIXTURE", event_id="fixed-event-id-1")
    assert second["seq"] == first["seq"]
    assert len(_rows(temp_db)) == 1


def test_05_persistence_failure_not_published(tmp_path):
    engine = create_engine(f"sqlite:///{(tmp_path / 'no-table.sqlite').as_posix()}", future=True)
    session = sessionmaker(bind=engine)
    broken = EventLogger(session_factory=session)
    with pytest.raises(EventPersistenceError):
        broken.append(event_type="fx.fail", source="TEST_FIXTURE")
    assert broken._cache == {}  # not published on failure


def test_06_query_by_run(logger, temp_db):
    logger.append(event_type="fx.run", source="TEST_FIXTURE", run_id="R-1")
    logger.append(event_type="fx.run", source="TEST_FIXTURE", run_id="R-1")
    logger.append(event_type="fx.run", source="TEST_FIXTURE", run_id="R-2")
    session = temp_db["Session"]()
    try:
        rows = session.execute(
            select(EventRecord).where(EventRecord.run_id == "R-1")
        ).scalars().all()
        assert len(rows) == 2
    finally:
        session.close()


def test_07_query_by_task(logger, temp_db):
    logger.append(event_type="fx.task", source="TEST_FIXTURE", task_id="T-1")
    logger.append(event_type="fx.task", source="TEST_FIXTURE", task_id="T-1")
    logger.append(event_type="fx.task", source="TEST_FIXTURE", task_id="T-2")
    session = temp_db["Session"]()
    try:
        rows = session.execute(
            select(EventRecord).where(EventRecord.task_id == "T-1")
        ).scalars().all()
        assert len(rows) == 2
    finally:
        session.close()


def test_08_after_seq(logger, temp_db):
    seqs = [logger.append(event_type="fx.after", source="TEST_FIXTURE")["seq"] for _ in range(5)]
    session = temp_db["Session"]()
    try:
        rows = session.execute(
            select(EventRecord).where(EventRecord.seq > seqs[1]).order_by(EventRecord.seq)
        ).scalars().all()
        assert [r.seq for r in rows] == seqs[2:]
    finally:
        session.close()


@pytest.fixture()
def client(temp_db, monkeypatch):
    import drx.api
    import drx.api_events as api_events

    monkeypatch.setattr(api_events, "_session", lambda: temp_db["Session"]())
    from fastapi.testclient import TestClient
    return TestClient(drx.api.app)


def test_09_last_event_id_reconnect(client, logger):
    for i in range(3):
        logger.append(event_type="fx.sse", source="TEST_FIXTURE", run_id="R-SSE", payload={"i": i})
    seqs = [r.seq for r in _rows_from(logger)]
    cursor = seqs[1]
    first_id = None
    with client.stream(
        "GET", "/api/v1/events/stream?run_id=R-SSE&after_seq=0",
        headers={"last-event-id": str(cursor)},
    ) as response:
        assert response.status_code == 200
        for line in response.iter_lines():
            if line.startswith("id: "):
                first_id = int(line[4:])
                break
    assert first_id is not None and first_id > cursor


def _rows_from(logger):
    from sqlalchemy import select as _select
    from drx.models.event import EventRecord as _E
    session = logger._factory()()
    try:
        return list(session.execute(_select(_E).order_by(_E.seq)).scalars())
    finally:
        session.close()


def test_10_history_order_restored(client, logger):
    for _ in range(4):
        logger.append(event_type="fx.hist", source="TEST_FIXTURE", task_id="T-HIST")
    body = client.get("/api/v1/tasks/T-HIST/events?after_seq=0").json()
    seqs = [e["seq"] for e in body["events"]]
    assert seqs == sorted(seqs)
    assert len(seqs) == 4


def test_11_12_file_sha_real_write(logger, tmp_path):
    protocol = CodingActionProtocol()
    content = "hello UPFILE visual\n"
    result = protocol.execute(
        CodingAction("create_file", {"path": "a.txt", "content": content, "expected_sha256": None}),
        workspace=tmp_path,
        run_id="R-FILE",
        iteration_id="I-FILE",
        passed_gates=frozenset({"G0_ENVIRONMENT", "G1_WORKSPACE", "G2_TASK"}),
    )
    real_sha = hashlib.sha256((tmp_path / "a.txt").read_bytes()).hexdigest()
    assert result.evidence.output_sha256 == real_sha
    assert result.evidence.before_sha256 == ""  # new file: no prior sha
    ev = logger.append(
        event_type="file.created", source="AI_GENERATED", task_id="T-FILE", run_id="R-FILE",
        action_id="A-FILE",
        payload={
            "path": result.evidence.path,
            "before_sha256": result.evidence.before_sha256 or None,
            "after_sha256": result.evidence.output_sha256,
            "action_id": "A-FILE", "run_id": "R-FILE",
        },
    )
    assert ev["payload"]["before_sha256"] is None  # new file must be null, not fabricated
    assert ev["payload"]["after_sha256"] == real_sha


def test_13_unknown_not_ai(logger):
    assert logger.append(event_type="fx.src", source="UNKNOWN")["source"] == "UNKNOWN"
    assert logger.append(event_type="fx.src", source="WHATEVER")["source"] == "UNKNOWN"


def test_14_secrets_redacted(logger, temp_db):
    ev = logger.append(
        event_type="fx.secret", source="TEST_FIXTURE",
        payload={"token": "DRX_SUPER_SECRET_VALUE", "nested": {"password": "P@ssw0rd"}},
    )
    blob = json.dumps(ev["payload"])
    assert "DRX_SUPER_SECRET_VALUE" not in blob
    assert "P@ssw0rd" not in blob
    assert ev["payload"]["token"] == "[REDACTED]"


def test_15_no_mutation_surface():
    for name in ("update", "delete", "remove", "mutate"):
        assert not hasattr(EventLogger, name)
    import drx.api_events as api_events

    for route in api_events.router.routes:
        methods = set(getattr(route, "methods", set()) or set())
        path = getattr(route, "path", "")
        if "/events" in path:
            assert methods <= {"GET"}
        assert not (methods & {"POST", "PUT", "PATCH", "DELETE"}) or "/events" not in path