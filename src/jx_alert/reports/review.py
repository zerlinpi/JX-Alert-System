"""Lay out the review by confirmed operator, with the analysis after the tables."""
from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass
import re

from jx_alert.notifications.cards import card_fits, markdown, md_safe, shell, table
from jx_alert.reports import cards, workbook
from jx_alert.sparkx import stores

_HEADERS = ("店铺", "广告活动", "异常", "关键数据")
_STORE = ("店铺", "店铺名", "店铺名称", "商城", "广告账户", "store", "storename", "profile", "profilename")
_PROFILE = ("店铺id", "账户id", "profileid")
_CAMPAIGN = ("广告活动", "广告活动名", "广告活动名称", "广告名称", "活动", "活动名", "活动名称",
             "campaign", "campaignname", "广告活动id", "campaignid")
_ISSUE = ("异常", "异常类型", "问题", "问题类型", "主要问题", "异常原因", "异常表现", "提醒类型", "类型")
_ADVICE = ("建议", "建议动作", "建议cpc", "建议出价", "处理建议", "优化建议", "处理动作")
_STORE_KEYS = set(_STORE + _PROFILE)
_CAMPAIGN_KEYS = set(_CAMPAIGN)
_OPERATOR = {"运营", "运营人", "运营人员", "运营负责人", "负责人", "对应运营", "operator", "owner"}
_METRICS = (
    (("当日花费", "当日广告花费", "本期花费", "广告花费", "花费", "spend"), "花费"),
    (("前7日日均花费", "前7天日均花费", "前7日均花费", "前七日日均花费", "基准日均花费", "日均花费"), "日均"),
    (("当日广告订单", "广告订单", "当日订单", "订单", "conversions"), "广告订单"),
    (("当日点击", "点击", "点击量", "clicks"), "点击"),
    (("当日acos", "本期acos", "acos"), "ACOS"),
    (("前7日acos", "前7天acos", "前七日acos", "基准acos"), "基准 ACOS"),
)
_PREFIX = re.compile(r"^\s*(?:[①②③④⑤⑥⑦⑧⑨⑩]|[一二三四五六七八九十0-9]+[、.．)）])\s*")
_COUNT = re.compile(r"\s*[(（]\s*\d+\s*[)）]\s*$")
_STRUCTURE = re.compile(r"最严重|异常店铺总览|店铺汇总|按问题类型|建议动作|复盘说明|复盘汇总")
_OVERVIEW = re.compile(r"店铺(?:总览|汇总|概览)|按店铺汇总")
_CRITICAL = re.compile(r"全店.{0,8}(?:零|无|0)\s*曝光|最严重")
_CATEGORY = re.compile(r"花费|转化|出单|停摆|曝光|异常|效率|上升|下降|恶化|机会|ACOS|CTR|CPC|CVR|ROAS",
                       re.IGNORECASE)
_PEOPLE = re.compile(r"^(?:对应(?:运营|负责人)|运营(?:人员|负责人)?|未映射运营)\s*[:：]")
_OPPORTUNITY = re.compile(r"机会|低花费高转化|低花费高订单")
_LIST_PREFIX = re.compile(r"^\s*(?:[-*+]\s+|[0-9]+(?:[)）．、]|\.(?!\d))\s*)")
_SUMMARY_HEADINGS = {"复盘说明", "复盘汇总", "复盘摘要", "异常摘要"}
_ACTION_HEADINGS = {"建议动作", "活动建议", "操作建议", "建议"}
_SENTENCES = re.compile(r"[^。！？]+[。！？]?")
_SUMMARY_LIMIT = 140
_BLANK = {"", "—", "-", "–", "无", "N/A"}
_ROWS_PER_CARD = 50


@dataclass
class Review:
    cards: list[dict]
    labels: list[str]
    scopes: list[tuple[str | None, list[str]]]
    workbook_text: str
    operator_copies: dict[str, tuple[list[dict], str, list[str]]]


@dataclass
class _Finding:
    pid: str | None
    compact: tuple[str, str, str, str]
    headers: list[str]
    row: list[str]
    advice: str


def _alias_index(roster, names, profiles):
    allowed = {str(pid) for pid in profiles}
    aliases = defaultdict(set)
    for pid in allowed & roster.keys():
        for alias in (names.get(pid), roster[pid].get("name")):
            if alias and (key := stores._look(alias)):
                aliases[key].add(pid)
                aliases[f"{key}{pid}"].add(pid)
        aliases[pid].add(pid)
    return aliases, allowed & roster.keys()


