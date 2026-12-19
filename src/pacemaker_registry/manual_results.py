"""Administrator entry for results that cannot be imported from a protocol."""
from datetime import date
from decimal import Decimal
import json
import re
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from psycopg import Error as PsycopgError
from starlette.concurrency import run_in_threadpool

from pacemaker_registry import auth, db
from pacemaker_registry.imports import Checkpoint, ManualResult, ResultImportError
from pacemaker_registry.names import name_key
from pacemaker_registry.times import (
    elapsed_seconds, format_distance, format_elapsed_time, format_pace, normalize_target_time, parse_distance,
)


MAX_CHECKPOINTS = 50
FIELDS = ('event_id', 'event_name', 'held_on', 'city', 'distance_km', 'pacemaker_id',
          'athlete_name', 'chip_time', 'target_time', 'time_source', 'time_confirmed')


def _require_admin(account):
    if not account.is_admin:
        raise HTTPException(403, 'Результаты вручную может добавить только администратор.')


def _positive_id(value):
    if value in ('0', ''):
        return None
    if not re.fullmatch(r'[1-9][0-9]{0,18}', value) or int(value) >= 2**63:
        raise ValueError('Выберите соревнование и пейсмейкера заново.')
    return int(value)


def _text(value, label, maximum, *, required=True):
    value = ' '.join(value.split())
    if (required and not value) or len(value) > maximum or '\0' in value:
        raise ValueError(f'Проверьте поле «{label}».')
    return value


def _elapsed(value, label):
    if re.fullmatch(r'(?:[0-9]{1,2}:)?[0-5]?[0-9]:[0-5][0-9]', value):
        seconds = elapsed_seconds(value)
        if seconds > 0:
            return seconds
    raise ValueError(f'Укажите «{label}» в формате ММ:СС или ЧЧ:ММ:СС.')


def _distance(value):
    if not re.fullmatch(r'[0-9]{1,5}(?:[.,][0-9]{1,3})?', value) or not parse_distance(value):
        raise ValueError('Укажите расстояние в километрах, например 21,097.')
    return parse_distance(value)


def _checkpoint(previous_distance, previous_time, distance, time):
    return Checkpoint(format_distance(distance), format_distance(distance - previous_distance),
                      format_elapsed_time(time), format_pace(time - previous_time, distance - previous_distance))


def _checkpoints(rows, distance, finish):
    previous_distance = Decimal(0)
    previous_time = 0
    points = []
    for distance_text, time_text in rows:
        if not distance_text and not time_text:
            continue
        point_distance = _distance(distance_text)
        point_time = _elapsed(time_text, 'Время на отсечке')
        if not (previous_distance < point_distance < distance and previous_time < point_time < finish):
            raise ValueError('Расстояние и время на отсечках должны возрастать и быть меньше финишных.')
        points.append(_checkpoint(previous_distance, previous_time, point_distance, point_time))
        previous_distance, previous_time = point_distance, point_time
    if points:
        points.append(_checkpoint(previous_distance, previous_time, distance, finish))
    return tuple(points)


def _parse_result(values, rows, pacemakers, events):
    event_id = _positive_id(values['event_id'])
    event = next((event for event in events if event.id == event_id), None)
    if event_id and event is None:
        raise ValueError('Выберите опубликованное соревнование или доступный черновик.')
    distance = event.distance_km if event and event.distance_km is not None else _distance(values['distance_km'])
    if event:
        event_name, event_source, held_on, city = event.name, event.source_event_id, event.held_on, event.city
    else:
        event_name = _text(values['event_name'], 'Название соревнования', 200)
        city = _text(values['city'], 'Город', 120, required=False) or None
        try:
            held_on = date.fromisoformat(values['held_on'])
        except ValueError:
            raise ValueError('Укажите дату соревнования.') from None
        event_source = 'manual:' + json.dumps([name_key(event_name), held_on.isoformat(), name_key(city or '')],
                                             ensure_ascii=False, separators=(',', ':'))
    pacemaker_id = _positive_id(values['pacemaker_id'])
    full_name = _text(values['athlete_name'], 'Фамилия и имя', 160, required=not pacemaker_id)
    if pacemaker_id:
        full_name = next((f'{last} {first}' for id, last, first in pacemakers if id == pacemaker_id), '')
        if not full_name:
            raise ValueError('Пейсмейкер не найден. Выберите профиль заново.')
    else:
        matches = [id for id, last, first in pacemakers if name_key(f'{last} {first}') == name_key(full_name)]
        if len(matches) > 1:
            raise ValueError('Найдено несколько совпадений. Выберите профиль из списка.')
        if matches:
            pacemaker_id = matches[0]
        if len(full_name.split()) < 2:
            raise ValueError('Укажите фамилию и имя пейсмейкера.')
    finish = _elapsed(values['chip_time'], 'Время финиша')
    target_time = normalize_target_time(values['target_time'], minutes_seconds=True)
    source = _text(values['time_source'], 'Источник времени', 1000)
    return event, ManualResult(
        full_name, event_source, str(uuid4()), event_name, format_distance(distance), format_elapsed_time(finish),
        target_time, format_pace(finish, distance) + ' /км', _checkpoints(rows, distance, finish), '',
        held_on, city, pacemaker_id=pacemaker_id, time_source=source, time_confirmed=values['time_confirmed'] == 'true',
    )


