from dataclasses import asdict, replace
from datetime import date
from decimal import Decimal
from math import exp

import pytest
from httpx import ASGITransport, AsyncClient

from pacemaker_registry.db import RegistryEvent
from pacemaker_registry.main import app, asset_url
from pacemaker_registry.performance_stats import finish_zone
from pacemaker_registry.rating import (
    EventRatingConfig, calculate_rating_for_difference as score,
    default_event_rating, parse_event_rating, rating_color_style,
)
from pacemaker_registry.registry import score_result
from pacemaker_registry.times import format_duration

pytestmark = pytest.mark.usefixtures("admin_session")


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.parametrize("seconds,expected", [
    (-45, 8), (-27.5, 9), (-10, 10), (0, 10),
    (10, 10), (27.5, 9), (45, 8), (-75, 8 / exp(1)), (75, 8 / exp(1)),
])
def test_sub_minute_five_zones(seconds, expected):
    assert score(seconds, default_event_rating("sub_minute")) == pytest.approx(expected)


@pytest.mark.parametrize("seconds,expected", [
    (-90, 8 / exp(1)), (-60, 8), (-37.5, 9), (-15, 10), (0, 10),
    (30, 10 / exp(1)),
])
def test_round_time_defaults(seconds, expected):
    assert score(seconds, default_event_rating("round")) == pytest.approx(expected)


def test_profile_finishes_use_both_yellow_and_red_zones_on_each_side():
    event = RegistryEvent(1, "Старт", rating_config=EventRatingConfig(left_bad=-30, right_bad=10))
    for seconds, expected in (
        (-31, 'early-bad'), (-30, 'early-good'), (-18, 'early-good'), (-15, 'within'),
        (0, 'within'), (3, 'late-good'), (10, 'late-good'), (11, 'late-bad'),
    ):
        result = score_result(1, event, Decimal(10), '00:50', format_duration(3000 + seconds), None, ())
        assert finish_zone(result) == expected


def test_config_handles_collapsed_zones_without_jumps_and_never_zero():
    config = EventRatingConfig(left_bad=-15)
    for boundary in (-15, 0):
        assert score(boundary, config) == 10
        assert score(boundary - 0.00001, config) == pytest.approx(10, abs=0.00001)
        assert score(boundary + 0.00001, config) == pytest.approx(10, abs=0.00001)
    assert 0 < score(-100000, config) < 0.001
    assert 0 < score(100000, config) < 0.001


def test_boundary_continuity_and_monotonicity():
    config = default_event_rating("sub_minute")
    for boundary in (-45, -10, 10, 45):
        assert score(boundary - 0.00001, config) == pytest.approx(score(boundary + 0.00001, config), abs=0.00001)
    values = [score(t, config) for t in range(0, 301)]
    assert all(a >= b > 0 for a, b in zip(values, values[1:]))


def test_sides_and_curvature_are_independent():
    config = default_event_rating("sub_minute")
    changed = replace(config, right_decay=15, right_curve=2)
    assert score(-75, changed) == score(-75, config)
    assert score(75, changed) < score(75, config)
    assert score(20, changed) == score(20, config)


@pytest.mark.parametrize("changes", [
    {"left_bad": -5}, {"right_bad": -1}, {"left_good": 1},
    {"right_good": -1}, {"left_bad": -601}, {"right_bad": 601},
    {"left_decay": 0}, {"right_decay": 301}, {"left_curve": 0.4},
    {"right_curve": 3.1}, {"right_curve": "nan"}, {"left_decay": "inf"},
    {"left_good": True}, {"left_curve": "oops"},
    {"left_score": 0}, {"right_score": 10.1}, {"left_score": "nan"},
])
def test_invalid_settings_rejected(changes):
    with pytest.raises(ValueError):
        parse_event_rating(asdict(EventRatingConfig()) | changes)


def test_complete_payload_required():
    with pytest.raises(ValueError):
        parse_event_rating({})
    with pytest.raises(ValueError):
        parse_event_rating(asdict(EventRatingConfig()) | {"unknown": 2})


@pytest.mark.anyio
async def test_event_save_reload_and_isolation(monkeypatch):
    events = {1: RegistryEvent(1, "Когалым", "sub_minute"),
              2: RegistryEvent(2, "Москва", "round")}
    monkeypatch.setattr("pacemaker_registry.main.get_event", events.get)
    monkeypatch.setattr("pacemaker_registry.main.get_event_results", lambda *_, **__: ())
    def save(event_id, config):
        events[event_id] = replace(events[event_id], rating_config=config)
        return True
    monkeypatch.setattr("pacemaker_registry.main.save_event_rating", save)
    values = asdict(default_event_rating("sub_minute")) | {"left_bad": -90, "left_score": 6, "right_score": 9}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        page = await client.get("/events/1")
        assert page.status_code == 200
        assert "саб-минута" in page.text
        assert 'value="-45"' in page.text
        basic, advanced = page.text.split('<details class="draft-rating-settings" data-finish-advanced>')
        advanced = advanced.split("</details>", 1)[0]
        assert "data-finish-summary" in basic
        for side in ("left", "right"):
            for name in ("bad", "good"):
                assert f'name="{side}_{name}"' in basic
            for name in ("score", "decay", "curve"):
                assert f'name="{side}_{name}"' in advanced
        saved = await client.post("/events/1/rating", data=values, follow_redirects=True)
        assert saved.status_code == 200
        assert "Формула сохранена" in saved.text
        assert 'value="-90.0"' in saved.text
        assert events[1].formula.left_score == 6
        assert events[1].formula.right_score == 9
        assert events[2].formula == default_event_rating("round")
        missing = await client.get("/events/999")
        assert missing.status_code == 404
        invalid = await client.post("/events/1/rating", data=values | {"left_good": -100})
        assert invalid.status_code == 422
        assert events[1].formula.left_good == -10
        assert 'value="-100"' in invalid.text


