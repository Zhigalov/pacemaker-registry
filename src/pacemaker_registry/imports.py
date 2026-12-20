"""Source-independent result models, import errors and flag-time guessing."""
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from pacemaker_registry.times import elapsed_seconds, parse_distance


TARGET_TIME_TYPE_ROUND = "round"
TARGET_TIME_TYPE_SUB_MINUTE = "sub_minute"


class InvalidResultUrl(ValueError):
    """The submitted URL is not a supported result URL."""


class ResultImportError(RuntimeError):
    """The source could not return a usable result."""


@dataclass(frozen=True, slots=True)
class Checkpoint:
    distance_km: str
    segment_distance_km: str
    time: str
    pace_per_km: str


@dataclass(frozen=True, slots=True)
class RaceResult:
    athlete_name: str
    source_event_id: str
    source_participant_id: str
    event_name: str
    distance_km: str
    chip_time: str | None
    target_time: str
    pace: str
    checkpoints: tuple[Checkpoint, ...]
    source_url: str
    held_on: date | None = None
    city: str | None = None
    organizer: str | None = None
    is_dnf: bool = field(default=False, kw_only=True)

    @property
    def event_distance(self) -> Decimal:
        # Match the precision of the official distance stored with the result.
        return parse_distance(self.distance_km).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)


@dataclass(frozen=True, slots=True, kw_only=True)
class ManualResult(RaceResult):
    pacemaker_id: int | None
    time_source: str
    time_confirmed: bool


def protocol_dnf(*values: object) -> bool:
    """Only explicit protocol statuses establish a withdrawal or a non-start."""
    statuses = {' '.join(value.strip().casefold().replace('ё', 'е').split())
                for value in values if isinstance(value, str)}
    if statuses & {'dns', 'did not start', 'didnotstart', 'не стартовал', 'не стартовала',
                   'не вышел на старт', 'не вышла на старт'}:
        raise ResultImportError('В протоколе отмечен невыход на старт. Он не учитывается как сход.')
    return bool(statuses & {'dnf', 'did not finish', 'didnotfinish', 'сход', 'сошел', 'сошла',
                            'сошел с дистанции', 'сошла с дистанции', 'не финишировал', 'не финишировала'})


def guess_target_time(chip_time: str, target_time_type: str | None = None) -> str:
    """Guess the flag time from the nearest common pacemaker target."""
    try:
        chip_seconds = elapsed_seconds(chip_time)
    except ValueError as error:
        raise ResultImportError("Не удалось определить время на флаге.") from error
    if chip_seconds <= 0:
        raise ResultImportError("В протоколе нет положительного финишного времени и подтверждённого схода.")
    center_minute = chip_seconds // 60
    candidate_minutes = range(max(0, center_minute - 5), center_minute + 7)
    allowed_remainders = {
        TARGET_TIME_TYPE_ROUND: (0,),
        TARGET_TIME_TYPE_SUB_MINUTE: (4,),
    }.get(target_time_type, (0, 4))
    candidates = [
        minute * 60
        for minute in candidate_minutes
        if minute % 5 in allowed_remainders
    ]
    target_seconds = min(
        candidates,
        key=lambda candidate: (
            abs(candidate - chip_seconds),
            candidate < chip_seconds,
        ),
    )
    target_minutes = target_seconds // 60
    return f"{target_minutes // 60:02d}:{target_minutes % 60:02d}"
