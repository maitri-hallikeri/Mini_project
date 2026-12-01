"""
Repository for risk assessment records (SQLite via SQLAlchemy 2.0).

Owner: Member 3 (backend core).
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import TYPE_CHECKING

from app.models.risk_assessment import RiskAssessmentModel
from app.schemas.detection import RiskAssessment

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


class RiskRepository:
    """
    CRUD access to the ``risk_assessments`` table.

    Args:
        db: An open SQLAlchemy ``Session``.
    """

    def __init__(self, db: Session) -> None:
        self._db = db

    def add(self, assessment: RiskAssessment) -> RiskAssessmentModel:
        """
        Persist a new ``RiskAssessment``.

        The signal list and the IP/endpoint/detector lists are serialised
        to JSON text columns; ``to_schema()`` reverses the transformation.

        Args:
            assessment: The assessment produced by the detection runner.

        Returns:
            The newly inserted ``RiskAssessmentModel`` ORM row.
        """
        row = RiskAssessmentModel(
            window_start=assessment.window_start,
            window_end=assessment.window_end,
            score=assessment.score,
            level=assessment.level.value,
            scenario=assessment.scenario.value,
            signals_json=json.dumps(
                [s.model_dump(mode="json") for s in assessment.signals]
            ),
            offending_ips_json=json.dumps(assessment.offending_ips),
            offending_endpoints_json=json.dumps(assessment.offending_endpoints),
            detectors_used_json=json.dumps(assessment.detectors_used),
        )
        self._db.add(row)
        self._db.commit()
        self._db.refresh(row)
        return row

    def get(self, assessment_id: int) -> RiskAssessmentModel | None:
        """
        Retrieve a single assessment by primary key.

        Args:
            assessment_id: Integer primary key.

        Returns:
            The ``RiskAssessmentModel`` row or ``None`` if not found.
        """
        return self._db.get(RiskAssessmentModel, assessment_id)

    def latest(self) -> RiskAssessmentModel | None:
        """
        Return the most recent assessment, or ``None`` if the table is empty.

        Used by ``GET /api/v1/risk/current``.
        """
        return (
            self._db.query(RiskAssessmentModel)
            .order_by(RiskAssessmentModel.window_start.desc())
            .first()
        )

    def list(
        self,
        limit: int = 100,
        since: datetime | None = None,
    ) -> list[RiskAssessmentModel]:
        """
        Return recent assessments ordered by ``window_start`` descending.

        Args:
            limit: Maximum number of rows to return.
            since: If given, return only assessments whose
                   ``window_start >= since``.
        """
        query = self._db.query(RiskAssessmentModel).order_by(
            RiskAssessmentModel.window_start.desc()
        )
        if since is not None:
            query = query.filter(RiskAssessmentModel.window_start >= since)
        return query.limit(limit).all()
