"""Lay out the review by confirmed operator, with the analysis after the tables."""
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
import re

from jx_alert.notifications.cards import card_fits, markdown, md_safe, shell, table
from jx_alert.reports import cards, workbook
from jx_alert.sparkx import stores

_HEADERS = ("店铺", "广告活动", "异常", "关键数据")
_STORE = ("店铺", "店铺名", "店铺名称", "商城", "广告账户", "store", "storename", "profile", "profilename")
_PROFILE = ("店铺id", "账户id", "profileid")
_CAMPAIGN_NAME = ("广告活动", "广告活动名", "广告活动名称", "广告名称", "活动", "活动名", "活动名称",
                  "campaign", "campaignname")
_CAMPAIGN_ID = ("广告活动id", "campaignid", "活动id")
_CAMPAIGN = _CAMPAIGN_NAME + _CAMPAIGN_ID
_ISSUE = ("异常", "异常类型", "问题", "问题类型", "主要问题", "异常原因", "异常表现", "提醒类型", "类型")
_ADVICE = ("建议", "建议动作", "建议cpc", "建议出价", "处理建议", "优化建议", "处理动作")
_STORE_KEYS = set(_STORE + _PROFILE)
_CAMPAIGN_KEYS = set(_CAMPAIGN)
_OPERATOR = {"运营", "运营人", "运营人员", "运营负责人", "负责人", "对应运营", "operator", "owner"}
_SPEND = ("当日花费", "当日广告花费", "本期花费", "广告花费", "花费", "spend")
_AVG_SPEND = ("前7日日均花费", "前7天日均花费", "前7日均花费", "前七日日均花费", "基准日均花费", "日均花费")
_ORDERS = ("当日广告订单", "广告订单", "当日订单", "订单", "conversions")
_CLICKS = ("当日点击", "点击", "点击量", "clicks")
_ACOS = ("当日acos", "本期acos", "acos")
_BASE_ACOS = ("前7日acos", "前7天acos", "前七日acos", "基准acos")
_METRICS = ((_SPEND, "花费"), (_AVG_SPEND, "日均"), (_ORDERS, "广告订单"), (_CLICKS, "点击"),
            (_ACOS, "ACOS"), (_BASE_ACOS, "基准 ACOS"))
_SALES = ("当日广告销售额", "当日广告销售", "广告销售额", "销售额", "sales")
_AVG_SALES = ("前7日日均广告销售额", "前7日日均销售额", "前7天日均销售额", "基准日均销售额")
_PRODUCT = ("主推产品", "主推asin", "产品asin", "asin")
_HISTORY = ("产品历史", "产品30天历史", "主推产品历史", "产品30天数据")
_EVIDENCE = ("异常依据", "复盘依据", "判断依据")
_FREE_METRICS = ("关键数据", "数据依据", "详细数据")
_HISTORY_METRIC = re.compile(
    r"(?<![A-Za-z0-9_])(CVR|ACOS|CPA|广告订单|广告销售额|花费|点击)"
    r"\s*(?:[:：为=]\s*)?(\$?\s*\d+(?:,\d{3})*(?:\.\d+)?\s*%?)", re.IGNORECASE)