def _match(name, profile, aliases, allowed):
    matches = aliases.get(stores._look(name), set())
    if profile in allowed:
        return profile if name in _BLANK or profile in matches else None
    if profile not in _BLANK:
        return None
    return next(iter(matches)) if len(matches) == 1 else None


def _columns(headers):
    return {stores._look(label): position for position, label in enumerate(headers)}


def _value(columns, row, labels):
    return next((row[index] for label in labels if (index := columns.get(label)) is not None
                 and row[index] not in _BLANK), "—")


def _without_people(headers, rows):
    kept = [index for index, heading in enumerate(headers) if stores._look(heading) not in _OPERATOR]
    return [headers[index] for index in kept], [[row[index] for index in kept] for row in rows]


def _category(title):
    label = _COUNT.sub("", _PREFIX.sub("", title or "")).rstrip("：:").strip()
    return label if _CATEGORY.search(label) and not _STRUCTURE.search(label) else "—"


def _metrics(columns, row):
    facts = [f"{name} {value}" for labels, name in _METRICS if (value := _value(columns, row, labels)) != "—"]
    if not facts:
        return _value(columns, row, ("关键数据", "数据依据", "详细数据"))
    return "\n".join(" · ".join(facts[index:index + 2]) for index in range(0, len(facts), 2))


def _findings(text, roster, names, profiles):
    aliases, allowed = _alias_index(roster, names, profiles)
    blocks = workbook.blocks(text)
    campaign_rows, store_rows, notes = [], [], []
    for index, part in enumerate(blocks):
        if part[0] == "text":
            line = part[1]
            after = blocks[index + 1] if index + 1 < len(blocks) else None
            if _PEOPLE.match(line) or (_STRUCTURE.search(line) and part[2] and after and after[0] == "table"):
                continue
            if (_category(line) != "—" and after and after[0] == "table" and after[1] == line.rstrip("：:")
                    and _STORE_KEYS & _columns(after[2]).keys()):
                continue  # Its issue names or table heading will supply the context.
            notes.append(part)
            continue
        _, title, headers, rows = part
        columns = _columns(headers)
        detailed_headers, detailed_rows = _without_people(headers, rows)
        if not _STORE_KEYS & columns.keys():
            if detailed_headers:
                notes.append(("table", title, detailed_headers, detailed_rows))
            continue
        is_campaign = bool(_CAMPAIGN_KEYS & columns.keys())
        for row, detailed in zip(rows, detailed_rows):
            name = _value(columns, row, _STORE)
            profile = _value(columns, row, _PROFILE)
            pid = _match(name, profile, aliases, allowed)
            name = names.get(pid, roster[pid]["name"]) if pid else name
            activity = _value(columns, row, _CAMPAIGN)
            issue = _value(columns, row, _ISSUE)
            if issue == "—":
                issue = _category(title)
            if is_campaign and _OPPORTUNITY.search(issue) and not issue.startswith("机会"):
                issue = f"机会 · {issue}"
            finding = _Finding(pid, (name, activity, issue, _metrics(columns, row)),
                               detailed_headers, detailed, _value(columns, row, _ADVICE))
            if is_campaign:
                campaign_rows.append(finding)
            else:
                overview = bool(_OVERVIEW.search(title or "") and not _CRITICAL.search(issue))
                store_rows.append((finding, overview))
        if not is_campaign and _OVERVIEW.search(title or ""):
            # Store totals are kept in the full workbook. The card shows store-only
            # findings in the owner's table only when campaign rows don't cover them.
            notes.append(("store_table", title, detailed_headers, detailed_rows))
    covered = {finding.pid or stores._look(finding.compact[0]) for finding in campaign_rows
               if not _OPPORTUNITY.search(finding.compact[2])}
    findings = campaign_rows + [finding for finding, overview in store_rows
                                if not overview or (finding.pid or stores._look(finding.compact[0])) not in covered]
    return findings, notes, aliases, allowed


def _by_store(findings):
    grouped = {}
    for item in findings:
        key = item.pid or stores._look(item.compact[0])
        grouped.setdefault(key, []).append(item)
    return grouped.values()


def _owner_cards(title, label, rows, reserve):
    heading = markdown(f"**{md_safe(label, 48)}**")

    def make(values, suffix=""):
        grid = table(_HEADERS, values, page_size=8)
        grid["row_height"] = "high"
        return shell(title + suffix, [heading, grid], color="orange")

    chunks, current = [], []
    for row in rows:
        candidate = current + [row]
        if current and (len(candidate) > _ROWS_PER_CARD or not card_fits(make(candidate, "（999/999）"), reserve)):
            chunks.append(current)
            current = []
            reserve = 0
        current.append(row)
    if current:
        chunks.append(current)
    if len(chunks) == 1:
        return [make(chunks[0])]
    return [make(chunk, f"（{index}/{len(chunks)}）") for index, chunk in enumerate(chunks, 1)]


