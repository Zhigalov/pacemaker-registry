from decimal import Decimal

import pytest
from httpx import ASGITransport, AsyncClient

from pacemaker_registry.db import (
    Registry, ResultImport,
    RegistryEvent,
    RegistryPacemaker,
)
from pacemaker_registry.models import RegistryCard
from pacemaker_registry.rating import RatingBreakdown
from pacemaker_registry.main import app, asset_url
from pacemaker_registry.imports import Checkpoint, RaceResult

pytestmark = pytest.mark.usefixtures("admin_session")


@pytest.fixture(autouse=True)
def event_lookup(monkeypatch):
    monkeypatch.setattr("pacemaker_registry.main.get_event_for_import", lambda *_: None)
    monkeypatch.setattr("pacemaker_registry.main.get_manual_import_match", lambda *_: None)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_home_page_is_rendered(monkeypatch) -> None:
    score = RatingBreakdown(9.2, 1, 1, Decimal("21.1"), Decimal("324"), False, 0)
    registry = Registry(
        pacemakers=(
            RegistryPacemaker(
                id=1,
                full_name="Жигалов Сергей",
                initials="ЖС",
                rating=score.total,
                rank=1,
                breakdown=score,
                results=(
                    RegistryCard(
                        id=1,
                        event_id=1,
                        event_name="Международный Когалымский полумарафон",
                        distance_km="21,1",
                        target_time="01:54",
                        chip_time="01:53:53",
                        finish_rating=9.533,
                        splits_rating=8.7,
                        rating=9.2,
                    ),
                ),
            ),
        ),
        event_count=1,
        result_count=1,
        events=(
            RegistryEvent(id=1, name="Международный Когалымский полумарафон"),
            RegistryEvent(id=2, name="Московский марафон"),
        ),
    )
    monkeypatch.setattr(
        "pacemaker_registry.main.load_registry",
        lambda event_id=None, min_events=1, distance_km=None, search="", page=1, *, city_id=None, linked_only=False: registry,
    )

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/")

    assert response.status_code == 200
    assert "Реестр пейсмейкеров" in response.text
    assert f'href="{asset_url("favicon.png")}"' in response.text
    assert f'href="{asset_url("apple-touch-icon.png")}"' in response.text
    assert f'href="{asset_url("styles.css")}"' in response.text
    assert f'src="{asset_url("registry-logo.svg")}"' in response.text
    assert 'class="registry-heading"' not in response.text
    assert 'Статистика отфильтрованного списка' in response.text
    toolbar = response.text.split('<details class="rating-methodology registry-toolbar">', 1)[1].split('</details>', 1)[0]
    assert '<span>Поиск и фильтры</span>' in toolbar
    assert 'Фильтры применены' not in toolbar
    assert 'class="registry-filter"' in toolbar
    assert response.text.index('class="registry-summary"') > response.text.index('class="registry-filter"')
    assert 'Результаты забегов' not in response.text
    assert 'class="visually-hidden">Пейсмейкеры</h1>' in response.text
    assert 'class="filter-hint" role="tooltip">За всю историю пейсера</span>' in response.text
    assert response.text.count('--rating-color: hsl(') == 3
    assert 'href="/add"' in response.text
    assert 'href="/results/1?event_id=0&amp;min_events=1"' in response.text
    assert "Жигалов Сергей" in response.text
    assert "Международный Когалымский полумарафон" in response.text
    assert "05:24 /км" not in response.text
    assert "05:23 /км" not in response.text
    assert 'class="result-event"' not in response.text
    assert '<strong class="annual-rank">#1</strong>' in response.text
    assert 'aria-label="Место 1. Рейтинг 91,20 из 100.' in response.text
    assert 'Выступлений:' not in response.text
    assert 'href="/about#rating-formulas"' in response.text
    assert '>Цель </span>' in response.text
    assert '>Факт </span>' in response.text
    assert '>Финиш </span>' in response.text
    assert '>Темп </span>' in response.text
    assert '<strong>01:54:00</strong>' in response.text
    assert '(−7 с)' in response.text
    card = response.text.split('class="result-summary-times"', 1)[1].split('</a>', 1)[0]
    assert '→' not in card
    assert card.count('class="result-icon"') == 4
    assert '<sup class="result-deviation"' in card
    assert '(−7 с)</sup></span></span>' in card
    assert 'class="result-time result-time--actual"' in card
    assert ">Итог<" in response.text
    assert "60% финиш + 40% темп" in response.text
    assert "По умолчанию отклонение до 5 секунд на километр не штрафуется" in response.text
    assert "После 30 секунд начинается экспонента" in response.text
    assert "Шкала темпа настраивается отдельно для каждого соревнования" in response.text
    assert "Международный Когалымский полумарафон</strong>" in response.text
    assert 'name="include_splits"' not in response.text
    assert 'Учитывать темп в рейтинге' not in response.text
    assert "−7 с" in response.text
    assert "Как считается рейтинг" in response.text
    assert "Автопилот" not in response.text
    assert "Конструктор" not in response.text
    assert 'href="/events"' in response.text
    assert 'class="event-directory"' not in response.text
    assert "Детали результата" not in response.text
    assert 'result-popover' not in response.text
    assert 'data-tooltip-id' not in response.text
    assert 'result-details-' not in response.text
    assert "Здесь появится список выступлений" not in response.text
    assert "Все соревнования" in response.text
    assert "Московский марафон" in response.text
    assert '<option value="0" selected>' in response.text
    assert 'name="rating_mode"' not in response.text
    assert '<noscript><button class="button registry-filter-submit"' in response.text


