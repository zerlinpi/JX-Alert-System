import json

from jx_alert.notifications.cards import card_fits, plain_text
from jx_alert.reports import cards, intraday, review, review_paging, workbook
from jx_alert.sparkx import stores

from lane_fakes import ROSTER, SEND

AREA = {"open_id": "ou_stephen", "name": "Stephen"}
WUU = {"open_id": "ou_wu", "name": "吴学钦"}
GAO = {"open_id": "ou_gao", "name": "高爽"}


def render(text, mappings, *, roster=ROSTER, profiles=None, disabled=(), campaign_profiles=None):
    directory = {"profiles": {pid: {"monitored": pid not in disabled, "operators": members}
                              for pid, members in mappings.items()}}
    return review.prepare(text, title="广告异常复盘", roster=roster, names=stores.display_names(roster),
                          directory=directory, profiles=list(roster) if profiles is None else profiles,
                          campaign_profiles=campaign_profiles)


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

    assert value.labels == ["高爽", "Stephen", "未映射运营", "店铺归属待核对", "复盘概览"]
    assert value.scopes == [("ou_gao", ["102", "103"]), ("ou_stephen", ["101"]),
                            (None, []), (None, []), (None, [])]
    first, second, unmapped, unresolved, summary = map(plain_text, value.cards)
    assert "高爽" in first.splitlines()[1]
    assert "甲活动" in first and "乙活动" in first and "丙活动" not in first
    assert "店铺 | 广告活动 | 异常 | 关键数据" in first
    assert "花费 $100.00 · 日均 $45.00" in first and "广告订单 0" in first
    assert first.index("乙活动") < first.index("复盘说明") < first.index("CPC 调至 $1.70")
    assert "搜索词" not in first
    assert "Stephen" in second.splitlines()[1]
    assert "丙活动" in second and "机会 · 低花费高转化" in second
    assert "店铺汇总" not in first
    assert "全店零曝光" in first
    assert "三号活动" in unresolved and "全店无曝光" in unmapped
    assert "两家店需要控制点击成本" not in summary
    assert "3 个可比异常活动当日合计花费 $171.10，前 7 日日均 $78.00" in summary
    assert "3 个活动当日有花费、广告订单为 0，合计花费 $171.10" in summary
    assert "CPC 调至 $1.70" not in unresolved + unmapped and "核对前三个搜索词" not in summary
    assert "核对前三个搜索词" in value.workbook_text
    assert "错误运营" not in first + second + unmapped + unresolved + value.workbook_text
    assert "模型自己指定的人" not in first + second + unmapped + unresolved + value.workbook_text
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
                   roster=roster)

    first_grid = value.cards[0]["body"]["elements"][1]
    assert [row["c1"] for row in first_grid["rows"]] == ["广泛:词组", "自动:低", "精确广告"]
    first, second, summary = map(plain_text, value.cards)
    assert value.labels == ["高爽", "Stephen", "复盘概览"]
    assert first.count("**复盘说明**") == second.count("**复盘说明**") == 1
    assert first.index("复盘说明") < first.index("**Campx**") < first.index("**FITFIZZ**")
    assert second.index("复盘说明") < second.index("**香港川页**") < second.index("**星选:Outlet**")
    assert "两家店共两个活动" not in summary and "20.93%" not in summary
    assert "星选:Outlet · 新广告" in summary and "当日花费 $75.00" in summary
    assert "两项活动的花费" in first and "核对曝光" in second and "最近三天的样本" in second
    assert first.count("CPC 调至 1.60") == 1
    assert "星选:Outlet" not in first and "Campx" not in second
    assert not any(word in first + second + summary
                   for word in ("重复降价", "加出价给机会", "未归属说明", "第三句"))
    gaps = {element["content"]: element.get("margin")
            for card in value.cards for element in card["body"]["elements"] if element["tag"] == "markdown"}
    assert gaps["**FITFIZZ**"] == "4px 0px 0px 0px"
    assert "未归属说明" in value.workbook_text and "第三句摘要" not in value.workbook_text
    personal = "\n".join(map(plain_text, value.operator_copies["ou_gao"][0]))
    assert "CPC 调至 1.60" in personal and "检查搜索词" in personal
    assert "两家店共两个活动" not in personal and "星选:Outlet" not in personal