def _store_note(line, aliases, allowed):
    """Bind a labeled note to the authorized store, accommodating colons inside the name."""
    for stop in reversed(list(re.finditer(r"[:：]|的", line))):
        pid = _match(line[:stop.start()].strip(), "—", aliases, allowed)
        if pid and (detail := line[stop.end():].strip()):
            return pid, detail
    return None, line


def _brief_summary(line):
    if len(line) <= _SUMMARY_LIMIT:
        return line, ""
    boundary = max(line.rfind("，", 0, _SUMMARY_LIMIT), line.rfind("；", 0, _SUMMARY_LIMIT))
    return (line[:boundary] + "。", line[boundary + 1:].strip()) if boundary > 0 else ("", line)


def _note_layout(notes, findings, aliases, allowed):
    """Select brief prose for the card, retaining unmatched or extended source notes in Excel."""
    summary, details, appendix, seen = [], defaultdict(list), [], set()
    alert_stores = {item.pid for item in findings if not _OPPORTUNITY.search(item.compact[2])}
    structured = {item.pid for item in findings
                  if item.advice not in _BLANK and not _OPPORTUNITY.search(item.compact[2])}
    actions = False
    for part in notes:
        if part[0] != "text":
            appendix.append(part)
            continue
        original, heading = part[1:]
        line = _LIST_PREFIX.sub("", original)
        title = _PREFIX.sub("", line).rstrip(":：").strip()
        if title in _SUMMARY_HEADINGS | _ACTION_HEADINGS:
            actions = title in _ACTION_HEADINGS
            continue
        key = stores._look(line)
        if not key or key in seen:
            continue
        seen.add(key)
        pid, detail = _store_note(line, aliases, allowed)
        if pid in alert_stores and pid is not None and not _OPPORTUNITY.search(detail):
            if actions and pid in structured:
                appendix.append(("text", line, False))
            else:
                details[pid].append(detail)
            continue
        if actions or _LIST_PREFIX.match(original) or heading and _STRUCTURE.search(line) or pid is not None:
            appendix.append(("text", line, heading))
            continue
        for sentence in _SENTENCES.findall(line):
            sentence = sentence.strip()
            short, remaining = _brief_summary(sentence) if len(summary) < 2 else ("", sentence)
            if short:
                summary.append(short)
            if remaining:
                appendix.append(("text", remaining, False))
    return summary, details, appendix


def _store_sections(items, details):
    for group in _by_store(items):
        store = group[0].compact[0]
        reasons = list(dict.fromkeys(details.get(group[0].pid, ())))
        actions = list(dict.fromkeys((item.compact[1], item.advice) for item in group
                       if item.advice not in _BLANK and not _OPPORTUNITY.search(item.compact[2])))
        if reasons or actions:
            yield store, reasons, actions


def _footer(groups, labels, summary=(), details=None, *, private=False):
    """Grouped bottom matter. Each store gets a separate block and each operator a larger gap."""
    details = details or {}
    body = []
    for owner, items in groups.items():
        sections = list(_store_sections(items, details))
        if not sections:
            continue
        if not private:
            heading = markdown(f"**{md_safe(labels[owner], 48)}**")
            heading["margin"] = "16px 0px 0px 0px"
            body.append(heading)
        for store, reasons, actions in sections:
            notes = [markdown(f"**{md_safe(store, 70)}**")]
            notes[0]["margin"] = "4px 0px 0px 0px"
            notes.extend(markdown(md_safe(reason, 350)) for reason in reasons)
            for campaign, action in actions:
                label = "" if campaign in _BLANK else f"{md_safe(campaign, 140)}："
                notes.append(markdown(f"- {label}{md_safe(action, 350)}"))
            body.extend(notes)
    if not summary and not body:
        return []
    heading = "**活动建议**" if private else "**复盘说明**"
    return [markdown(heading), *(markdown(md_safe(line, _SUMMARY_LIMIT + 1)) for line in summary), *body]


def _append_footer(title, values, footer, *, reserve=0):
    """Append in place if the last page can fit the footer, or return its continuation pages."""
    if not footer:
        return []
    if values:
        last = values[-1]
        nodes = last["body"]["elements"]
        if card_fits(shell(last["header"]["title"]["content"], nodes + footer, "orange"), reserve):
            nodes.extend(footer)
            return []
    label = footer[0]["content"].strip("*")
    return cards.split_cards(f"{title} · {label}", footer[1:], color="orange", reserve=0, max_cards=len(footer))