@pytest.mark.parametrize('target,chip,expected_target,expected_chip,delta', [
    ('00:54', '54:53', '00:54:00', '00:54:53', '+53 с'),
    ('00:40', '39:39.1', '00:40:00', '00:39:39', '−21 с'),
    ('00:44', '00:44:00', '00:44:00', '00:44:00', '0 с'),
    ('1:05', '65:07', '01:05:00', '01:05:07', '+7 с'),
    ('03:59', '03:58:48', '03:59:00', '03:58:48', '−12 с'),
    ('03:59', '04:01:01', '03:59:00', '04:01:01', '+121 с'),
])
def test_card_time_formatting(target, chip, expected_target, expected_chip, delta):
    result = RegistryCard(1, 1, 'Старт', '10', target, chip, 10, None, 10)
    assert result.target_time_display == expected_target
    assert result.chip_time_display == expected_chip
    assert result.finish_difference_display == delta
    assert result.target_time == target and result.chip_time == chip


@pytest.mark.anyio
async def test_card_distinguishes_missing_pace_from_zero(monkeypatch):
    from dataclasses import replace
    missing = RegistryCard(1, 1, 'Старт', '10', '00:54', '54:53', 10, None, 10)
    zero = replace(missing, id=2, splits_rating=0.0)
    registry = Registry((RegistryPacemaker(1, 'Тестовый пейсер', 'ТП', 10, (missing, zero)),), 1, 2)
    monkeypatch.setattr('pacemaker_registry.main.load_registry', lambda *args, **kwargs: registry)
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        response = await client.get('/')
    assert response.status_code == 200
    assert response.text.count('result-score--missing') == 1
    assert 'Недостаточно данных по отсечкам — это не нулевая оценка' in response.text
    assert '<strong>—</strong>' in response.text
    assert '<strong>0,0</strong>' in response.text
    assert '--rating-color: hsl(4.00 65% 28%)' in response.text


@pytest.mark.anyio
async def test_home_filters_ignore_legacy_include_splits(monkeypatch) -> None:
    requested = []
    def fake_load_registry(event_id=None, min_events=1, distance_km=None, search="", page=1, *, city_id=None, linked_only=False):
        requested.append(event_id)
        return Registry((), 1, 0, events=(RegistryEvent(2, "Марафон"),),
                        selected_event_id=event_id)
    monkeypatch.setattr("pacemaker_registry.main.load_registry", fake_load_registry)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/?event_id=2&include_splits=false")
        await client.get("/?event_id=1")
        await client.get("/?event_id=0")
        await client.get("/?include_splits=false&include_splits=true")
        # Old shared links no longer select a different formula.
        await client.get("/?rating_mode=custom&custom_points=1,1,1,1,1,1,1")
    assert response.status_code == 200
    assert requested == [2, 1, None, None, None]
    assert 'href="/events/2"' in response.text
    assert 'href="/?event_id=0&amp;min_events=1"' in response.text


