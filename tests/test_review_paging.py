from copy import deepcopy

from jx_alert.notifications.cards import card_fits, markdown, shell, table
from jx_alert.reports.review_paging import combine


TITLE = "广告异常复盘 · 2026-11-30"
HEADERS = ("店铺", "广告活动", "异常", "关键数据")


def _card(name, store, count, *, suffix="", footer=()):
    grid = table(HEADERS, [(store, f"活动{i}", "订单下滑", "广告订单 0") for i in range(count)])
    return shell(TITLE + suffix, [markdown(f"**{name}**"), grid, *footer], color="orange")


def test_operator_changes_start_a_new_native_page_and_keep_the_footer():
    summary = markdown("**复盘说明**")
    advice = markdown("先核查详情页")
    values = [_card("运维甲", "店A", 1), _card("运维乙", "店B", 2),
              _card("运维丙", "店C", 1, footer=(summary,)), shell(TITLE + " · 复盘说明", [advice])]
    original = deepcopy(values)

    result, = combine(values)

    grid, *footer = result["body"]["elements"]
    assert values == original
    assert grid["tag"] == "table" and grid["page_size"] == 2
    assert [column["display_name"] for column in grid["columns"]] == ["运营", *HEADERS]
    assert [row["c0"] for row in grid["rows"]] == ["运维甲", "", "运维乙", "运维乙", "运维丙"]
    assert [row["c1"] for row in grid["rows"]] == ["店A", "", "店B", "店B", "店C"]
    assert [row["c2"] for row in grid["rows"]] == ["活动0", "", "活动0", "活动1", "活动0"]
    assert footer == [summary, advice]
    assert result["header"]["title"]["content"] == TITLE
    assert card_fits(result)


def test_owner_continuations_combine_without_merging_distinct_same_names():
    values = [_card("同名", "店A", 7, suffix="（1/2）"),
              _card("同名", "店B", 5, suffix="（2/2）"),
              _card("同名", "另一位运营的店", 2)]

    result, = combine(values)

    grid = result["body"]["elements"][0]
    assert grid["page_size"] == 10
    assert len(grid["rows"]) == 22
    assert (grid["rows"][0]["c0"], grid["rows"][10]["c0"], grid["rows"][20]["c0"]) == ("同名", "同名", "同名")
    assert grid["rows"][11]["c1"] == "店B"
    assert grid["rows"][12]["c1"] == "" and grid["rows"][20]["c1"] == "另一位运营的店"


def test_fallback_keeps_every_original_card_when_the_combined_card_is_too_big():
    row = ("款" * 300, "闪" * 300, "花" * 300, "贵" * 300)
    values = [shell(TITLE, [markdown(f"**运营{i}**"), table(HEADERS, [row] * 3)]) for i in range(2)]

    assert all(card_fits(value) for value in values)
    assert combine(values) == values


def test_fallback_respects_the_component_limit_even_when_the_card_fits_in_bytes():
    notes = [markdown("店铺说明")] * 100
    values = [_card("运维甲", "店A", 1, footer=notes), shell(TITLE + " · 复盘说明", notes)]

    assert all(card_fits(value) for value in values)
    assert combine(values) == values


def test_non_review_cards_and_incomplete_continuations_are_left_unchanged():
    values = [_card("运维甲", "店A", 2, suffix="（1/2）"), _card("运维乙", "店B", 1)]
    assert combine(values) == values

    other = shell(TITLE, [markdown("演示"), table(("统计日期", "综合指标"), [("11/30", "10")])])
    mixed = [other, _card("运维甲", "店A", 1)]
    assert combine(mixed) == mixed
