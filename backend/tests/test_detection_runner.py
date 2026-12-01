"""
Tests for the combined DetectionRunner merge rule.

Two kinds of tests:

1. ``TestMergeRule`` — fake engine/P99/persistence components feed
   controlled assessments into the runner so every branch of the merge
   rule (max score, max level, the two-triggered-signal guard, the
   persistence exception, scenario/offender merging) is verified in
   isolation.

2. ``TestRealStack`` — the real DetectionEngine (Rule + Statistical +
   WeightedRiskScorer) and the real P99 / persistence detectors run on
   features derived from the sample logs in tests/data/ and must
   reproduce the expected LOW / HIGH / MEDIUM classification.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.modules.detection.engine import DetectionEngine
from app.modules.detection.multi_signal_persistence import (
    MultiSignalPersistenceResult,
)
from app.modules.detection.p99_detector import P99DetectionResult
from app.modules.detection.risk_scoring import WeightedRiskScorer
from app.modules.detection.rules import RuleDetector
from app.modules.detection.statistical import StatisticalDetector
from app.modules.detection.temporal_persistence import PersistenceResult
from app.modules.traffic_analysis.features import WindowFeatureExtractor
from app.modules.traffic_analysis.parser import NginxLogParser
from app.modules.traffic_analysis.windowing import FixedWindowAggregator
from app.orchestrator.baseline_seeder import seed_baseline_store
from app.orchestrator.detection_runner import DetectionRunner
from app.schemas.detection import RiskAssessment, RiskLevel, Scenario, SignalEvidence
from app.schemas.traffic import WindowFeatures

DATA_DIR = Path(__file__).resolve().parent / "data"
WINDOW_START = datetime(2026, 1, 23, 10, 0, 0, tzinfo=UTC)
WINDOW_END = WINDOW_START + timedelta(seconds=10)


def make_features(**overrides: float) -> WindowFeatures:
    """A minimal valid WindowFeatures; any field can be overridden."""
    base = dict(
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        duration_s=10.0,
        total_requests=160,
        requests_per_sec=16.0,
        unique_ips=65,
        top_ip="10.1.0.1",
        top_ip_share=0.02,
        max_requests_per_ip=3,
        mean_requests_per_ip=2.46,
        top_endpoint="/api/items",
        top_endpoint_share=0.22,
        status_4xx_rate=0.0,
        status_5xx_rate=0.0,
        avg_latency_ms=55.0,
        p95_latency_ms=69.0,
        burstiness=0.1,
    )
    base.update(overrides)
    return WindowFeatures(**base)


def make_assessment(
    score: float,
    level: RiskLevel,
    signals: list[SignalEvidence] | None = None,
    scenario: Scenario = Scenario.NONE,
    ips: list[str] | None = None,
    endpoints: list[str] | None = None,
) -> RiskAssessment:
    return RiskAssessment(
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        score=score,
        level=level,
        scenario=scenario,
        signals=signals or [],
        offending_ips=ips or [],
        offending_endpoints=endpoints or [],
        detectors_used=["Engine"],
    )


def make_signal(name: str, triggered: bool, weight: float = 0.3) -> SignalEvidence:
    return SignalEvidence(
        name=name,
        observed_value=1.0,
        baseline_value=None,
        threshold=1.0,
        deviation=None,
        weight=weight,
        triggered=triggered,
        description="test signal",
    )


# ---------------------------------------------------------------------------
# Fakes for the merge-rule tests
# ---------------------------------------------------------------------------


class FakeEngine:
    def __init__(self, assessment: RiskAssessment) -> None:
        self._assessment = assessment

    def assess(self, features, baseline):  # noqa: ANN001
        return self._assessment


class FakeP99:
    def __init__(self, assessment: RiskAssessment) -> None:
        self._assessment = assessment

    def assess(self, features, records):  # noqa: ANN001
        return P99DetectionResult(
            classification="ATTACK" if self._assessment.level.value in ("HIGH", "CRITICAL") else "BENIGN",
            risk_assessment=self._assessment,
            candidate_source_ips=[],
            suspicious_endpoints=[],
        )


class FakeMulti:
    def __init__(self, triggered: bool, indicators: int = 3) -> None:
        self._triggered = triggered
        self._indicators = indicators
        self.required_indicators = 3  # the real detector exposes this attribute

    def evaluate(self, features, records):  # noqa: ANN001
        return MultiSignalPersistenceResult(
            triggered=self._triggered,
            indicators_exceeded=self._indicators,
            consecutive_windows=2 if self._triggered else 1,
            required_windows=2,
            triggered_indicators=["a", "b", "c"][: self._indicators],
            observed_values={},
            thresholds={},
            description="fake multi",
        )


class FakeTemporal:
    def __init__(self, triggered: bool) -> None:
        self._triggered = triggered
        self.required_windows = 3  # the real detector exposes this attribute

    def evaluate(self, features):  # noqa: ANN001
        return PersistenceResult(
            triggered=self._triggered,
            consecutive_windows=3 if self._triggered else 1,
            observed_requests_per_sec=50.0,
            threshold=18.68,
            description="fake temporal",
        )


def make_runner(
    engine_assessment: RiskAssessment,
    p99_assessment: RiskAssessment,
    multi_triggered: bool = False,
    temporal_triggered: bool = False,
) -> DetectionRunner:
    return DetectionRunner(
        engine=FakeEngine(engine_assessment),
        p99=FakeP99(p99_assessment),
        multi=FakeMulti(multi_triggered),
        temporal=FakeTemporal(temporal_triggered),
    )


# ---------------------------------------------------------------------------
# 1. Merge rule (fakes)
# ---------------------------------------------------------------------------


class TestMergeRule:
    def test_score_and_level_are_the_maximum(self) -> None:
        runner = make_runner(
            engine_assessment=make_assessment(
                57.5, RiskLevel.MEDIUM, signals=[make_signal("a", True), make_signal("b", True)]
            ),
            p99_assessment=make_assessment(
                65.0, RiskLevel.HIGH, signals=[make_signal("p", True), make_signal("q", True)]
            ),
        )
        result = runner.run(make_features(), [], None)
        assert result.score == 65.0
        assert result.level == RiskLevel.HIGH

    def test_engine_high_p99_low_stays_high(self) -> None:
        runner = make_runner(
            engine_assessment=make_assessment(75.0, RiskLevel.HIGH, signals=[make_signal("a", True), make_signal("b", True)]),
            p99_assessment=make_assessment(0.0, RiskLevel.LOW),
        )
        result = runner.run(make_features(), [], None)
        assert result.level == RiskLevel.HIGH
        assert result.score == 75.0

    def test_single_signal_high_is_capped_to_medium(self) -> None:
        """HIGH with fewer than two triggered signals and no persistence → MEDIUM."""
        runner = make_runner(
            engine_assessment=make_assessment(
                70.0, RiskLevel.HIGH, signals=[make_signal("only_one", True)]
            ),
            p99_assessment=make_assessment(0.0, RiskLevel.LOW),
        )
        result = runner.run(make_features(), [], None)
        assert result.level == RiskLevel.MEDIUM

    def test_single_signal_critical_is_capped_to_medium(self) -> None:
        runner = make_runner(
            engine_assessment=make_assessment(
                90.0, RiskLevel.CRITICAL, signals=[make_signal("only_one", True)]
            ),
            p99_assessment=make_assessment(0.0, RiskLevel.LOW),
        )
        result = runner.run(make_features(), [], None)
        assert result.level == RiskLevel.MEDIUM

    def test_single_signal_high_kept_when_persistence_triggered(self) -> None:
        """A persistence detector justifies HIGH even with one signal."""
        runner = make_runner(
            engine_assessment=make_assessment(
                70.0, RiskLevel.HIGH, signals=[make_signal("only_one", True)]
            ),
            p99_assessment=make_assessment(0.0, RiskLevel.LOW),
            multi_triggered=True,
        )
        result = runner.run(make_features(), [], None)
        assert result.level == RiskLevel.HIGH

    def test_two_signals_high_is_kept(self) -> None:
        runner = make_runner(
            engine_assessment=make_assessment(
                65.0, RiskLevel.HIGH, signals=[make_signal("a", True), make_signal("b", True)]
            ),
            p99_assessment=make_assessment(0.0, RiskLevel.LOW),
        )
        result = runner.run(make_features(), [], None)
        assert result.level == RiskLevel.HIGH

    def test_signals_and_detectors_concatenated(self) -> None:
        runner = make_runner(
            engine_assessment=make_assessment(
                55.0, RiskLevel.MEDIUM, signals=[make_signal("e1", False), make_signal("e2", True)]
            ),
            p99_assessment=make_assessment(
                30.0, RiskLevel.MEDIUM, signals=[make_signal("p1", True)]
            ),
        )
        result = runner.run(make_features(), [], None)
        # 2 engine + 1 p99 + 2 persistence = 5 signals
        assert len(result.signals) == 5
        names = {s.name for s in result.signals}
        assert {"e1", "e2", "p1", "multi_signal_persistence", "temporal_persistence"} <= names
        # detectors_used lists every component that ran (fake class names here).
        assert {"Engine", "FakeP99", "FakeMulti", "FakeTemporal"} <= set(result.detectors_used)

    def test_offenders_are_the_union(self) -> None:
        runner = make_runner(
            engine_assessment=make_assessment(
                40.0, RiskLevel.MEDIUM, ips=["1.1.1.1"], endpoints=["/a"]
            ),
            p99_assessment=make_assessment(
                40.0, RiskLevel.MEDIUM, ips=["2.2.2.2", "1.1.1.1"], endpoints=["/b"]
            ),
        )
        result = runner.run(make_features(), [], None)
        assert result.offending_ips == ["1.1.1.1", "2.2.2.2"]
        assert result.offending_endpoints == ["/a", "/b"]

    def test_scenario_taken_from_highest_level(self) -> None:
        runner = make_runner(
            engine_assessment=make_assessment(
                55.0, RiskLevel.MEDIUM,
                signals=[make_signal("a", True), make_signal("b", True)],
                scenario=Scenario.REQUEST_FLOOD,
            ),
            p99_assessment=make_assessment(
                65.0, RiskLevel.HIGH,
                signals=[make_signal("p", True), make_signal("q", True)],
                scenario=Scenario.ENDPOINT_FLOOD,
            ),
        )
        result = runner.run(make_features(), [], None)
        assert result.level == RiskLevel.HIGH
        assert result.scenario == Scenario.ENDPOINT_FLOOD

    def test_low_stays_low(self) -> None:
        runner = make_runner(
            engine_assessment=make_assessment(0.0, RiskLevel.LOW, scenario=Scenario.NONE),
            p99_assessment=make_assessment(0.0, RiskLevel.LOW),
        )
        result = runner.run(make_features(), [], None)
        assert result.level == RiskLevel.LOW
        assert result.score == 0.0
        assert result.scenario == Scenario.NONE


# ---------------------------------------------------------------------------
# 2. Real stack over the sample logs
# ---------------------------------------------------------------------------


def build_real_runner() -> DetectionRunner:
    from app.modules.detection.multi_signal_persistence import MultiSignalPersistenceDetector
    from app.modules.detection.p99_detector import P99Detector
    from app.modules.detection.temporal_persistence import TemporalPersistenceDetector
    from app.modules.traffic_analysis.baseline import InMemoryBaselineStore
    from app.orchestrator.baseline_seeder import DEFAULT_BASELINE_CSV

    store = InMemoryBaselineStore()
    seed_baseline_store(store, DEFAULT_BASELINE_CSV)

    engine = DetectionEngine(
        detectors=[RuleDetector(), StatisticalDetector()],
        scorer=WeightedRiskScorer(),
    )
    return DetectionRunner(
        engine=engine,
        p99=P99Detector(DEFAULT_BASELINE_CSV),
        multi=MultiSignalPersistenceDetector(baseline_path=DEFAULT_BASELINE_CSV),
        temporal=TemporalPersistenceDetector(baseline_path=DEFAULT_BASELINE_CSV),
    ), store


def window_from_log_lines(lines: list[str]) -> tuple[WindowFeatures, list]:
    """Parse log lines, aggregate them into one window, extract features."""
    parser = NginxLogParser()
    records = [r for r in (parser.parse_line(raw) for raw in lines) if r is not None]
    assert records, "no records parsed from sample log"

    aggregator = FixedWindowAggregator(window_seconds=10)
    aggregator.add(records)
    ready = aggregator.pop_ready_windows(datetime.now(UTC))
    assert len(ready) == 1, f"expected exactly one window, got {len(ready)}"
    start, end, window_records = ready[0]

    extractor = WindowFeatureExtractor()
    features = extractor.extract(window_records, start, end)
    assert features.duration_s == 10.0
    assert len(window_records) == features.total_requests
    return features, window_records


class TestRealStack:
    def test_normal_traffic_is_low(self) -> None:
        runner, store = build_real_runner()
        lines = (DATA_DIR / "normal_traffic.log").read_text().splitlines()
        features, records = window_from_log_lines(lines)

        baseline = store.get(features.window_start)
        assert baseline is not None, "seeded baseline must be available"

        result = runner.run(features, records, baseline)
        assert result.level == RiskLevel.LOW, (
            f"normal traffic must be LOW, got {result.level.value} "
            f"(score {result.score}); triggered: "
            f"{[s.name for s in result.signals if s.triggered]}"
        )
        assert result.score < 30

    def test_flood_from_3_ips_is_high_or_critical(self) -> None:
        runner, store = build_real_runner()
        lines = (DATA_DIR / "flood_3ip_search.log").read_text().splitlines()
        features, records = window_from_log_lines(lines)

        baseline = store.get(features.window_start)
        result = runner.run(features, records, baseline)

        assert result.level in (RiskLevel.HIGH, RiskLevel.CRITICAL), (
            f"flood must be HIGH or CRITICAL, got {result.level.value} (score {result.score})"
        )
        assert result.score >= 50
        # The search endpoint and the three flood IPs must be flagged.
        assert "/search" in result.offending_endpoints
        assert set(result.offending_ips) == {"10.9.8.1", "10.9.8.2", "10.9.8.3"}
        triggered = [s.name for s in result.signals if s.triggered]
        assert len(triggered) >= 2

    def test_spike_over_many_ips_stays_at_or_below_medium(self) -> None:
        runner, store = build_real_runner()
        lines = (DATA_DIR / "spike_many_ips.log").read_text().splitlines()
        features, records = window_from_log_lines(lines)

        baseline = store.get(features.window_start)
        result = runner.run(features, records, baseline)

        assert result.level in (RiskLevel.LOW, RiskLevel.MEDIUM), (
            f"spike spread over many IPs must stay at or below MEDIUM, "
            f"got {result.level.value} (score {result.score})"
        )