@pytest.mark.anyio
async def test_add_form_renders_parsed_result(monkeypatch) -> None:
    async def fake_load_race_result(value: str) -> RaceResult:
        return RaceResult(
            athlete_name="Жигалов Сергей",
            source_event_id="490b438c-8b18-4162-8382-4f1b480960cd",
            source_participant_id="827f5fcd-eaaf-41c0-93d2-ed4fd58de206",
            event_name="Международный Когалымский полумарафон",
            distance_km="21,1",
            chip_time="01:53:53",
            target_time="01:54",
            pace="05:23 /км",
            checkpoints=(
                Checkpoint(
                    distance_km="5,00",
                    segment_distance_km="5,00",
                    time="27:29",
                    pace_per_km="05:25",
                ),
            ),
            source_url=value,
        )

    monkeypatch.setattr(
        "pacemaker_registry.main.load_race_result", fake_load_race_result
    )

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/add",
            data={
                "result_url": "https://results.russiarunning.com/participant/event/race/827f5fcd-eaaf-41c0-93d2-ed4fd58de206"
            },
        )

    assert response.status_code == 200
    assert f'href="{asset_url("favicon.png")}"' in response.text
    assert f'href="{asset_url("apple-touch-icon.png")}"' in response.text
    assert "Жигалов Сергей" in response.text
    assert "01:53:53" in response.text
    assert 'value="01:54:00"' in response.text
    assert "27:29" in response.text
    assert "Отрезок" in response.text
    assert "Проверьте полученные данные" in response.text
    assert "При необходимости скорректируйте время на флаге." in response.text
    assert "Убедитесь, что имя, время" not in response.text
    assert "Контрольные точки" in response.text
    assert "Добавить в черновик" in response.text
    assert "Ожидаемый темп" in response.text
    assert 'data-distance="21,1"' in response.text
    assert f'src="{asset_url("add.js")}"' in response.text
    assert "пока ничего не сохраняется" not in response.text
    assert response.text.index("Добавить в черновик") < response.text.index(
        "Контрольные точки"
    )


@pytest.mark.anyio
async def test_add_form_parses_result_url_from_query_without_saving(monkeypatch) -> None:
    result_url = (
        "https://results.russiarunning.com/participant/"
        "kazanmarathon2026/21km/edf120ca-d0dd-408e-94d2-52bb06f4f101"
    )
    loaded_urls: list[str] = []

    async def fake_load_race_result(value: str) -> RaceResult:
        loaded_urls.append(value)
        return RaceResult(
            athlete_name="Андреев Артем",
            source_event_id="21ca4584-8f8b-47df-85ee-4fbcef005074",
            source_participant_id="edf120ca-d0dd-408e-94d2-52bb06f4f101",
            event_name="СберПрайм Казанский марафон 2026",
            distance_km="21,1",
            chip_time="01:19:53",
            target_time="01:20",
            pace="03:47 /км",
            checkpoints=(),
            source_url=value,
        )

    def fail_if_saved(*_: object) -> bool:
        raise AssertionError("GET /add must not save a result")

    monkeypatch.setattr(
        "pacemaker_registry.main.load_race_result", fake_load_race_result
    )
    monkeypatch.setattr(
        "pacemaker_registry.main.save_race_result", fail_if_saved
    )
    monkeypatch.setattr(
        "pacemaker_registry.main.get_event_for_import", lambda *_: None
    )

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/add", params={"result_url": result_url})

    assert response.status_code == 200
    assert loaded_urls == [result_url]
    assert "Андреев Артем" in response.text
    assert "01:19:53" in response.text
    assert 'value="01:20:00"' in response.text
    assert "Проверьте полученные данные" in response.text
    assert "Добавить в черновик" in response.text


