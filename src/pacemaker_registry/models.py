"""Immutable view models, independent of SQL and HTTP."""
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from enum import StrEnum
from hashlib import sha256
from typing import Any, TYPE_CHECKING
from pacemaker_registry.rating import EventRatingConfig, PaceRatingConfig, RatingBreakdown, default_event_rating
from pacemaker_registry.times import elapsed_seconds, format_duration, format_target_time
from pacemaker_registry.times import time_difference_seconds as _time_difference_seconds

if TYPE_CHECKING:
    from pacemaker_registry.performance_stats import PerformanceStatistics
    from pacemaker_registry.registry import ScoredResult


@dataclass(frozen=True, slots=True)
class ResultScore:
    finish_rating: float
    splits_rating: float | None
    rating: float
    finish_deviation: int | None


class EventStatus(StrEnum):
    AVAILABLE = 'available'
    DRAFT = 'draft'
    PENDING_REVIEW = 'pending_review'
    HIDDEN = 'hidden'

    @property
    def label(self) -> str:
        return {
            self.AVAILABLE: 'Опубликовано',
            self.DRAFT: 'Черновик',
            self.PENDING_REVIEW: 'На модерации',
            self.HIDDEN: 'Скрыто',
        }[self]


@dataclass(frozen=True, slots=True)
class TeamRoster:
    """A confirmation covers the exact result/profile pairs displayed to the editor."""
    count: int
    version: str

    @classmethod
    def from_rows(cls, rows):
        pairs = sorted(rows)
        return cls(len({pacer for _, pacer in pairs}), sha256(str(pairs).encode()).hexdigest())

    @classmethod
    def from_results(cls, results):
        return cls.from_rows((r.id, r.pacemaker_id) for r in results)

    @property
    def enough(self):
        return self.count >= 3

    def validate(self, confirmed_team):
        if not self.enough:
            raise ValueError("Добавьте всю команду дистанции. Нужны минимум три разных пейсмейкера.")
        if not confirmed_team:
            raise ValueError("Сверьте состав команды и подтвердите, что добавили всех пейсмейкеров.")
        if confirmed_team != self.version:
            raise ValueError("Состав команды изменился. Сверьте его и подтвердите заново.")


class ResultStatus(StrEnum):
    AVAILABLE = 'available'
    HIDDEN = 'hidden'


@dataclass(frozen=True, slots=True)
class RegistryCard:
    id: int
    event_id: int
    event_name: str
    distance_km: str
    target_time: str
    chip_time: str | None
    finish_rating: float
    splits_rating: float | None
    rating: float
    splits_enabled: bool = field(default=True, kw_only=True)
    ideal_finish_time: str | None = field(default=None, kw_only=True)
    status: ResultStatus = field(default=ResultStatus.AVAILABLE, kw_only=True)
    hidden_reason: str | None = field(default=None, kw_only=True)
    event_status: EventStatus = field(default=EventStatus.AVAILABLE, kw_only=True)
    event_hidden_reason: str | None = field(default=None, kw_only=True)
    is_manual: bool = field(default=False, kw_only=True)
    time_confirmed: bool = field(default=True, kw_only=True)
    is_dnf: bool = field(default=False, kw_only=True)
    report_preview: str | None = field(default=None, kw_only=True)

    @property
    def visibility_status(self) -> EventStatus:
        return EventStatus.HIDDEN if self.status == ResultStatus.HIDDEN else self.event_status

    @property
    def visibility_reason(self) -> str:
        return '\n'.join(reason for reason in (
            f'Соревнование · {self.event_hidden_reason}' if self.event_hidden_reason else '',
            f'Выступление · {self.hidden_reason}' if self.hidden_reason else '',
        ) if reason)

    @property
    def target_time_display(self) -> str:
        return format_target_time(self.target_time)

    @property
    def chip_time_display(self) -> str:
        return format_duration(elapsed_seconds(self.chip_time)) if self.chip_time is not None else '—'

    @property
    def time_deviation(self) -> int | None:
        return _time_difference_seconds(self.target_time, self.chip_time) if self.chip_time is not None else None

    @property
    def ideal_finish_deviation(self) -> int | None:
        return (_time_difference_seconds(self.ideal_finish_time or self.target_time, self.chip_time)
                if self.chip_time is not None else None)

    @property
    def finish_difference_display(self) -> str:
        difference = self.time_deviation
        if difference is None:
            return '—'
        sign = "+" if difference > 0 else "−" if difference < 0 else ""
        return f"{sign}{abs(difference)} с"


