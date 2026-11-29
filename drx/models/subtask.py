from sqlalchemy import Boolean, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from drx.storage.database import Base


class SubtaskRecord(Base):
    __tablename__ = "subtasks"

    subtask_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    task_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("tasks.id"), nullable=False
    )
    depends_on_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="created")
    is_critical: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    objective: Mapped[str] = mapped_column(Text, nullable=False, default="")
    acceptance_criteria_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")