@pytest.mark.anyio
async def test_save_failure_keeps_edits(monkeypatch):
    monkeypatch.setattr("pacemaker_registry.main.get_event", lambda _: RegistryEvent(1, "Забег", "round"))
    monkeypatch.setattr("pacemaker_registry.main.get_event_results", lambda *_, **__: ())
    def unavailable(*_):
        raise RuntimeError("DB unavailable")
    monkeypatch.setattr("pacemaker_registry.main.save_event_rating", unavailable)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/events/1/rating", data=asdict(EventRatingConfig(left_bad=-80)))
    assert response.status_code == 503
    assert 'value="-80"' in response.text
    assert "Не удалось сохранить" in response.text


def test_incomplete_config_is_rejected():
    legacy = asdict(default_event_rating("sub_minute"))
    del legacy["left_score"], legacy["right_score"]
    with pytest.raises(ValueError):
        parse_event_rating(legacy)


def test_editable_scores_are_continuous_and_independent():
    config = replace(default_event_rating("sub_minute"), left_score=6, right_score=9)
    assert score(-45, config) == 6
    assert score(-27.5, config) == 8
    assert score(27.5, config) == 9.5
    assert score(45, config) == 9
    assert score(-75, config) == pytest.approx(6 / exp(1))
    assert score(75, config) == pytest.approx(9 / exp(1))
    for boundary in (-45, -10, 10, 45):
        assert score(boundary - 1e-6, config) == pytest.approx(score(boundary + 1e-6, config), abs=1e-5)
    collapsed = replace(config, right_bad=10)
    assert score(10, collapsed) == 10
    assert score(10 + 1e-6, collapsed) == pytest.approx(10, abs=1e-5)


@pytest.mark.anyio
async def test_events_list_links_to_settings_and_participants(monkeypatch):
    events = (
        RegistryEvent(1, "Первое", "round", result_count=12, team_rating=8.75, participant_count=10,
                      held_on=date(2026, 4, 17), added_on=date(2026, 10, 4)),
        RegistryEvent(2, "Второе", "sub_minute", result_count=3, team_rating=0.0, participant_count=3,
                      added_on=date(2026, 9, 29)),
        RegistryEvent(3, "Третье", splits_enabled=False),
    )
    monkeypatch.setattr("pacemaker_registry.main.list_events", lambda *_: events[::-1])
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/events")
        assert response.status_code == 200
        assert 'data-rating-widget' not in response.text
        assert 'href="/events/1"' in response.text
        assert 'href="/events/1#team"' in response.text
        assert 'href="/events/3#team"' not in response.text
        assert 'Результат добавлял' not in response.text
        assert 'Результатов: 12' in response.text
        assert 'Результатов: 0' in response.text
        assert 'data-participants="10" data-team-rating="8.8"' in response.text
        assert '<span>Участники</span><strong>10</strong>' in response.text
        assert '<span>· 12 рез.</span>' in response.text
        assert '<span><strong>8,8</strong> / 10</span>' in response.text
        assert '<span><strong>0,0</strong> / 10</span>' in response.text
        assert 'data-sort-key="rating" aria-pressed="false"' in response.text
        assert 'data-sort-key="date" aria-pressed="true">По дате соревнования' in response.text
        assert response.text.index('href="/events/2"') < response.text.index('href="/events/1"') < response.text.index('href="/events/3"')
        for rating in (8.75, 0.0):
            assert f'class="event-preview-tile event-preview-rating" style="{rating_color_style(rating)}"' in response.text
        assert 'Балл команды' not in response.text
        assert 'data-tooltip="Ровное время на флаге, например 0:40"><svg' in response.text
        assert 'data-tooltip="Саб-минута на флаге, например 0:39"><svg' in response.text
        assert 'aria-label="Отсечки учитываются" data-tooltip="Оценка темпа по отсечкам включена"' in response.text
        assert 'aria-label="Отсечки отключены" data-tooltip="Оценка темпа по отсечкам отключена"' in response.text
        assert response.text.count(asset_url('result-icons.svg') + '#pace') == len(events)
        assert 'placeholder="Поиск"' in response.text
        monkeypatch.setattr("pacemaker_registry.main.list_events", lambda *_: ())
        response = await client.get("/events")
        assert "Пока нет соревнований" in response.text
