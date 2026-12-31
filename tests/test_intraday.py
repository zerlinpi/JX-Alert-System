import asyncio
from datetime import date, datetime, timedelta, timezone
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
    ([{"date": "20261203", "hour": "09"}, {"date": "2026-12-03", "hour": 13}], False, None),
    ([{"date": "20261203", "hour": h, "Impressions": 0} for h in [0, 1, 3, 4]], False, 2),
    ([{"date": "20261203", "hour": h, "Impressions": value} for h, value in enumerate(["0", None, 6])], False, 1),
    ([{"date": "20261203", "hour": 0}], False, None),
    ([{"date": "20261203", "hour": 0, "Impressions": True}], False, None),
    ([{"date": "20261203", "hour": 0, "Impressions": "NaN"}], False, None),
    ([{"date": "20261203", "hour": 0, "Impressions": -1}], False, None),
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
        assert arguments["profileIds"] == ["9", "102"] and arguments["pageSize"] >= 168
        if arguments["dateStart"] == "2026-11-26":
            assert cutoff is not None and arguments["dateEnd"] == "2026-12-02"
            assert arguments["filters"] == {"hour": {"<": cutoff}}
            return {"data": {"rows": [{"date": day, "hour": h, "Impressions": 0} for day, h in _days_and_hours(
                date(2026, 11, 26), 7, cutoff)]}, "meta": {"hasNextPage": False}}
        assert arguments["dateStart"] == arguments["dateEnd"] == "2026-12-03"
        assert arguments["filters"] == {"hour": {"<": 16}} and arguments["select"] == ["date", "hour"]
        return {"data": {"rows": rows}, "meta": {"hasNextPage": has_more}}

    monkeypatch.setattr(intraday.client, "call", call)
    monitored = {"102", "9", 9, "09", True, None}
    if cutoff is None:
        with pytest.raises(intraday.NoHourlyData):
            asyncio.run(intraday.confirm_cutoff(marker, dates, monitored))
    else:
        assert asyncio.run(intraday.confirm_cutoff(marker, dates, monitored)) == cutoff


def _days_and_hours(start, days, cutoff):
    return [((start + timedelta(days=n)).isoformat(), hour) for n in range(days) for hour in range(cutoff)]


@pytest.mark.parametrize(("missing", "expected"), [
    (("2026-12-02", 12), 12),
    (("2026-11-29", 4), 4),
    (("2026-12-02", 0), None),
    (None, 14),
])
def test_preflight_uses_earliest_missing_comparison_hour(monkeypatch, missing, expected):
    dates = intraday.review_dates(datetime(2026, 12, 4, 0, 30, tzinfo=timezone.utc))
    calls = []

    async def call(session, name, arguments):
        first = date.fromisoformat(arguments["dateStart"])
        last = date.fromisoformat(arguments["dateEnd"])
        calls.append((first, last, arguments["filters"]["hour"]["<"]))
        rows = [{"date": d, "hour": h, "Impressions": 0} for d, h in
                _days_and_hours(first, (last - first).days + 1, 14) if (d, h) != missing]
        return {"data": {"rows": rows}, "meta": {"hasNextPage": False}}

    monkeypatch.setattr(intraday.client, "call", call)
    if expected is None:
        with pytest.raises(intraday.NoComparisonHours):
            asyncio.run(intraday.confirm_cutoff(None, dates, {"101"}))
    else:
        assert asyncio.run(intraday.confirm_cutoff(None, dates, {"101"})) == expected
    assert calls == [(date(2026, 12, 3), date(2026, 12, 3), 16), (date(2026, 11, 26), date(2026, 12, 2), 14)]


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
    baseline_days = _days_and_hours(date(2026, 11, 26), 7, 14)
    current_hours = _days_and_hours(date(2026, 12, 3), 1, 14)
    today = _evidence(*day, current_hours)
    baseline1 = _evidence(*before, baseline_days[:5], more=True)
    baseline2 = _evidence(*before, baseline_days[5:], page=2)

    assert intraday.periods_observed(_summary(today, baseline2, baseline1), dates, monitored={"101", "102"})
    assert not intraday.periods_observed(_summary(today, baseline2), dates)
    assert not intraday.periods_observed(_summary(today, baseline1), dates)
    assert not intraday.periods_observed(_summary(today, _evidence(*before, baseline_days[:-1])), dates)
    assert not intraday.periods_observed(_summary(today, _evidence(*before, baseline_days[::14])), dates)
    assert not intraday.periods_observed(_summary(today, _evidence(*before, baseline_days, filters={})), dates)
    assert not intraday.periods_observed(
        _summary(today, _evidence(*before, baseline_days, timeGranularity="daily")), dates)
    assert not intraday.periods_observed(
        _summary(today, _evidence(*before, baseline_days, profileIds=[101])), dates, monitored={"101", "102"})
    assert not intraday.periods_observed(
        _summary(_evidence(*day, current_hours[:4] + current_hours[5:]), baseline1, baseline2), dates)
    assert not intraday.periods_observed(
        _summary(_evidence(*day, [("20261203", 13), ("20261203", 14)]), baseline1, baseline2), dates)