@pytest.mark.anyio
async def test_add_form_uses_saved_event_target_time_type(monkeypatch) -> None:
    async def fake_load_race_result(value: str) -> RaceResult:
        return RaceResult(
            athlete_name="Пейсер Второй",
            source_event_id="event-id",
            source_participant_id="827f5fcd-eaaf-41c0-93d2-ed4fd58de206",
            event_name="Забег с ровными флагами",
            distance_km="21,1",
            chip_time="01:04:20",
            target_time="01:04",
            pace="03:03 /км",
            checkpoints=(),
            source_url=value,
        )

    monkeypatch.setattr(
        "pacemaker_registry.main.load_race_result", fake_load_race_result
    )
    monkeypatch.setattr(
        "pacemaker_registry.main.get_event_for_import", lambda *_: RegistryEvent(3, "Забег", target_time_type="round", captain_account_id=1)
    )

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get(
            "/add",
            params={
                "result_url": (
                    "https://results.russiarunning.com/participant/"
                    "event/race/827f5fcd-eaaf-41c0-93d2-ed4fd58de206"
                )
            },
        )

    assert response.status_code == 200
    assert 'value="01:05:00"' in response.text
    assert 'value="01:04:00"' not in response.text


@pytest.mark.anyio
@pytest.mark.parametrize('submitted, format_fields, expected', [
    ('01:55', {}, '01:55'),
    ('22:30', {'target_time_format': 'duration'}, '00:22:30'),
    ('27:30', {'target_time_format': 'duration'}, '00:27:30'),
    ('36:15', {'target_time_format': 'duration'}, '00:36:15'),
    ('1:12:30', {'target_time_format': 'duration'}, '01:12:30'),
])
async def test_result_can_be_saved_after_review(monkeypatch, submitted, format_fields, expected) -> None:
    result = RaceResult(
        athlete_name="Жигалов Сергей",
        source_event_id="490b438c-8b18-4162-8382-4f1b480960cd",
        source_participant_id="827f5fcd-eaaf-41c0-93d2-ed4fd58de206",
        event_name="Международный Когалымский полумарафон",
        distance_km="21,1",
        chip_time="01:53:53",
        target_time="01:54",
        pace="05:23 /км",
        checkpoints=(
            Checkpoint(
                distance_km="5,00",
                segment_distance_km="5,00",
                time="27:29",
                pace_per_km="05:25",
            ),
        ),
        source_url=(
            "https://results.russiarunning.com/participant/event/race/"
            "827f5fcd-eaaf-41c0-93d2-ed4fd58de206"
        ),
    )

    async def fake_load_race_result(_: str) -> RaceResult:
        return result

    saved: list[str] = []

    def fake_save_race_result(_: RaceResult, target_time: str, account, *, event_id):
        saved.append(target_time)
        return ResultImport(RegistryEvent(5, "Забег"), True)

    monkeypatch.setattr(
        "pacemaker_registry.main.load_race_result", fake_load_race_result
    )
    monkeypatch.setattr(
        "pacemaker_registry.main.save_race_result", fake_save_race_result
    )

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/results",
            data={"result_url": result.source_url, "target_time": submitted, **format_fields},
        )

    assert response.status_code == 303
    assert saved == [expected]
    assert response.headers["location"] == "/events/5?notice=added"


@pytest.mark.anyio
async def test_duplicate_result_is_not_added(monkeypatch) -> None:
    result = RaceResult(
        athlete_name="Жигалов Сергей",
        source_event_id="event-id",
        source_participant_id="827f5fcd-eaaf-41c0-93d2-ed4fd58de206",
        event_name="Забег",
        distance_km="5",
        chip_time="00:29:53",
        target_time="00:30",
        pace="05:59 /км",
        checkpoints=(),
        source_url=(
            "https://results.russiarunning.com/participant/event/race/"
            "827f5fcd-eaaf-41c0-93d2-ed4fd58de206"
        ),
    )

    async def fake_load_race_result(_: str) -> RaceResult:
        return result

    monkeypatch.setattr(
        "pacemaker_registry.main.load_race_result", fake_load_race_result
    )
    monkeypatch.setattr(
        "pacemaker_registry.main.save_race_result", lambda *_, **__: ResultImport(RegistryEvent(5, "Забег"), False)
    )

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/results",
            data={"result_url": result.source_url, "target_time": "00:30"},
        )

    assert response.status_code == 303
    assert response.headers["location"] == "/events/5?notice=duplicate"


