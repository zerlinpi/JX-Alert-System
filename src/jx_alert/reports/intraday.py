"""The morning review uses a fixed local-time cutoff and SparkX hourly evidence."""
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
import json
from zoneinfo import ZoneInfo

from jx_alert.reports import coverage
from jx_alert.sparkx import client, stores

BEIJING = ZoneInfo("Asia/Shanghai")
PACIFIC = ZoneInfo("America/Los_Angeles")
MORNING = time(8, 30)


class NoHourlyData(ValueError):
    """SparkX could not confirm an available completed hourly bucket."""


class NoComparisonHours(NoHourlyData):
    """At least one reference date has no comparable hours from local midnight."""


def review_dates(now):
    """Use the 08:30 Beijing cutoff even when a scheduled review runs late."""
    if now.utcoffset() is None:
        raise ValueError("Intraday review requires a timezone-aware clock")
    beijing_now = now.astimezone(BEIJING)
    scheduled = datetime.combine(beijing_now.date(), MORNING, BEIJING)
    as_of = min(beijing_now, scheduled).astimezone(PACIFIC)
    day = as_of.date()
    return {"report_date": day, "window": (day, day),
            "previous_window": (day - timedelta(days=7), day - timedelta(days=1)),
            "as_of": as_of, "cutoff_hour": as_of.hour}


def _hour(value):
    if isinstance(value, str) and len(value) <= 2 and value.isascii() and value.isdecimal():
        value = int(value)
    return value if type(value) is int and 0 <= value < 24 else None


def _valid_count(value):
    if type(value) not in (int, float, str):
        return False
    try:
        count = Decimal(str(value))
    except InvalidOperation:
        return False
    return count.is_finite() and count >= 0 and count == count.to_integral_value()


def _read_buckets(rows, start, end, cutoff, *, require_impressions=False):
    buckets = set()
    for row in rows:
        if not isinstance(row, dict):
            return None
        day, hour = coverage._day(row.get("date")), _hour(row.get("hour"))
        if day is None or not start <= day <= end or hour is None or hour >= cutoff:
            return None
        if require_impressions and not _valid_count(row.get("Impressions")):
            continue
        buckets.add((day, hour))
    return buckets


def _continuous_cutoff(buckets, start, end, cutoff):
    """First missing local hour across these dates, ignoring a skipped DST hour."""
    for offset in range((end - start).days + 1):
        day = start + timedelta(days=offset)
        for hour in range(cutoff):
            if (day, hour) in buckets:
                continue
            local = datetime.combine(day, time(hour), PACIFIC)
            if local.astimezone(timezone.utc).astimezone(PACIFIC).hour == hour:
                cutoff = hour
                break
    return cutoff


async def _probe(session, profiles, start, end, cutoff):
    # With date and hour alone there are at most 7 * 24 rows, within a single page.
    result = await client.call(session, coverage.TOOL, {
        "userContext": "08:30 广告异常复盘，核对从美西午夜起连续返回的小时",
        "factEntity": "campaign", "timeGranularity": "hourly",
        "dateStart": start.isoformat(), "dateEnd": end.isoformat(),
        "profileIds": profiles, "select": ["date", "hour"],
        "metrics": ["Impressions"], "filters": {"hour": {"<": cutoff}},
        "page": 1, "pageSize": 200,
    })
    data, meta = result.get("data"), result.get("meta")
    rows = data.get("rows") if isinstance(data, dict) else None
    complete = not (isinstance(meta, dict) and meta.get("hasNextPage") is True)
    buckets = (_read_buckets(rows, start, end, cutoff, require_impressions=True)
               if isinstance(rows, list) and complete else None)
    return _continuous_cutoff(buckets, start, end, cutoff) if buckets else 0


async def confirm_cutoff(session, dates, monitored):
    """Find the common continuous window using the monitored profiles' aggregate hourly rows."""
    day, cutoff = dates["report_date"], dates["cutoff_hour"]
    profiles = sorted({pid for value in monitored if (pid := client.pid(value)) is not None}, key=int)
    if not profiles or cutoff == 0:
        raise NoHourlyData("没有可核验的已结束小时时段。")
    current = await _probe(session, profiles, day, day, cutoff)
    if not current:
        raise NoHourlyData("SparkX 尚未返回从美西当日午夜起可核验的整点数据。")
    first, last = dates["previous_window"]
    common = await _probe(session, profiles, first, last, current)
    if not common:
        raise NoComparisonHours("SparkX 前七日缺少从美西午夜起可核验的共同整点数据。")
    return common