_ASIN = re.compile(r"(?<![A-Za-z0-9])(?:B[A-Z0-9]{9}|\d{10})(?![A-Za-z0-9])")
_FIGURE = re.compile(r"[+-]?\s*[$¥￥]?\s*\d+(?:,\d{3})*(?:\.\d+)?\s*(?:%|元|单|次)?")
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
_REVIEW_TITLE = re.compile(r"广告异常复盘(?:\s*[·：:]?\s*(?:\d{4}[-/年])?\d{1,2}[-/月]\d{1,2}日?)?")
_BLANK = {"", "—", "-", "–", "无", "N/A"}
_ROWS_PER_CARD = 50
_NOTE_CHARS = 1200
_NUMBER = r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)"
_OVERVIEW_NUMBERS = {
    "amount": re.compile(rf"(?:(?:USD|美元|美金)\s*)?\$?\s*({_NUMBER}(?:\.[0-9]+)?)\s*(?:USD|美元|美金)?", re.I),
    "orders": re.compile(rf"({_NUMBER})(?:\.0+)?\s*(?:单|个广告订单)?"),
    "clicks": re.compile(rf"({_NUMBER})(?:\.0+)?\s*(?:次|次点击)?"),
    "impressions": re.compile(rf"({_NUMBER})(?:\.0+)?\s*(?:次|次曝光)?"),
    "rate": re.compile(rf"({_NUMBER}(?:\.[0-9]+)?)\s*%"),
}
_OVERVIEW_FIELDS = ((_SPEND, "amount"), (_AVG_SPEND, "amount"), (_ORDERS, "orders"), (_CLICKS, "clicks"),
                    (_SALES, "amount"), (_AVG_SALES, "amount"), (_ACOS, "rate"), (_BASE_ACOS, "rate"))
_CURRENCY = ("currency", "currencycode", "币种", "货币", "货币代码")
_UNLISTED = "本次复盘未列出以下店铺的异常活动。"
_UNRESOLVED = "店铺归属待核对"


@dataclass
class Review:
    cards: list[dict]
    labels: list[str]
    scopes: list[tuple[str | None, list[str]]]
    workbook_text: str
    operator_copies: dict[str, tuple[list[dict], str, list[str]]]
    affected_profiles: list[str]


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
    # Resolve collisions against the roster before limiting delivery to monitored stores.
    for pid in roster:
        for alias in (names.get(pid), roster[pid].get("name")):
            if alias and (key := stores._look(alias)):
                aliases[key].add(pid)
                aliases[f"{key}{pid}"].add(pid)
        aliases[pid].add(pid)
    return aliases, allowed & roster.keys()


def _match(name, profile, aliases, allowed, *, evidence=None, require_unique=False):
    matches = aliases.get(stores._look(name), set())
    if evidence is not None:
        matches = matches & evidence
    if profile not in _BLANK:
        if profile not in allowed or (evidence is not None and profile not in evidence):
            return None
        # A model-supplied profile ID cannot break a campaign name collision.
        if require_unique and len(evidence if name in _BLANK else matches) != 1:
            return None
        return profile if name in _BLANK or profile in matches else None
    return next(iter(matches & allowed), None) if len(matches) == 1 else None


def _columns(headers):
    return {stores._look(label): position for position, label in enumerate(headers)}


def _value(columns, row, labels):
    return next((row[index] for label in labels if (index := columns.get(label)) is not None
                 and row[index] not in _BLANK), "—")


def _has_alert(item):
    issue = item.compact[2]
    return issue not in _BLANK and not _OPPORTUNITY.search(issue)


def _without_routing_columns(headers, rows):
    internal = _OPERATOR | set(_PROFILE)
    kept = [index for index, heading in enumerate(headers) if stores._look(heading) not in internal]
    return [headers[index] for index in kept], [[row[index] for index in kept] for row in rows]


def _category(title):
    label = _COUNT.sub("", _PREFIX.sub("", title or "")).rstrip("：:").strip()
    return label if _CATEGORY.search(label) and not _STRUCTURE.search(label) else "—"


def _metrics(columns, row, *, private=False):
    facts = [f"{name} {value}" for labels, name in _METRICS if (value := _value(columns, row, labels)) != "—"
             and (not private or _FIGURE.fullmatch(value))]
    if not facts:
        return "—" if private else _value(columns, row, _FREE_METRICS)
    return "\n".join(" · ".join(facts[index:index + 2]) for index in range(0, len(facts), 2))


