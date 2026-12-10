"""FlipTrack tables. Linked to flipdesk's tables by foreign key; never new columns on theirs."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String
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
