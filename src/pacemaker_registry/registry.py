"""Registry assembly and scoring; no database or network operations."""
from dataclasses import asdict, dataclass
from decimal import Decimal
from math import isfinite
from pacemaker_registry.models import RegistryCard, RegistryResult, RegistryPacemaker, RegistryEvent, ResultScore, ResultStatus
from pacemaker_registry.rating import (
    PaceRatingConfig, calculate_rating_for_difference, calculate_split_rating,
)
from pacemaker_registry.times import (
    target_seconds as _target_time_seconds,
    elapsed_seconds, pace_seconds, format_pace, parse_distance, format_distance,
)

FINISH_RATING_WEIGHT = 0.6
SPLITS_RATING_WEIGHT = 0.4
MIN_SPLITS_COVERAGE = Decimal("0.8")


@dataclass(slots=True)
class ScoredResult:
    id: int
    event: RegistryEvent
    distance: Decimal
    target_time: str
    chip_time: str | None
    score: ResultScore
    target_seconds: int
    chip_seconds: int | None
    pacemaker_id: int = 0
    last_name: str = ""
    first_name: str = ""
    avatar_key: str | None = None
    total_result_count: int = 0
    actual_pace: str | None = None
    source_url: str = ""
    checkpoints: tuple = ()
    segments: tuple = ()
    ideal_finish_time: str | None = None
    status: ResultStatus = ResultStatus.AVAILABLE
    hidden_reason: str | None = None
    is_manual: bool = False
    time_source: str | None = None
    time_confirmed: bool = True
    pacemaker_registry_hidden: bool = False
    is_dnf: bool = False
    report_preview: str | None = None
    report_text: str | None = None

    @property
    def is_public(self) -> bool:
        return self.event.is_public and self.status == ResultStatus.AVAILABLE

    @property
    def rating(self) -> float:
        return self.score.rating

    @property
    def time_deviation(self) -> int | None:
        return self.score.finish_deviation

    @property
    def ideal_finish_deviation(self) -> int | None:
        if self.chip_seconds is None:
            return None
        ideal = _target_time_seconds(self.ideal_finish_time) if self.ideal_finish_time else self.target_seconds
        return self.chip_seconds - ideal

    def card(self) -> RegistryCard:
        return RegistryCard(
            self.id, self.event.id, self.event.name, format_distance(self.distance),
            self.target_time, self.chip_time, self.score.finish_rating, self.score.splits_rating,
            self.rating, splits_enabled=self.event.splits_enabled, ideal_finish_time=self.ideal_finish_time,
            status=self.status, hidden_reason=self.hidden_reason, event_status=self.event.status,
            event_hidden_reason=self.event.hidden_reason,
            is_manual=self.is_manual, time_confirmed=self.time_confirmed, is_dnf=self.is_dnf,
            report_preview=self.report_preview,
        )

    def details(self) -> RegistryResult:
        return RegistryResult(
            **asdict(self.card()), target_pace=format_pace(self.target_seconds, self.distance) + " /км",
            actual_pace=self.actual_pace,
            time_difference=_format_time_difference(self.score.finish_deviation) if not self.is_dnf else '—',
            checkpoints=self.checkpoints, finish_deviation=self.score.finish_deviation,
            time_source=self.time_source,
            pace_markers=tuple({"label": str(point.get("distance_km", "?")) + " км",
                               "deviation": deviation, "score": score}
                              for point, _, deviation, score in self.segments),
        )


def score_result(result_id, event, distance, target_time, chip_time, actual_pace, checkpoints,
                 *, details=False, collect_segments=False, is_dnf=False, **metadata) -> ScoredResult:
    target = _target_time_seconds(target_time)
    if is_dnf:
        return ScoredResult(result_id, event, distance, target_time, None,
                            ResultScore(0.0, None, 0.0, None), target, None, is_dnf=True, **metadata)
    chip = elapsed_seconds(chip_time)
    segments = _rated_segments(target, distance, checkpoints, event.pace_formula) if event.splits_enabled else ()
    if details or collect_segments:
        segments = tuple(segments)
    deviation = chip - target
    finish = calculate_rating_for_difference(deviation, event.formula)
    splits = _weighted_splits_rating(distance, segments)
    score = ResultScore(finish, splits, calculate_combined_rating(finish, splits), deviation)
    return ScoredResult(result_id, event, distance, target_time, chip_time, score, target, chip,
                        actual_pace=actual_pace, checkpoints=tuple(checkpoints) if details else (),
                        segments=segments if details or collect_segments else (), **metadata)


def calculate_splits_rating(
    target_time: str,
    distance_km: Decimal,
    checkpoints: list[dict[str, str]] | tuple[dict[str, str], ...],
    config: PaceRatingConfig = PaceRatingConfig(),
) -> float | None:
    """Return a distance-weighted rating for checkpoint segment paces."""
    return _weighted_splits_rating(distance_km, _rated_segments(_target_time_seconds(target_time), distance_km, checkpoints, config))


def _weighted_splits_rating(distance_km, segments) -> float | None:
    if not distance_km.is_finite() or distance_km <= 0:
        return None

    weighted_rating = 0.0
    covered_distance = Decimal("0")
    for _, segment_distance, _, score in segments:
        weighted_rating += score * float(segment_distance)
        covered_distance += segment_distance

    if covered_distance < distance_km * MIN_SPLITS_COVERAGE:
        return None
    return weighted_rating / float(covered_distance)


def _rated_segments(target_seconds, distance_km, checkpoints, config):
    """One source for the weighted rating and exact per-segment chart markers."""
    if not distance_km.is_finite() or distance_km <= 0:
        return
    target_pace_seconds = target_seconds / float(distance_km)
    for checkpoint in checkpoints:
        try:
            segment_distance = parse_distance(checkpoint["segment_distance_km"])
            pace = pace_seconds(str(checkpoint["pace_per_km"]))
        except (KeyError, ValueError, ArithmeticError):
            continue
        if not segment_distance.is_finite() or segment_distance <= 0 or pace <= 0:
            continue
        deviation = pace - target_pace_seconds
        if isfinite(deviation):
            yield checkpoint, segment_distance, deviation, calculate_split_rating(deviation, config)


def calculate_combined_rating(
    finish_rating: float,
    splits_rating: float | None,
) -> float:
    if splits_rating is None:
        return finish_rating
    return (
        finish_rating * FINISH_RATING_WEIGHT
        + splits_rating * SPLITS_RATING_WEIGHT
    )


def _format_time_difference(seconds: int) -> str:
    if seconds == 0:
        return "ровно"
    sign = "+" if seconds > 0 else "−"
    absolute = abs(seconds)
    if absolute < 60:
        return f"{sign}{absolute} с"
    minutes, remaining_seconds = divmod(absolute, 60)
    return f"{sign}{minutes}:{remaining_seconds:02d}"


def _sort_pacemakers(pacemakers: list[RegistryPacemaker]) -> tuple[RegistryPacemaker, ...]:
    return tuple(
        sorted(
            pacemakers,
            key=lambda pacemaker: (
                -pacemaker.rating,
                -len(pacemaker.results),
                pacemaker.mean_finish_deviation,
                pacemaker.full_name.casefold(),
                pacemaker.id,
            ),
        )
    )