def _campaign_scope(name, campaign_id, campaign_profiles):
    """A supplied source index must support the reported activity in its store."""
    if campaign_id in _BLANK:
        return campaign_profiles.get(("name", stores._look(name)), set())
    if name in _BLANK:
        return campaign_profiles.get(("id", campaign_id), set())
    return campaign_profiles.get(("pair", f"{campaign_id}:{stores._look(name)}"), set())


def _findings(text, roster, names, profiles, campaign_profiles=None):
    aliases, allowed = _alias_index(roster, names, profiles)
    blocks = workbook.blocks(text)
    campaign_rows, store_rows, notes = [], [], []
    unobserved = set()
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
        detailed_headers, detailed_rows = _without_routing_columns(headers, rows)
        if not _STORE_KEYS & columns.keys():
            if detailed_headers:
                notes.append(("table", title, detailed_headers, detailed_rows))
            continue
        is_campaign = bool(_CAMPAIGN_KEYS & columns.keys())
        for row, detailed in zip(rows, detailed_rows):
            name = _value(columns, row, _STORE)
            profile = _value(columns, row, _PROFILE)
            evidence = None
            campaign_id = _value(columns, row, _CAMPAIGN_ID)
            if is_campaign and campaign_profiles is not None:
                campaign_name = _value(columns, row, _CAMPAIGN_NAME)
                evidence = _campaign_scope(campaign_name, campaign_id, campaign_profiles)
                # A current ID with a conflicting name is for the lead to resolve. Without
                # even a current identity, the row is not a finding for any recipient.
                if not evidence and not campaign_profiles.get(("id", campaign_id)):
                    if campaign_id not in _BLANK:
                        unobserved.add(campaign_id)
                    if campaign_name not in _BLANK and ("name", stores._look(campaign_name)) not in campaign_profiles:
                        unobserved.add(campaign_name)
                    continue
            pid = _match(name, profile, aliases, allowed, evidence=evidence,
                         require_unique=evidence is not None and campaign_id in _BLANK)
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
    if unobserved:
        # A store can have valid current rows as well. Don't reintroduce a rejected
        # campaign in its separate narrative or action list.
        terms = "|".join(map(re.escape, unobserved))
        rejected = re.compile(rf"(?<![a-z0-9.$])(?:{terms})(?![a-z0-9])", re.I)
        notes = [part for part in notes if part[0] != "text" or not rejected.search(part[1])]
    return findings, notes, aliases, allowed


def _by_store(findings):
    grouped = {}
    for item in findings:
        key = item.pid or stores._look(item.compact[0])
        grouped.setdefault(key, []).append(item)
    return grouped.values()


def _numbered_cards(title, pages):
    return [shell(title + (f"（{index}/{len(pages)}）" if len(pages) > 1 else ""), page, color="orange")
            for index, page in enumerate(pages, 1)]


def _owner_cards(title, label, items, *, details=None, private=False, reserve=0):
    heading = markdown(f"**{md_safe(label, 48)}**")
    pages, shown_stores = [], set()

    def elements(values):
        rows = [(*item.compact[:3], _metrics(_columns(item.headers), item.row, private=True))
                if private else item.compact for item in values]
        grid = table(_HEADERS, rows, page_size=8)
        grid["row_height"] = "high"
        return [heading, grid, *_footer(values, details, shown_stores, private=private)]

    def fits(page):
        return card_fits(shell(title + "（999/999）", page, color="orange"), 0 if pages else reserve)

    def finish(values):
        page = elements(values)
        if fits(page):
            pages.append(page)
        else:
            # A single activity can have enough notes to fill several cards.
            # Keep its table once, then continue the notes under the same owner.
            _, grid, section, *notes = page
            part = [heading, grid]
            for note in notes:
                candidate = [*part, note] if section in part else [*part, section, note]
                if fits(candidate):
                    part = candidate
                else:
                    pages.append(part)
                    part = [heading, section, note]
            pages.append(part)
        shown_stores.update(item.pid for item in values)

    current = []
    for item in items:
        candidate = current + [item]
        if current and (len(candidate) > _ROWS_PER_CARD or not fits(elements(candidate))):
            finish(current)
            current = []
        current.append(item)
    if current:
        finish(current)
    return _numbered_cards(title, pages)


