"""FlipTrack tables. Linked to flipdesk's tables by foreign key; never new columns on theirs."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base
from ..util import utcnow


class ItemDetail(Base):
    """Extra per-item fields FlipTrack needs (one row per item, created on first save)."""
    __tablename__ = "ft_item_details"

    item_id: Mapped[int] = mapped_column(ForeignKey("items.id", ondelete="CASCADE"), primary_key=True)
    serial: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class TestRun(Base):
    """One test of one item: from the fliptest bench script (source "bench") or the checklist page ("manual")."""
    __tablename__ = "ft_tests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("items.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(20))  # gpu | cpu | ram | storage | psu | pc (testing.KINDS)
    passed: Mapped[bool] = mapped_column(Boolean)
    max_temp_c: Mapped[float | None] = mapped_column(Float, nullable=True)
    results_json: Mapped[str] = mapped_column(Text, default="{}")  # {"checks": {...}, "readings": {...}, "fail_reasons": [...]}
    log_path: Mapped[str | None] = mapped_column(String(500), nullable=True)  # under DATA_DIR/test_logs
    source: Mapped[str] = mapped_column(String(20), default="manual")
    run_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class ItemStage(Base):
    """Where an item is in testing: testing | ready | repair | parts. Kept here rather than in
    flipdesk's items.status (whose lists only show unlisted/listed stock)."""
    __tablename__ = "ft_item_stage"

    item_id: Mapped[int] = mapped_column(ForeignKey("items.id", ondelete="CASCADE"), primary_key=True)
    stage: Mapped[str] = mapped_column(String(20), index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
