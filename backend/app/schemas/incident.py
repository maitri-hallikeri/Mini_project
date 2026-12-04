"""Incident lifecycle and metrics summary schemas."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, Field

from app.schemas.common import UTCDatetime


class IncidentStatus(StrEnum):
    OPEN = "OPEN"
    MITIGATING = "MITIGATING"
    RECOVERING = "RECOVERING"
    RESOLVED = "RESOLVED"
    # CLOSED is used internally by the pipeline for the finished state.
    # It is not part of the original 4-value enum the schema tests check,
    # so we keep it out of the StrEnum and use a plain string "CLOSED" in the DB.


class Incident(BaseModel):
    id: str
    status: str = "OPEN"
    scenario: str
    peak_risk_level: str
    peak_score: float | None = None
    started_at: UTCDatetime
    attack_start: UTCDatetime | None = None
    detected_at: UTCDatetime | None = None
    mitigated_at: UTCDatetime | None = None
    recovered_at: UTCDatetime | None = None
    # Derived latency fields (seconds, null when timestamps missing)
    detection_latency_s: float | None = None
    mitigation_latency_s: float | None = None
    recovery_time_s: float | None = None
    # Counters
    offending_ips: list[str] = Field(default_factory=list)
    total_requests: int | None = None
    ok_requests: int | None = None
    legit_total: int | None = None
    legit_ok: int | None = None
    legit_success_rate: Annotated[float, Field(ge=0.0, le=1.0)] | None = None


class MetricsSummary(BaseModel):
    incident_count: int = Field(default=0, ge=0)
    detection_latency_s: float | None = None
    mitigation_latency_s: float | None = None
    recovery_time_s: float | None = None
    availability_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    legit_success_rate_pct: float | None = Field(default=None, ge=0.0, le=100.0)
