"""Feishu cards for DeepSeek's reports and answers, and the hourly alert table.

DeepSeek writes Markdown, like an agent answering in chat. Here it becomes Feishu
card 2.0 elements: Markdown tables become native table components, headings and
**bold** stay bold, lists and paragraphs stay text. Everything else is neutralised
by md_safe, so provider text (store or campaign names) and model output can never
inject @-mentions, links or HTML. Long reports are split over several cards.
The 运营 column is always the last column of a table (owner decision, Nov 2026),
whatever order the model wrote.
"""
import copy
import json
import re

from jx_alert.notifications.cards import MAX_MENTION_LINE_BYTES, card_fits, markdown, md_safe, shell, table

# Room for the send-time line "对应运营：<at id=…></at>（店铺） …" (see notifications.cards).
MENTION_RESERVE = 2048
# Feishu shows up to 50 columns; the daily store table has 15 since the owner's lead metrics (Nov 26 2026).
MAX_COLUMNS = 16
MAX_ROWS = 60
_SEPARATOR = re.compile(r"^\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)*\|?$")
_LINK = re.compile(r"\[([^\]\n]{1,200})\]\((?:https?://|mailto:)[^)\s]{1,500}\)")
_RULE = re.compile(r"^\s*(?:-{3,}|\*{3,}|_{3,})\s*$")
_OPERATOR = re.compile(r"(?:对应|负责)?运营(?:人员|负责人)?")
_BOLD = "＊＊"


def _cells(line):
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def column_order(headers):
    """Indexes of the columns to show: 运营 last, at most MAX_COLUMNS (运营 is kept when trimming)."""
    operator = [index for index, name in enumerate(headers) if _OPERATOR.fullmatch(name)][:2]
    rest = [index for index in range(len(headers)) if index not in operator]
    return rest[:MAX_COLUMNS - len(operator)] + operator


def _plain_cell(value):
    text = _LINK.sub(r"\1", value).replace("**", "").replace("`", "")
    return re.sub(r"<[^>]{0,200}>", "", text).strip() or "—"


def _line(line):
    """One Markdown line as safe card markdown: only **bold** survives as markup."""
    text = _LINK.sub(r"\1", line.rstrip())
    heading = re.match(r"^\s*#{1,6}\s+(.*)$", text)
    if heading:
        inner = md_safe(heading.group(1).replace("**", ""), len(text))
        return f"**{inner}**"
    quote = re.match(r"^\s*>\s?(.*)$", text)
    if quote:
        text = quote.group(1)
    bullet = re.match(r"^(\s*)[*+]\s+(.*)$", text)
    if bullet:
        text = f"{bullet.group(1)}- {bullet.group(2)}"
    safe = md_safe(text, len(text))
    # md_safe turned "**" into full-width stars; restore balanced pairs as bold.
    if safe.count(_BOLD) % 2 == 0:
        safe = safe.replace(_BOLD, "**")
    return safe


def markdown_elements(text):
    """Feishu elements for one Markdown document (tables, paragraphs, rules)."""
    lines = (text or "").replace("\r\n", "\n").split("\n")
    elements, paragraph, index, fenced = [], [], 0, False

    def flush():
        if paragraph:
            content = "\n".join(paragraph).strip("\n")
            if content.strip():
                elements.append(markdown(content))
            paragraph.clear()

    while index < len(lines):
        raw = lines[index]
        stripped = raw.strip()
        if stripped.startswith("```"):
            fenced = not fenced
            index += 1
            continue
        if (not fenced and stripped.startswith("|") and index + 1 < len(lines)
                and _SEPARATOR.match(lines[index + 1].strip())):
            flush()
            written = [_plain_cell(cell) for cell in _cells(stripped)]
            order = column_order(written)
            headers = [written[position] for position in order]
            rows = []
            index += 2
            while index < len(lines) and lines[index].strip().startswith("|"):
                cells = [_plain_cell(cell) for cell in _cells(lines[index])]
                cells = (cells + ["—"] * len(written))[:len(written)]
                rows.append([cells[position] for position in order])
                index += 1
            elements.extend(table(headers, rows[start:start + MAX_ROWS]) for start in range(0, len(rows), MAX_ROWS))
            continue
        if not fenced and _RULE.match(raw):
            flush()
            elements.append({"tag": "hr"})
        elif stripped:
            paragraph.append(_line(raw) if not fenced else md_safe(raw, len(raw)))
        else:
            flush()
        index += 1
    flush()
    return elements