def test_unequal_operator_pages_keep_observed_evidence_and_actions_together():
    value = render("""**高花费**
| 店铺 | 广告活动 | 主推产品 | 当日花费 | 前7日日均花费 | 当日广告销售额 | 前7日日均广告销售额 | 当日点击 | 当日广告订单 | 当日ACOS | 前7日ACOS | 产品历史 | 异常依据 | 建议 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Campx | 甲活动 | B000000005 | $141.18 | $107.00 | $0.00 | $172.00 | 70 | 0 | — | 23.0% | CVR 10.1% / ACOS 23% | 当日点击70次未产生广告订单。 | 核对搜索词后将 CPC 降至 $1.85。 |
| FITFIZZ | 乙活动 | B000000006 | $53.20 | — | — | — | — | 2 | 50.3% | 22.7% | 样本不足 | — | 核对出价。 |
| Campx | 丙活动 | — | $51.00 | — | — | — | 21 | 1 | — | — | — | — | 核对流量。 |

**复盘说明**
广告异常复盘 · 11-30
整体表现待核查，Campx 和 FITFIZZ 有不同类型的异常。
- Campx：该店出现点击增加但未出单的活动。
- FITFIZZ：ACOS 高于前 7 日。
""", {"102": [GAO], "103": [WUU]})

    first, second, overview = map(plain_text, value.cards)
    assert [len(card["body"]["elements"][1]["rows"]) for card in value.cards[:2]] == [2, 1]
    assert first.index("丙活动") < first.index("复盘说明")
    assert "乙活动" not in first and "FITFIZZ" not in first
    assert "甲活动" not in second and "Campx" not in second
    assert "整体表现待核查" not in overview and "11-30" not in overview
    assert "当日广告销售额 $0.00（前 7 日日均 $172.00）" in overview
    assert "当日 ACOS 50.3%（较前 7 日 +27.6 个百分点）" in overview
    assert "当日：花费 $141.18，广告销售额 $0.00，广告订单 0，点击 70" in first
    assert "前 7 日：日均花费 $107.00，日均广告销售额 $172.00，ACOS 23.0%" in first
    assert "主推产品 B000000005 的历史 30 天：CVR 10.1%，ACOS 23%" in first
    assert "补充依据：当日点击70次未产生广告订单" in first and "CPC 降至 $1.85" in first
    assert "主推产品 B000000006 的历史 30 天：样本不足" in second and "广告销售额" not in second
    private_pages, private_source, _ = value.operator_copies["ou_gao"]
    personal = "\n".join(map(plain_text, private_pages))
    assert "广告销售额 $0.00" in personal and "前 7 日：日均花费 $107.00" in personal
    for private in (personal, private_source):
        assert "FITFIZZ" not in private and "整体表现" not in private and "当日点击70次未产生" not in private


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
| 同名店 | 101 | 共同负责活动 | 低花费高转化 | 其他店订单 10 |
| 其他店 | 103 | 明确活动 | ACOS 上升 | 80% |
| 同名店 | 102 | 非异常机会 | 低花费高转化 | 10 单 |
说明放在最后。""", {"101": [AREA, WUU], "102": [GAO],
                     "103": [{"open_id": "ou_without_name", "name": ""}]}, roster=roster)

    assert value.labels == ["Stephen", "吴学钦", "运营姓名未设置", "高爽", "店铺归属待核对"]
    assert all("共同负责活动" in plain_text(card) for card in value.cards[:2])
    assert value.scopes == [(None, []), (None, []), ("ou_without_name", ["103"]), (None, []), (None, [])]
    assert value.operator_copies["ou_stephen"][2] == ["101"]  # A private copy includes opportunity data.
    private_cards, private_excel, _ = value.operator_copies["ou_stephen"]
    assert "其他店订单" not in plain_text(private_cards[0]) + private_excel
    assert "ou_without_name" not in plain_text(value.cards[2])
    assert "非异常机会" in plain_text(value.operator_copies["ou_gao"][0][0])
    assert "未确认店铺" in plain_text(value.cards[-1]) and "店铺资料冲突" in plain_text(value.cards[-1])
    assert "说明放在最后" not in plain_text(value.operator_copies["ou_without_name"][0][-1])


def test_operator_without_findings_receives_only_their_live_monitored_store_scope():
    value = render("""| 店铺 | 广告活动 | 异常 | 当日花费 |