def _store_note(line, aliases, allowed):
    """Bind a labeled note to the authorized store, accommodating colons inside the name."""
    for stop in reversed(list(re.finditer(r"[:：]|的", line))):
        pid = _match(line[:stop.start()].strip(), "—", aliases, allowed)
        if pid and (detail := line[stop.end():].strip()):
            return pid, detail
    return None, line


def _note_layout(notes, findings, aliases, allowed):
    """Keep attributed notes with their store; Excel also retains supplementary tables and actions."""
    details, appendix, seen = defaultdict(list), [], set()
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
        if _REVIEW_TITLE.fullmatch(title):
            continue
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
        if actions or pid is not None or (_LIST_PREFIX.match(original) and re.search(r"[:：]", line)):
            appendix.append(("text", line, heading))
    return details, appendix


def _overview_number(value, kind):
    """Parse a single unsigned figure from the USD campaign report; preserve unknowns."""
    if len(value) > 32:
        return None
    found = _OVERVIEW_NUMBERS[kind].fullmatch(value)
    return Decimal(found[1].replace(",", "")) if found else None


def _campaign_evidence(grouped):
    # Older reports contain names only. Resolve them to an ID only when the
    # same store and exact name identify a single campaign in this report.
    campaigns_by_id = defaultdict(list)
    for (pid, name), group in grouped.items():
        keyed = [(_value(_columns(item.headers), item.row, _CAMPAIGN_ID), item)
                 for item in group]
        ids = {cid for cid, _ in keyed if cid not in _BLANK}
        for cid, item in keyed:
            if cid not in _BLANK:
                key = ("id", cid)
            elif len(ids) > 1:
                continue
            else:
                key = ("id", next(iter(ids))) if ids else ("name", name)
            campaigns_by_id[(pid, key)].append(item)

    campaigns = []
    for group in campaigns_by_id.values():
        # A campaign can be flagged under multiple issue headings. Conflicting
        # figures for the same identity cannot safely be counted or ranked.
        measures = defaultdict(set)
        for item in group:
            columns = _columns(item.headers)
            if columns.keys() & _CURRENCY and _value(columns, item.row, _CURRENCY).upper() not in {"USD", "美元", "美金"}:
                measures.clear()
                break
            for labels, kind in _OVERVIEW_FIELDS:
                value = _overview_number(_value(columns, item.row, labels), kind)
                if value is not None:
                    measures[labels].add(value)
        if measures.keys() & {_SPEND, _SALES, _ACOS} and all(len(values) == 1 for values in measures.values()):
            issues = "、".join(dict.fromkeys(item.compact[2] for item in group))
            campaigns.append((group[0], issues, {key: next(iter(values)) for key, values in measures.items()}))
    return campaigns


