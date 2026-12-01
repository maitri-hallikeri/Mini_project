"""
Combined detection runner.

Owner: Member 3 (backend core / orchestrator).

Runs the teammate-owned detection stack in one place and merges everything
into a single ``RiskAssessment``:

  1. ``DetectionEngine.assess(features, baseline)``
     → RuleDetector + StatisticalDetector + WeightedRiskScorer
  2. ``P99Detector.assess(features, records)``
     → eight P99-threshold indicators (needs the window's raw records)
  3. ``MultiSignalPersistenceDetector.evaluate(features, records)``
     → ≥3 indicators over P95 for 2 consecutive windows (stateful)
  4. ``TemporalPersistenceDetector.evaluate(features)``
     → requests-per-sec over P95 for 3 consecutive windows (stateful)

THE MERGE RULE (required behaviour, covered by tests):

  * ``signals``       — the concatenation of every signal produced by the
                        engine, the P99 detector, plus one synthetic
                        evidence entry per persistence detector (triggered
                        or not) so the dashboard can see them.
  * ``detectors_used``— every detector that ran (engine's own list plus the
                        three extra detectors).
  * ``score``         — the MAXIMUM of the sub-assessment scores
                        (never lower than any single detector's).
  * ``level``         — the MAXIMUM (most severe) of the sub-assessment
                        levels, with one guard:
                        the merged level is never HIGH or CRITICAL when the
                        total number of triggered signals is less than two,
                        UNLESS a persistence detector triggered (a sustained
                        anomaly is trusted even on a single strong signal).
  * ``scenario``      — taken from the sub-assessment with the highest level
                        (P99 wins ties in severity over the engine).
  * ``offending_ips`` / ``offending_endpoints`` — union of all sub-assessments.

The two persistence detectors are STATEFUL (consecutive-window counters),
so a ``DetectionRunner`` instance must be constructed once and reused for
every window — never rebuilt per cycle.
"""

from __future__ import annotations

import logging

from app.modules.detection.engine import DetectionEngine
from app.modules.detection.multi_signal_persistence import (
    MultiSignalPersistenceDetector,
    MultiSignalPersistenceResult,
)
from app.modules.detection.p99_detector import P99Detector
from app.modules.detection.temporal_persistence import (
    PersistenceResult,
    TemporalPersistenceDetector,
)
from app.schemas.detection import RiskAssessment, RiskLevel, Scenario, SignalEvidence
from app.schemas.traffic import BaselineProfile, RequestLogRecord, WindowFeatures

logger = logging.getLogger(__name__)

_LEVEL_ORDER: dict[RiskLevel, int] = {
    RiskLevel.LOW: 0,
    RiskLevel.MEDIUM: 1,
    RiskLevel.HIGH: 2,
    RiskLevel.CRITICAL: 3,
}

# Weight of the synthetic persistence evidence entries. The merged score is
# the max of the sub-assessment scores, so these weights do NOT inflate it;
# they only make the persistence state visible in the signal list.
_PERSISTENCE_SIGNAL_WEIGHT = 0.10


