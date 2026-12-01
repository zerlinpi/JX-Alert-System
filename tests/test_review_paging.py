from copy import deepcopy

from jx_alert.notifications.cards import card_fits, markdown, shell, table
from jx_alert.reports.review_paging import combine


TITLE = "广告异常复盘 · 2026-11-30"
HEADERS = ("店铺", "广告活动", "异常", "关键数据")


def _card(name, store, count, *, suffix="", footer=()):
    grid = table(HEADERS, [(store, f"活动{i}", "订单下滑", "广告订单 0") for i in range(count)])
    return shell(TITLE + suffix, [markdown(f"**{name}**"), grid, *footer], color="orange")


def test_operator_panels_expand_their_own_notes_and_display_only_actual_rows():
    owner_a_notes = markdown("核查店A详情页")
    owner_b_notes = markdown("核查店B流量")
    overview = markdown("当日经营汇总")
    values = [_card("运营甲", "店A", 2, footer=(owner_a_notes,)),
              _card("运营乙", "店B", 3, footer=(owner_b_notes,)),
              shell(TITLE + " · 复盘概览", [overview])]
    original = deepcopy(values)

    result, = combine(values)

    owner_a, owner_b, summary = result["body"]["elements"]
    assert values == original
    assert all(panel["tag"] == "collapsible_panel" for panel in (owner_a, owner_b, summary))
    assert [panel["header"]["title"]["content"] for panel in (owner_a, owner_b, summary)] == [
        "运营甲", "运营乙", "复盘概览",
    ]
    assert [panel["expanded"] for panel in (owner_a, owner_b, summary)] == [True, False, False]
    assert owner_a["elements"][0]["content"].splitlines() == [
        "| 店铺 | 广告活动 | 异常 | 关键数据 |", "| --- | --- | --- | --- |",
        "| 店A | 活动0 | 订单下滑 | 广告订单 0 |", "| 店A | 活动1 | 订单下滑 | 广告订单 0 |",
    ]
    assert owner_b["elements"][0]["content"].splitlines()[2:] == [
        f"| 店B | 活动{i} | 订单下滑 | 广告订单 0 |" for i in range(3)
    ]
    assert owner_a["elements"][1:] == [owner_a_notes]
    assert owner_b["elements"][1:] == [owner_b_notes]
    assert summary["elements"] == [overview]
    assert result["header"]["title"]["content"] == TITLE
    assert card_fits(result)


def test_owner_continuations_combine_without_merging_distinct_same_names():
    notes = [markdown("店A的说明"), markdown("店B的说明"), markdown("另一位运营的说明")]
    heading = markdown("**复盘说明**")
    values = [_card("同名", "店A", 7, suffix="（1/2）", footer=(heading, notes[0])),
              _card("同名", "店B", 5, suffix="（2/2）", footer=(heading, notes[1])),
              _card("同名", "另一位运营的店", 2, footer=notes[2:])]

    result, = combine(values)

    first, second = result["body"]["elements"]
    assert first["header"]["title"]["content"] == second["header"]["title"]["content"] == "同名"
    tables = [element["content"].splitlines()[2:] for element in first["elements"][:3]]
    assert list(map(len, tables)) == [5, 5, 2]
    assert [row.split("|")[1].strip() for block in tables for row in block] == ["店A"] * 7 + ["店B"] * 5
    assert first["elements"][3:] == [heading, *notes[:2]]
    assert len(second["elements"][0]["content"].splitlines()[2:]) == 2
    assert second["elements"][1:] == notes[2:]


def test_table_conversion_cannot_inject_rows_mentions_or_links():
    grid = table(HEADERS, [("店A|活动", "<at id=all>\n| 假行 |", "[跳转](https://example.test)", "广告订单 0")])
    values = [shell(TITLE, [markdown("**运营甲**"), grid]), _card("运营乙", "店B", 1)]

    result, = combine(values)

    content = result["body"]["elements"][0]["elements"][0]["content"]
    assert len(content.splitlines()) == 3 and content.splitlines()[-1].count("|") == 5
    assert "店A｜活动" in content and "广告订单 0" in content
    assert all(invalid not in content for invalid in ("<at", "https://", "[跳转]"))


def test_fallback_keeps_every_original_card_when_the_combined_card_is_too_big():
    row = ("款" * 300, "闪" * 300, "花" * 300, "贵" * 300)
    values = [shell(TITLE, [markdown(f"**运营{i}**"), table(HEADERS, [row] * 3)]) for i in range(2)]

    assert all(card_fits(value) for value in values)
    assert combine(values) == values


def test_fallback_respects_the_component_limit_even_when_the_card_fits_in_bytes():
    notes = [markdown("店铺说明")] * 100
    values = [_card("运营甲", "店A", 1, footer=notes), shell(TITLE + " · 复盘概览", notes)]

    assert all(card_fits(value) for value in values)
    assert combine(values) == values


def test_non_review_cards_and_incomplete_continuations_are_left_unchanged():
    values = [_card("运维甲", "店A", 2, suffix="（1/2）"), _card("运维乙", "店B", 1)]
    assert combine(values) == values

    other = shell(TITLE, [markdown("演示"), table(("统计日期", "综合指标"), [("11/30", "10")])])
    mixed = [other, _card("运维甲", "店A", 1)]
    assert combine(mixed) == mixed
