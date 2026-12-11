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


class CatalogModel(Base):
    """A product you buy and resell (e.g. "RTX 3060 12GB"); `pattern` is a regex matched against ad titles."""
    __tablename__ = "ft_catalog_models"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    category: Mapped[str] = mapped_column(String(60), default="Other")
    pattern: Mapped[str] = mapped_column(String(500))
    resale: Mapped[float | None] = mapped_column(Float, nullable=True)  # manual resale value, used until 3 of your own sales exist
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Lead(Base):
    """A for-sale ad in the deal inbox. status: lead | negotiating | bought | skipped.
    model_id None = needs review (never guessed)."""
    __tablename__ = "ft_leads"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(500))
    title_key: Mapped[str] = mapped_column(String(500), index=True)
    price: Mapped[float | None] = mapped_column(Float, nullable=True)
    city: Mapped[str | None] = mapped_column(String(120), nullable=True)
    url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    url_key: Mapped[str | None] = mapped_column(String(1000), nullable=True, index=True)
    source: Mapped[str | None] = mapped_column(String(60), nullable=True)
    body: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="lead", index=True)
    model_id: Mapped[int | None] = mapped_column(ForeignKey("ft_catalog_models.id", ondelete="SET NULL"), nullable=True, index=True)
    model_locked: Mapped[bool] = mapped_column(Boolean, default=False)  # you picked the model; don't re-match
    km: Mapped[float | None] = mapped_column(Float, nullable=True)  # round trip
    resale_override: Mapped[float | None] = mapped_column(Float, nullable=True)
    paid: Mapped[float | None] = mapped_column(Float, nullable=True)
    item_id: Mapped[int | None] = mapped_column(ForeignKey("items.id", ondelete="SET NULL"), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
