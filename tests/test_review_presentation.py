from jx_alert.notifications.cards import card_fits, plain_text
from jx_alert.reports import cards, review, workbook
from jx_alert.sparkx import stores

from lane_fakes import ROSTER

AREA = {"open_id": "ou_stephen", "name": "Stephen"}
WUU = {"open_id": "ou_wu", "name": "吴学钦"}
GAO = {"open_id": "ou_gao", "name": "高爽"}


def render(text, mappings, *, roster=ROSTER, flagged=("101", "102", "103", "105")):
    directory = {"profiles": {pid: {"monitored": True, "operators": members}
                              for pid, members in mappings.items()}}
    return review.prepare(text, title="广告异常复盘", roster=roster, names=stores.display_names(roster),
                          directory=directory, profiles=list(roster), flagged=list(flagged))


def test_owner_order_compact_data_and_footer_preserve_review_details():
    value = render("""**对应运营：模型自己指定的人**
两家店需要控制点击成本。

**异常店铺总览**
| 店铺 | 主要问题 | 当日花费 | 运营 |
| --- | --- | --- | --- |
| Campx | 店铺汇总 | $177.39 | 错误运营 |
| Campx | 全店零曝光 | $0.00 | 错误运营 |
| 昌泉 | 全店无曝光 | $0.00 | 错误运营 |

**① 高花费无转化（2）**
| 店铺 | Campaign | 当日花费 | 前7日日均花费 | 当日点击 | 当日广告订单 | 主推产品 | 建议 | 运营 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 不匹配店 | 三号活动 | $45.00 | $17.00 | 15 | 0 | B000000003 | 核对搜索词 | 错误运营 |
| Campx-主账号 | 甲活动 | $100.00 | $45.00 | 24 | 0 | B000000001 | CPC 调至 $1.70 | 错误运营 |
| FITFIZZ | 乙活动 | $20.00 | $10.00 | 18 | 0 | B000000002 | 排查投放 | 错误运营 |
| 香港川页 | 丙活动 | $51.10 | $23.00 | 27 | 0 | B000000004 | 降低竞价 | 错误运营 |

**⑤ 低花费高转化**
| 店铺 | 广告活动 | 广告订单 | 花费 |
| --- | --- | --- | --- |
| 香港川页 | 机会活动 | 9 | $8.00 |

**建议动作**
核对前三个搜索词。""", {"101": [AREA], "102": [GAO], "103": [GAO]})

    assert value.labels == ["高爽", "Stephen", "未映射运营"]
    assert value.scopes == [("ou_gao", ["102", "103"]), ("ou_stephen", ["101"]), (None, [])]
    first, second, last = map(plain_text, value.cards)
    assert "高爽" in first.splitlines()[1]
    assert "甲活动" in first and "乙活动" in first and "丙活动" not in first
    assert "店铺 | 广告活动 | 异常 | 关键数据" in first
    assert "花费 $100.00 · 日均 $45.00" in first and "广告订单 0" in first
    assert "建议" not in first and "搜索词" not in first
    assert "Stephen" in second.splitlines()[1]
    assert "丙活动" in second and "机会 · 低花费高转化" in second
    assert "店铺汇总" not in first
    assert "全店零曝光" in first
    assert "三号活动" in last and "全店无曝光" in last
    assert last.index("全店无曝光") < last.index("两家店需要控制点击成本")
    assert "核对前三个搜索词" not in last and "CPC 调至 $1.70" in last
    assert "核对前三个搜索词" in value.workbook_text
    assert "错误运营" not in first + second + last + value.workbook_text
    assert "模型自己指定的人" not in first + second + last + value.workbook_text
    assert value.workbook_text.index("**高爽**") < value.workbook_text.index("B000000001")
    assert value.workbook_text.index("**Stephen**") < value.workbook_text.index("异常店铺总览")
    assert "店铺汇总" in value.workbook_text and "CPC 调至 $1.70" in value.workbook_text
    copies, source, ids = value.operator_copies["ou_gao"]
    assert ids == ["102", "103"]
    assert "B000000001" in source and "B000000004" not in source
    assert "两家店" not in source and "核对前三个搜索词" not in plain_text(copies[0])
    assert plain_text(copies[-1]).index("乙活动") < plain_text(copies[-1]).index("CPC 调至 $1.70")
    assert "降低竞价" not in plain_text(copies[-1])


