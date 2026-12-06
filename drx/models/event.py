"""Append-only execution event record (SQLite, monotonic seq)."""

from datetime import datetime

from sqlalchemy import DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from drx.storage.database import Base


class EventRecord(Base):
    """Append-only event row.

    ``seq`` is the SQLite rowid (``INTEGER PRIMARY KEY AUTOINCREMENT``), giving a
    monotonic, gap-tolerant sequence that is unique under concurrent writers
    (SQLite serialises writes). ``event_id`` is unique for idempotent replay.
    """

    __tablename__ = "events"
    __table_args__ = {"sqlite_autoincrement": True}

    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    task_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    run_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    action_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    event_type: Mapped[str] = mapped_column(String(48), nullable=False)
    source: Mapped[str] = mapped_column(String(24), nullable=False, default="UNKNOWN")
    payload_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    previous_digest: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    event_digest: Mapped[str] = mapped_column(String(64), nullable=False, default="")