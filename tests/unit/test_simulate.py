# ADDED: A retry must not inflate first-offer or acceptance timing.
from scripts.simulate import timing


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