@pytest.mark.anyio
async def test_liveness_endpoint() -> None:
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.anyio
async def test_readiness_reports_database_failure(monkeypatch) -> None:
    def unavailable_database() -> None:
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(
        "pacemaker_registry.main.check_database", unavailable_database
    )

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/ready")

    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}


@pytest.mark.anyio
async def test_distance_selection_switching_combination_and_validation(monkeypatch):
    from decimal import Decimal
    requested = []
    def load(event_id=None, min_events=1, distance_km=None, search="", page=1, *, city_id=None, linked_only=False):
        requested.append((event_id, min_events, distance_km))
        return Registry((), 0, 0, events=(RegistryEvent(2, 'Марафон'),),
            selected_event_id=event_id, min_events=min_events,
            distances=('5', '10', '21.1', '42.2'),
            selected_distance=format(distance_km.normalize(), 'f') if distance_km else None)
    monkeypatch.setattr('pacemaker_registry.main.load_registry', load)
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        r = await client.get('/?event_id=2&distance_km=21.100&min_events=3&include_splits=false')
        assert r.status_code == 200
        assert 'value="21.1" selected>21,1 км' in r.text
        assert 'Место в общем рейтинге рассчитано по выступлениям за последний год.' in r.text
        assert 'min_events=3&amp;distance_km=21.1' in r.text
        assert 'Нет пейсеров по выбранным условиям' in r.text
        await client.get('/?distance_km=10')
        reset = await client.get('/?distance_km=0')
        assert 'value="0" selected>Все</option>' in reset.text
        await client.get('/')
        for value in ('-1', 'oops', 'NaN', 'Infinity', '100000', '0.0001'):
            assert (await client.get('/?distance_km=' + value)).status_code == 422
    assert requested == [(2, 3, Decimal('21.100')), (None, 1, Decimal('10')),
                         (None, 1, None), (None, 1, None)]


@pytest.mark.anyio
async def test_name_search_url_clear_and_empty_state_preserve_other_filters(monkeypatch):
    from decimal import Decimal
    import html
    import re
    from urllib.parse import parse_qs, urlsplit
    calls = []
    def load(event_id=None, min_events=1, distance_km=None, search='', page=1, *, city_id=None, linked_only=False):
        calls.append(search)
        return Registry((), 0, 0, events=(RegistryEvent(2, 'Забег'),), selected_event_id=event_id,
            min_events=min_events, distances=('10',),
            selected_distance='10', search=search)
    monkeypatch.setattr('pacemaker_registry.main.load_registry', load)
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        response = await client.get('/', params={'q': '  Иван   ПЕТРОВ ', 'event_id': 2,
            'distance_km': '10', 'min_events': 3, 'include_splits': 'false'})
        assert response.status_code == 200 and 'Никого не нашли' in response.text
        assert '<span class="rating-methodology-hint">Фильтры применены</span>' in response.text
        assert 'value="Иван ПЕТРОВ"' in response.text
        clear = html.unescape(re.search(r'class="registry-search-clear" href="([^"]+)"', response.text).group(1))
        assert parse_qs(urlsplit(clear).query) == {'event_id': ['2'], 'distance_km': ['10'],
            'min_events': ['3']}
        await client.get(clear)
        invalid = await client.get('/', params={'q': 'a' * 161})
        assert invalid.status_code == 422
        unsafe = await client.get('/', params={'q': '<script>alert(1)</script>'})
        assert '<script>alert(1)</script>' not in unsafe.text
        assert '&lt;script&gt;alert(1)&lt;/script&gt;' in unsafe.text
    assert calls == ['Иван ПЕТРОВ', '', '<script>alert(1)</script>']


