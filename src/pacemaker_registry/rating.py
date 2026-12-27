"""Event scoring and annual pacemaker ranking."""

from dataclasses import asdict, dataclass
from decimal import Decimal
from math import exp, fsum, isfinite
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pacemaker_registry.registry import ScoredResult


@dataclass(frozen=True, slots=True)
class PaceRatingConfig:
    tolerance: float = 5
    checkpoint: float = 10
    bad: float = 30
    checkpoint_score: float = 9
    bad_score: float = 7
    decay: float = 15
    curve: float = 1

    def __post_init__(self) -> None:
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not isfinite(v)
               for v in asdict(self).values()):
            raise ValueError("Все параметры темпа должны быть конечными числами.")
        if not 0 <= self.tolerance < self.checkpoint < self.bad <= 600:
            raise ValueError("Границы темпа: 0 ≤ допуск < опорная точка < начало экспоненты ≤ 600 с/км.")
        if not 0.1 <= self.bad_score <= self.checkpoint_score <= 10:
            raise ValueError("Баллы должны убывать: 10 ≥ опорная точка ≥ начало экспоненты ≥ 0,1.")
        if not 1 <= self.decay <= 300:
            raise ValueError("Масштаб падения темпа должен быть от 1 до 300 с/км.")
        if not 0.5 <= self.curve <= 3:
            raise ValueError("Кривизна должна быть от 0,5 до 3.")


def parse_pace_rating(values: dict) -> PaceRatingConfig:
    if not isinstance(values, dict) or set(values) != set(asdict(PaceRatingConfig())):
        raise ValueError("Передайте все семь параметров оценки темпа.")
    try:
        if any(isinstance(v, bool) for v in values.values()):
            raise ValueError("Параметры темпа должны быть числами.")
        return PaceRatingConfig(**{key: float(value) for key, value in values.items()})
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError(str(error) or "Некорректные параметры темпа.") from error


def calculate_split_rating(deviation_seconds_per_km: float, config: PaceRatingConfig = PaceRatingConfig()) -> float:
    """Symmetric pace score; default anchors preserve the original rating exactly."""
    deviation = abs(deviation_seconds_per_km)
    if deviation <= config.tolerance:
        return 10.0
    if deviation <= config.checkpoint:
        return 10 - (10 - config.checkpoint_score) * (deviation - config.tolerance) / (config.checkpoint - config.tolerance)
    if deviation <= config.bad:
        return config.checkpoint_score - (config.checkpoint_score - config.bad_score) * (deviation - config.checkpoint) / (config.bad - config.checkpoint)
    return config.bad_score * exp(-min(700, ((deviation - config.bad) / config.decay) ** config.curve))


def rating_color_style(rating: float) -> str:
    """Continuous red → amber/yellow → green UI scale, independent of scoring."""
    value = max(0, min(10, rating)) if isfinite(rating) else 0
    stops = ((0, 4), (6, 10), (7, 42), (8, 50), (9, 125), (10, 142))
    hue = stops[-1][1]
    for (start, low), (end, high) in zip(stops, stops[1:]):
        if value <= end:
            hue = low + (high - low) * (value - start) / (end - start)
            break
    # Dark text on a lightly tinted background remains legible, including yellow.
    return f"--rating-color: hsl({hue:.2f} 65% 28%); --rating-bg: hsl({hue:.2f} 70% 94%)"


@dataclass(frozen=True, slots=True)
class EventRatingConfig:
    left_bad: float = -60
    left_good: float = -15
    right_good: float = 0
    right_bad: float = 0
    left_decay: float = 30
    right_decay: float = 30
    left_curve: float = 1
    right_curve: float = 1
    left_score: float = 8
    right_score: float = 8

    def __post_init__(self) -> None:
        values = asdict(self)
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not isfinite(v)
               for v in values.values()):
            raise ValueError("Все параметры должны быть конечными числами.")
        if not (-600 <= self.left_bad <= self.left_good <= 0
                <= self.right_good <= self.right_bad <= 600):
            raise ValueError("Границы должны идти по порядку: красная слева ≤ начало допуска ≤ 0 ≤ конец допуска ≤ красная справа (от −600 до +600 с).")
        if not all(1 <= v <= 300 for v in (self.left_decay, self.right_decay)):
            raise ValueError("Масштаб экспоненты должен быть от 1 до 300 секунд.")
        if not all(0.5 <= v <= 3 for v in (self.left_curve, self.right_curve)):
            raise ValueError("Кривизна должна быть от 0,5 до 3.")
        if not all(0.1 <= v <= 10 for v in (self.left_score, self.right_score)):
            raise ValueError("Оценка на границе должна быть от 0,1 до 10 баллов.")


