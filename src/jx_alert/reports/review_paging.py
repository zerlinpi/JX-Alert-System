"""Keep each operator's records and explanation together in one Feishu message."""
import re

from jx_alert.notifications.cards import card_fits, markdown, md_safe, shell

_HEADERS = ("店铺", "广告活动", "异常", "关键数据")
_OVERVIEW = "复盘概览"
# Feishu's Markdown renderer paginates tables at five data rows. Use exact-sized
# blocks so the only navigation needed to see an operator's notes is its arrow.
_ROWS_PER_TABLE = 5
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
    notes = elements[2:]
    if any(element.get("tag") not in {"markdown", "hr"} for element in notes):
        return None
    return name[1], rows, notes


def _collect(values):
    title, _, _ = _card_number(values[0]["header"]["title"]["content"])
    owners, overview = [], []
    continuation = None
    for value in values:
        base, page, count = _card_number(value["header"]["title"]["content"])
        elements = value["body"]["elements"]
        if base == f"{title} · {_OVERVIEW}" and continuation is None:
            if any(element.get("tag") not in {"markdown", "hr"} for element in elements):
                return None
            overview.extend(elements)
            continue
        if base != title or overview or page > count:
            return None
        owner = _owner_page(elements)
        if owner is None:
            return None
        name, rows, notes = owner
        if continuation is None and page == 1:
            owners.append((name, rows, notes))
        elif continuation == (name, page, count):
            _, previous_rows, previous_notes = owners[-1]
            previous_rows.extend(rows)
            if notes and previous_notes and notes[0] == previous_notes[0] == markdown("**复盘说明**"):
                notes = notes[1:]
            previous_notes.extend(notes)
        else:
            return None
        continuation = (name, page + 1, count) if page < count else None
    if owners and continuation is None:
        return title, owners, overview
    return None


def _markdown_tables(rows):
    def line(cells):
        return "| " + " | ".join(cells) + " |"

    heading = [line(_HEADERS), line(("---",) * len(_HEADERS))]
    for start in range(0, len(rows), _ROWS_PER_TABLE):
        values = [
            line(" · ".join(md_safe(cell, 500).splitlines()) for cell in row)
            for row in rows[start:start + _ROWS_PER_TABLE]
        ]
        yield markdown("\n".join([*heading, *values]))


def _panel(name, elements, *, expanded=False):
    # Native table components cannot be nested in a Feishu 2.0 collapsible panel.
    # Rich-text tables use Markdown inside a supported container child instead.
    return {
        "tag": "collapsible_panel",
        "expanded": expanded,
        "header": {
            "title": {"tag": "plain_text", "content": name},
            "icon": {"tag": "standard_icon", "token": "down-small-ccm_outlined", "size": "16px 16px"},
            "icon_position": "right",
            "icon_expanded_angle": -180,
        },
        "border": {"color": "grey", "corner_radius": "5px"},
        "elements": elements,
    }


def combine(values):
    """Expand an operator's table and its own evidence together, with no padded rows."""
    if len(values) < 2:
        return values
    report = _collect(values)
    if report is None:
        return values

    title, owners, overview = report
    panels = [
        _panel(name, [*_markdown_tables(rows), *notes], expanded=index == 0)
        for index, (name, rows, notes) in enumerate(owners)
    ]
    if overview:
        panels.append(_panel(_OVERVIEW, overview))
    result = shell(title, panels, color=values[0]["header"]["template"])
    return [result] if card_fits(result) else values
