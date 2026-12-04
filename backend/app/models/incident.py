"""ORM model for a DDoS incident record."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, Float, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin

# Columns added after the initial migration.  `create_all_tables()` in
# database.py calls `_ensure_incident_columns()` at startup so old SQLite
# databases get them without Alembic.
NEW_COLUMNS: list[tuple[str, str]] = [
    ("attack_start",    "TIMESTAMP"),
    ("detected_at",     "TIMESTAMP"),
    ("mitigated_at",    "TIMESTAMP"),
    ("recovered_at",    "TIMESTAMP"),
    ("peak_score",      "REAL"),
    ("offending_ips",   "TEXT"),
    ("total_requests",  "INTEGER"),
    ("ok_requests",     "INTEGER"),
    ("legit_total",     "INTEGER"),
    ("legit_ok",        "INTEGER"),
]


class Incident(Base, TimestampMixin):
    __tablename__ = "incidents"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="OPEN", index=True)
    scenario: Mapped[str] = mapped_column(String(32), nullable=False, default="NONE")
    peak_risk_level: Mapped[str] = mapped_column(String(16), nullable=False, default="LOW")

    # Original timing columns (from the scaffold)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    t_detect: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    t_mitigate: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    t_recover: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    legit_success_rate: Mapped[float | None] = mapped_column(Float, nullable=True)

    # New columns (added via _ensure_incident_columns on old DBs)
    attack_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    detected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    mitigated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    recovered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    peak_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    offending_ips: Mapped[str | None] = mapped_column(Text, nullable=True)   # JSON list
    total_requests: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ok_requests: Mapped[int | None] = mapped_column(Integer, nullable=True)
    legit_total: Mapped[int | None] = mapped_column(Integer, nullable=True)
    legit_ok: Mapped[int | None] = mapped_column(Integer, nullable=True)

    def __repr__(self) -> str:
        return f"<Incident id={self.id} status={self.status}>"
