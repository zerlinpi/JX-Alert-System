"""The morning review uses a fixed local-time cutoff and SparkX hourly evidence."""
from datetime import datetime, time, timedelta
import json
from zoneinfo import ZoneInfo

from jx_alert.reports import coverage
from jx_alert.sparkx import client

BEIJING = ZoneInfo("Asia/Shanghai")
PACIFIC = ZoneInfo("America/Los_Angeles")
MORNING = time(8, 30)


class NoHourlyData(ValueError):
    """SparkX could not confirm an available completed hourly bucket."""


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


def _read_buckets(rows, start, end, cutoff):
    buckets = set()
    for row in rows:
        if not isinstance(row, dict):
            return None
        day, hour = coverage._day(row.get("date")), _hour(row.get("hour"))
        if day is None or not start <= day <= end or hour is None or hour >= cutoff:
            return None
        buckets.add((day, hour))
    return buckets


async def confirm_cutoff(session, dates, monitored):
    """Read only returned current-day hours below the latest elapsed whole hour."""
    day, cutoff = dates["report_date"], dates["cutoff_hour"]
    profiles = sorted({int(pid) for value in monitored if (pid := client.pid(value)) is not None})
    if not profiles or cutoff == 0:
        raise NoHourlyData("没有可核验的已结束小时时段。")
    result = await client.call(session, coverage.TOOL, {
        "userContext": "08:30 广告异常复盘，核对当日实际可用的完整小时",
        "factEntity": "campaign", "timeGranularity": "hourly",
        "dateStart": day.isoformat(), "dateEnd": day.isoformat(),
        "profileIds": profiles, "select": ["date", "hour"],
        "metrics": ["Impressions"], "filters": {"hour": {"<": cutoff}},
        "page": 1, "pageSize": 200,
    })
    data, meta = result.get("data"), result.get("meta")
    rows = data.get("rows") if isinstance(data, dict) else None
    complete = not (isinstance(meta, dict) and meta.get("hasNextPage") is True)
    buckets = _read_buckets(rows, day, day, cutoff) if isinstance(rows, list) and complete else None
    if not buckets:
        raise NoHourlyData("SparkX 尚未返回可核验的当日小时数据。")
    return max(hour for _, hour in buckets) + 1


def periods_observed(summary, dates, *, monitored=None):
    """Require current and seven comparison dates in complete, hour-capped AMS evidence."""
    day, cutoff = dates["report_date"], dates["cutoff_hour"]
    first, _ = dates["previous_window"]
    expected_profiles = set(monitored) if monitored is not None else None
    required = {day - timedelta(days=offset) for offset in range(8)}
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
    return required <= {date for date, _ in observed} and (day, cutoff - 1) in observed