@dataclass(frozen=True, slots=True)
class RegistryResult(RegistryCard):
    """Full information loaded only for an individual performance page."""
    target_pace: str
    actual_pace: str
    time_difference: str
    checkpoints: tuple[dict[str, str], ...]
    finish_deviation: int | None = 0
    pace_markers: tuple[dict[str, Any], ...] = ()
    time_source: str | None = None


@dataclass(frozen=True, slots=True)
class RegistryPacemaker:
    id: int
    full_name: str
    initials: str
    rating: float
    results: tuple["RegistryCard | ScoredResult", ...]
    total_result_count: int = 0
    avatar_key: str | None = None
    rank: int | None = None
    achievements: tuple[str, ...] = ()
    breakdown: RatingBreakdown | None = None

    @property
    def performance_count(self) -> int:
        return self.total_result_count or len(self.results)

    @property
    def mean_finish_deviation(self) -> float:
        deviations = [abs(deviation) for result in self.results if (deviation := result.ideal_finish_deviation) is not None]
        return sum(deviations) / len(deviations) if deviations else float("inf")


@dataclass(frozen=True, slots=True)
class PacemakerProfile:
    id: int
    last_name: str
    first_name: str
    about: str | None = None
    avatar_key: str | None = None
    contacts: tuple[dict[str, str], ...] = ()
    achievements: tuple[str, ...] = ()
    version: int = 0
    results: tuple[RegistryCard, ...] = ()
    login: str | None = None
    city: str | None = None
    club: str | None = None
    personal_records: dict | None = None
    rating: float | None = None
    rank: int | None = None
    donation_url: str | None = None
    preferred_distances: tuple[str, ...] = ()
    is_linked: bool = False
    statistics: 'PerformanceStatistics | None' = None
    registry_hidden: bool = False
    city_id: int | None = None
    breakdown: RatingBreakdown | None = None

    @property
    def public_path(self) -> str:
        return f'/p/{self.login}' if self.login else f'/pacemakers/{self.id}'

    @property
    def full_name(self) -> str:
        return f'{self.last_name} {self.first_name}'

    @property
    def initials(self) -> str:
        return self.last_name[0] + self.first_name[0]


@dataclass(frozen=True, slots=True)
class RegistryEvent:
    id: int
    name: str
    target_time_type: str | None = None
    rating_config: EventRatingConfig | None = None
    pace_rating_config: PaceRatingConfig | None = None
    captain_account_id: int | None = None
    splits_enabled: bool = True
    result_count: int = 0
    team_rating: float | None = None
    participant_count: int = 0
    status: EventStatus = EventStatus.AVAILABLE
    source_event_id: str = ''
    held_on: date | None = None
    added_on: date | None = None
    city: str | None = None
    is_outdated: bool = False
    distance_km: Decimal | None = None
    hidden_reason: str | None = None
    organizer_id: int | None = None
    organizer_name: str | None = None
    reports_enabled: bool = True

    @property
    def event_date(self) -> date | None:
        return self.held_on or self.added_on

    @property
    def is_draft(self) -> bool:
        return self.status == EventStatus.DRAFT

    @property
    def is_public(self) -> bool:
        return self.status == EventStatus.AVAILABLE

    @property
    def status_label(self) -> str:
        return self.status.label

    @property
    def formula(self) -> EventRatingConfig:
        return self.rating_config or default_event_rating(self.target_time_type)

    @property
    def pace_formula(self) -> PaceRatingConfig:
        return self.pace_rating_config or PaceRatingConfig()


@dataclass(frozen=True, slots=True)
class Registry:
    pacemakers: tuple[RegistryPacemaker, ...]
    event_count: int
    result_count: int
    events: tuple[RegistryEvent, ...] = ()
    selected_event_id: int | None = None
    min_events: int = 1
    distances: tuple[str, ...] = ()
    selected_distance: str | None = None
    search: str = ""
    pacemaker_count: int = 0
    page: int = 1
    page_count: int = 1
    cities: tuple[tuple[int, str], ...] = ()
    selected_city_id: int | None = None


@dataclass(frozen=True, slots=True)
class ResultDetails:
    athlete_name: str
    source_url: str
    event: RegistryEvent
    result: RegistryResult
    pacemaker_id: int
    pacemaker_registry_hidden: bool = False
    report_text: str | None = None