def default_event_rating(target_time_type: str | None) -> EventRatingConfig:
    if target_time_type == "sub_minute":
        return EventRatingConfig(left_bad=-45, left_good=-10, right_good=10, right_bad=45)
    return EventRatingConfig()


def parse_event_rating(values: dict) -> EventRatingConfig:
    keys = set(asdict(EventRatingConfig()))
    if not isinstance(values, dict) or set(values) != keys:
        raise ValueError("Передайте все десять параметров формулы.")
    try:
        if any(isinstance(v, bool) for v in values.values()):
            raise ValueError
        return EventRatingConfig(**{key: float(value) for key, value in values.items()})
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError(str(error) or "Некорректные параметры формулы.") from error


def calculate_rating_for_difference(difference: float, config: EventRatingConfig) -> float:
    if config.left_good <= difference <= config.right_good:
        return 10.0
    if difference < config.left_good:
        width = config.left_good - config.left_bad
        if difference >= config.left_bad and width > 0:
            return config.left_score + (10 - config.left_score) * (difference - config.left_bad) / width
        distance = (config.left_bad - difference) / config.left_decay
        edge_score = config.left_score if width > 0 else 10
        curve = config.left_curve
    else:
        width = config.right_bad - config.right_good
        if difference <= config.right_bad and width > 0:
            return 10 - (10 - config.right_score) * (difference - config.right_good) / width
        distance = (difference - config.right_bad) / config.right_decay
        edge_score = config.right_score if width > 0 else 10
        curve = config.right_curve
    # Prevent numerical underflow: even a very distant finish stays above zero.
    return edge_score * exp(-min(700, distance ** curve))


SUCCESS_THRESHOLD = 8
SERIOUS_MISS_THRESHOLD = 6


@dataclass(frozen=True, slots=True)
class RatingBreakdown:
    average: float
    successful: int
    max_successful: int
    longest_km: Decimal | None
    fastest_pace: Decimal | None
    has_misses: bool
    penalty_rate: float

    @property
    def quality(self) -> float:
        return self.average * 8.5

    @property
    def starts(self) -> float:
        return 10 * self.successful / self.max_successful if self.max_successful else 0

    @property
    def distance(self) -> float:
        km = self.longest_km or 0
        if km >= Decimal("42.195"):
            return 3
        if km >= 21:
            return 2
        if km >= 10:
            return 1
        return 0.5 if km >= 5 else 0

    @property
    def speed(self) -> float:
        if self.fastest_pace is None:
            return 0
        if self.fastest_pace <= 270:
            return 2
        if self.fastest_pace <= 300:
            return 1.5
        return 1 if self.fastest_pace <= 360 else 0.5

    @property
    def subtotal(self) -> float:
        return self.quality + self.starts + self.distance + self.speed

    @property
    def penalty(self) -> float:
        return self.subtotal * self.penalty_rate

    @property
    def total(self) -> float:
        return self.subtotal * (1 - self.penalty_rate)


def pacemaker_rating(results: list["ScoredResult"], *, max_successful: int) -> RatingBreakdown | None:
    """Use all ranked results for quality but only successful ones for bonuses."""
    if not results:
        return None

    successful = [r for r in results if r.rating >= SUCCESS_THRESHOLD]
    shortfalls = [max(0, SERIOUS_MISS_THRESHOLD - r.rating) for r in results]
    average = fsum(r.rating + 0.75 * gap for r, gap in zip(results, shortfalls)) / len(results)
    severities = [gap / SERIOUS_MISS_THRESHOLD for gap in shortfalls]
    severity = fsum(severities)
    repeated = severity - max(severities)
    return RatingBreakdown(
        average=average,
        successful=len(successful),
        max_successful=max_successful,
        longest_km=max((r.distance for r in successful), default=None),
        fastest_pace=min((r.target_seconds / r.distance for r in successful), default=None),
        has_misses=severity > 0,
        penalty_rate=(severity / len(results)) * (repeated / (1 + repeated)),
    )