@pytest.mark.anyio
async def test_name_search_is_carried_by_result_cards(monkeypatch):
    from urllib.parse import parse_qs, urlsplit
    import html,re
    card = RegistryCard(7, 2, 'Забег', '10', '00:50', '00:50:00', 10, None, 10)
    registry = Registry((RegistryPacemaker(1, 'Петров Иван', 'ПИ', 10, (card,)),), 1, 1,
        events=(RegistryEvent(2, 'Забег'),), distances=('10',), selected_distance='10', search='Иван Петров')
    monkeypatch.setattr('pacemaker_registry.main.load_registry', lambda *a, **k: registry)
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        r = await client.get('/?q=Иван+Петров&distance_km=10')
    link = html.unescape(re.search(r'class="result-summary"\s+href="([^"]+)"',r.text).group(1))
    assert parse_qs(urlsplit(link).query)['q'] == ['Иван Петров']


@pytest.mark.anyio
async def test_large_registry_is_paginated_and_keeps_filters(monkeypatch):
    from dataclasses import replace
    from urllib.parse import parse_qs, urlsplit
    import html
    import re

    card = RegistryCard(1, 1, 'Большое соревнование', '10', '00:50', '00:49:59', 10, 10, 10)
    score = RatingBreakdown(10, 5, 5, Decimal("10"), Decimal("300"), False, 0)
    pacemakers = tuple(
        RegistryPacemaker(i, f'Пейсмейкер {i}', 'ПП', score.total,
                          tuple(replace(card, id=i * 10 + n) for n in range(5)), rank=i + 10, breakdown=score)
        for i in range(501)
    )
    registry = Registry(pacemakers, 1, 2505, selected_event_id=1)
    def load(*args, page=1, **kwargs):
        page = min(page, 21)
        return replace(registry, pacemakers=pacemakers[(page - 1) * 25:page * 25],
                       pacemaker_count=501, page=page, page_count=21)
    monkeypatch.setattr('pacemaker_registry.main.load_registry', load)
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        first = await client.get('/?event_id=1&min_events=2&distance_km=10&q=Пейсмейкер')
        assert first.status_code == 200
        assert len(first.content) < 1_000_000
        assert first.text.count('class="pacemaker-row"') == 25
        assert 'Страница 1 из 21' in first.text
        next_url = html.unescape(re.search(r'href="([^"]+)" data-next-page>Далее', first.text)[1])
        assert parse_qs(urlsplit(next_url).query) == {
            'event_id': ['1'], 'min_events': ['2'], 'distance_km': ['10'],
            'q': ['Пейсмейкер'], 'page': ['2'],
        }
        second = await client.get(next_url)
        assert 'Пейсмейкер 25</a>' in second.text
        assert 'Пейсмейкер 0</a>' not in second.text
        fragment = await client.get(next_url + '&fragment=true')
        assert fragment.status_code == 200
        assert '<html' not in fragment.text
        assert '<script' not in fragment.text
        assert 'data-registry-fragment' in fragment.text
        assert 'data-next-url=' in fragment.text
        assert fragment.text.count('class="pacemaker-row"') == 25
        assert 'Пейсмейкер 25</a>' in fragment.text
        assert '<strong class="annual-rank">#35</strong>' in fragment.text
        assert len(fragment.content) < len(second.content)
        last = await client.get('/?page=999')
        assert last.text.count('class="pacemaker-row"') == 1
        assert 'Страница 21 из 21' in last.text
        last_fragment = await client.get('/?page=21&fragment=true')
        assert 'data-next-url=' not in last_fragment.text
        invalid = await client.get('/?page=0')
        assert invalid.status_code == 422


@pytest.mark.anyio
async def test_fragment_database_error_can_be_retried(monkeypatch):
    def unavailable(*args, **kwargs):
        raise RuntimeError('Database unavailable')
    monkeypatch.setattr('pacemaker_registry.main.load_registry', unavailable)
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        assert (await client.get('/?fragment=true')).status_code == 503
