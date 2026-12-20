import asyncio
from datetime import date, datetime
from html import unescape
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

import httpx

from pacemaker_registry.times import format_distance
from pacemaker_registry.names import name_key
from pacemaker_registry.imports import (
    InvalidResultUrl, ResultImportError, Checkpoint, RaceResult, guess_target_time, protocol_dnf,
)


RUSSIA_RUNNING_ORIGIN = "https://results.russiarunning.com"
RESULT_STATUSES = {1: "DNF", 3: "DNS"}
SLUG_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")
ORGANIZER_NAME = re.compile(
    r"<h4>\s*Информация об организаторе\s*</h4>\s*"
    r'<div class="row">\s*<div[^>]*>\s*<label>\s*Наименование\s*</label>\s*</div>\s*'
    r"<div[^>]*>\s*<span>\s*([^<>]+?)\s*</span>",
)
ORGANIZER_ALIASES = {
    'ооо комрадс': 'ООО «Комрадс»',
    'ооо «агентство спортивного маркетинга «новый спорт»': 'Timerman',
    'ано "цопсм" "волгамэн"': 'VOLGAMAN',
    'ассоциация "петербургский спорт"': 'Ассоциация «Петербургский спорт»',
    'мау до "сш "спартак" г. перми': 'Спортивная школа «Спартак» (Пермь)',
    'ано цпсм уфимский марафон': 'АНО «Уфимский марафон»',
    'ооо "космический марафон"': 'ООО «Космический марафон»',
    'рейтинг спорт ано': 'АНО «Рейтинг Спорт»',
    'линия жизни': 'Фонд «Линия жизни»',
    '"мир бега"': 'Мир бега',
}


@dataclass(frozen=True, slots=True)
class ParticipantLink:
    event_code: str
    race_code: str
    participant_id: str
    source_url: str


def parse_participant_url(value: str) -> ParticipantLink:
    source_url = value.strip()
    parsed = urlsplit(source_url)

    if (
        parsed.scheme != "https"
        or parsed.netloc.lower() != "results.russiarunning.com"
        or parsed.query
        or parsed.fragment
    ):
        raise InvalidResultUrl(
            "Нужна HTTPS-ссылка на результат с results.russiarunning.com."
        )

    parts = parsed.path.strip("/").split("/")
    if len(parts) != 4 or parts[0] != "participant":
        raise InvalidResultUrl("Ссылка должна вести на страницу участника.")

    _, event_code, race_code, participant_id = parts
    if not SLUG_PATTERN.fullmatch(event_code) or not SLUG_PATTERN.fullmatch(race_code):
        raise InvalidResultUrl("В ссылке некорректный код мероприятия или дистанции.")

    try:
        participant_id = str(UUID(participant_id))
    except ValueError as error:
        raise InvalidResultUrl("В ссылке некорректный идентификатор участника.") from error

    return ParticipantLink(
        event_code=event_code,
        race_code=race_code,
        participant_id=participant_id,
        source_url=source_url,
    )