def create_manual_results_router(templates):
    router = APIRouter()

    def page(request, values, rows=(), *, result=None, event=None, choices=None, error=None, status_code=200):
        if choices is None:
            choices = db.manual_result_choices()
        return templates.TemplateResponse(request=request, name='manual_result.html', status_code=status_code,
            context={'values': values, 'rows': rows, 'pacemakers': choices[0], 'events': choices[1], 'cities': choices[2],
                     'result': result, 'event': event, 'error': error, 'max_checkpoints': MAX_CHECKPOINTS,
                     'manual_entry': True})

    @router.get('/add/manual')
    def manual_form(request: Request, event_id: Annotated[int, Query(ge=0, lt=2**63)] = 0):
        _require_admin(auth.require_account(request))
        try:
            return page(request, {'event_id': str(event_id), 'pacemaker_id': '0'})
        except (PsycopgError, RuntimeError) as error:
            raise HTTPException(503, 'Не удалось загрузить форму добавления.') from error

    @router.post('/add/manual')
    async def manual_result(request: Request):
        account = auth.require_write(request)
        _require_admin(account)
        content_length = request.headers.get('content-length', '0')
        if not content_length.isdecimal():
            raise HTTPException(400, 'Некорректный размер формы.')
        if int(content_length) > 32_000:
            raise HTTPException(413, 'Слишком большой объём данных.')
        async with request.form(max_files=0, max_fields=2 * MAX_CHECKPOINTS + len(FIELDS) + 1) as form:
            values = {key: str(form.get(key, '')).strip() for key in FIELDS}
            intent = form.get('intent')
            distances = form.getlist('split_distance')
            times = form.getlist('split_time')
        if len(distances) != len(times) or len(distances) > MAX_CHECKPOINTS:
            raise HTTPException(422, 'Проверьте список контрольных точек.')
        rows = [(str(distance).strip(), str(time).strip()) for distance, time in zip(distances, times)]
        try:
            choices = await run_in_threadpool(db.manual_result_choices)
        except (PsycopgError, RuntimeError) as error:
            raise HTTPException(503, 'Не удалось загрузить форму добавления.') from error
        try:
            event, result = _parse_result(values, rows, choices[0], choices[1])
            if intent == 'preview':
                return page(request, values, rows, result=result, event=event, choices=choices)
            if intent != 'save':
                raise ValueError('Выберите действие.')
            saved = await run_in_threadpool(db.save_race_result, result, result.target_time, account,
                                            event_id=event.id if event else None)
        except (ValueError, ResultImportError) as error:
            return page(request, values, rows, error=str(error), choices=choices, status_code=422)
        except PermissionError as error:
            raise HTTPException(403, str(error)) from error
        except (PsycopgError, RuntimeError) as error:
            raise HTTPException(503, 'Не удалось сохранить результат. Попробуйте ещё раз.') from error
        notice = 'added' if saved.created else 'duplicate'
        anchor = '#team' if saved.event.is_draft and event is not None else ''
        return RedirectResponse(f'/events/{saved.event.id}?notice={notice}{anchor}', status_code=303)

    return router