| --- | --- | --- | --- |
| Campx | 只发给店铺运营的活动 | 无转化 | $20 |""",
                   {"102": [GAO], "103": [WUU], "105": [WUU], "106": [AREA], "201": [AREA]},
                   profiles=["102", "103", "105", "106"], disabled=["106"])
    assert value.affected_profiles == ["102"]
    assert set(value.operator_copies) == {"ou_gao", "ou_wu"}
    detailed_cards, detailed_excel, detailed_ids = value.operator_copies["ou_gao"]
    assert detailed_ids == ["102"]
    assert "只发给店铺运营的活动" in plain_text(detailed_cards[0]) and "FITFIZZ" not in detailed_excel
    pages, excel, ids = value.operator_copies["ou_wu"]
    assert ids == ["103", "105"]
    combined, = review_paging.combine(pages)
    panel, = combined["body"]["elements"]
    assert panel["tag"] == "collapsible_panel" and panel["expanded"] is False
    body = "".join(p["content"] for p in panel["elements"])
    for content in (body, excel):
        assert "FITFIZZ、昌泉" in content and "本次复盘未列出" in content
        assert all(word not in content for word in ("Campx", "私发", "只发", "OCTORA", "川页", "正常"))


def test_active_store_does_not_inherit_an_ambiguous_row_when_same_name_store_is_disabled():
    roster = {
        "101": {"name": "同名店", "country": "US"},
        "102": {"name": "同名店", "country": "US"},
    }
    value = render("""| 店铺 | 广告活动 | 异常 |
| --- | --- | --- |
| 同名店 | 归属不确定 | 无转化 |""",
                   {"101": [AREA], "102": [GAO]}, roster=roster, disabled=["102"])
    assert not value.affected_profiles and set(value.operator_copies) == {"ou_stephen"}
    personal, excel, ids = value.operator_copies["ou_stephen"]
    assert ids == ["101"] and "归属不确定" not in plain_text(personal[0]) + excel


def test_same_name_profiles_use_observed_campaigns_and_keep_unverified_rows_with_the_lead():
    roster = {pid: {"name": "香港川页", "country": country, "store_type": "seller"}
              for pid, country in (("101", "US"), ("102", "CA"), ("103", "MX"))}
    roster["104"] = {"name": "新店", "country": "US"}
    evidence = {
        ("id", "9001"): {"101"},
        ("name", stores._look("美国活动")): {"101"},
        ("pair", f"9001:{stores._look('美国活动')}"): {"101"},
        ("name", stores._look("以名字确认")): {"101"},
        ("id", "9002"): {"102"},
        ("name", stores._look("ID 与店铺冲突")): {"102"},
        ("pair", f"9002:{stores._look('ID 与店铺冲突')}"): {"102"},
        ("id", "9003"): {"101"},
        ("name", stores._look("同名活动")): {"101", "103"},
        ("name", stores._look("只有明确负责人待设")): {"104"},
    }
    value = render("""| 店铺 | Profile ID | Campaign | Campaign ID | 异常 |
| --- | --- | --- | --- | --- |
| 香港川页 | — | 美国活动 | 9001 | 点击率下降 |
| 香港川页 | — | 以名字确认 | — | 点击率下降 |
| 香港川页 | 101 | ID 与店铺冲突 | 9002 | 点击率下降 |
| 香港川页 | 101 | ID 与名称冲突 | 9002 | 点击率下降 |
| 香港川页 | — | 同名活动 | — | 点击率下降 |
| 香港川页 | 101 | 同名活动 | — | 凭模型指定店铺 |
| 香港川页 | 101 | 没有来源 | — | 点击率下降 |
| 香港川页 | 101 | 美国活动 | 9888 | 点击率下降 |
| 香港川页 | 101 | 美国活动 | 9003 | 同店的活动名称与 ID 不一致 |
| 香港川页 | 101 | ID 与店铺冲突 | 9003 | 点击率下降 |
| 新店 | — | 只有明确负责人待设 | — | 点击率下降 |

