# ADDED: A retry must not inflate first-offer or acceptance timing.
from unittest.mock import Mock

from scripts.simulate import offer_delay, timing


def test_offer_delay_keeps_ignore_and_late_boundaries():
    rng = Mock()
    rng.random.side_effect = [0.099, 0.10, 0.15]
    rng.uniform.return_value = 8
    assert offer_delay(rng, True) == 0.2
    assert [offer_delay(rng, False) for _ in range(3)] == [None, 31, 8]
    rng.uniform.assert_called_once_with(0, 20)


def test_measure_first_offer_and_accepted_attempt():
    row = {
        "order_id": "a",
        "ready_at": "2026-12-23T10:00:00Z",
        "offered_at": "2026-12-23T10:00:01Z",
        "status": "EXPIRED",
    }
    retry = row | {
        "offered_at": "2026-12-23T10:00:31Z",
        "responded_at": "2026-12-23T10:00:34Z",
        "status": "ACCEPTED",
    }
    report = timing([row, retry])
    assert report["offered"] == report["accepted"] == report["expired"] == 1
    assert report["offer_p95_s"] == 1 and report["accept_p95_s"] == 3


def test_progress_excludes_drain():
    from scripts.simulate import progress

    start, end, late = ("2026-12-23T10:" + t + "Z" for t in ["00:00", "02:00", "02:01"])
    rows = [{"order_id": "a", "offered_at": t} for t in [start, end]]
    order = {"created_at": start, "assigned_at": end, "delivered_at": late}
    assert progress([order], rows) == {
        "within_120s": {"created": 1, "offered": 1, "assigned": 1, "delivered": 0},
        "last_delivery_s": 121,
    }


def test_compare_eta_on_the_same_route():
    import pytest

    from scripts.simulate import check_approach

    start = {
        "version": 2,
        "remaining_m": 779,
        "eta_seconds": 286,
        "stops_before_you": 0,
        "pickups_before_you": 1,
    }
    closer = start | {"remaining_m": 668, "eta_seconds": 322}
    assert not check_approach(start, closer | {"pickups_before_you": 2})
    assert not check_approach(start, closer | {"stops_before_you": 1})
    assert check_approach(start, closer | {"eta_seconds": 262})
    with pytest.raises(RuntimeError, match="ETA rose"):
        check_approach(start, closer)
