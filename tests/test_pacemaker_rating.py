from dataclasses import replace
from decimal import Decimal

from pacemaker_registry.models import RegistryEvent
from pacemaker_registry.rating import EventRatingConfig, pacemaker_rating
from pacemaker_registry.registry import score_result


EVENT = RegistryEvent(1, "Тест", rating_config=EventRatingConfig(right_bad=70, right_score=3))


def performance(chip="03:00:00", *, distance="42.195", flag="03:00", checkpoints=()):
    return score_result(1, EVENT, Decimal(distance), flag, chip, None, checkpoints)


def test_experience_rewards_a_long_strong_history():
    ten, nine, eight = performance(), performance("03:00:10"), performance("03:00:20")
    assert [ten.rating, nine.rating, eight.rating] == [10, 9, 8]
    assert pacemaker_rating([]) is None
    one = pacemaker_rating([ten])
    two = pacemaker_rating([ten] * 2)
    assert 8 < one < two < pacemaker_rating([ten] * 5 + [nine])
    assert two > pacemaker_rating([eight] * 6)
    assert pacemaker_rating([ten] * 10 + [nine]) > pacemaker_rating([ten] * 5)


def test_precision_distinguishes_equal_scores_and_uses_an_explicit_ideal():
    precise, early = performance("02:59:58"), performance("02:59:47")
    assert precise.rating == early.rating == 10
    assert pacemaker_rating([precise]) > pacemaker_rating([early])
    ideal = "02:59:47"
    assert pacemaker_rating([replace(precise, ideal_finish_time=ideal)]) < pacemaker_rating(
        [replace(early, ideal_finish_time=ideal)]
    )


def test_difficulty_uses_distance_and_assigned_pace():
    fast = performance("01:30:00", distance="21.0975", flag="01:30")
    slow = performance("01:45:00", distance="21.0975", flag="01:45")
    assert pacemaker_rating([performance()]) > pacemaker_rating([fast]) > pacemaker_rating([slow])
    early = performance("01:44:55", distance="21.0975", flag="01:45")
    assert early.rating == slow.rating
    assert pacemaker_rating([early]) < pacemaker_rating([slow])


def test_uses_pace_only_when_checkpoints_cover_enough_distance():
    missing = performance(distance="10", flag="00:50", chip="50:00",
                          checkpoints=({"segment_distance_km": "7.999", "pace_per_km": "05:30"},))
    rated = performance(distance="10", flag="00:50", chip="50:00",
                        checkpoints=({"segment_distance_km": "8", "pace_per_km": "05:30"},))
    assert missing.score.splits_rating is None and missing.rating == 10
    assert rated.score.splits_rating == 7
    assert pacemaker_rating([rated]) < pacemaker_rating([missing])


def test_serious_misses_grow_with_severity_and_repetition():
    ten, three, worse = performance(), performance("03:01:10"), performance("03:02:10")
    assert three.rating == 3
    initial = pacemaker_rating([ten] * 10)
    once = pacemaker_rating([ten] * 10 + [three])
    twice = pacemaker_rating([ten] * 10 + [three] * 2)
    assert 0 < initial - once < 0.4
    assert once - twice > 1.5 * (initial - once)
    assert pacemaker_rating([ten] * 10 + [worse] * 2) < twice
    short_loss = pacemaker_rating([ten] * 4) - pacemaker_rating([ten] * 2 + [three] * 2)
    long_loss = pacemaker_rating([ten] * 20) - pacemaker_rating([ten] * 18 + [three] * 2)
    assert short_loss > long_loss


def test_dnf_uses_serious_miss_penalty_without_a_fictitious_finish():
    dnf = score_result(1, EVENT, Decimal("42.195"), "03:00", None, None, (), is_dnf=True)
    assert dnf.rating == 0
    assert dnf.ideal_finish_deviation is dnf.time_deviation is None
    history = [performance()] * 10
    initial = pacemaker_rating(history)
    once = pacemaker_rating(history + [dnf])
    twice = pacemaker_rating(history + [dnf] * 2)
    three_times = pacemaker_rating(history + [dnf] * 3)
    assert 0 < initial - once < 0.4
    assert once - twice > initial - once
    assert initial - three_times > 1.5