def parse_result_payloads(
    link: ParticipantLink,
    event: dict[str, Any],
    options: dict[str, Any],
    profile: dict[str, Any],
    *,
    organizer: str | None = None,
) -> RaceResult:
    race = next(
        (item for item in event.get("races", []) if item.get("code") == link.race_code),
        None,
    )
    if race is None:
        raise ResultImportError("Дистанция из ссылки не найдена в мероприятии.")

    results = profile.get("result", {}).get("results", [])
    if not results:
        raise ResultImportError("RussiaRunning не вернул результат участника.")
    participant = results[0]
    chip_time = participant.get("individualResult")
    pace = participant.get("pace")
    status = participant.get("status")
    if type(status) is int:
        status = RESULT_STATUSES.get(status)
    is_dnf = protocol_dnf(status, participant.get("statusName"), participant.get("resultStatus"), chip_time)

    stage_results = {
        item.get("raceStageId"): item
        for item in participant.get("stageResults", [])
        if item.get("raceStageId")
    }
    checkpoints: list[Checkpoint] = []
    finish_distance: Any = None
    previous_checkpoint_distance = Decimal("0")

    for stage in options.get("stagesInfo", []):
        distance = stage.get("distance")
        if distance is None or Decimal(str(distance)) <= 0:
            continue
        if str(stage.get("name", "")).casefold() == "финиш":
            finish_distance = distance

        stage_result = stage_results.get(stage.get("id"))
        if not stage_result:
            continue
        checkpoint_time = stage_result.get("absoluteResult") or stage_result.get(
            "individualResult"
        )
        checkpoint_pace = stage_result.get("pace")
        if is_dnf or not checkpoint_time or not checkpoint_pace:
            continue

        checkpoint_distance = Decimal(str(distance))
        segment_distance = checkpoint_distance - previous_checkpoint_distance
        checkpoints.append(
            Checkpoint(
                distance_km=format_distance(checkpoint_distance, fixed=True),
                segment_distance_km=format_distance(segment_distance, fixed=True),
                time=checkpoint_time,
                pace_per_km=_pace_value(checkpoint_pace),
            )
        )
        previous_checkpoint_distance = checkpoint_distance

    distance = finish_distance if finish_distance is not None else race.get("distance")
    if distance is None:
        raise ResultImportError("Не удалось определить дистанцию.")

    required_fields = {
        "athlete_name": participant.get("fullName"),
        "source_event_id": event.get("id"),
        "event_name": event.get("title"),
    }
    if not all(required_fields.values()):
        raise ResultImportError("В ответе RussiaRunning не хватает обязательных полей.")
    if not is_dnf and not chip_time:
        raise ResultImportError("В протоколе RussiaRunning нет финишного времени и подтверждённого схода.")
    if not is_dnf and not pace:
        raise ResultImportError("В ответе RussiaRunning нет среднего темпа.")

    place = event.get("place")
    city = place.rsplit(",", 1)[-1].strip() if isinstance(place, str) else ""
    return RaceResult(
        athlete_name=required_fields["athlete_name"],
        source_event_id=str(required_fields["source_event_id"]),
        source_participant_id=link.participant_id,
        event_name=required_fields["event_name"],
        distance_km=format_distance(distance),
        chip_time=None if is_dnf else chip_time,
        target_time='' if is_dnf else guess_target_time(chip_time),
        pace='' if is_dnf else pace,
        checkpoints=tuple(checkpoints),
        source_url=link.source_url,
        held_on=_event_date(event.get("beginDate")),
        city=city or None,
        organizer=organizer,
        is_dnf=is_dnf,
    )


def _event_date(value: object) -> date | None:
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value).date()
        except ValueError:
            pass
    return None


async def load_race_result(value: str) -> RaceResult:
    link = parse_participant_url(value)
    headers = {
        "Accept": "application/json",
        "User-Agent": "pacemaker-registry/0.1",
    }

    try:
        async with httpx.AsyncClient(
            base_url=RUSSIA_RUNNING_ORIGIN,
            headers=headers,
            timeout=httpx.Timeout(10.0),
            follow_redirects=False,
        ) as client:
            event_response = await client.post(
                "/api/events/get",
                json={"eventCode": link.event_code, "language": "ru"},
            )
            event_response.raise_for_status()
            event = event_response.json()

            race = next(
                (
                    item
                    for item in event.get("races", [])
                    if item.get("code") == link.race_code
                ),
                None,
            )
            if race is None or not race.get("id") or not event.get("id"):
                raise ResultImportError("Мероприятие или дистанция не найдены.")

            options_response, profile_response, organizer = await asyncio.gather(
                client.get(
                    "/api/results/options/get",
                    params={"RaceId": race["id"], "Language": "ru"},
                ),
                client.post(
                    "/api/results/individual/profile",
                    json={
                        "participantId": link.participant_id,
                        "eventId": event["id"],
                        "language": "ru",
                    },
                ),
                _load_organizer(client, link.event_code),
            )
            options_response.raise_for_status()
            profile_response.raise_for_status()
            options = options_response.json()
            profile = profile_response.json()
    except ResultImportError:
        raise
    except (httpx.HTTPError, ValueError, TypeError) as error:
        raise ResultImportError(
            "Не удалось получить данные от RussiaRunning. Попробуйте ещё раз."
        ) from error

    return parse_result_payloads(link, event, options, profile, organizer=organizer)


async def _load_organizer(client: httpx.AsyncClient, event_code: str) -> str | None:
    # The results API has no organizer field. The registration page lists the legal organizer.
    try:
        response = await client.get(f"https://events.run-rus.com/event/{event_code}", timeout=2.0)
        if response.is_success and (match := ORGANIZER_NAME.search(response.text)):
            name = ' '.join(unescape(match[1]).split())
            if name and len(name) <= 120 and '\0' not in name:
                return ORGANIZER_ALIASES.get(name_key(name), name)
    except httpx.HTTPError:
        pass
    return None


def _pace_value(value: str) -> str:
    return value.split()[0]
