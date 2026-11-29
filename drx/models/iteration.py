from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from drx.storage.database import Base


class IterationRecord(Base):
    __tablename__ = "iterations"

    iteration_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    run_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("runs.id"), nullable=False
    )
    subtask_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    iteration_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    prompt_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    tool_call_ids_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    test_result_ref: Mapped[str] = mapped_column(Text, nullable=False, default="")
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    outcome: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")