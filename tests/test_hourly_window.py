"""Beijing hourly sends must respect both the queued and the current window."""
from datetime import timedelta

import pytest

from jx_alert.notifications import worker
from jx_alert.notifications.feishu_app import FeishuRejected
from jx_alert.reports import lanes
from lane_fakes import HOUR, runner_for
from test_report_lanes import enable, rows
from test_worker import FakeClient, pin_times, row, run


CLOSE = HOUR.replace(hour=10, minute=0)  # 18:00 Beijing


def _queue(settings, session_factory, *, end=18, now=CLOSE - timedelta(minutes=15)):
    enable(settings, hourly={"start_hour": 9, "end_hour": end})
    with session_factory() as db:
        result = lanes.run_hourly(db, settings, now=now, runner=runner_for())
        db.commit()
    pin_times(session_factory, now)
    assert len(result["outbox_ids"]) == 4  # card and workbook each for group and lead
    return result["outbox_ids"]


@pytest.mark.parametrize("end", [18, 24])
def test_close_is_exclusive_even_after_extending_the_window(settings, session_factory, monkeypatch, end):
    close = CLOSE + timedelta(hours=end - 18)
    ids = _queue(settings, session_factory, end=end, now=close - timedelta(minutes=15))
    enable(settings, hourly={"start_hour": 0, "end_hour": 24})
    for item in ids:
        queued = row(session_factory, item)
        key, payload = queued.idempotency_key, queued.payload
        assert lanes.delivery_window(key, payload, close - timedelta(seconds=1))[0] == "READY"
        assert lanes.delivery_window(key, payload, close.replace(tzinfo=None))[0] == "EXPIRED"
    monkeypatch.setattr(worker, "_clock", lambda: close)
    client = FakeClient()
    run(settings, session_factory, client)
    assert not client.sent
    assert all(row(session_factory, item).status == "EXPIRED" for item in ids)


def test_current_shorter_hours_also_block_legacy_rows_but_not_console_tests(settings, session_factory, monkeypatch):
    ids = _queue(settings, session_factory, end=20)
    queued = row(session_factory, ids[0])
    key, payload = queued.idempotency_key, queued.payload.copy()
    assert lanes.delivery_blocked(settings, key, payload, CLOSE.replace(tzinfo=None)) is None
    enable(settings, hourly={"end_hour": 18})
    payload.pop("jx_hourly_until")
    assert lanes.delivery_blocked(settings, key, payload, CLOSE.replace(tzinfo=None))
    test_payload = {**payload, "jx_test": True}
    assert lanes.delivery_blocked(settings, "jx:test:hourly:job:1", test_payload, CLOSE) is None
    monkeypatch.setattr(worker, "_clock", lambda: CLOSE)
    client = FakeClient()
    run(settings, session_factory, client)
    assert not client.sent
    assert all(row(session_factory, item).status == "SKIPPED" for item in ids)


def test_commit_crossing_close_stops_the_post(settings, session_factory, monkeypatch):
    first = _queue(settings, session_factory)[0]
    original = worker._record_submission

    def cross_close(*args, **kwargs):
        result = original(*args, **kwargs)
        monkeypatch.setattr(worker, "_clock", lambda: CLOSE)
        return result

    monkeypatch.setattr(worker, "_clock", lambda: CLOSE - timedelta(seconds=1))
    monkeypatch.setattr(worker, "_record_submission", cross_close)
    client = FakeClient()
    run(settings, session_factory, client, outbox_ids=[first])
    kept = row(session_factory, first)
    assert not client.sent and kept.status == "SKIPPED"
    assert kept.payload["delivery_intent"]["aborted_before_post"] is True


def test_plain_text_fallback_keeps_the_same_cutoff(settings, session_factory, monkeypatch):
    first = _queue(settings, session_factory)[0]
    monkeypatch.setattr(worker, "_clock", lambda: CLOSE - timedelta(seconds=1))
    rejection = FeishuRejected("card refused", 230099, subcode=11310)
    run(settings, session_factory, FakeClient(rejection), outbox_ids=[first])
    with session_factory() as db:
        fallback, = (r for r in rows(db) if r.payload.get("jx_fallback_for") == first)
        assert lanes.delivery_window(fallback.idempotency_key, fallback.payload, CLOSE)[0] == "EXPIRED"


def test_cutoff_cannot_extend_the_ttl_or_be_timezone_naive(settings, session_factory):
    first = _queue(settings, session_factory, end=20)[0]
    queued = row(session_factory, first)
    key, payload = queued.idempotency_key, queued.payload
    assert lanes.delivery_window(key, payload, CLOSE + timedelta(minutes=36))[0] == "EXPIRED"
    payload["jx_hourly_until"] = "2026-11-24T20:00:00"
    assert lanes.delivery_window(key, payload, CLOSE)[0] == "EXPIRED"