def test_review_groups_notes_by_operator_and_store_without_repeating_suggestions():
    roster = {**ROSTER, "107": {"name": "星选:Outlet", "country": "US"}}
    value = render("""**高花费无转化**
| 店铺 | Campaign | 当日花费 | 建议 |
| --- | --- | --- | --- |
| Campx | 广泛:词组 | $31.00 | CPC 调至 1.60 |
| FITFIZZ | 精确广告 | $42.00 | 检查搜索词 |
| 香港川页 | 零转化广告 | $55.00 | — |
| Campx | 自动:低 | $62.00 | CPC 调至 0.49 |
| 星选:Outlet | 新广告 | $75.00 | — |

**低花费高转化**
| 店铺 | Campaign | 当日花费 | 建议 |
| --- | --- | --- | --- |
| 香港川页 | 放量广告 | $7.00 | 加出价给机会 |

**复盘说明**
**复盘说明**
两家店共两个活动需要处理。当日 ACOS 20.93%，时段表现分化。
多余的第三句摘要。
1. Campx：两项活动的花费集中在宽泛词组。
1) FITFIZZ：点击集中在同类词。
- 星选:Outlet：最近三天的样本已包含订单。
- 无法确认店：未归属说明。

**建议动作**
1. Campx：广泛:词组重复降价到 1.60。
1) 香港川页：核对曝光是否来自新增搜索词。
**活动建议**
- Campx：自动:低重复降价到 0.49。""",
                   {"102": [GAO], "103": [GAO], "101": [AREA], "107": [AREA]},
                   roster=roster, flagged=("101", "102", "103", "107"))

    first_grid = value.cards[0]["body"]["elements"][1]
    assert [row["c1"] for row in first_grid["rows"]] == ["广泛:词组", "自动:低", "精确广告"]
    complete = "\n".join(map(plain_text, value.cards))
    assert complete.count("**复盘说明**") == 1
    notes = complete.split("**复盘说明**")[1]
    assert notes.index("**高爽**") < notes.index("**Campx**") < notes.index("**FITFIZZ**") < notes.index("**Stephen**")
    assert notes.index("**香港川页**") < notes.index("**星选:Outlet**")
    assert "两家店共两个活动" in notes and "20.93%" in notes
    assert "两项活动的花费" in notes and "核对曝光" in notes and "最近三天的样本" in notes
    assert notes.count("CPC 调至 1.60") == 1
    assert not any(word in notes for word in ("重复降价", "加出价给机会", "未归属说明", "第三句"))
    gaps = {element["content"]: element.get("margin")
            for card in value.cards for element in card["body"]["elements"] if element["tag"] == "markdown"}
    assert gaps["**高爽**"] == "16px 0px 0px 0px" and gaps["**FITFIZZ**"] == "4px 0px 0px 0px"
    assert "未归属说明" in value.workbook_text and "第三句摘要" in value.workbook_text
    personal = "\n".join(map(plain_text, value.operator_copies["ou_gao"][0]))
    assert "CPC 调至 1.60" in personal and "检查搜索词" in personal
    assert "两家店共两个活动" not in personal and "星选:Outlet" not in personal


def test_ambiguous_or_conflicting_store_ids_never_assign_a_guessed_operator():
    roster = {
        "101": {"name": "同名店", "country": "US"},
        "102": {"name": "同名店", "country": "US"},
        "103": {"name": "其他店", "country": "US"},
    }
    value = render("""| 店铺 | 店铺ID | 广告活动 | 异常 | 关键数据 |
| --- | --- | --- | --- | --- |
| 同名店 | — | 未确认店铺 | ACOS 上升 | 50% |
| 其他店 | 101 | 店铺资料冲突 | ACOS 上升 | 60% |
| 同名店 | 101 | 共同负责活动 | 低花费高转化 | 订单 10 |
| 其他店 | 103 | 明确活动 | ACOS 上升 | 80% |
| 同名店 | 102 | 非异常机会 | 低花费高转化 | 10 单 |
说明放在最后。""", {"101": [AREA, WUU], "102": [GAO],
                     "103": [{"open_id": "ou_without_name", "name": ""}]}, roster=roster,
                   flagged=("101", "103"))

    assert value.labels == ["Stephen", "吴学钦", "运营姓名未设置", "高爽", "未映射运营"]
    assert all("共同负责活动" in plain_text(card) for card in value.cards[:2])
    assert value.scopes == [(None, []), (None, []), ("ou_without_name", ["103"]), (None, []), (None, [])]
    assert value.operator_copies["ou_stephen"][2] == ["101"]  # A private copy includes opportunity data.
    assert "ou_without_name" not in plain_text(value.cards[2])
    assert "ou_gao" not in value.operator_copies
    assert "未确认店铺" in plain_text(value.cards[-1]) and "店铺资料冲突" in plain_text(value.cards[-1])
    assert "说明放在最后" not in plain_text(value.operator_copies["ou_without_name"][0][-1])


def test_long_owner_review_uses_sized_continuations_without_losing_campaigns():
    data = ["| 店铺 | 广告活动 | 当日花费 | 当日广告订单 | 建议 |", "| --- | --- | --- | --- | --- |"]
    for index in range(75):
        data.append(f"| Campx | 活动-{index:03d}-{'投放计划' * 55} | $50.00 | 0 | 处理建议-{index:03d} |")
    result = render("**高花费无转化**\n" + "\n".join(data) + "\n\n文字留待底部。",
                    {"102": [GAO]})

    assert len(result.cards) > 1
    assert result.scopes.count(("ou_gao", ["102"])) == 1
    assert all(card_fits(card, cards.MENTION_RESERVE if scope[0] else 0)
               for card, scope in zip(result.cards, result.scopes))
    activities = [row["c1"] for page in result.cards for element in page["body"]["elements"]
                  if element["tag"] == "table" for row in element["rows"]]
    assert len(activities) == 75
    assert activities[-1].startswith("活动-074-")
    assert "文字留待底部" not in plain_text(result.cards[0])
    assert len(set(result.labels)) == len(result.labels)
    footer = "\n".join(plain_text(card) for card, label in zip(result.cards, result.labels) if label.startswith("复盘说明"))
    assert "文字留待底部" in footer and "处理建议-074" in footer
    full_data = [part for part in workbook.blocks(result.workbook_text) if part[0] == "table"]
    assert len(full_data[0][3]) == 75 and full_data[0][3][-1][-1] == "处理建议-074"