def _markdown_table(headers, rows):
    def line(values):
        return "| " + " | ".join(str(value).replace("|", "｜").replace("\n", " ") for value in values) + " |"

    return [line(headers), line(["---"] * len(headers)), *(line(row) for row in rows), ""]


def _workbook(groups, labels, *, summary=(), details=None, appendix=()):
    lines = []
    for owner, findings in groups.items():
        lines += [f"**{labels[owner]}**", ""]
        for group in _by_store(findings):
            by_columns = defaultdict(list)
            for finding in group:
                headers, row = finding.headers, finding.row
                if len(headers) < cards.MAX_COLUMNS and not set(_ISSUE) & _columns(headers).keys():
                    headers, row = ["复盘问题", *headers], [finding.compact[2], *row]
                by_columns[tuple(headers)].append(row)
            for headers, rows in by_columns.items():
                lines += _markdown_table(headers, rows)
    if summary or details or appendix:
        lines += ["**复盘说明**", ""]
        for line in summary:
            lines += [line, ""]
        for owner, findings in groups.items():
            sections = [(store, reasons) for store, reasons, _ in _store_sections(findings, details or {})
                        if reasons]
            if sections:
                lines += ["", f"**{labels[owner]}**", ""]
                for store, reasons in sections:
                    lines += [f"**{store}**", *reasons, ""]
    table_titles = {part[1] for part in appendix if part[0] != "text"}
    for part in appendix:
        if part[0] == "text" and part[1].rstrip("：:") not in table_titles:
            lines += [f"**{part[1]}**" if part[2] else part[1], ""]
        elif part[0] != "text" and part[3]:
            if part[1]:
                lines += [f"**{part[1]}**", ""]
            lines += _markdown_table(part[2], part[3])
    return "\n".join(lines)


def _page_labels(label, pages):
    return ([f"{label}（{index}/{len(pages)}）" for index in range(1, len(pages) + 1)]
            if len(pages) > 1 else [label])


def prepare(text, *, title, roster, names, directory, profiles, flagged):
    """Group proven directory mappings and keep the model's prose below the data."""
    findings, notes, aliases, allowed = _findings(text, roster, names, profiles)
    summary, details, appendix = _note_layout(notes, findings, aliases, allowed)
    groups, owner_names = {}, {None: stores.UNMAPPED}
    for finding in findings:
        owners = stores.operators(directory, finding.pid) if finding.pid else []
        for owner in owners or [{"open_id": None, "name": stores.UNMAPPED}]:
            uid = owner["open_id"]
            name = stores.clean_name(owner["name"])
            if name and not name.startswith("ou_"):
                owner_names.setdefault(uid, name)
            groups.setdefault(uid, []).append(finding)
    if None in groups:
        groups[None] = groups.pop(None)

    values, labels, scopes, operator_copies = [], [], [], {}
    flagged = {str(pid) for pid in (flagged or ())}
    for owner, items in groups.items():
        items = [item for group in _by_store(items) for item in group]
        label = owner_names.setdefault(owner, "运营姓名未设置")
        mentioned = list(dict.fromkeys(item.pid for item in items
                                       if item.pid in flagged and not _OPPORTUNITY.search(item.compact[2])))
        spoken = (owner, mentioned) if owner and mentioned else (None, [])
        pages = _owner_cards(title, label, [item.compact for item in items],
                             cards.MENTION_RESERVE if mentioned and owner else 0)
        values.extend(pages)
        labels.extend(_page_labels(label, pages))
        scopes.extend([spoken, *[(None, []) for _ in pages[1:]]])
        private = [item for item in items if item.pid in flagged]
        if owner and private:
            private_pages = (deepcopy(pages) if len(private) == len(items)
                             else _owner_cards(title, label, [item.compact for item in private], 0))
            private_pages.extend(_append_footer(
                title, private_pages, _footer({owner: private}, owner_names, private=True)))
            affected = list(dict.fromkeys(item.pid for item in private))
            operator_copies[owner] = private_pages, _workbook({owner: private}, owner_names), affected

    reserve = cards.MENTION_RESERVE if scopes and scopes[-1][0] else 0
    pages = _append_footer(title, values, _footer(groups, owner_names, summary, details), reserve=reserve)
    if pages:
        values.extend(pages)
        labels.extend(_page_labels("复盘说明", pages))
        scopes.extend((None, []) for _ in pages)

    source = _workbook(groups, owner_names, summary=summary, details=details, appendix=appendix)
    return Review(values, labels, scopes, source, operator_copies)
