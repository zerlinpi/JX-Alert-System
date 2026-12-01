"""Build a single, roster-grouped Feishu table from the administrator review pages."""
import re

from jx_alert.notifications.cards import card_fits, shell, table

_HEADERS = ("店铺", "广告活动", "异常", "关键数据")
_MAX_PAGE_SIZE = 10  # Feishu's native table uses a fixed page size from 1 to 10.
_CONTINUATION = re.compile(r"(.+)（([1-9][0-9]*)/([1-9][0-9]*)）")
_OWNER = re.compile(r"\*\*([^*\r\n]+)\*\*")


def _card_number(title):
    match = _CONTINUATION.fullmatch(title)
    if match:
        base, page, count = match.groups()
        return base, int(page), int(count)
    return title, 1, 1


def _owner_page(elements):
    if len(elements) < 2 or elements[0].get("tag") != "markdown" or elements[1].get("tag") != "table":
        return None
    name = _OWNER.fullmatch(elements[0].get("content", ""))
    grid = elements[1]
    columns = grid["columns"]
    if not name or tuple(column["display_name"] for column in columns) != _HEADERS or not grid["rows"]:
        return None
    rows = [tuple(row[column["name"]] for column in columns) for row in grid["rows"]]
    return name[1], rows, elements[2:]


def _collect(values):
    title, _, _ = _card_number(values[0]["header"]["title"]["content"])
    owners, footer = [], []
    continuation = None
    for value in values:
        base, page, count = _card_number(value["header"]["title"]["content"])
        elements = value["body"]["elements"]
        if base == title + " · 复盘说明" and continuation is None:
            footer.extend(elements)
            continue
        if base != title or footer or page > count:
            return None
        owner = _owner_page(elements)
        if owner is None:
            return None
        name, rows, notes = owner
        if continuation is None and page == 1:
            owners.append((name, rows))
        elif continuation == (name, page, count):
            owners[-1][1].extend(rows)
        else:
            return None
        continuation = (name, page + 1, count) if page < count else None
        footer.extend(notes)
    if owners and continuation is None:
        return title, owners, footer
    return None


def combine(values):
    """Use Feishu's own arrows and pad short pages to keep the next operator on a new page."""
    if len(values) < 2:
        return values
    report = _collect(values)
    if report is None:
        return values

    title, owners, footer = report
    headers = ("运营", *_HEADERS)
    page_size = min(_MAX_PAGE_SIZE, max(len(rows) for _, rows in owners))
    rows = []
    for name, findings in owners:
        # Padding belongs only between owners. The final page need not be full.
        rows.extend([("",) * len(headers)] * (-len(rows) % page_size))
        rows.extend((name, *finding) for finding in findings)
    grid = table(headers, rows, page_size=page_size)
    grid["row_height"] = "high"
    result = shell(title, [grid, *footer], color=values[0]["header"]["template"])
    return [result] if card_fits(result) else values
