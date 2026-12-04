import asyncio
from datetime import date, datetime, timezone
import json

import pytest

from jx_alert.reports import intraday


@pytest.mark.parametrize(("now", "day", "as_of", "cutoff"), [
    ("2026-12-04T00:30:00+00:00", date(2026, 12, 3), "2026-12-03T16:30:00-08:00", 16),
    ("2026-12-04T09:00:00+00:00", date(2026, 12, 3), "2026-12-03T16:30:00-08:00", 16),
    ("2026-07-04T02:00:00+00:00", date(2026, 7, 3), "2026-07-03T17:30:00-07:00", 17),
    ("2026-12-03T23:00:00+00:00", date(2026, 12, 3), "2026-12-03T15:00:00-08:00", 15),
])
def test_morning_review_dates_freeze_to_local_830_across_delays_and_dst(now, day, as_of, cutoff):
    observed = intraday.review_dates(datetime.fromisoformat(now))
    assert observed["report_date"] == day
    assert observed["as_of"].isoformat() == as_of
    assert observed["cutoff_hour"] == cutoff


@pytest.mark.parametrize(("rows", "has_more", "cutoff"), [
    ([{"date": "20261203", "hour": "09"}, {"date": "2026-12-03", "hour": 13}], False, 14),
    ([{"date": "20261203", "hour": 16}], False, None),
    ([{"date": "20261202", "hour": 13}], False, None),
    ([{"date": "20261203", "hour": True}], False, None),
    ([{"date": "20261203", "hour": 13}], True, None),
    ([], False, None),
])
def test_cutoff_requires_returned_current_date_and_completed_hour(monkeypatch, rows, has_more, cutoff):
    dates = intraday.review_dates(datetime(2026, 12, 4, 0, 30, tzinfo=timezone.utc))
    marker = object()

    async def call(session, name, arguments):
        assert session is marker and name == "get_ads_perf"
        assert arguments["timeGranularity"] == "hourly" and arguments["factEntity"] == "campaign"
        assert arguments["dateStart"] == arguments["dateEnd"] == "2026-12-03"
        assert arguments["filters"] == {"hour": {"<": 16}} and arguments["select"] == ["date", "hour"]
        assert arguments["profileIds"] == [101, 102] and arguments["pageSize"] >= 168
        return {"data": {"rows": rows}, "meta": {"hasNextPage": has_more}}

    monkeypatch.setattr(intraday.client, "call", call)
    if cutoff is None:
        with pytest.raises(intraday.NoHourlyData):
            asyncio.run(intraday.confirm_cutoff(marker, dates, {"102", "101"}))
    else:
        assert asyncio.run(intraday.confirm_cutoff(marker, dates, {"102", "101"})) == cutoff


def _evidence(start, end, on_days, *, page=1, more=False, **changes):
    args = {"dateStart": start, "dateEnd": end, "factEntity": "campaign", "timeGranularity": "hourly",
            "filters": {"hour": {"<": 14}}, "select": ["date", "hour"], "profileIds": [101, 102], "page": page,
            **changes}
    rows = [{"date": day, "hour": hour} for day, hour in on_days]
    return args, json.dumps({"data": {"rows": rows}, "meta": {"hasNextPage": more}})


def _summary(*evidence):
    return {"tools_used": ["get_ads_perf"] * len(evidence),
            "requests": [args for args, _ in evidence], "evidence": [body for _, body in evidence]}


def test_review_period_evidence_requires_hour_cap_both_periods_and_complete_pages():
    dates = intraday.review_dates(datetime(2026, 12, 4, 0, 30, tzinfo=timezone.utc))
    assert dates["previous_window"] == (date(2026, 11, 26), date(2026, 12, 2))
    dates["cutoff_hour"] = 14
    day = ("2026-12-03", "2026-12-03")
    before = ("2026-11-26", "2026-12-02")
    baseline_days = [("2026-11-" + str(n), 13) for n in range(26, 31)] + [("20261201", 10), ("20261202", 0)]
    today = _evidence(*day, [("20261203", 13)])
    baseline1 = _evidence(*before, baseline_days[:5], more=True)
    baseline2 = _evidence(*before, baseline_days[5:], page=2)

    assert intraday.periods_observed(_summary(today, baseline2, baseline1), dates, monitored={"101", "102"})
    assert not intraday.periods_observed(_summary(today, baseline2), dates)
    assert not intraday.periods_observed(_summary(today, baseline1), dates)
    assert not intraday.periods_observed(_summary(today, _evidence(*before, baseline_days[:-1])), dates)
    assert not intraday.periods_observed(_summary(today, _evidence(*before, baseline_days, filters={})), dates)
    assert not intraday.periods_observed(
        _summary(today, _evidence(*before, baseline_days, timeGranularity="daily")), dates)
    assert not intraday.periods_observed(
        _summary(today, _evidence(*before, baseline_days, profileIds=[101])), dates, monitored={"101", "102"})
    assert not intraday.periods_observed(
        _summary(_evidence(*day, [("20261203", 12)]), baseline1, baseline2), dates)
    assert not intraday.periods_observed(
        _summary(_evidence(*day, [("20261203", 13), ("20261203", 14)]), baseline1, baseline2), dates)