**复盘说明**
- 香港川页（101）：美国站点有明确归属的说明。
- 香港川页：站点未核对的说明。
""", {"101": [AREA], "102": [WUU], "103": [GAO]}, roster=roster,
                   disabled=["102", "103"], campaign_profiles=evidence)

    assert value.labels == ["Stephen", "未映射运营", "店铺归属待核对"]
    assert value.affected_profiles == ["101", "104"]
    assert value.scopes == [("ou_stephen", ["101"]), (None, []), (None, [])]
    resolved, unmapped, unresolved = map(plain_text, value.cards)
    assert "美国活动" in resolved and "以名字确认" in resolved and "美国站点有明确归属的说明" in resolved
    assert "只有明确负责人待设" in unmapped
    assert "ID 与店铺冲突" in unresolved and "同名活动" in unresolved and "没有来源" not in unresolved
    assert "凭模型指定店铺" in unresolved and "同店的活动名称与 ID 不一致" in unresolved
    assert "Profile ID" not in value.workbook_text
    pages, excel, ids = value.operator_copies["ou_stephen"]
    personal = "\n".join(map(plain_text, pages)) + excel
    assert ids == ["101"] and "美国活动" in personal and "以名字确认" in personal
    assert all(word not in personal for word in ("ID 与店铺冲突", "ID 与名称冲突", "同名活动",
                                                 "没有来源", "9888", "9003", "站点未核对", "新店", "Profile ID"))


def test_review_excludes_prior_only_campaigns_for_both_lead_and_operators():
    dates = intraday.review_dates(SEND)
    args = {"factEntity": "campaign", "timeGranularity": "hourly", "profileIds": [102, 103],
            "filters": {"hour": {"<": dates["cutoff_hour"]}}}
    summary = {
        "tools_used": ["get_ads_perf"] * 2,
        "requests": [{**args, "dateStart": "2026-11-23", "dateEnd": "2026-11-23"},
                     {**args, "dateStart": "2026-11-16", "dateEnd": "2026-11-22"}],
        "evidence": [json.dumps({"data": {"rows": rows}}) for rows in (
            [{"profileId": 102, "campaignId": 111, "campaignName": "当日活动", "Spend": 30},
             {"profileId": 103, "campaignId": 222, "campaignName": "未分配活动", "Spend": 20}],
            [{"profileId": 102, "campaignId": 333, "campaignName": "仅历史活动", "Spend": 40},
             {"profileId": 102, "campaignId": 444, "campaignName": "历史名称", "Spend": 50}])],
    }
    evidence = intraday.campaign_profiles(summary, dates, {"102", "103"})
    value = render("""| 店铺 | Campaign | Campaign ID | 异常 | 当日花费 |
| --- | --- | --- | --- | --- |
| Campx | 当日活动 | — | 点击率下降 | $30 |
| Campx | 仅历史活动 | 333 | 无转化 | $999 |
| Campx | 历史名称 | — | 无转化 | $888 |
| FITFIZZ | 未分配活动 | 222 | 点击率下降 | $20 |

**复盘说明**
- Campx：仅历史活动花费 $999。
- Campx：当日活动建议复核点击质量。

**建议动作**
- Campx：请复核活动 333。
""", {"102": [WUU]}, profiles=["102", "103"], campaign_profiles=evidence)
    lead = "\n".join(map(plain_text, value.cards)) + value.workbook_text
    pages, excel, profiles = value.operator_copies["ou_wu"]
    own = "\n".join(map(plain_text, pages)) + excel
    assert profiles == ["102"] and "当日活动" in own and "未分配活动" not in own
    assert "当日活动" in lead and "未分配活动" in lead and "未映射运营" in lead
    assert "建议复核点击质量" in lead
    assert not any(token in lead + own for token in ("仅历史活动", "历史名称", "$999", "$888", "复核活动 333"))


def test_overview_counts_the_same_activity_once_and_compares_only_paired_observations():
    value = render("""| 店铺 | 广告活动 | Campaign ID | 异常 | 当日花费 | 前7日日均花费 | 当日广告订单 |
| --- | --- | --- | --- | --- | --- | --- |
| Campx | 原名 | 123 | 点击率下降 | USD 130.00 | 100 美元 | — |
| Campx | 改名 | 123 | 花费增加 | 美元 130 | USD $100.00 | 0 单 |
| Campx | 改名 | — | 点击率下降 | $130 | $100 | — |
| Campx | 花费缺口 | 124 | 花费增加 | — | $75 | — |
| Campx | 同名 | 125 | 花费增加 | $20 | $0 | 1 |
| Campx | 同名 | 126 | 无转化 | $40 | $0 | 0 |
| Campx | 同名 | — | 无转化 | $900 | $0 | 0 |
| Campx | 不一致 | 127 | 花费增加 | $999 | $0 | 0 |
| Campx | 不一致 | 127 | 点击率下降 | $9 | $0 | 0 |
| Campx | 另一币种 | 128 | 无转化 | ¥800 | ¥250 | 0 |
| FITFIZZ | 机会活动 | 123 | 低花费高转化 | $4,000 | $2,000 | 9 |

**全店零曝光**
| 店铺 | 当日曝光 | 前7日日均曝光 |
| --- | --- | --- |
| FITFIZZ | 0 | 800 |

