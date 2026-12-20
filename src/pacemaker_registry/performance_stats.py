"""Profile statistics calculated from the registry's scored performances."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal
from math import ceil
from statistics import mean, median

from pacemaker_registry.registry import ScoredResult
from pacemaker_registry.times import elapsed_seconds, format_distance, target_seconds

RECENT_LIMIT = 10
PACE_BAND_SECONDS = 30


def outside_tolerance(result: ScoredResult) -> float:
    deviation = result.time_deviation
    bounds = result.event.formula
    return deviation - min(max(deviation, bounds.left_good), bounds.right_good)


def finish_zone(result: ScoredResult) -> str:
    deviation = result.time_deviation
    bounds = result.event.formula
    if deviation < bounds.left_good:
        return 'early-bad' if deviation < bounds.left_bad else 'early-good'
    if deviation > bounds.right_good:
        return 'late-bad' if deviation > bounds.right_bad else 'late-good'
    return 'within'


@dataclass(frozen=True, slots=True)
class FinishStatistics:
    count: int
    early_bad: int
    early_good: int
    within: int
    late_good: int
    late_bad: int
    average_absolute: float
    median_absolute: float
    average_signed: float
    average_excess: float | None
    closest: ScoredResult


def _finish_statistics(results: list[ScoredResult]) -> FinishStatistics:
    deviations = [result.time_deviation for result in results]
    absolute = list(map(abs, deviations))
    excesses = [abs(excess) for result in results if (excess := outside_tolerance(result))]
    zones = Counter(map(finish_zone, results))
    return FinishStatistics(
        count=len(results), early_bad=zones['early-bad'], early_good=zones['early-good'],
        within=zones['within'], late_good=zones['late-good'], late_bad=zones['late-bad'],
        average_absolute=mean(absolute), median_absolute=median(absolute), average_signed=mean(deviations),
        average_excess=mean(excesses) if excesses else None,
        closest=min(results, key=lambda result: abs(result.time_deviation)),
    )


@dataclass(frozen=True, slots=True)
class PaceStatistics:
    count: int
    average_score: float
    average_error: float
    within_share: float


def _pace_statistics(results: list[ScoredResult]) -> PaceStatistics | None:
    rated = [result for result in results if result.score.splits_rating is not None]
    covered = within = weighted_error = 0.0
    for result in rated:
        tolerance = result.event.pace_formula.tolerance
        for _, distance, deviation, _ in result.segments:
            length = float(distance)
            covered += length
            weighted_error += abs(deviation) * length
            if abs(deviation) <= tolerance:
                within += length
    if not covered:
        return None
    return PaceStatistics(len(rated), mean(result.score.splits_rating for result in rated),
                          weighted_error / covered, within / covered)


@dataclass(frozen=True, slots=True)
class ExperienceGroup:
    name: str
    count: int
    within: int
    median_absolute: float


def _experience_groups(groups, label) -> tuple[ExperienceGroup, ...]:
    return tuple(
        ExperienceGroup(label(key), len(results),
                        sum(outside_tolerance(result) == 0 for result in results),
                        median(abs(result.time_deviation) for result in results))
        for key, results in sorted(groups.items())
    )


def _pace_band(result: ScoredResult) -> int:
    pace = result.target_seconds / result.distance
    return int(pace // PACE_BAND_SECONDS) * PACE_BAND_SECONDS


def _pace_band_label(start: int) -> str:
    end = start + PACE_BAND_SECONDS - 1
    return f"{start // 60}:{start % 60:02d}–{end // 60}:{end % 60:02d} /км"


def recent_performances(results: list[ScoredResult]) -> list[ScoredResult]:
    dated = sorted((result for result in results if result.event.held_on is not None),
                   key=lambda result: (result.event.held_on, result.id))
    return dated[-RECENT_LIMIT:]


@dataclass(frozen=True, slots=True)
class RecentFinish:
    result: ScoredResult
    zone: str
    event_median: float
    event_count: int


def _recent_finishes(recent: list[ScoredResult], event_finishes) -> tuple[RecentFinish, ...]:
    deviations = defaultdict(list)
    for event_id, flag, chip in event_finishes:
        deviations[event_id].append(elapsed_seconds(chip) - target_seconds(flag))
    points = []
    for result in recent:
        group = deviations[result.event.id]
        points.append(RecentFinish(result, finish_zone(result), median(group), len(group)))
    return tuple(points)


@dataclass(frozen=True, slots=True)
class PerformanceStatistics:
    finish: FinishStatistics
    year: int
    year_count: int
    average_finish_score: float
    average_total_score: float
    pace: PaceStatistics | None
    distance: Decimal
    duration: int
    distances: tuple[ExperienceGroup, ...]
    paces: tuple[ExperienceGroup, ...]
    cities: tuple[tuple[str, int], ...]
    organizers: tuple[tuple[str, int], ...]
    recent: tuple[RecentFinish, ...]
    recent_finish: FinishStatistics | None
    chart_bound: int


def _start_counts(values) -> tuple[tuple[str, int], ...]:
    counts = Counter(value for value in values if value)
    return tuple(sorted(counts.items(), key=lambda pair: (-pair[1], pair[0].casefold())))


def performance_statistics(results: list[ScoredResult], recent: list[ScoredResult], event_finishes,
                           year: int) -> PerformanceStatistics:
    distances = defaultdict(list)
    paces = defaultdict(list)
    for result in results:
        distances[result.distance].append(result)
        paces[_pace_band(result)].append(result)
    points = _recent_finishes(recent, event_finishes)
    largest_deviation = max((max(abs(point.result.time_deviation), abs(point.event_median))
                             for point in points), default=0)
    return PerformanceStatistics(
        finish=_finish_statistics(results), year=year,
        year_count=sum(result.event.held_on is not None and result.event.held_on.year == year for result in results),
        average_finish_score=mean(result.score.finish_rating for result in results),
        average_total_score=mean(result.rating for result in results), pace=_pace_statistics(results),
        distance=sum(result.distance for result in results), duration=sum(result.chip_seconds for result in results),
        distances=_experience_groups(distances, lambda distance: f"{format_distance(distance)} км"),
        paces=_experience_groups(paces, _pace_band_label),
        cities=_start_counts(result.event.city for result in results),
        organizers=_start_counts(result.event.organizer_name for result in results),
        recent=points, recent_finish=_finish_statistics(recent) if recent else None,
        chart_bound=max(5, ceil(largest_deviation / 5) * 5),
    )
