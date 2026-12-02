from dataclasses import replace

import pytest
from httpx import ASGITransport, AsyncClient

from pacemaker_registry.db import Registry, RegistryEvent, RegistryPacemaker, _sort_pacemakers
from pacemaker_registry.models import RegistryCard
from pacemaker_registry.main import app


@pytest.fixture
def anyio_backend():
    return "asyncio"


def result(event_id, chip):
    return RegistryCard(1, event_id, "Забег", "10", "01:00", chip, 10, None, 10)


def test_sort_uses_exact_rating_then_performances_then_absolute_mean_then_name():
    a = RegistryPacemaker(1, "А Первый", "АП", 10, (result(1, "01:00:01"),))
    b = replace(a, id=2, full_name="Б Второй", results=(result(1, "00:59:50"), result(2, "01:00:10")))
    c = replace(b, id=3, full_name="В Третий", results=(result(1, "00:59:58"), result(2, "01:00:04")))
    lower = replace(c, id=4, rating=9.94, total_result_count=10)
    assert b.mean_finish_deviation == 10  # Early and late finishes do not cancel.
    assert c.mean_finish_deviation == 3
    assert [p.id for p in _sort_pacemakers([a, b, lower, c])] == [3, 2, 1, 4]
    duplicate_event = replace(b, results=(result(1, "01:00:02"), result(1, "01:00:03")))
    assert duplicate_event.performance_count == 2
    same = replace(c, id=5, full_name="А Третий")
    assert [p.id for p in _sort_pacemakers([c, same])] == [5, 3]




def test_unrounded_rating_decides_an_apparent_tie():
    precise = RegistryPacemaker(2, "Б Второй", "БВ", 8.457, (result(1, "00:59:58"),))
    other = replace(precise, id=1, full_name="А Первый", rating=8.458,
                    results=(result(1, "00:59:47"),))
    assert format(precise.rating, '.1f') == format(other.rating, '.1f') == '8.5'
    assert [p.id for p in _sort_pacemakers([precise, other])] == [1, 2]


@pytest.mark.anyio
async def test_min_events_parameter_validation_and_empty_state(monkeypatch):
    calls = []
    def load(event_id=None, min_events=1, distance_km=None, search="", page=1, rating_formula=None, *, city_id=None):
        calls.append((event_id, min_events))
        return Registry((), 0, 0, (RegistryEvent(1, "Первое"),), event_id, min_events)
    monkeypatch.setattr("pacemaker_registry.main.load_registry", load)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await client.get("/")
        r = await client.get("/?event_id=1&include_splits=false&min_events=3")
        assert r.status_code == 200
        assert 'value="3" data-registry-filter' in r.text
        assert 'include_splits' not in r.text
        assert "Нет пейсеров по выбранным условиям" in r.text
        for value in ['0', '-1', '1.5', 'abc', '10001']:
            assert (await client.get('/?min_events=' + value)).status_code == 422
    assert calls == [(None, 1), (1, 3)]
