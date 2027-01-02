from dataclasses import replace
from decimal import Decimal

import pytest

from pacemaker_registry.models import RegistryEvent
from pacemaker_registry.rating import EventRatingConfig, pacemaker_rating
from pacemaker_registry.registry import score_result


EVENT = RegistryEvent(1, "Тест", rating_config=EventRatingConfig(right_bad=70, right_score=3))


def performance(chip="03:00:00", *, distance="42.195", flag="03:00", checkpoints=()):
    return score_result(1, EVENT, Decimal(distance), flag, chip, None, checkpoints)


def score(results, maximum=15):
    return pacemaker_rating(results, max_successful=maximum).total


def test_starts_relative_to_leader_and_full_score():
    ten, nine, eight = performance(), performance("03:00:10"), performance("03:00:20")
    assert [ten.rating, nine.rating, eight.rating] == [10, 9, 8]
    assert pacemaker_rating([], max_successful=0) is None
    assert score([ten] * 15) == 100
    assert score([ten] * 10) == pytest.approx(90 + 10 * 10 / 15)
    assert score([ten] * 10, 16) == 96.25
    assert score([ten, eight], 2) == 9 * 8.5 + 15
    assert score([ten, eight], 2) > score([eight] * 2, 2)


def test_finish_inside_tolerance_and_explicit_ideal_do_not_change_score():
    precise, early = performance("02:59:58"), performance("02:59:47")
    assert precise.rating == early.rating == 10
    assert score([precise]) == score([early]) == score([replace(precise, ideal_finish_time="02:59:47")])


def test_bonuses_use_different_successful_starts_and_ignore_a_miss():
    fast = performance("40:00", distance="10", flag="00:40")
    long = performance("01:59:55", distance="21.1", flag="02:00")
    miss = performance("02:30:21", flag="02:30")
    assert miss.rating < 8
    b = pacemaker_rating([fast, long, miss], max_successful=2)
    assert (b.successful, b.starts, b.longest_km, b.fastest_pace) == (2, 10, Decimal("21.1"), 240)
    assert b.distance == b.speed == 2
    assert b.quality < 85


def test_unsuccessful_results_without_a_leader():
    almost = replace(performance(), score=replace(performance().score, rating=7.999))
    b = pacemaker_rating([almost], max_successful=0)
    assert b.successful == b.starts == b.distance == b.speed == 0
    assert b.fastest_pace is b.longest_km is None
    assert b.total == pytest.approx(7.999 * 8.5)


@pytest.mark.parametrize("km,points", [
    ("4.99", 0), ("5", 0.5), ("10", 1), ("21", 2), ("21.1", 2), ("42.195", 3), ("42.2", 3),
])
def test_longest_distance_steps(km, points):
    assert pacemaker_rating([performance(distance=km)], max_successful=1).distance == points


@pytest.mark.parametrize("flag,points", [
    ("00:45:00", 2), ("00:45:01", 1.5), ("00:50:00", 1.5),
    ("00:50:01", 1), ("01:00:00", 1), ("01:00:01", 0.5),
])
def test_unrounded_target_pace_steps(flag, points):
    result = performance(flag, distance="10", flag=flag)
    assert pacemaker_rating([result], max_successful=1).speed == points


def test_uses_pace_only_when_checkpoints_cover_enough_distance():
    missing = performance(distance="10", flag="00:50", chip="50:00",
                          checkpoints=({"segment_distance_km": "7.999", "pace_per_km": "05:10"},))
    rated = performance(distance="10", flag="00:50", chip="50:00",
                        checkpoints=({"segment_distance_km": "8", "pace_per_km": "05:10"},))
    assert missing.score.splits_rating is None and missing.rating == 10
    assert rated.score.splits_rating == 7
    assert score([rated]) < score([missing])


def test_serious_misses_grow_with_severity_and_repetition():
    ten, three, worse = performance(), performance("03:01:10"), performance("03:02:10")
    assert three.rating == 3
    initial = score([ten] * 10)
    once = score([ten] * 10 + [three])
    twice = score([ten] * 10 + [three] * 2)
    assert 0 < initial - once < 5
    assert once - twice > 1.5 * (initial - once)
    assert score([ten] * 10 + [worse] * 2) < twice
    short_loss = score([ten] * 4) - score([ten] * 2 + [three] * 2)
    long_loss = score([ten] * 20, 20) - score([ten] * 18 + [three] * 2, 20)
    assert short_loss > long_loss


def test_dnf_uses_serious_miss_penalty_without_a_fictitious_finish():
    dnf = score_result(1, EVENT, Decimal("42.195"), "03:00", None, None, (), is_dnf=True)
    assert dnf.rating == 0
    assert dnf.ideal_finish_deviation is dnf.time_deviation is None
    history = [performance()] * 10
    initial = score(history)
    once = score(history + [dnf])
    twice = score(history + [dnf] * 2)
    three_times = score(history + [dnf] * 3)
    assert 0 < initial - once < 5
    assert once - twice > initial - once
    b = pacemaker_rating(history + [dnf] * 3, max_successful=15)
    assert b.average == pytest.approx((100 + 3 * 4.5) / 13)
    assert b.penalty == pytest.approx(b.subtotal * (3 / 13) * (2 / 3))
    assert three_times == pytest.approx(b.subtotal - b.penalty)
    assert pacemaker_rating(history + [dnf], max_successful=15).penalty == 0
