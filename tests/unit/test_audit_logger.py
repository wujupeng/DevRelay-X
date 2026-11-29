"""Unit tests for audit logger append-only behavior (T05)."""

from collections.abc import Iterator

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from drx.audit.logger import AuditLogger
from drx.models.audit import AuditRecord
from drx.storage.database import Base


@pytest.fixture
def db_session() -> Iterator[Session]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    session = factory()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


class TestAuditLoggerAppendOnly:
    def test_append_creates_record_with_correct_fields(
        self, db_session: Session
    ) -> None:
        logger = AuditLogger()
        audit_id = logger.append_with_session(
            db_session, "run-abc", "gate", {"decision": "PASS"}
        )
        db_session.flush()
        record = db_session.get(AuditRecord, audit_id)
        assert record is not None
        assert record.run_id == "run-abc"
        assert record.category == "gate"
        assert "PASS" in record.payload_json

    def test_all_valid_categories_accepted(self, db_session: Session) -> None:
        logger = AuditLogger()
        for category in AuditLogger.VALID_CATEGORIES:
            audit_id = logger.append_with_session(
                db_session, "run-1", category, {"test": True}
            )
            assert len(audit_id) > 0

    def test_unknown_category_rejected(self, db_session: Session) -> None:
        logger = AuditLogger()
        with pytest.raises(ValueError, match="unknown audit category"):
            logger.append_with_session(db_session, "run-1", "invalid_cat", {})

    def test_records_are_immutable(self, db_session: Session) -> None:
        logger = AuditLogger()
        audit_id = logger.append_with_session(
            db_session, "run-1", "iteration", {"index": 1}
        )
        db_session.flush()
        record = db_session.get(AuditRecord, audit_id)
        original_payload = record.payload_json
        new_id = logger.append_with_session(
            db_session, "run-1", "iteration", {"index": 2}
        )
        db_session.flush()
        assert db_session.get(AuditRecord, audit_id).payload_json == original_payload
        assert new_id != audit_id

    def test_run_id_category_chain(self, db_session: Session) -> None:
        logger = AuditLogger()
        for cat in ("iteration", "tool_call", "gate"):
            logger.append_with_session(db_session, "run-chain", cat, {"step": cat})
        db_session.flush()
        records = (
            db_session.query(AuditRecord)
            .filter(AuditRecord.run_id == "run-chain")
            .all()
        )
        assert len(records) == 3
        categories = {r.category for r in records}
        assert categories == {"iteration", "tool_call", "gate"}