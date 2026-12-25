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