def _split_markdown(content):
    """Use conservative chunks that fit in a card even when every character has four UTF-8 bytes."""
    limit = 2500
    while len(content) > limit:
        split = max(content.rfind(mark, limit // 2, limit) for mark in "\n。！？； ")
        split = split + 1 if split >= 0 else limit
        yield markdown(content[:split])
        content = content[split:]
    if content:
        yield markdown(content)


def _fit_element(element, fits):
    if fits([element]):
        yield element
        return
    if element["tag"] == "markdown":
        yield from _split_markdown(element["content"])
    elif element["tag"] == "table":
        rows = element["rows"]
        if len(rows) > 1:
            cut = len(rows) // 2
            for part in (rows[:cut], rows[cut:]):
                yield from _fit_element(
                    {**element, "rows": part, "page_size": min(element["page_size"], len(part))}, fits)
        elif rows:
            # A single wide row can exceed the wire budget on its own. Keep its
            # values together as text, with labels and safely escaped cells.
            lines = []
            for column in element["columns"]:
                label = column["display_name"]
                value = rows[0].get(column["name"], "—")
                lines.append(f"{md_safe(label, len(label))}：{md_safe(value, len(value))}")
            yield from _split_markdown("\n".join(lines))


def split_cards(title, elements, *, color="blue", reserve=MENTION_RESERVE, max_cards=None):
    """Paginate complete elements within the wire budget, including page numbering."""
    def fits(items, headroom):
        return card_fits(shell(f"{title}（99999/99999）", items, color), headroom)

    # Reserve mentions on a possibly oversized first element as well as in
    # the assembled first card. Remaining elements can use the full budget.
    ready = (part for index, element in enumerate(elements)
             for part in _fit_element(element, lambda items: fits(items, reserve if index == 0 else 0)))
    groups, current = [], []
    for element in ready:
        candidate = [*current, element]
        if current and not fits(candidate, reserve if not groups else 0):
            groups.append(current)
            current = [element]
        else:
            current = candidate
    if current:
        groups.append(current)
    if max_cards and len(groups) > max_cards:
        groups = groups[:max_cards]
        last = groups[-1]
        notice = markdown("回答只展示了一部分。缩小查询范围后可查看余下内容。")
        while last and not fits([*last, notice], reserve if max_cards == 1 else 0):
            last.pop()
        last.append(notice)
    if len(groups) == 1:
        return [shell(title, groups[0], color)]
    return [shell(f"{title}（{index}/{len(groups)}）", group, color) for index, group in enumerate(groups, 1)]


def report_cards(title, text, *, color="blue", reserve=MENTION_RESERVE, max_cards=None):
    """The report itself: no footer about where the data came from or how it was written (owner, Nov 2026)."""
    elements = markdown_elements(text)
    values = split_cards(title, elements, color=color, reserve=reserve, max_cards=max_cards)
    return values or [shell(title, [markdown("本次没有可展示的内容。")], color)]


# ---------------------------------------------------------------- hourly monitor

HOURLY_ORDER = ("high_spend_no_conversion", "high_spend_low_conversion", "low_spend_no_conversion",
                "low_spend_high_conversion")
HOURLY_LABELS = {"high_spend_no_conversion": "高花费无转化", "high_spend_low_conversion": "高花费低转化",
                 "low_spend_no_conversion": "低花费无转化", "low_spend_high_conversion": "低花费高转化"}
NO_CONVERSION = ("high_spend_no_conversion", "low_spend_no_conversion")


def _money(value):
    return "—" if value is None else f"${value:,.2f}"


def _count(value):
    return "—" if value is None else f"{value:,.0f}"


def _percent(value):
    return "—" if value is None else f"{value:.1f}%"


def hourly_title(day, time):
    return f"广告实时监控 · 美西 {day} {time}"


def hourly_lead(findings, *, scoped=False):
    """The first line of an hourly alert: what triggered, and what the campaigns without a single ad
    order have spent. No reader notes (owner, Nov 26 2026: 「今日数据仍在累计…金额 USD」 says nothing)."""
    stores = len({item["pid"] for item in findings})
    line = ("你负责的店铺中，" if scoped else "") + f"{stores} 个店铺 {len(findings)} 个广告活动触发提醒"
    wasted = [item for item in findings if item["category"] in NO_CONVERSION]
    if wasted:
        line += f"，其中 {len(wasted)} 个无转化活动共花费 {_money(sum(item['spend'] for item in wasted))}"
    return line + "。"


def hourly_card(findings, *, day, time, names, operators, scoped=False, cap=10):
    """The alert table of new findings, grouped by category; None when there is nothing to send.

    The title carries the marketplace day and time; the body is the lead line and the alerts.
    """
    if not findings:
        return None
    elements = [markdown(hourly_lead(findings, scoped=scoped))]
    headers = ["店铺", "广告活动", "花费", "点击", "广告订单", "ACOS", "CVR", "建议", "运营"]
    for code in HOURLY_ORDER:
        items = [item for item in findings if item["category"] == code]
        if not items:
            continue
        items.sort(key=lambda item: -item["spend"])
        rows = [(names.get(item["pid"], item["pid"]), item["campaign"], _money(item["spend"]), _count(item["clicks"]),
                 _count(item["orders"]), _percent(item["acos"]), _percent(item["cvr"]), item["suggestion"] or "—",
                 operators.get(item["pid"], "未映射运营")) for item in items[:cap]]
        elements += [markdown(f"**{HOURLY_LABELS[code]}（{len(items)}）**"), table(headers, rows)]
        if len(items) > cap:
            elements.append(markdown(f"另有 {len(items) - cap} 个{HOURLY_LABELS[code]}活动未展开。"))
    color = "red" if any(item["category"].startswith("high_spend") for item in findings) else "orange"
    value = shell(hourly_title(day, time), elements, color)
    if card_fits(value, MENTION_RESERVE):
        return value
    if cap > 1:
        return hourly_card(findings, day=day, time=time, names=names, operators=operators, scoped=scoped,
                           cap=cap // 2)
    # Preserve the alert summary and let the caller attach the detailed workbook.
    return shell(hourly_title(day, time), elements[:1], color)


# ---------------------------------------------------------------- the responsible operators

def operator_line(people, unmapped, *, markup=True, limit=6):
    """「对应运营：高爽（Campx、XPE）、皮泽霖（香港川页）；未映射运营：昌泉」, or "" when nobody is concerned.

    ``people`` and ``unmapped`` come from recipients.responsible. With ``markup`` the names are made
    safe for card markdown (they are provider text) and the line is shortened (fewer store names,
    then none) until it fits the room kept for the mention line; without it, plain text for Excel.
    """
    safe = (lambda text: md_safe(text, 60)) if markup else (lambda text: str(text)[:60])

    def listed(stores, cap):
        shown = "、".join(safe(store) for store in stores[:cap])
        return shown + (f" 等 {len(stores)} 家" if len(stores) > cap else "")

    line = ""
    for cap in (limit, 3, 0):
        parts = []
        if people:
            parts.append("对应运营：" + "、".join(safe(name) + (f"（{listed(stores, cap)}）" if cap else "")
                                                for name, stores in people))
        if unmapped:
            parts.append("未映射运营：" + listed(unmapped, cap or 3))
        line = "；".join(parts)
        if not markup or len(json.dumps(line, ensure_ascii=False).encode()) <= MAX_MENTION_LINE_BYTES:
            break
    return line


def with_operator_line(values, line):
    """Copies of the cards with ``line`` first on the first card (private lead copies, owner Nov 2026).

    A private copy gets no @-mention line at send time, so the room kept for it takes this line;
    when it still does not fit, the cards go out unchanged.
    """
    if not line or not values:
        return values
    first = copy.deepcopy(values[0])
    first["body"]["elements"].insert(0, markdown(line))
    return [first, *values[1:]] if card_fits(first) else values


# ---------------------------------------------------------------- console test sends

def test_copies(values, *, reserve=MENTION_RESERVE):
    """The previewed cards for a test send, unchanged (owner, Nov 2026: no 测试 wording in the message).

    Each copy must still fit Feishu's card limit, the first one with room for the @-mention line.
    """
    copies = []
    for index, value in enumerate(values):
        card = copy.deepcopy(value)
        if not card_fits(card, reserve if index == 0 else 0):
            raise ValueError("test card does not fit")
        copies.append(card)
    return copies