class DetectionRunner:
    """
    Orchestrates the whole detection stack for one traffic window.

    Args:
        engine:   ``DetectionEngine`` (Rule + Statistical + scorer), wired
                  by the caller.
        p99:      ``P99Detector`` (needs raw records; calibrated for 10 s windows).
        multi:    ``MultiSignalPersistenceDetector`` (stateful).
        temporal: ``TemporalPersistenceDetector`` (stateful).
    """

    def __init__(
        self,
        engine: DetectionEngine,
        p99: P99Detector,
        multi: MultiSignalPersistenceDetector,
        temporal: TemporalPersistenceDetector,
    ) -> None:
        self._engine = engine
        self._p99 = p99
        self._multi = multi
        self._temporal = temporal

    # ----------------------------------------------------------------- #
    # Synthetic evidence for the two stateful persistence detectors
    # ----------------------------------------------------------------- #

    def _multi_signal_evidence(self, result: MultiSignalPersistenceResult) -> SignalEvidence:
        return SignalEvidence(
            name="multi_signal_persistence",
            observed_value=float(result.indicators_exceeded),
            baseline_value=None,
            threshold=float(self._multi.required_indicators),
            deviation=None,
            weight=_PERSISTENCE_SIGNAL_WEIGHT,
            triggered=result.triggered,
            description=result.description,
        )

    def _temporal_signal_evidence(self, result: PersistenceResult) -> SignalEvidence:
        return SignalEvidence(
            name="temporal_persistence",
            observed_value=float(result.consecutive_windows),
            baseline_value=None,
            threshold=float(self._temporal.required_windows),
            deviation=None,
            weight=_PERSISTENCE_SIGNAL_WEIGHT,
            triggered=result.triggered,
            description=result.description,
        )

    # ----------------------------------------------------------------- #
    # Main entry point
    # ----------------------------------------------------------------- #

    def run(
        self,
        features: WindowFeatures,
        records: list[RequestLogRecord] | list,
        baseline: BaselineProfile | None,
    ) -> RiskAssessment:
        """
        Run every detector and merge the results into one ``RiskAssessment``.

        Args:
            features: Extracted features of the completed window.
            records:  The window's raw ``RequestLogRecord`` list (the P99 and
                      multi-signal detectors re-derive per-request metrics
                      such as error rate and rate-limit rate from them).
            baseline: Learned baseline profile, or ``None``.

        Returns:
            A single merged ``RiskAssessment`` (see the module docstring for
            the exact merge rule).
        """
        # 1. Engine (RuleDetector + StatisticalDetector + scorer)
        engine_assessment = self._engine.assess(features, baseline)

        # 2. P99 detector (raw records required)
        p99_result = self._p99.assess(features, records)  # type: ignore[arg-type]
        p99_assessment = p99_result.risk_assessment

        # 3./4. Stateful persistence detectors
        multi_result = self._multi.evaluate(features, records)  # type: ignore[arg-type]
        temporal_result = self._temporal.evaluate(features)

        # ----------------------------------------------------------------- #
        # Merge
        # ----------------------------------------------------------------- #
        signals: list[SignalEvidence] = (
            list(engine_assessment.signals)
            + list(p99_assessment.signals)
            + [
                self._multi_signal_evidence(multi_result),
                self._temporal_signal_evidence(temporal_result),
            ]
        )

        detectors_used: list[str] = (
            list(engine_assessment.detectors_used)
            + [self._p99.__class__.__name__, type(self._multi).__name__]
            + [type(self._temporal).__name__]
        )

        # Score: never lower than any single detector's.
        best_score = max(engine_assessment.score, p99_assessment.score)

        # Level: the most severe sub-level, subject to the multi-signal guard.
        if _LEVEL_ORDER[p99_assessment.level] > _LEVEL_ORDER[engine_assessment.level]:
            level = p99_assessment.level
            scenario = p99_assessment.scenario
        else:
            level = engine_assessment.level
            scenario = engine_assessment.scenario

        triggered_count = sum(1 for s in signals if s.triggered)
        persistence_triggered = multi_result.triggered or temporal_result.triggered

        if level in (RiskLevel.HIGH, RiskLevel.CRITICAL):
            if triggered_count < 2 and not persistence_triggered:
                # A single noisy signal must never escalate on its own.
                logger.info(
                    "Capping %s to MEDIUM: only %d triggered signal(s) and no "
                    "persistence detector fired.",
                    level.value,
                    triggered_count,
                )
                level = RiskLevel.MEDIUM
                if scenario not in (Scenario.NONE, Scenario.UNKNOWN):
                    scenario = Scenario.UNKNOWN

        # Unions of offenders.
        offending_ips = list(dict.fromkeys(
            list(engine_assessment.offending_ips) + list(p99_assessment.offending_ips)
        ))
        offending_endpoints = list(dict.fromkeys(
            list(engine_assessment.offending_endpoints)
            + list(p99_assessment.offending_endpoints)
        ))

        return RiskAssessment(
            window_start=features.window_start,
            window_end=features.window_end,
            score=best_score,
            level=level,
            scenario=scenario,
            signals=signals,
            offending_ips=offending_ips,
            offending_endpoints=offending_endpoints,
            detectors_used=detectors_used,
        )