def _overview(findings):
    """Compare the same campaign rows, before expanding a store to its operators."""
    grouped = defaultdict(list)
    outages = {}
    for item in findings:
        store, campaign, issue, _ = item.compact
        if not item.pid or issue in _BLANK or _OPPORTUNITY.search(issue):
            continue
        if campaign not in _BLANK:
            grouped[(item.pid, campaign)].append(item)
        elif _CRITICAL.search(issue):
            impressions = _value(_columns(item.headers), item.row, ("当日曝光", "当日曝光量", "曝光", "曝光量"))
            if _overview_number(impressions, "impressions") == 0:
                outages[item.pid] = store
    campaigns = _campaign_evidence(grouped)

    lines = []
    if outages:
        names = "、".join(store[:70] for store in list(outages.values())[:3])
        tail = f"等 {len(outages)} 家店铺" if len(outages) > 3 else ""
        lines.append(f"{names}{tail}当日全店广告曝光为 0。")
    comparable = [m for _, _, m in campaigns if _SPEND in m and _AVG_SPEND in m]
    if comparable:
        current = sum(m[_SPEND] for m in comparable)
        previous = sum(m[_AVG_SPEND] for m in comparable)
        delta = f"，变化 {(current / previous - 1) * 100:+.1f}%" if previous else ""
        lines.append(f"{len(comparable)} 个可比异常活动当日合计花费 ${current:,.2f}，"
                     f"前 7 日日均 ${previous:,.2f}{delta}。")
    zero_orders = [m[_SPEND] for _, _, m in campaigns if m.get(_ORDERS) == 0 and m.get(_SPEND, 0) > 0]
    if zero_orders:
        lines.append(f"{len(zero_orders)} 个活动当日有花费、广告订单为 0，合计花费 ${sum(zero_orders):,.2f}。")
    # Bound the overview without truncating the operator sections or their workbooks.
    ranked = sorted(campaigns, key=lambda entry: entry[2].get(_SPEND, -1), reverse=True)
    for item, issues, m in ranked[:3]:
        facts = []
        for current, previous, label in ((_SPEND, _AVG_SPEND, "当日花费"), (_SALES, _AVG_SALES, "当日广告销售额")):
            if current in m:
                baseline = f"（前 7 日日均 ${m[previous]:,.2f}）" if previous in m else ""
                facts.append(f"{label} ${m[current]:,.2f}{baseline}")
        if _ACOS in m:
            delta = f"（较前 7 日 {m[_ACOS] - m[_BASE_ACOS]:+.1f} 个百分点）" if _BASE_ACOS in m else ""
            facts.append(f"当日 ACOS {m[_ACOS]:f}%{delta}")
        facts.extend(f"{m[key]:,.0f} {unit}" for key, unit in ((_CLICKS, "次点击"), (_ORDERS, "个广告订单")) if key in m)
        if facts:
            store, campaign = item.compact[:2]
            lines.append(f"{store[:70]} · {campaign[:140]}（{issues[:75]}）：{'，'.join(facts)}。")
    return lines


def _store_sections(items, details):
    for group in _by_store(items):
        reasons = list(dict.fromkeys(details.get(group[0].pid, ())))
        yield group[0].compact[0], reasons, group


def _history_values(text):
    metrics = "，".join(dict.fromkeys(f"{key.upper()} {value.strip()}"
                                     for key, value in _HISTORY_METRIC.findall(text)))
    return metrics or ("样本不足" if "样本不足" in text else "")


def _review_facts(columns, row):
    def joined(metrics):
        return "，".join(f"{name} {md_safe(value, 45)}" for labels, name in metrics
                        if _FIGURE.fullmatch(value := _value(columns, row, labels)))

    today = joined(((_SPEND, "花费"), (_SALES, "广告销售额"), (_ORDERS, "广告订单"),
                    (_CLICKS, "点击"), (_ACOS, "ACOS")))
    previous = joined(((_AVG_SPEND, "日均花费"), (_AVG_SALES, "日均广告销售额"), (_BASE_ACOS, "ACOS")))
    history = _history_values(_value(columns, row, _HISTORY))
    product = _ASIN.search(_value(columns, row, _PRODUCT))
    history_label = f"主推产品 {product[0]} 的历史 30 天" if product else "产品历史 30 天"
    return [f"{label}：{values}" for label, values in (("当日", today), ("前 7 日", previous), (history_label, history))
            if values]


def _note_text(value):
    return md_safe(value, len(value))