当日有八个异常活动，合计浪费 $4500。""", {"102": [WUU, GAO], "103": [AREA]})
    overview = plain_text(value.cards[-1])
    assert "3 个可比异常活动当日合计花费 $190.00，前 7 日日均 $100.00，变化 +90.0%" in overview
    assert "2 个活动当日有花费、广告订单为 0，合计花费 $170.00" in overview
    assert "FITFIZZ当日全店广告曝光为 0" in overview
    assert "原名" in overview and all(word not in overview for word in ("机会活动", "$900", "$999", "¥", "浪费"))
    assert "点击率下降、花费增加" in overview
    assert "合计浪费" not in value.workbook_text
    for pages, text, _ in value.operator_copies.values():
        assert "可比异常活动" not in text + "".join(map(plain_text, pages))


def test_overview_rejects_foreign_currency_and_does_not_read_clicks_as_orders():
    value = render("""| 店铺 | 广告活动 | 异常 | 当日花费 | 币种 | 当日点击 | 当日广告订单 |
| --- | --- | --- | --- | --- | --- | --- |
| Campx | 一条记录 | 点击率下降 | USD 35.53 | 美元 | 30次 | 0次 |
| Campx | 外币记录 | 无转化 | 200 | CAD | 20次 | 0单 |
| Campx | 币种不明 | 无转化 | 300 | — | 20次 | 0单 |
""", {"102": [GAO]})
    summary = plain_text(value.cards[-1])
    assert "当日花费 $35.53，30 次点击" in summary
    assert all(word not in summary for word in ("广告订单", "外币记录", "币种不明"))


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
    assert "文字留待底部" not in plain_text(result.cards[-1]) and result.labels[-1] == "复盘概览"
    assert "75 个活动当日有花费、广告订单为 0，合计花费 $3,750.00" in plain_text(result.cards[-1])
    assert "处理建议-074" in plain_text(result.cards[-2])
    for page in result.cards[:-1]:
        rows = page["body"]["elements"][1]["rows"]
        rendered = plain_text(page)
        assert len(rows) == rendered.count("建议动作：处理建议-") and all(row["c1"][:7] in rendered for row in rows)
    full_data = [part for part in workbook.blocks(result.workbook_text) if part[0] == "table"]
    assert len(full_data[0][3]) == 75 and full_data[0][3][-1][-1] == "处理建议-074"


def test_full_store_explanation_and_activity_advice_survive_owner_continuations():
    long_reason = "当天点击下降。" * 1200 + "长说明的完整结尾。"
    evidence = "核查流量结构。" * 220 + "补充依据的完整结尾。"
    advice = "核对搜索词投放。" * 220 + "处理步骤的完整结尾 https://example.test"
    data = f"""| 店铺 | 广告活动 | 异常 | 当日花费 | 异常依据 | 建议 |
| --- | --- | --- | --- | --- | --- |
| Campx | 测试活动 | 订单下降 | $100.00 | {evidence} | {advice} |

**复盘说明**
- Campx：{long_reason}
- Campx：第二条说明。
- Campx：第三条说明。
- Campx：第四条说明。
"""
    value = render(data, {"102": [GAO]})
    assert value.labels[-1] == "复盘概览" and len(value.cards) > 2
    pages = value.cards[:-1]
    assert all(card_fits(card, cards.MENTION_RESERVE if scope[0] else 0)
               for card, scope in zip(pages, value.scopes))
    assert sum(len(element["rows"]) for page in pages for element in page["body"]["elements"]
               if element["tag"] == "table") == 1
    assert all(page["body"]["elements"][0]["content"] == "**高爽**" for page in pages)
    chunks = [element["content"] for page in pages for element in page["body"]["elements"][1:]
              if element["tag"] == "markdown" and element["content"] != "**复盘说明**"]
    full_text = "".join(chunks)
    assert long_reason in full_text and long_reason in value.workbook_text
    assert "第四条说明。" in full_text
    assert "补充依据：" + evidence in full_text
    safe_advice = advice.replace("https://", "https：//")
    assert "建议动作：" + safe_advice in full_text and "https://" not in full_text
    private_pages, private_source, _ = value.operator_copies["ou_gao"]
    private = "".join(plain_text(page) for page in private_pages)
    assert "处理步骤的完整结尾 https：//example.test" in private and advice in private_source
    assert "补充依据的完整结尾" not in private + private_source
    assert "长说明的完整结尾" not in private + private_source