@pytest.mark.parametrize(("transition", "missing", "expected"), [
    (date(2026, 3, 8), 2, True),    # There is no 02:00 local hour on this date.
    (date(2026, 3, 8), 3, False),
    (date(2026, 11, 1), None, True),  # Hour-only aggregation combines the repeated 01:00.
    (date(2026, 11, 1), 1, False),
])
def test_postflight_evidence_respects_pacific_clock_changes(transition, missing, expected):
    day = transition + timedelta(days=1)
    first = day - timedelta(days=7)
    before = [pair for pair in _days_and_hours(first, 7, 14) if pair != (transition.isoformat(), missing)]
    current = _days_and_hours(day, 1, 14)
    dates = {"report_date": day, "cutoff_hour": 14, "previous_window": (first, transition)}
    assert intraday.periods_observed(_summary(_evidence(day.isoformat(), day.isoformat(), current),
                                               _evidence(first.isoformat(), transition.isoformat(), before)),
                                     dates) is expected


def test_campaign_owner_evidence_requires_hourly_date_filter_and_requested_profiles():
    dates = intraday.review_dates(datetime(2026, 12, 4, 0, 30, tzinfo=timezone.utc))
    dates["cutoff_hour"] = 14
    args, _ = _evidence("2026-12-03", "2026-12-03", [], profileIds=[101])
    rows = [{"profileId": 101, "campaignId": 9001, "campaignName": "品牌 - 广告"},
            {"profileId": 102, "campaignId": 9002, "campaignName": "未请求店铺"},
            {"profileId": 101, "campaignName": "无法验证活动"}]
    body = json.dumps({"data": {"rows": rows}, "meta": {"hasNextPage": True}})
    incorrect = json.dumps({"data": {"rows": [
        {"profileId": 101, "campaignId": 9500, "campaignName": "范围外活动"}]}})
    summary = _summary(
        (args, body),
        ({**args, "dateStart": "2026-11-26", "dateEnd": "2026-12-02"}, incorrect),
        ({**args, "timeGranularity": "daily"}, incorrect),
        ({**args, "filters": {"hour": {"<": 15}}}, incorrect),
        ({**args, "dateStart": "2026-11-24", "dateEnd": "2026-11-24"}, incorrect),
        ({**args, "profileIds": [101, 999]}, incorrect),
    )
    assert intraday.campaign_profiles(summary, dates, {"101", "102"}) == {
        ("id", "9001"): {"101"},
        ("name", "品牌广告"): {"101"},
        ("pair", "9001:品牌广告"): {"101"},
    }


def test_review_index_rejects_response_buckets_outside_the_report_day_and_cutoff():
    dates = intraday.review_dates(datetime(2026, 12, 4, 0, 30, tzinfo=timezone.utc))
    dates["cutoff_hour"] = 14
    args, _ = _evidence("2026-12-03", "2026-12-03", [], profileIds=[101])
    rows = [{"profileId": 101, "campaignId": campaign, "date": day, "hour": hour}
            for campaign, day, hour in [(1, "20261203", "13"), (2, "2026-12-02", 13),
                                        (3, "2026-12-03", 14), (4, "2026-12-03", -1),
                                        (5, None, 0), (6, "2026-12-03", None)]]
    summary = _summary((args, json.dumps({"data": {"rows": rows}})))

    assert intraday.campaign_profiles(summary, dates, {"101"}) == {("id", "1"): {"101"}}
