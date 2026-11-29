"""Unit tests for memory store, signature, and audit logger (T25~T26, T05)."""

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from drx.audit.logger import AuditLogger
from drx.memory.signature import TaskSignature, build_signature, similarity
from drx.memory.store import MemoryStore
from drx.storage.database import Base, create_database


class TestTaskSignature:
    def test_empty_signature_is_empty(self) -> None:
        sig = TaskSignature()
        assert sig.is_empty is True

    def test_non_empty_signature_is_not_empty(self) -> None:
        sig = TaskSignature(keywords=frozenset({"foo"}), objective_hash="abc")
        assert sig.is_empty is False

    def test_to_json_roundtrip(self) -> None:
        sig = TaskSignature(
            keywords=frozenset({"foo", "bar"}),
            objective_hash="hash123",
            criteria_count=3,
        )
        data = json.loads(sig.to_json())
        assert data["keywords"] == ["bar", "foo"]
        assert data["objective_hash"] == "hash123"
        assert data["criteria_count"] == 3


class TestBuildSignature:
    def test_extracts_keywords_from_objective(self) -> None:
        sig = build_signature("implement user authentication login")
        assert "implement" in sig.keywords
        assert "user" in sig.keywords
        assert "authentication" in sig.keywords

    def test_stopswords_are_excluded(self) -> None:
        sig = build_signature("the user must be able to login")
        assert "the" not in sig.keywords
        assert "must" not in sig.keywords

    def test_objective_hash_is_deterministic(self) -> None:
        sig1 = build_signature("same objective")
        sig2 = build_signature("same objective")
        assert sig1.objective_hash == sig2.objective_hash

    def test_criteria_count_matches(self) -> None:
        sig = build_signature("obj", ("c1", "c2", "c3"))
        assert sig.criteria_count == 3


class TestSimilarity:
    def test_identical_signatures_have_similarity_one(self) -> None:
        sig = build_signature("implement user login authentication")
        assert similarity(sig, sig) == 1.0

    def test_disjoint_signatures_have_similarity_zero(self) -> None:
        sig_a = TaskSignature(keywords=frozenset({"alpha", "beta"}), objective_hash="a")
        sig_b = TaskSignature(keywords=frozenset({"gamma", "delta"}), objective_hash="b")
        assert similarity(sig_a, sig_b) == 0.0

    def test_empty_signature_has_zero_similarity(self) -> None:
        sig = TaskSignature(keywords=frozenset({"foo"}), objective_hash="x")
        assert similarity(sig, TaskSignature()) == 0.0

    def test_partial_overlap(self) -> None:
        sig_a = TaskSignature(keywords=frozenset({"a", "b", "c"}), objective_hash="x")
        sig_b = TaskSignature(keywords=frozenset({"b", "c", "d"}), objective_hash="y")
        score = similarity(sig_a, sig_b)
        assert 0.0 < score < 1.0
        assert abs(score - 2 / 4) < 0.001


class TestMemoryStore:
    def test_disabled_store_retrieve_returns_empty(self) -> None:
        store = MemoryStore(enabled=False)
        sig = build_signature("test objective")
        assert store.retrieve(sig) == []

    def test_disabled_store_write_returns_empty(self) -> None:
        store = MemoryStore(enabled=False)
        sig = build_signature("test objective")
        assert store.write("run-1", sig, "lesson", {"key": "value"}) == ""

    def test_empty_signature_retrieve_returns_empty(self) -> None:
        store = MemoryStore(enabled=True)
        assert store.retrieve(TaskSignature()) == []


class TestAuditLogger:
    def test_valid_categories(self) -> None:
        logger = AuditLogger()
        assert "iteration" in logger.VALID_CATEGORIES
        assert "tool_call" in logger.VALID_CATEGORIES
        assert "policy" in logger.VALID_CATEGORIES
        assert "gate" in logger.VALID_CATEGORIES
        assert "memory" in logger.VALID_CATEGORIES

    @pytest.fixture
    def db_session(self) -> Iterator[Session]:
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

    def test_append_with_session_writes_record(self, db_session: Session) -> None:
        logger = AuditLogger()
        audit_id = logger.append_with_session(
            db_session, "run-1", "iteration", {"index": 1}
        )
        assert len(audit_id) > 0
        db_session.commit()

    def test_append_with_session_rejects_unknown_category(
        self, db_session: Session
    ) -> None:
        logger = AuditLogger()
        with pytest.raises(ValueError, match="unknown audit category"):
            logger.append_with_session(db_session, "run-1", "bogus", {})

    def test_no_update_or_delete_methods_exist(self) -> None:
        logger = AuditLogger()
        assert not hasattr(logger, "update")
        assert not hasattr(logger, "delete")
        assert not hasattr(logger, "remove")