def periods_observed(summary, dates, *, monitored=None):
    """Require current and seven comparison dates in complete, hour-capped AMS evidence."""
    day, cutoff = dates["report_date"], dates["cutoff_hour"]
    first, _ = dates["previous_window"]
    expected_profiles = set(monitored) if monitored is not None else None
    scopes, observed = {}, set()
    calls = zip(summary.get("tools_used") or (), summary.get("requests") or (), summary.get("evidence") or ())
    for tool, arguments, text in calls:
        if (tool != coverage.TOOL or not isinstance(arguments, dict) or arguments.get("factEntity") != "campaign"
                or arguments.get("timeGranularity") != "hourly"
                or arguments.get("filters") != {"hour": {"<": cutoff}}):
            continue
        selected, profiles = arguments.get("select"), arguments.get("profileIds")
        if not isinstance(selected, list) or "hour" not in selected or "date" not in selected:
            continue  # Day or campaign aggregates cannot establish that a bucket was present.
        if expected_profiles is not None and (not isinstance(profiles, list)
                or {client.pid(pid) for pid in profiles} != expected_profiles):
            continue
        start, end = coverage._day(arguments.get("dateStart")), coverage._day(arguments.get("dateEnd"))
        page = arguments.get("page", 1)
        if (start is None or end is None or not first <= start <= end <= day
                or (end - start).days >= 7 or type(page) is not int or not 1 <= page <= 500):
            continue
        rows, complete = coverage._result(text)
        buckets = _read_buckets(rows, start, end, cutoff) if rows is not None else None
        if buckets is None:
            continue
        scope = json.dumps({key: value for key, value in arguments.items() if key not in {"page", "userContext"}},
                           sort_keys=True)
        scopes.setdefault(scope, {})[page] = (complete, buckets)
    for pages in scopes.values():
        last = next((page for page in sorted(pages) if pages[page][0]), None)
        if last is None or any(page not in pages for page in range(1, last + 1)):
            continue
        for page in range(1, last + 1):
            observed.update(pages[page][1])
    return cutoff > 0 and _continuous_cutoff(observed, first, day, cutoff) == cutoff


def campaign_profiles(summary, dates, monitored):
    """Only report-day observations establish a current campaign, never its baseline."""
    day, cutoff = dates["report_date"], dates["cutoff_hour"]
    found = {}
    calls = zip(summary.get("tools_used") or (), summary.get("requests") or (), summary.get("evidence") or ())
    for tool, arguments, body in calls:
        if (tool != coverage.TOOL or not isinstance(arguments, dict) or arguments.get("factEntity") != "campaign"
                or arguments.get("timeGranularity") != "hourly" or not isinstance(arguments.get("filters"), dict)
                or arguments["filters"].get("hour") != {"<": cutoff}):
            continue
        start, end = coverage._day(arguments.get("dateStart")), coverage._day(arguments.get("dateEnd"))
        if start != day or end != day:
            continue
        profiles = arguments.get("profileIds")
        requested = {client.pid(pid) for pid in profiles} if isinstance(profiles, list) else set()
        if not requested or not requested <= monitored:
            continue
        rows, _ = coverage._result(body)
        for row in rows or ():
            # Aggregates can omit date/hour. Explicit buckets must agree with the request.
            if "date" in row and coverage._day(row["date"]) != day:
                continue
            if "hour" in row and ((hour := _hour(row["hour"])) is None or hour >= cutoff):
                continue
            pid, campaign = client.pid(row.get("profileId")), client.pid(row.get("campaignId"))
            if pid not in requested or campaign is None:
                continue
            found.setdefault(("id", campaign), set()).add(pid)
            name = row.get("campaignName")
            if isinstance(name, str) and (key := stores._look(name)):
                found.setdefault(("name", key), set()).add(pid)
                found.setdefault(("pair", f"{campaign}:{key}"), set()).add(pid)
    return found