def _note_chunks(text, limit=_NOTE_CHARS):
    """Split escaped text into card components, preferring sentence boundaries."""
    while len(text) > limit:
        stop = max(text.rfind(mark, limit // 2, limit) for mark in "。！？；\n ")
        stop = stop + 1 if stop >= 0 else limit
        yield text[:stop]
        text = text[stop:]
    if text:
        yield text


def _joined_note_chunks(paragraphs):
    """Keep short activity notes together and split longer ones between paragraphs."""
    current = ""
    for line in paragraphs:
        separator = "\n\n" if current else ""
        for chunk in _note_chunks(line):
            combined = current + separator + chunk
            if len(combined) > _NOTE_CHARS:
                yield current
                current = chunk
            else:
                current = combined
            separator = ""
    if current:
        yield current


def _activity_note(item, reasons, *, private):
    campaign, issue = item.compact[1:3]
    if _OPPORTUNITY.search(issue):
        return ()
    columns = _columns(item.headers)
    facts = _review_facts(columns, item.row)
    evidence = _value(columns, item.row, _EVIDENCE) if not private else "—"
    if not any((facts, evidence not in _BLANK, item.advice not in _BLANK)):
        return ()
    if campaign not in _BLANK:
        lines = [f"**{chunk}**" for chunk in _note_chunks(_note_text(campaign), _NOTE_CHARS - 4)]
    else:
        lines = []
    if issue not in _BLANK:
        lines.append(f"异常：{_note_text(issue)}")
    lines.extend(facts)
    if evidence not in _BLANK and stores._look(evidence) not in reasons:
        lines.append(f"补充依据：{_note_text(evidence)}")
    if item.advice not in _BLANK:
        lines.append(f"建议动作：{_note_text(item.advice)}")
    return tuple(lines)


def _footer(items, details, shown_stores, *, private=False):
    """Place each store's notes below the activities on this owner's page."""
    body = []
    for store, reasons, group in _store_sections(items, details or {}):
        described = {stores._look(reason) for reason in reasons}
        activity_notes = list(dict.fromkeys(note for item in group
                                            if (note := _activity_note(item, described, private=private))))
        if group[0].pid in shown_stores:
            reasons = []
        if not reasons and not activity_notes:
            continue
        heading = markdown(f"**{md_safe(store, 70)}**")
        heading["margin"] = "4px 0px 0px 0px"
        body.append(heading)
        for reason in reasons:
            body.extend(markdown(chunk) for chunk in _note_chunks(_note_text(reason)))
        for note in activity_notes:
            body.extend(markdown(chunk) for chunk in _joined_note_chunks(note))
    return [markdown("**复盘说明**"), *body] if body else []


def _markdown_table(headers, rows):
    def line(values):
        return "| " + " | ".join(str(value).replace("|", "｜").replace("\n", " ") for value in values) + " |"

    return [line(headers), line(["---"] * len(headers)), *(line(row) for row in rows), ""]


def _workbook(groups, labels, *, summary=(), details=None, appendix=(), private=False):
    lines = []
    for owner, findings in groups.items():
        lines += [f"**{labels[owner]}**", ""]
        for group in _by_store(findings):
            by_columns = defaultdict(list)
            for finding in group:
                headers, row = finding.headers, finding.row
                if private:
                    scoped = [(key, (_history_values(value) or "—") if stores._look(key) in _HISTORY else value)
                              for key, value in zip(headers, row) if stores._look(key) not in _EVIDENCE + _FREE_METRICS]
                    headers = [key for key, _ in scoped]
                    row = [value for _, value in scoped]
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


def _status_copy(title, label, shop_names):
    """Send the scoped status if this operator has no resolved findings in the review."""
    label_line = markdown(f"**{md_safe(label, 48)}**")
    scope_heading = markdown("**复盘范围**")
    elements = [markdown(_UNLISTED), *(markdown(part) for part in _note_chunks(
        "、".join(_note_text(name) for name in shop_names)))]
    parts, current = [], []
    for element in elements:
        if current and not card_fits(shell(f"{title}（999/999）",
                                           [label_line, scope_heading, *current, element], "orange")):
            parts.append(current)
            current = []
        current.append(element)
    parts.append(current)
    pages = _numbered_cards(title, [[label_line, scope_heading, *items] for items in parts])
    excel = "\n\n".join((f"**{label}**", "**复盘范围**", _UNLISTED, "、".join(shop_names)))
    return pages, excel


def _private_copies(title, roster, names, directory, allowed, groups, owner_names):
    profiles_by_owner = defaultdict(list)
    for pid in sorted(allowed, key=int):
        for owner in stores.operators(directory, pid):
            uid = owner["open_id"]
            profiles_by_owner[uid].append(pid)
            name = stores.clean_name(owner["name"])
            if name and not name.startswith("ou_"):
                owner_names.setdefault(uid, name)
    result = {}
    for owner, profiles in profiles_by_owner.items():
        label = owner_names.setdefault(owner, "运营姓名未设置")
        scope = set(profiles)
        items = [item for group in _by_store(groups.get(owner, ())) for item in group if item.pid in scope]
        if items:
            pages = _owner_cards(title, label, items, private=True)
            excel = _workbook({owner: items}, owner_names, private=True)
            uncovered = scope - {item.pid for item in items}
            if uncovered:
                status, detail = _status_copy(title, label, [names.get(pid, roster[pid]["name"]) for pid in profiles
                                                             if pid in uncovered])
                pages = _numbered_cards(title, [page["body"]["elements"] for page in pages + status])
                excel = excel.rstrip() + "\n\n" + detail.split("\n\n", 1)[1]
        else:
            pages, excel = _status_copy(title, label, [names.get(pid, roster[pid]["name"]) for pid in profiles])
        result[owner] = pages, excel, profiles
    return result


def prepare(text, *, title, roster, names, directory, profiles, campaign_profiles=None):
    """Group proven directory mappings and keep the model's prose below the data."""
    profiles = [pid for pid in profiles if stores.monitored(directory, str(pid))]
    findings, notes, aliases, allowed = _findings(text, roster, names, profiles, campaign_profiles)
    affected = {item.pid for item in findings if item.pid is not None and _has_alert(item)}
    details, appendix = _note_layout(notes, findings, aliases, allowed)
    summary = _overview(findings)
    groups, owner_names = {}, {None: stores.UNMAPPED, _UNRESOLVED: _UNRESOLVED}
    for finding in findings:
        if finding.pid is None:
            groups.setdefault(_UNRESOLVED, []).append(finding)
            continue
        owners = stores.operators(directory, finding.pid)
        for owner in owners or [{"open_id": None, "name": stores.UNMAPPED}]:
            uid = owner["open_id"]
            name = stores.clean_name(owner["name"])
            if name and not name.startswith("ou_"):
                owner_names.setdefault(uid, name)
            groups.setdefault(uid, []).append(finding)
    for unassigned in (None, _UNRESOLVED):
        if unassigned in groups:
            groups[unassigned] = groups.pop(unassigned)

    values, labels, scopes = [], [], []
    for owner, items in groups.items():
        items = [item for group in _by_store(items) for item in group]
        label = owner_names.setdefault(owner, "运营姓名未设置")
        mentioned = list(dict.fromkeys(item.pid for item in items if item.pid is not None and _has_alert(item)))
        spoken = (owner, mentioned) if owner and mentioned else (None, [])
        pages = _owner_cards(title, label, items, details=details,
                             reserve=cards.MENTION_RESERVE if mentioned and owner else 0)
        values.extend(pages)
        labels.extend(_page_labels(label, pages))
        scopes.extend([spoken, *[(None, []) for _ in pages[1:]]])
    if not values and allowed:
        summary = ["本次复盘未列出可展示的异常活动。"]
    if summary:
        values.append(shell(f"{title} · 复盘概览",
                            [markdown(md_safe(line, 700)) for line in summary], "orange"))
        labels.append("复盘概览")
        scopes.append((None, []))

    source = _workbook(groups, owner_names, summary=summary, details=details, appendix=appendix)
    operator_copies = _private_copies(title, roster, names, directory, allowed, groups, owner_names)
    return Review(values, labels, scopes, source, operator_copies, sorted(affected, key=int))
