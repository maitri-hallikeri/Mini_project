"""
Repository for traffic window records (SQLite via SQLAlchemy 2.0).

Owner: Member 3 (backend core).
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from app.models.traffic_window import TrafficWindow
from app.schemas.traffic import WindowFeatures

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


class WindowRepository:
    """
    CRUD access to the ``traffic_windows`` table.

    Args:
        db: An open SQLAlchemy ``Session`` (injected by ``Depends(get_db)``
            in the API, or created per pipeline cycle by the session factory).
    """

    def __init__(self, db: Session) -> None:
        self._db = db

    def add(self, features: WindowFeatures) -> TrafficWindow:
        """
        Persist a new ``WindowFeatures`` snapshot.

        Args:
            features: Extracted features for the window to persist.

        Returns:
            The newly inserted ``TrafficWindow`` ORM row (id populated).
        """
        row = TrafficWindow(
            window_start=features.window_start,
            window_end=features.window_end,
            duration_s=features.duration_s,
            total_requests=features.total_requests,
            requests_per_sec=features.requests_per_sec,
            unique_ips=features.unique_ips,
            top_ip=features.top_ip,
            top_ip_share=features.top_ip_share,
            max_requests_per_ip=features.max_requests_per_ip,
            mean_requests_per_ip=features.mean_requests_per_ip,
            top_endpoint=features.top_endpoint,
            top_endpoint_share=features.top_endpoint_share,
            status_4xx_rate=features.status_4xx_rate,
            status_5xx_rate=features.status_5xx_rate,
            avg_latency_ms=features.avg_latency_ms,
            p95_latency_ms=features.p95_latency_ms,
            burstiness=features.burstiness,
        )
        self._db.add(row)
        self._db.commit()
        self._db.refresh(row)
        return row

    def get(self, window_id: int) -> TrafficWindow | None:
        """
        Retrieve a single window by primary key.

        Args:
            window_id: Integer primary key.

        Returns:
            The ``TrafficWindow`` row or ``None`` if not found.
        """
        return self._db.get(TrafficWindow, window_id)

    def list(
        self,
        limit: int = 100,
        since: datetime | None = None,
    ) -> list[TrafficWindow]:
        """
        Return recent windows, optionally filtered by start time.

        Args:
            limit: Maximum number of rows to return.
            since: If given, return only windows whose ``window_start >= since``.

        Returns:
            List of ``TrafficWindow`` rows ordered by ``window_start``
            descending (newest first).
        """
        query = self._db.query(TrafficWindow).order_by(TrafficWindow.window_start.desc())
        if since is not None:
            query = query.filter(TrafficWindow.window_start >= since)
        return query.limit(limit).all()
