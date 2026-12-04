"""Keep each operator's records and explanation together in one Feishu message."""
import re

from jx_alert.notifications.cards import MAX_TABLES, card_fits, markdown, md_safe, shell

_HEADERS = ("店铺", "广告活动", "异常", "关键数据")
_TABLE_START = "| " + " | ".join(_HEADERS) + " |\n"
_OVERVIEW = "复盘概览"
# Feishu's Markdown renderer paginates tables at five data rows. Use exact-sized
# blocks so the only navigation needed to see an operator's notes is its arrow.
_ROWS_PER_TABLE = 5
_CONTINUATION = re.compile(r"(.+)（([1-9][0-9]*)/([1-9][0-9]*)）")
_OWNER = re.compile(r"\*\*([^*\r\n]+)\*\*")
_NOTES_HEADING = markdown("**复盘说明**")
_SCOPE_HEADING = markdown("**复盘范围**")


def _card_number(title):
    match = _CONTINUATION.fullmatch(title)
    if match:
        base, page, count = match.groups()
        return base, int(page), int(count)
    return title, 1, 1


def _owner_page(elements, *, allow_notes_only):
    if len(elements) < 2 or elements[0].get("tag") != "markdown":
        return None
    name = _OWNER.fullmatch(elements[0].get("content", ""))
    if not name:
        return None
    first = elements[1]
    if first.get("tag") == "table":
        columns = first["columns"]
        if tuple(column["display_name"] for column in columns) != _HEADERS or not first["rows"]:
            return None
        rows = [tuple(row[column["name"]] for column in columns) for row in first["rows"]]
        notes = elements[2:]
    elif (first == _SCOPE_HEADING or (allow_notes_only and first == _NOTES_HEADING)) and len(elements) > 2:
        rows, notes = [], elements[1:]
    else:
        return None
    if any(element.get("tag") not in {"markdown", "hr"} for element in notes):
        return None
    return name[1], rows, notes


def _collect(values):
    title, _, _ = _card_number(values[0]["header"]["title"]["content"])
    title = title.removesuffix(f" · {_OVERVIEW}")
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
        owner = _owner_page(elements, allow_notes_only=continuation is not None)
        if owner is None:
            return None
        name, rows, notes = owner
        if continuation is None and page == 1:
            owners.append((name, rows, notes))
        elif continuation == (name, page, count):
            _, previous_rows, previous_notes = owners[-1]
            previous_rows.extend(rows)
            if notes and previous_notes and notes[0] == previous_notes[0] and notes[0] in (_NOTES_HEADING, _SCOPE_HEADING):
                notes = notes[1:]
            previous_notes.extend(notes)
        else:
            return None
        continuation = (name, page + 1, count) if page < count else None
    if (owners or overview) and continuation is None:
        return title, owners, overview
    return None


def _markdown_tables(rows, page_size=_ROWS_PER_TABLE):
    def line(cells):
        return "| " + " | ".join(cells) + " |"

    heading = [line(_HEADERS), line(("---",) * len(_HEADERS))]
    for start in range(0, len(rows), page_size):
        values = [
            line(" · ".join(md_safe(cell, 500).splitlines()) for cell in row)
            for row in rows[start:start + page_size]
        ]
        yield markdown("\n".join([*heading, *values]))


def _panel(name, elements):
    # Native table components cannot be nested in a Feishu 2.0 collapsible panel.
    # Rich-text tables use Markdown inside a supported container child instead.
    return {
        "tag": "collapsible_panel",
        "expanded": False,
        "header": {
            "title": {"tag": "plain_text", "content": name},
            "icon": {"tag": "standard_icon", "token": "down-small-ccm_outlined", "size": "16px 16px"},
            "icon_position": "right",
            "icon_expanded_angle": -180,
        },
        "border": {"color": "grey", "corner_radius": "5px"},
        "elements": elements,
    }


def _pack(items, fits):
    """Split into ordered batches that fit, or return None if a single item is too large."""
    groups, current = [], []
    for item in items:
        if not fits([item]):
            return None
        if current and not fits([*current, item]):
            groups.append(current)
            current = []
        current.append(item)
    if current:
        groups.append(current)
    return groups


def _fits(value):
    """Count rendered Markdown tables, which the native-card check cannot see."""
    return card_fits(value) and sum(
        child.get("tag") == "markdown" and child.get("content", "").startswith(_TABLE_START)
        for panel in value["body"]["elements"] for child in panel["elements"]
    ) <= MAX_TABLES


def combine(values):
    """Render the review as initially collapsed sections, splitting oversized messages without opening them."""
    if not values:
        return values
    report = _collect(values)
    if report is None:
        return values

    title, owners, overview = report
    color = values[0]["header"]["template"]
    test_title = f"{title}（999/999）"

    def fits(elements):
        return _fits(shell(test_title, elements, color))

    if overview:
        owners.append((_OVERVIEW, [], overview))
    panels = []
    for name, rows, notes in owners:
        def section_fits(elements):
            return fits([_panel(name, elements)])

        parts = _pack([*_markdown_tables(rows), *notes], section_fits)
        if parts is None:
            parts = _pack([*_markdown_tables(rows, 1), *notes], section_fits)
        if parts is None:
            return values
        panels.extend(_panel(name if len(parts) == 1 else f"{name}（{index}/{len(parts)}）", elements)
                      for index, elements in enumerate(parts, 1))
    messages = _pack(panels, fits)
    if not messages:
        return values
    if len(messages) == 1:
        return [shell(title, messages[0], color)]
    return [shell(f"{title}（{index}/{len(messages)}）", elements, color)
            for index, elements in enumerate(messages, 1)]
