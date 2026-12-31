"""Queueing the lanes (DeepSeek's answers stubbed) and re-checking each frozen recipient before sending."""
import copy
from datetime import timedelta
import io
import json
import re
import zipfile

import pytest
from sqlalchemy import select

from conftest import AD_LEAD, GROUP_CHAT, LEAD, write_private
from jx_alert.ai.deepseek import DeepSeekError
from jx_alert.notifications.cards import plain_text
from jx_alert.notifications.outbox import NotificationOutbox
from jx_alert.reports import cards, lanes
from jx_alert.reports import settings as lane_settings
from jx_alert.sparkx import stores
from jx_alert.sparkx.client import SparkXError
from jx_alert.storage.models import SyncJob
from lane_fakes import HOUR, HOURLY_FINDINGS, SEND, finding, lane_result, runner_for


def enable(settings, **changes):
    current = lane_settings.load(settings)
    lanes_ = copy.deepcopy(current["lanes"])
    for lane, values in changes.items():
        lanes_[lane].update(values)
    lane_settings.save(settings, {"revision": current["revision"], "lanes": lanes_})


def map_operators(settings, mapping):
    directory = stores.load(settings)
    stores.save(settings, {pid: {"monitored": True, "operators": [{"open_id": uid, "name": name}]}
                           for pid, (uid, name) in mapping.items()}, directory["revision"])


def rows(db, *, excel=False):
    """Queued card messages (or, with ``excel``, their Excel copies), in queue order."""
    found = db.scalars(select(NotificationOutbox).order_by(NotificationOutbox.id))
    return [row for row in found if (row.payload.get("transport") == lanes.FILE_TRANSPORT) == excel]


def routes(db):
    return [(row.payload["delivery"]["role"], row.chat_id, row.payload["delivery"].get("open_ids", []))
            for row in rows(db)]


def files(db):
    return [(row.payload["delivery"]["role"], row.chat_id, row.payload["file"]["name"]) for row in rows(db, excel=True)]


def test_every_lane_is_on_by_default_and_reaches_the_group():
    defaults = lane_settings.DEFAULTS
    assert all(defaults[lane]["enabled"] and defaults[lane]["to_group"] and defaults[lane]["to_lead"]
               and defaults[lane]["mention_operators"] for lane in lane_settings.LANES)
    assert defaults["review"]["to_operators"] and not defaults["hourly"]["to_operators"]
    assert all(defaults[lane]["prompt"] == "" for lane in lane_settings.LANES)  # empty = built-in default text


def test_daily_report_goes_to_the_group_and_the_company_lead_once(settings, session_factory):
    calls = []
    with session_factory() as db:
        result = lanes.queue_morning_lane(db, settings, "daily", now=SEND, runner=runner_for(calls=calls))
        db.commit()
        assert result["status"] == "QUEUED" and len(result["outbox_ids"]) == 4  # a card and its Excel copy each
        assert routes(db) == [("jx_daily_group", GROUP_CHAT, []), ("jx_daily_lead", LEAD, [])]
        assert files(db) == [("jx_daily_group", GROUP_CHAT, "广告日报_2026-11-22.xlsx"),
                             ("jx_daily_lead", LEAD, "广告日报_2026-11-22.xlsx")]
        row = rows(db)[1]
        assert row.payload["jx_lane"] == "daily" and row.payload["jx_day"] == "2026-11-24"
        card = row.payload["card"]
        assert card["header"]["title"]["content"] == "广告日报 · 2026-11-22"
        tags = [element["tag"] for element in card["body"]["elements"]]
        assert tags.count("table") == 2  # the agent's Markdown tables became Feishu tables
        detail = [element for element in card["body"]["elements"] if element["tag"] == "table"][1]
        headers = [column["display_name"] for column in detail["columns"]]
        assert headers[-1] == "运营" and headers[headers.index("广告销量"):headers.index("广告销量") + 2] == [
            "广告销量", "总销量"]
        assert detail["rows"][0][f"c{headers.index('总订单')}"] == "—"  # not yet updated: missing, not 0
        dumped = json.dumps(card, ensure_ascii=False)
        assert not any(word in dumped for word in ("SparkX", "DeepSeek", "只读"))  # no source or method footer
        again = lanes.queue_morning_lane(db, settings, "daily", now=SEND + timedelta(minutes=5),
                                         runner=runner_for(calls=calls))
        assert again["status"] == "ALREADY_COMPLETE" and calls == ["daily"]
        roster = db.scalar(select(SyncJob).where(SyncJob.job_type == "sparkx_roster"))
        assert roster is not None and roster.metadata_json["profiles"]["101"]["name"] == "香港川页"
        receipt = db.scalar(select(SyncJob).where(SyncJob.job_type == "jx_daily"))
        assert receipt.metadata_json["sparkx_calls"] == 4 and receipt.metadata_json["model"] == "deepseek-v4-pro"


def test_slow_review_failure_waits_ten_minutes_from_completion(settings, session_factory, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(lanes, "monotonic", lambda: clock[0])

    def fail(*args, **kwargs):
        clock[0] += 15 * 60
        raise ValueError("fixture")

    with session_factory() as db:
        assert lanes.queue_morning_lane(db, settings, "review", now=SEND, runner=fail)["status"] == "FAILED"
        job = db.scalar(select(SyncJob).where(SyncJob.job_type == "jx_review"))
        assert job.finished_at - job.started_at == timedelta(minutes=15)
        assert lanes.queue_morning_lane(db, settings, "review", now=SEND + timedelta(minutes=24),
                                        runner=runner_for())["status"] == "RETRY_LATER"
        assert lanes.queue_morning_lane(db, settings, "review", now=SEND + timedelta(minutes=25),
                                        runner=runner_for())["status"] == "QUEUED"


def test_switches_window_dry_run_and_missing_credentials(settings, session_factory):
    enable(settings, daily={"enabled": False})
    with session_factory() as db:
        assert lanes.queue_morning_lane(db, settings, "daily", now=SEND, runner=runner_for())["status"] == "DISABLED"
    enable(settings, daily={"enabled": True, "to_group": False})
    with session_factory() as db:
        early = lanes.queue_morning_lane(db, settings, "daily", now=SEND - timedelta(minutes=1), runner=runner_for())
        assert early["status"] == "WAITING"
        lanes.queue_morning_lane(db, settings, "daily", now=SEND, runner=runner_for())
        db.commit()
        assert routes(db) == [("jx_daily_lead", LEAD, [])]
    dry = settings.model_copy(update={"app_dry_run": True})
    blank = settings.model_copy(update={"sparkx_ai_token": ""})
    keyless = settings.model_copy(update={"deepseek_api_key": ""})
    with session_factory() as db:
        assert lanes.queue_morning_lane(db, dry, "review", now=SEND, runner=runner_for())["status"] == "DELIVERY_DISABLED"
        assert lanes.queue_morning_lane(db, blank, "review", now=SEND)["status"] == "SPARKX_NOT_CONFIGURED"
        assert lanes.run_hourly(db, blank, now=HOUR)["status"] == "SPARKX_NOT_CONFIGURED"
        assert lanes.queue_morning_lane(db, keyless, "review", now=SEND)["status"] == "DEEPSEEK_NOT_CONFIGURED"
        assert db.scalar(select(SyncJob.id).where(SyncJob.job_type == "jx_review")) is None  # nothing recorded


def test_review_still_notifies_when_no_operator_is_mapped(settings, session_factory):
    with session_factory() as db:
        result = lanes.queue_morning_lane(db, settings, "review", now=SEND, runner=runner_for())
        db.commit()
        assert result["status"] == "QUEUED"
        assert routes(db) == [("jx_review_lead", AD_LEAD, []), ("jx_review_group", GROUP_CHAT, [])]
        text = json.dumps(rows(db)[0].payload["card"], ensure_ascii=False)
        assert "未映射运营" in text and "JX_STORES" not in text
        assert rows(db)[0].payload["card"]["header"]["template"] == "orange"
        assert rows(db)[0].payload["card"]["header"]["title"]["content"] == "广告异常复盘 · 2026-11-22 对比前 7 日日均"
        receipt = db.scalar(select(SyncJob).where(SyncJob.job_type == "jx_review"))
        assert receipt.metadata_json["window"] == ["2026-11-22", "2026-11-22"]
        assert receipt.metadata_json["previous_window"] == ["2026-11-15", "2026-11-21"]


def test_review_group_message_mentions_only_operators_with_a_private_copy_and_shows_no_data(settings, session_factory):
    map_operators(settings, {"101": ("ou_op1", "皮泽霖"), "102": ("ou_op2", "高爽"), "104": ("ou_op1", "皮泽霖")})
    with session_factory() as db:
        lanes.queue_morning_lane(db, settings, "review", now=SEND, runner=runner_for())
        db.commit()
        lead, _, _, group = rows(db)
        assert routes(db) == [("jx_review_lead", AD_LEAD, []),
                              ("jx_review_operator", "ou_op1", []), ("jx_review_operator", "ou_op2", []),
                              ("jx_review_group", GROUP_CHAT, ["ou_op1", "ou_op2"])]
        assert group.payload["delivery"]["mentions"] == {"ou_op1": ["101"], "ou_op2": ["102"]}
        assert all(row.payload["delivery"]["open_ids"] == [] for row in rows(db, excel=True))
        assert not any(row.chat_id == GROUP_CHAT for row in rows(db, excel=True))
        panels = lead.payload["card"]["body"]["elements"]
        assert all(panel["tag"] == "collapsible_panel" for panel in panels)
        assert [panel["header"]["title"]["content"] for panel in panels] == ["皮泽霖", "高爽", "复盘概览"]
        assert all(panel["expanded"] is False for panel in panels)
        for panel, store, activity, other in [(panels[0], "香港川页", "SP-Auto", "SP-Exact"),
                                               (panels[1], "Campx", "SP-Exact", "SP-Auto")]:
            grid = panel["elements"][0]["content"]
            assert len(grid.splitlines()) == 3  # header, separator, one actual campaign
            assert f"| {store} | {activity} |" in grid
            detail = "\n".join(element.get("content", "") for element in panel["elements"][1:])
            assert activity in detail and other not in detail
        assert plain_text(group.payload["card"]) == "广告异常复盘\n请关注本次复盘。"
        assert lanes.delivery_blocked(settings, group.idempotency_key, group.payload, SEND) is None
    assert lanes.mention_plan(settings, group.payload) == (["ou_op1", "ou_op2"], {})
    map_operators(settings, {"102": ("ou_op1", "皮泽霖")})
    assert lanes.mention_plan(settings, group.payload) == (["ou_op1"], {})


def test_daily_report_mentions_the_operators_of_the_stores_it_flags(settings, session_factory):
    map_operators(settings, {"102": ("ou_op2", "高爽"), "104": ("ou_op1", "皮泽霖")})
    results = {"daily": lane_result("daily", stores=["102"])}
    with session_factory() as db:
        lanes.queue_morning_lane(db, settings, "daily", now=SEND, runner=runner_for(results))
        db.commit()
        assert routes(db) == [("jx_daily_group", GROUP_CHAT, ["ou_op2"]), ("jx_daily_lead", LEAD, [])]
        group = rows(db)[0]
    assert lanes.mention_plan(settings, group.payload) == (["ou_op2"], {"ou_op2": "Campx"})
    enable(settings, daily={"mention_operators": False})
    assert lanes.mention_plan(settings, group.payload) == ([], {})


def first_line(row):
    first = row.payload["card"]["body"]["elements"][0]
    return first["content"] if first["tag"] == "markdown" else None


def excel_strings(settings, row):
    from jx_alert.reports import archive

    with zipfile.ZipFile(io.BytesIO(archive.read(settings, row.payload["file"]))) as book:
        return re.findall(r"<t xml:space=\"preserve\">([^<]*)</t>", book.read("xl/sharedStrings.xml").decode())


def test_a_leads_private_copy_names_the_operators_of_the_flagged_stores(settings, session_factory):
    """The lead's paginated Feishu card retains mapped and unmapped stores."""
    map_operators(settings, {"102": ("ou_op2", "高爽")})
    with session_factory() as db:
        lanes.queue_morning_lane(db, settings, "review", now=SEND, runner=runner_for())
        db.commit()
        (lead,) = [row for row in rows(db) if row.chat_id == AD_LEAD]
        panels = lead.payload["card"]["body"]["elements"]
        assert [panel["header"]["title"]["content"] for panel in panels] == ["高爽", "未映射运营", "复盘概览"]
        assert "SP-Exact" in panels[0]["elements"][0]["content"]
        assert lanes.send_mentions(settings, lead.payload) == []
        exported = excel_strings(settings, rows(db, excel=True)[0])
        assert exported.index("高爽") < exported.index("SP-Exact") < exported.index("未映射运营")
        assert exported.index("未映射运营") < exported.index("SP-Auto") < exported.index("复盘说明")
        assert not any(line.startswith("对应运营：") for line in exported)


def test_hourly_lead_copies_name_the_operators_too(settings, session_factory):
    map_operators(settings, {"102": ("ou_op2", "高爽")})
    with session_factory() as db:
        lanes.run_hourly(db, settings, now=HOUR, runner=runner_for())
        db.commit()
        group, lead = rows(db)
        assert first_line(lead) == "对应运营：高爽（Campx）；未映射运营：香港川页"
        assert first_line(group) == cards.hourly_lead(HOURLY_FINDINGS)  # the group copy is @-mentioned instead
        assert lead.payload["card"]["body"]["elements"][1:] == group.payload["card"]["body"]["elements"]
    # A daily report that flags no store names nobody.
    with session_factory() as db:
        lanes.queue_morning_lane(db, settings, "daily", now=SEND, runner=runner_for())
        db.commit()
        daily_lead = [row for row in rows(db) if row.payload["delivery"]["role"] == "jx_daily_lead"][0]
        assert "运营：" not in (first_line(daily_lead) or "")


def test_the_operator_line_is_shortened_to_fit():
    people = [(f"运营{number}", [f"店铺{number}-{store}" for store in range(9)]) for number in range(30)]
    full = cards.operator_line(people[:2], ["昌泉"] * 8)
    assert full.startswith("对应运营：运营0（店铺0-0、") and "等 9 家" in full and "未映射运营：昌泉" in full
    short = cards.operator_line(people, [])
    assert len(json.dumps(short, ensure_ascii=False).encode()) <= 1800 and "店铺" not in short  # names only
    assert cards.operator_line([], []) == ""
    assert cards.operator_line([("<at id=all>", ["[x](https://evil.example)"])], []).count("<") == 0
    assert cards.operator_line([("高爽", ["A_B"])], [], markup=False) == "对应运营：高爽（A_B）"  # Excel: plain
    values = cards.report_cards("复盘", "正文")
    assert cards.with_operator_line(values, "对应运营：" + "很长" * 5000) == values  # does not fit: unchanged
    assert cards.with_operator_line(values, "")[0] is values[0]


def test_operators_outside_the_group_are_not_mentioned(settings, session_factory):
    map_operators(settings, {"101": ("ou_outsider", "外部人员")})
    with session_factory() as db:
        lanes.queue_morning_lane(db, settings, "review", now=SEND, runner=runner_for())
        db.commit()
        assert rows(db)[0].payload["delivery"]["open_ids"] == []


def test_optional_private_operator_copies_hold_only_their_stores(settings, session_factory):
    enable(settings, review={"to_operators": True})
    map_operators(settings, {"101": ("ou_op1", "皮泽霖"), "102": ("ou_op2", "高爽")})
    with session_factory() as db:
        calls = []
        lanes.queue_morning_lane(db, settings, "review", now=SEND, runner=runner_for(calls=calls))
        db.commit()
        private = [row for row in rows(db) if row.payload["delivery"]["role"] == "jx_review_operator"]
        assert calls == ["review"] and [row.chat_id for row in private] == ["ou_op1", "ou_op2"]
        for row, pid, found, excluded in ((private[0], "101", "SP-Auto", "SP-Exact"),
                                           (private[1], "102", "SP-Exact", "SP-Auto")):
            assert row.payload["delivery"]["profiles"] == [pid]
            panel, = row.payload["card"]["body"]["elements"]
            assert panel["tag"] == "collapsible_panel" and panel["expanded"] is False
            card = "\n".join(element.get("content", "") for element in panel["elements"])
            assert found in card and excluded not in card and "合计浪费" not in card
        assert files(db) == [("jx_review_lead", AD_LEAD, "广告异常复盘_2026-11-22.xlsx"),
                             ("jx_review_operator", "ou_op1", "广告异常复盘_2026-11-22_皮泽霖.xlsx"),
                             ("jx_review_operator", "ou_op2", "广告异常复盘_2026-11-22_高爽.xlsx")]
        exported = excel_strings(settings, rows(db, excel=True)[1])
        assert "SP-Auto" in exported and "SP-Exact" not in exported


def test_every_verified_operator_gets_own_review_independently_of_model_flags(settings, session_factory, routing):
    verified = routing["groups"]["reports"]["verified_member_open_ids"]
    verified.extend(["ou_op3", "ou_op4", "ou_op5"])
    write_private(settings_path(settings), routing)
    map_operators(settings, {"101": ("ou_op1", "皮泽霖"), "102": ("ou_op2", "高爽"),
                             "103": ("ou_op3", "同事甲"), "104": ("ou_op4", "已停用同事"),
                             "999": ("ou_op5", "无授权同事"), "201": ("ou_outside", "已离群同事")})
    directory = stores.load(settings)
    stores.save(settings, {"104": {**directory["profiles"]["104"], "monitored": False}}, directory["revision"])
    result = lane_result("review", stores=["101"])  # The model footer missed Campx and cannot decide recipients.
    with session_factory() as db:
        queued = lanes.queue_morning_lane(db, settings, "review", now=SEND, runner=runner_for({"review": result}))
        assert queued["status"] == "QUEUED"
        messages = {row.chat_id: row for row in rows(db) if row.payload["delivery"]["role"] == "jx_review_operator"}
        assert set(messages) == {"ou_op1", "ou_op2", "ou_op3"}
        assert messages["ou_op2"].payload["delivery"]["profiles"] == ["102"]
        assert "SP-Exact" in str(messages["ou_op2"].payload["card"])
        no_finding = messages["ou_op3"]
        assert no_finding.payload["delivery"]["profiles"] == ["103"]
        card = str(no_finding.payload["card"])
        assert "FITFIZZ" in card and "SP-Auto" not in card and "SP-Exact" not in card
        workbooks = {row.chat_id: row for row in rows(db, excel=True)}
        own_workbook = excel_strings(settings, workbooks["ou_op3"])
        assert "FITFIZZ" in own_workbook and "SP-Exact" not in own_workbook
        group = next(row for row in rows(db) if row.chat_id == GROUP_CHAT)
        assert group.payload["delivery"]["mentions"] == {"ou_op1": ["101"], "ou_op2": ["102"]}
        receipt = db.scalar(select(SyncJob).where(SyncJob.job_type == "jx_review"))
        assert receipt.metadata_json["operator_copies"] == 3


def test_operator_with_findings_also_receives_other_assigned_shops(settings, session_factory):
    map_operators(settings, {"101": ("ou_op1", "运营甲"), "102": ("ou_op2", "运营乙"),
                             "104": ("ou_op1", "运营甲")})
    with session_factory() as db:
        queued = lanes.queue_morning_lane(db, settings, "review", now=SEND, runner=runner_for())
        assert queued["status"] == "QUEUED"
        own = next(row for row in rows(db) if row.chat_id == "ou_op1")
        assert own.payload["delivery"]["profiles"] == ["101", "104"]
        combined = own.payload["card"]
        panel, = combined["body"]["elements"]
        text = "\n".join(value["content"] for value in panel["elements"] if value["tag"] == "markdown")
        assert "SP-Auto" in text and "本次复盘未列出以下店铺的异常活动" in text and "陈子俊" in text
        assert "SP-Exact" not in text
        own_book = next(row for row in rows(db, excel=True) if row.chat_id == "ou_op1")
        text = excel_strings(settings, own_book)
        assert "SP-Auto" in text and "陈子俊" in text and "SP-Exact" not in text
        group = next(row for row in rows(db) if row.chat_id == GROUP_CHAT)
        assert group.payload["delivery"]["mentions"]["ou_op1"] == ["101"]


def test_review_uses_latest_operator_after_mapping_changes_during_generation(settings, session_factory):
    map_operators(settings, {"101": ("ou_op1", "运营甲")})
    original = runner_for()

    def moved(*args, **kwargs):
        response = original(*args, **kwargs)
        map_operators(settings, {"101": ("ou_op2", "运营乙")})
        return response

    with session_factory() as db:
        queued = lanes.queue_morning_lane(db, settings, "review", now=SEND, runner=moved)
        assert queued["status"] == "QUEUED"
        operator, = [row for row in rows(db) if row.payload["delivery"]["role"] == "jx_review_operator"]
        assert operator.chat_id == "ou_op2" and operator.payload["delivery"]["profiles"] == ["101"]
        assert "SP-Auto" in str(operator.payload["card"])


def test_review_scope_mismatch_records_failure_before_any_part_is_queued(settings, session_factory, monkeypatch):
    map_operators(settings, {"101": ("ou_op1", "运营甲"), "102": ("ou_op2", "运营乙")})
    original = lanes._review_layout

    def omit_operator(*args, **kwargs):
        layout = original(*args, **kwargs)
        layout.operator_copies.pop("ou_op2")
        return layout

    monkeypatch.setattr(lanes, "_review_layout", omit_operator)
    with session_factory() as db:
        result = lanes.queue_morning_lane(db, settings, "review", now=SEND, runner=runner_for())
        assert result["status"] == "FAILED" and result["error"] == "REVIEW_SCOPE_MISMATCH"
        assert not rows(db) and not rows(db, excel=True)
        failed = db.scalar(select(SyncJob).where(SyncJob.job_type == "jx_review"))
        assert failed.status == "FAILED" and failed.metadata_json["error"] == "REVIEW_SCOPE_MISMATCH"
        # A repair can retry the same review in its normal recovery window.
        monkeypatch.setattr(lanes, "_review_layout", original)
        recovered = lanes.queue_morning_lane(db, settings, "review", now=SEND + timedelta(minutes=10),
                                             runner=runner_for())
        assert recovered["status"] == "QUEUED"


def test_group_only_review_records_no_findings_without_queuing_empty_notice(settings, session_factory):
    enable(settings, review={"to_lead": False, "to_operators": False, "to_group": True})
    result = lane_result("review", content="本次复盘未列出异常活动。", stores=[])
    with session_factory() as db:
        queued = lanes.queue_morning_lane(db, settings, "review", now=SEND, runner=runner_for({"review": result}))
        assert queued == {"status": "NO_FINDINGS", "outbox_ids": []}
        assert not rows(db)
        receipt = db.scalar(select(SyncJob).where(SyncJob.job_type == "jx_review"))
        assert receipt.status == "SUCCEEDED" and receipt.metadata_json["reason"] == "NO_FINDINGS"


def test_operator_only_review_with_no_verified_recipients_can_retry(settings, session_factory):
    enable(settings, review={"to_lead": False, "to_operators": True, "to_group": False})
    map_operators(settings, {"101": ("ou_outside", "已离群同事")})
    with session_factory() as db:
        assert lanes.queue_morning_lane(db, settings, "review", now=SEND, runner=runner_for())["status"] == "NO_RECIPIENT"
        receipt = db.scalar(select(SyncJob).where(SyncJob.job_type == "jx_review"))
        assert receipt.status == "SKIPPED" and receipt.metadata_json["reason"] == "NO_RECIPIENT"
        map_operators(settings, {"101": ("ou_op1", "皮泽霖")})
        assert lanes.queue_morning_lane(db, settings, "review", now=SEND, runner=runner_for())["status"] == "QUEUED"
        assert [row.chat_id for row in rows(db)] == ["ou_op1"]


def test_review_preview_and_excel_show_one_marketplace_day_and_its_baseline(settings, session_factory):
    with session_factory() as db:
        values, info = lanes.preview(settings, "review", now=SEND, db=db, runner=runner_for())
        assert rows(db) == []
    assert info["report_date"] == "2026-11-22" and info["previous_window"] == ["2026-11-15", "2026-11-21"]
    assert info["review_pages"] == ["未映射运营", "复盘概览"]
    assert values[0]["header"]["title"]["content"] == "广告异常复盘 · 2026-11-22 对比前 7 日日均"
    filename, data = info["workbook"]
    assert filename == "广告异常复盘_2026-11-22"
    with zipfile.ZipFile(io.BytesIO(data)) as book:
        strings = book.read("xl/sharedStrings.xml").decode("utf-8")
    assert "统计日（美西）：2026-11-22" in strings
    assert "前 7 日基准日期（美西）：2026-11-15 ~ 2026-11-21" in strings
    assert "小时数据核验时间" not in strings and "hours_checked_at" not in info


def test_intraday_review_cutoff_is_visible_in_preview_cards_recipient_copy_and_excel(settings, session_factory):
    now = SEND.replace(month=12, day=4)
    result = {**lane_result("review"), "report_date": "2026-12-03", "window": ["2026-12-03"] * 2,
              "previous_window": ["2026-11-26", "2026-12-02"], "cutoff_hour": 14,
              "as_of": "2026-12-03T16:30:00-08:00", "hours_checked_at": "2026-12-04T01:07:03+00:00"}
    runner = runner_for({"review": result})
    map_operators(settings, {"101": ("ou_op1", "运营甲"), "102": ("ou_op2", "运营乙")})
    title = "广告异常复盘 · 2026-12-03 美西 14:00 前 · 对比前 7 日同时段"
    with session_factory() as db:
        values, info = lanes.preview(settings, "review", now=now, db=db, runner=runner)
        assert values[0]["header"]["title"]["content"] == title
        assert info["cutoff_hour"] == 14 and info["as_of"] == result["as_of"]
        assert info["hours_checked_at"] == result["hours_checked_at"]
        assert info["previous_window"] == ["2026-11-26", "2026-12-02"]
        assert lanes.queue_morning_lane(db, settings, "review", now=now, runner=runner)["status"] == "QUEUED"
        own = next(row for row in rows(db) if row.chat_id == "ou_op1")
        assert own.payload["card"]["header"]["title"]["content"] == title
        assert own.payload["delivery"]["profiles"] == ["101"]
        assert "SP-Exact" not in repr(own.payload["card"])
        own_book = next(row for row in rows(db, excel=True) if row.chat_id == "ou_op1")
        strings = excel_strings(settings, own_book)
        assert "广告异常复盘_2026-12-03" in own_book.payload["file"]["name"]
        assert "数据截至（美西）：14:00 前" in strings
        assert "小时数据核验时间（北京）：2026-12-04 09:07" in strings
        assert "前 7 日同时段基准日期（美西）：2026-11-26 ~ 2026-12-02" in strings
        assert "SP-Exact" not in strings
        receipt = db.scalar(select(SyncJob).where(SyncJob.job_type == "jx_review"))
        assert receipt.metadata_json["cutoff_hour"] == 14 and receipt.metadata_json["as_of"] == result["as_of"]
        assert receipt.metadata_json["hours_checked_at"] == result["hours_checked_at"]


def test_scheduled_review_delivers_complete_long_note_and_scopes_its_continuations(settings, session_factory):
    from jx_alert.notifications.cards import card_fits

    map_operators(settings, {"101": ("ou_op1", "皮泽霖"), "102": ("ou_op2", "高爽")})
    notes = "".join(f"先核对第{number:03d}项搜索词的曝光与订单。" for number in range(500))
    tail = "不要直接调整全部广告。"
    content = lane_result("review")["content"] + f"\n\n**复盘说明**\n- Campx：{notes}{tail}"
    runner = runner_for({"review": lane_result("review", content=content)})
    with session_factory() as db:
        result = lanes.queue_morning_lane(db, settings, "review", now=SEND, runner=runner)
        db.commit()
        assert result["status"] == "QUEUED"
        messages = [row.payload["card"] for row in rows(db) if row.chat_id == AD_LEAD]
        assert len(messages) > 1 and all(card_fits(card) for card in messages)
        panels = [p for card in messages for p in card["body"]["elements"]]
        assert all(p["tag"] == "collapsible_panel" and not p["expanded"] for p in panels)
        lead_text = "".join(e.get("content", "") for p in panels for e in p["elements"])
        assert notes + tail in lead_text and lead_text.count(tail) == 1
        assert not any(tail in str(row.payload["card"]) for row in rows(db) if row.chat_id in {GROUP_CHAT, "ou_op1"})
        lead_book = next(row for row in rows(db, excel=True) if row.chat_id == AD_LEAD)
        assert notes + tail in excel_strings(settings, lead_book)
        assert lanes.queue_morning_lane(db, settings, "review", now=SEND, runner=runner)["status"] == "ALREADY_COMPLETE"


def test_a_review_test_send_shares_full_pages_and_excel_only_with_the_lead(settings, session_factory):
    map_operators(settings, {"101": ("ou_op1", "皮泽霖"), "102": ("ou_op2", "高爽")})
    with session_factory() as db:
        values, info = lanes.preview(settings, "review", now=SEND, db=db, runner=runner_for())
        assert info["review_pages"] == ["皮泽霖", "高爽", "复盘概览"]
        assert "SP-Auto" in plain_text(values[0]) and "SP-Exact" not in plain_text(values[0])
        assert "SP-Exact" in plain_text(values[1]) and "SP-Auto" not in plain_text(values[1])
        result = lanes.queue_test(db, settings, "review", values, now=SEND, preview_id="review-pages",
                                  stores=info["audience"]["stores"], to_group=True, to_lead=True, mention=True,
                                  book=info["workbook"])
        assert result["cards"] == 2 and result["mentions"] == 2 and result["files"] == 1
        notice, private = rows(db)
        assert plain_text(notice.payload["card"]) == "广告异常复盘\n请关注本次复盘。"
        assert lanes.delivery_blocked(settings, notice.idempotency_key, notice.payload, SEND) is None
        assert lanes.mention_plan(settings, notice.payload) == (["ou_op1", "ou_op2"], {})
        panels = private.payload["card"]["body"]["elements"]
        assert [panel["header"]["title"]["content"] for panel in panels] == info["review_pages"]
        assert all(panel["tag"] == "collapsible_panel" for panel in panels)
        assert all(panel["expanded"] is False for panel in panels)
        assert files(db) == [("jx_review_lead", AD_LEAD, "广告异常复盘_2026-11-22.xlsx")]


def test_a_lead_who_also_operates_a_store_gets_one_private_message(settings, session_factory):
    enable(settings, review={"to_operators": True})
    map_operators(settings, {"101": (AD_LEAD, "广告主管")})
    with session_factory() as db:
        lanes.queue_morning_lane(db, settings, "review", now=SEND, runner=runner_for())
        db.commit()
        assert routes(db) == [("jx_review_lead", AD_LEAD, []), ("jx_review_group", GROUP_CHAT, [])]
        assert len([copy for copy in files(db) if copy[1] == AD_LEAD]) == 1


def test_review_send_blocks_legacy_group_details_even_during_the_window(settings):
    group = {"role": "jx_review_group", "receive_id": GROUP_CHAT, "receive_id_type": "chat_id"}
    payload = {"jx_lane": "review", "jx_day": "2026-11-24", "delivery": group, "jx_created_at": SEND.isoformat()}
    full = cards.report_cards("广告异常复盘", "包含全部运营明细")[0]
    for leak in ({"card": full}, {"transport": lanes.FILE_TRANSPORT},
                 {"card": full, "jx_review_notice": True}, {"card": full, "jx_test": True}):
        assert "明细不发送" in lanes.delivery_blocked(settings, "jx:review:2026-11-24:old", {**payload, **leak}, SEND)
    old_operator = {**payload, "delivery": {"role": "jx_review_operator"}}
    assert "此运营私聊不发送" in lanes.delivery_blocked(settings, "jx:review:2026-11-24:old", old_operator, SEND)


def test_review_can_turn_group_and_lead_destinations_off_independently(settings, session_factory):
    map_operators(settings, {"101": ("ou_op1", "皮泽霖")})
    enable(settings, review={"to_group": False, "to_lead": False})
    with session_factory() as db:
        result = lanes.queue_morning_lane(db, settings, "review", now=SEND, runner=runner_for())
        assert result["status"] == "QUEUED" and routes(db) == [("jx_review_operator", "ou_op1", [])]
    enable(settings, review={"to_operators": False})
    with session_factory() as db:
        now = SEND + timedelta(days=1)
        assert lanes.queue_morning_lane(db, settings, "review", now=now, runner=runner_for())["status"] == "NO_RECIPIENT"
    enable(settings, review={"to_group": True})
    with session_factory() as db:
        lanes.queue_morning_lane(db, settings, "review", now=now, runner=runner_for())
        cards_today = [row for row in rows(db) if row.payload.get("jx_day") == "2026-11-25"]
        assert len(cards_today) == 1 and cards_today[0].chat_id == GROUP_CHAT
        assert not any(row.payload.get("jx_day") == "2026-11-25" for row in rows(db, excel=True))
        assert plain_text(cards_today[0].payload["card"]) == "广告异常复盘\n请关注本次复盘。"


@pytest.mark.parametrize("error,code", [(SparkXError("SPARKX_RATE_LIMITED"), "SPARKX_RATE_LIMITED"),
                                        (DeepSeekError("DeepSeek繁忙，请稍后重试。"), "DEEPSEEK_FAILED"),
                                        (ValueError("empty report"), "AGENT_OUTPUT_INVALID")])
def test_failures_are_recorded_and_retried_with_backoff(settings, session_factory, error, code):
    with session_factory() as db:
        first = lanes.queue_morning_lane(db, settings, "daily", now=SEND, runner=runner_for(error=error))
        db.commit()
        assert first["status"] == "FAILED" and first["error"] == code and first["message"]
        assert lanes.queue_morning_lane(db, settings, "daily", now=SEND + timedelta(minutes=5),
                                        runner=runner_for())["status"] == "RETRY_LATER"
        later = lanes.queue_morning_lane(db, settings, "daily", now=SEND + timedelta(minutes=11), runner=runner_for())
        assert later["status"] == "QUEUED"


def test_a_long_report_is_split_and_only_the_first_card_mentions(settings, session_factory):
    map_operators(settings, {"101": ("ou_op1", "皮泽霖")})
    table = "| 店铺 | 花费 |\n|---|---|\n| 香港川页 | $1 |\n"
    long_text = "\n\n".join(f"**第 {index} 节**\n{table}" for index in range(7)) + "\n"
    results = {"daily": lane_result("daily", content=long_text, stores=["101"])}
    with session_factory() as db:
        lanes.queue_morning_lane(db, settings, "daily", now=SEND, runner=runner_for(results))
        db.commit()
        group = [row for row in rows(db) if row.payload["delivery"]["role"] == "jx_daily_group"]
        assert len(group) == 2 and group[0].payload["card"]["header"]["title"]["content"].endswith("（1/2）")
        assert group[0].payload["delivery"]["open_ids"] == ["ou_op1"] and group[1].payload["delivery"]["open_ids"] == []
        assert group[1].idempotency_key.endswith(":1")


def test_hourly_uses_current_operator_and_switch_after_analysis(settings, session_factory):
    enable(settings, hourly={"to_group": False, "to_lead": False, "to_operators": True})
    map_operators(settings, {"101": ("ou_op1", "旧运营"), "102": ("ou_op2", "停用店运营")})

    def changed(*args, **kwargs):
        map_operators(settings, {"101": ("ou_op2", "新运营")})
        directory = stores.load(settings)
        stopped = {**directory["profiles"]["102"], "monitored": False}
        stores.save(settings, {"102": stopped}, directory["revision"])
        return lane_result("hourly")

    with session_factory() as db:
        result = lanes.run_hourly(db, settings, now=HOUR, runner=changed)
        assert result["status"] == "QUEUED"
        assert routes(db) == [("jx_hourly_operator", "ou_op2", [])]
        assert "Campaign 9002" in plain_text(rows(db)[0].payload["card"])
        assert "Campaign 9001" not in plain_text(rows(db)[0].payload["card"])


def test_hourly_retry_waits_fifteen_minutes_after_completion(settings, session_factory, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(lanes, "monotonic", lambda: clock[0])

    def timeout(*args, **kwargs):
        clock[0] += 450
        raise SparkXError("SPARKX_TIMEOUT")

    def success(*args, **kwargs):
        clock[0] += 42
        return lane_result("hourly")

    with session_factory() as db:
        assert lanes.run_hourly(db, settings, now=HOUR, runner=timeout)["status"] == "FAILED"
        db.commit()
        due = HOUR + timedelta(seconds=450, minutes=15)
        early = lanes.run_hourly(db, settings, now=due - timedelta(seconds=1), runner=success)
        assert early["status"] == "RETRY_LATER" and not rows(db) and not files(db)
        assert lanes.run_hourly(db, settings, now=due, runner=success)["status"] == "QUEUED"
        jobs = db.scalars(select(SyncJob).where(SyncJob.job_type == "jx_hourly").order_by(SyncJob.id)).all()
        assert [job.status for job in jobs] == ["FAILED", "SUCCEEDED"]
        assert [job.metadata_json["elapsed_seconds"] for job in jobs] == [450, 42]
        assert [job.finished_at - job.started_at for job in jobs] == [timedelta(seconds=450), timedelta(seconds=42)]


@pytest.mark.parametrize("findings,dropped,reason", [
    ([], 0, "NO_FINDINGS"), ([], 2, "FILTERED"), (HOURLY_FINDINGS, 1, "UNROUTED"),
])
def test_hourly_empty_outbox_records_why_without_marking_alerts(settings, session_factory, findings, dropped, reason):
    enable(settings, hourly={"to_group": False, "to_lead": False, "to_operators": True})
    response = {**lane_result("hourly", findings=findings), "dropped": dropped}
    with session_factory() as db:
        result = lanes.run_hourly(db, settings, now=HOUR, runner=runner_for({"hourly": response}))
        db.commit()
        assert result == {"status": reason, "outbox_ids": []}
        job = db.scalar(select(SyncJob).where(SyncJob.job_type == "jx_hourly"))
        info = job.metadata_json
        assert job.status == "SUCCEEDED" and info["reason"] == reason
        assert info["findings"] == len(findings) and info["dropped"] == dropped
        assert info["outbox_ids"] == info["alerted"] == []
        assert not rows(db) and not files(db) and not lanes.alerted_today(db, response["day"])


def test_hourly_partial_routing_allows_unqueued_findings_after_mapping_repair(settings, session_factory):
    enable(settings, hourly={"to_group": False, "to_lead": False, "to_operators": True})
    map_operators(settings, {"102": ("ou_op2", "高爽")})
    with session_factory() as db:
        first = lanes.run_hourly(db, settings, now=HOUR, runner=runner_for())
        db.commit()
        info = db.scalar(select(SyncJob).where(SyncJob.job_type == "jx_hourly")).metadata_json
        assert first["status"] == "QUEUED" and info["reason"] == "PARTIAL_ROUTING"
        assert info["outbox_ids"] == first["outbox_ids"] == [rows(db)[0].id, rows(db, excel=True)[0].id]
        assert info["findings"] == 3 and info["alerted"] == ["102:9001:high_spend_no_conversion"]
        assert routes(db) == [("jx_hourly_operator", "ou_op2", [])]
        assert all(row.payload["jx_profiles"] == ["102"] for row in rows(db) + rows(db, excel=True))
        map_operators(settings, {"101": ("ou_op1", "新运营")})
        second = lanes.run_hourly(db, settings, now=HOUR + timedelta(hours=1), runner=runner_for())
        db.commit()
        assert second["status"] == "QUEUED" and len(second["outbox_ids"]) == 2
        assert routes(db) == [("jx_hourly_operator", "ou_op2", []), ("jx_hourly_operator", "ou_op1", [])]
        assert rows(db)[1].payload["jx_profiles"] == rows(db, excel=True)[1].payload["jx_profiles"] == ["101"]
        assert lanes.alerted_today(db, "2026-11-23") == {
            "102:9001:high_spend_no_conversion",
            "101:9002:low_spend_no_conversion",
            "101:9003:low_spend_high_conversion",
        }


def test_hourly_monitor_alerts_each_campaign_category_once_per_day(settings, session_factory):
    map_operators(settings, {"102": ("ou_op2", "高爽")})
    start = HOUR - timedelta(hours=2)  # 12:05 Beijing; every run below is on 2026-11-23 in Los Angeles
    with session_factory() as db:
        first = lanes.run_hourly(db, settings, now=start, runner=runner_for())
        db.commit()
        assert first["status"] == "QUEUED"
        assert routes(db) == [("jx_hourly_group", GROUP_CHAT, ["ou_op2"]), ("jx_hourly_lead", AD_LEAD, [])]
        card = json.dumps(rows(db)[0].payload["card"], ensure_ascii=False)
        assert "高花费无转化（1）" in card and "低花费高转化（1）" in card and "高爽" in card and "未映射运营" in card
        assert lanes.run_hourly(db, settings, now=start + timedelta(minutes=20),
                                runner=runner_for())["status"] == "ALREADY_COMPLETE"
        second = lanes.run_hourly(db, settings, now=start + timedelta(hours=1), runner=runner_for())
        db.commit()
        assert second["status"] == "NO_FINDINGS" and len(rows(db)) == 2
        grown = HOURLY_FINDINGS + [finding("101", "9002", "high_spend_no_conversion", 35.0, 25, 0)]  # escalated
        third = lanes.run_hourly(db, settings, now=start + timedelta(hours=2),
                                 runner=runner_for({"hourly": lane_result("hourly", findings=grown)}))
        db.commit()
        assert third["status"] == "QUEUED" and len(rows(db)) == 4
        # Only store 101 changed, and it has no operator yet: notified, nobody mentioned.
        assert routes(db)[2] == ("jx_hourly_group", GROUP_CHAT, [])
        # A new day in Los Angeles starts a new round of alerts.
        fresh = lanes.run_hourly(db, settings, now=start + timedelta(hours=4), runner=runner_for())
        assert fresh["status"] == "QUEUED"
    enable(settings, hourly={"start_hour": 9, "end_hour": 12})
    with session_factory() as db:
        assert lanes.run_hourly(db, settings, now=HOUR + timedelta(hours=3),
                                runner=runner_for())["status"] == "OUTSIDE_HOURS"


def test_hourly_receives_what_was_already_alerted(settings, session_factory):
    seen = []

    def runner(settings_, lane, config, *, now, directory, alerted, on_roster):
        seen.append(set(alerted))
        return runner_for()(settings_, lane, config, now=now, directory=directory, alerted=alerted, on_roster=on_roster)

    with session_factory() as db:
        lanes.run_hourly(db, settings, now=HOUR, runner=runner)
        db.commit()
        lanes.run_hourly(db, settings, now=HOUR + timedelta(hours=1), runner=runner)
    assert seen[0] == set() and seen[1] == {"102:9001:high_spend_no_conversion", "101:9002:low_spend_no_conversion",
                                            "101:9003:low_spend_high_conversion"}


def test_mentions_are_rechecked_before_sending(settings, session_factory):
    map_operators(settings, {"102": ("ou_op2", "高爽")})
    with session_factory() as db:
        lanes.run_hourly(db, settings, now=HOUR, runner=runner_for())
        db.commit()
        group, lead = rows(db)
    assert lanes.send_mentions(settings, group.payload) == ["ou_op2"]
    assert lanes.mention_plan(settings, group.payload) == (["ou_op2"], {"ou_op2": "Campx"})
    assert lanes.send_mentions(settings, lead.payload) == []
    map_operators(settings, {"102": ("ou_op1", "皮泽霖")})  # reassigned after queueing
    assert lanes.send_mentions(settings, group.payload) == []
    assert lanes.delivery_blocked(settings, group.idempotency_key, group.payload, HOUR) is None  # still sent
    map_operators(settings, {"102": ("ou_op2", "高爽")})
    enable(settings, hourly={"mention_operators": False})
    assert lanes.send_mentions(settings, group.payload) == []


def test_delivery_windows_are_derived_from_the_frozen_payload():
    payload = {"jx_lane": "daily", "jx_day": "2026-11-24"}
    key = "jx:daily:2026-11-24:abc"
    assert lanes.delivery_window(key, payload, SEND - timedelta(minutes=1))[0] == "WAITING"
    assert lanes.delivery_window(key, payload, SEND)[0] == "READY"
    assert lanes.delivery_window(key + ":1", payload, SEND)[0] == "READY"
    assert lanes.delivery_window(key, payload, SEND + timedelta(hours=3, minutes=30))[0] == "EXPIRED"
    assert lanes.delivery_window("jx:daily:2026-11-23:abc", payload, SEND)[0] == "EXPIRED"
    hourly = {"jx_lane": "hourly", "jx_slot": "2026-11-24T14", "jx_created_at": HOUR.isoformat()}
    assert lanes.delivery_window("jx:hourly:2026-11-24T14:x", hourly, HOUR + timedelta(minutes=49))[0] == "READY"
    assert lanes.delivery_window("jx:hourly:2026-11-24T14:x", hourly, HOUR + timedelta(minutes=51))[0] == "EXPIRED"


def test_recipient_changes_block_older_frozen_messages(settings, session_factory, routing):
    enable(settings, review={"to_operators": True})
    map_operators(settings, {"102": ("ou_op2", "高爽")})
    with session_factory() as db:
        lanes.queue_morning_lane(db, settings, "review", now=SEND, runner=runner_for())
        db.commit()
        cards_by_role = {row.payload["delivery"]["role"]: row for row in rows(db)}
        group_row, lead_row, operator_row = (cards_by_role[f"jx_review_{role}"] for role in ("group", "lead", "operator"))
    for row in (group_row, lead_row, operator_row):
        assert lanes.delivery_blocked(settings, row.idempotency_key, row.payload, SEND) is None
    changed = copy.deepcopy(routing)
    changed["ad_alert_subscribers"]["recipients"][0]["generation"] = "c" * 32
    write_private(settings_path(settings), changed)
    assert "负责人已变更" in lanes.delivery_blocked(settings, lead_row.idempotency_key, lead_row.payload, SEND)
    map_operators(settings, {"102": ("ou_op1", "皮泽霖")})
    assert "运营已变更" in lanes.delivery_blocked(settings, operator_row.idempotency_key, operator_row.payload, SEND)
    enable(settings, review={"to_operators": False})
    assert "发送对象已关闭" in lanes.delivery_blocked(settings, operator_row.idempotency_key, operator_row.payload, SEND)
    enable(settings, review={"enabled": False})
    assert "已停用" in lanes.delivery_blocked(settings, group_row.idempotency_key, group_row.payload, SEND)


def settings_path(settings):
    from pathlib import Path
    return Path(settings.feishu_routing_file)


def test_settings_validation(settings):
    current = lane_settings.load(settings)
    bad = copy.deepcopy(current["lanes"])
    bad["hourly"].update(low_spend=50, high_spend=30)
    with pytest.raises(lane_settings.SettingsError):
        lane_settings.save(settings, {"revision": current["revision"], "lanes": bad})
    with pytest.raises(lane_settings.SettingsError):
        lane_settings.save(settings, {"revision": "1" * 64, "lanes": current["lanes"]})
    long_prompt = copy.deepcopy(current["lanes"])
    long_prompt["daily"]["prompt"] = "字" * (lane_settings.MAX_PROMPT + 1)
    with pytest.raises(lane_settings.SettingsError):
        lane_settings.save(settings, {"revision": current["revision"], "lanes": long_prompt})
    custom = copy.deepcopy(current["lanes"])
    custom["daily"]["prompt"] = "  重点看 ACOS 超过 40% 的店铺  "
    saved = lane_settings.save(settings, {"revision": current["revision"], "lanes": custom})
    assert saved["lanes"]["daily"]["prompt"] == "重点看 ACOS 超过 40% 的店铺"


def test_a_test_send_queues_unmarked_copies_outside_the_lane_schedule(settings, session_factory):
    map_operators(settings, {"102": ("ou_op2", "高爽")})
    enable(settings, daily={"enabled": False, "to_group": False})  # a test is the owner's explicit choice
    values = cards.report_cards("广告日报 · 2026-11-22", "**全公司核心指标**\n正文")
    later = SEND + timedelta(hours=6)  # 14:30 Beijing, after the 08:30–12:00 window of the daily report
    with session_factory() as db:
        result = lanes.queue_test(db, settings, "daily", values, now=later, preview_id="job-1",
                                  stores={"102": "Campx"}, to_group=True, to_lead=True, mention=True)
        db.commit()
        assert result["status"] == "QUEUED" and result["mentions"] == 1
        assert routes(db) == [("jx_daily_group", GROUP_CHAT, ["ou_op2"]), ("jx_daily_lead", LEAD, [])]
        group, lead = rows(db)
        assert group.idempotency_key.startswith("jx:test:daily:job-1:") and group.payload["jx_test"] is True
        # Owner (Nov 2026): the test send reads like the real message; only its key and receipt differ.
        assert group.payload["card"]["header"]["title"]["content"] == "广告日报 · 2026-11-22"
        assert group.payload["card"]["body"] == values[0]["body"]
        assert first_line(lead) == "对应运营：高爽（Campx）"  # like a real lead copy
        again = lanes.queue_test(db, settings, "daily", values, now=later, preview_id="job-1",
                                 stores={"102": "Campx"}, to_group=True, to_lead=False, mention=False)
        assert again["status"] == "ALREADY_QUEUED" and len(rows(db)) == 2
        receipt = db.scalar(select(SyncJob).where(SyncJob.job_type == "jx_test"))
        assert receipt.metadata_json["lane"] == "daily" and receipt.metadata_json["targets"] == ["group", "lead"]
        assert db.scalar(select(SyncJob.id).where(SyncJob.job_type == "jx_daily")) is None  # not the day's run
    for row in (group, lead):
        assert lanes.delivery_window(row.idempotency_key, row.payload, later + timedelta(minutes=29))[0] == "READY"
        assert lanes.delivery_window(row.idempotency_key, row.payload, later + timedelta(minutes=31))[0] == "EXPIRED"
        assert lanes.delivery_blocked(settings, row.idempotency_key, row.payload, later) is None
    assert lanes.mention_plan(settings, group.payload) == (["ou_op2"], {"ou_op2": "Campx"})
    assert lanes.mention_plan(settings, lead.payload) == ([], {})
    forged = {**group.payload, "jx_test": False}
    assert lanes.delivery_window(group.idempotency_key, forged, later)[0] == "EXPIRED"  # not a daily key


def test_a_hourly_test_send_never_counts_as_an_alert(settings, session_factory, routing):
    value = cards.hourly_card(HOURLY_FINDINGS, day="2026-11-23", time="22:05", names={}, operators={})
    with session_factory() as db:
        queued = lanes.queue_test(db, settings, "hourly", [value], now=HOUR, preview_id="job-2", stores={},
                                  to_group=True, to_lead=False, mention=True)
        db.commit()
        assert queued["status"] == "QUEUED" and queued["mentions"] == 0
        assert lanes.alerted_today(db, "2026-11-23") == set()
        assert lanes.run_hourly(db, settings, now=HOUR, runner=runner_for())["status"] == "QUEUED"
        changed = copy.deepcopy(routing)
        changed.pop("ad_alert_subscribers")
        write_private(settings_path(settings), changed)
        missing = lanes.queue_test(db, settings, "hourly", [value], now=HOUR, preview_id="job-3", stores={},
                                   to_group=True, to_lead=True, mention=False)
        assert missing == {"status": "NO_RECIPIENT", "missing": ["lead"]}  # nothing is queued half-way
        assert not [row for row in rows(db) if "job-3" in row.idempotency_key]


def two_leads(settings, routing):
    """A second 总负责人 and a second 广告负责人 (both report-group members), as the console stores them."""
    changed = copy.deepcopy(routing)
    changed["company_executive_digest"]["more_recipients"] = [
        {"open_id": "ou_op1", "name": "皮泽霖", "generation": "d" * 32}]
    changed["ad_alert_subscribers"]["more_recipients"] = [{"open_id": "ou_op2", "name": "高爽", "generation": "e" * 32}]
    write_private(settings_path(settings), changed)
    return changed


def test_every_lead_gets_the_message_and_its_excel(settings, session_factory, routing):
    """Owner (Nov 2026): 总负责人 and 广告负责人 can be several people; each one gets a private copy."""
    changed = two_leads(settings, routing)
    with session_factory() as db:
        lanes.queue_morning_lane(db, settings, "daily", now=SEND, runner=runner_for())
        lanes.run_hourly(db, settings, now=HOUR, runner=runner_for())
        db.commit()
        assert routes(db) == [("jx_daily_group", GROUP_CHAT, []), ("jx_daily_lead", LEAD, []),
                              ("jx_daily_lead", "ou_op1", []), ("jx_hourly_group", GROUP_CHAT, []),
                              ("jx_hourly_lead", AD_LEAD, []), ("jx_hourly_lead", "ou_op2", [])]
        # The Excel copy goes exactly where its message goes.
        assert [(role, chat) for role, chat, _ in files(db)] == [(role, chat) for role, chat, _ in routes(db)]
        hourly_files = {name for role, _, name in files(db) if role.startswith("jx_hourly")}
        assert hourly_files == {"广告实时监控_2026-11-23_2205_美西.xlsx"}
        second = next(row for row in rows(db) if row.chat_id == "ou_op1")
    assert lanes.delivery_blocked(settings, second.idempotency_key, second.payload, SEND) is None
    changed["company_executive_digest"].pop("more_recipients")  # the owner removed the second lead
    write_private(settings_path(settings), changed)
    assert "负责人已变更" in lanes.delivery_blocked(settings, second.idempotency_key, second.payload, SEND)


def test_operator_copies_of_the_hourly_monitor_carry_their_own_excel(settings, session_factory):
    enable(settings, hourly={"to_operators": True})
    map_operators(settings, {"102": ("ou_op2", "高爽")})
    with session_factory() as db:
        lanes.run_hourly(db, settings, now=HOUR, runner=runner_for())
        db.commit()
        assert files(db) == [("jx_hourly_group", GROUP_CHAT, "广告实时监控_2026-11-23_2205_美西.xlsx"),
                             ("jx_hourly_lead", AD_LEAD, "广告实时监控_2026-11-23_2205_美西.xlsx"),
                             ("jx_hourly_operator", "ou_op2", "广告实时监控_2026-11-23_2205_美西_高爽.xlsx")]
        receipt = db.scalar(select(SyncJob).where(SyncJob.job_type == "jx_hourly"))
        assert receipt.metadata_json["files"] == ["广告实时监控_2026-11-23_2205_美西.xlsx",
                                                  "广告实时监控_2026-11-23_2205_美西_高爽.xlsx"]
        own = rows(db, excel=True)[2]
    from jx_alert.reports import archive
    with zipfile.ZipFile(io.BytesIO(archive.read(settings, own.payload["file"]))) as book:
        strings = book.read("xl/sharedStrings.xml").decode()
    assert "Campaign 9001" in strings and "Campaign 9002" not in strings  # only 高爽's store


def test_excel_copies_are_dated_and_hold_the_report_tables(settings, session_factory):
    from jx_alert.reports import archive
    with session_factory() as db:
        lanes.queue_morning_lane(db, settings, "daily", now=SEND, runner=runner_for())
        db.commit()
        row = rows(db, excel=True)[0]
    meta = row.payload["file"]
    assert meta["path"] == "daily/2026-11/广告日报_2026-11-22.xlsx" and len(meta["sha256"]) == 64
    assert row.payload["text"] == "Excel：广告日报_2026-11-22.xlsx" and "card" not in row.payload
    with zipfile.ZipFile(io.BytesIO(archive.read(settings, meta))) as book:
        workbook_xml = book.read("xl/workbook.xml").decode()
        strings = re.findall(r"<t xml:space=\"preserve\">([^<]*)</t>", book.read("xl/sharedStrings.xml").decode())
        detail = book.read("xl/worksheets/sheet3.xml").decode()
        styles = book.read("xl/styles.xml").decode()

    def cell(reference):
        found = re.search(rf'<c r="{reference}"[^>]*?(t="s")?><v>([^<]+)</v>', detail)
        return strings[int(found.group(2))] if found.group(1) else found.group(2)

    # The whole message first (owner, Nov 26 2026: the tables are what the file is for), then each table.
    assert re.findall(r'<sheet name="([^"]+)"', workbook_xml) == ["完整内容", "全公司核心指标", "有花费店铺明细"]
    assert {"统计日（美西）：2026-11-22", "对比日：2026-11-21"} <= set(strings)
    assert any(text.startswith("生成时间（北京）：2026-11-24 08:30") for text in strings)
    # Store table: the date first (sheets of many days stack), the owner's lead figures, 运营 last as on the
    # card, money as numbers.
    assert [cell(f"{column}1") for column in "ABCDEFGHP"] == ["统计日（美西）", "店铺", "广告花费", "ACOS", "TACOS", "CPC",
                                                            "ROAS", "CVR", "运营"]
    assert cell("A2") == "2026-11-22" and cell("B2") == "香港川页" and cell("C2") == "3217.7"
    assert cell("F2") == "1.52" and cell("G2") == "2.8"  # CPC and ROAS are numbers too
    assert 'autoFilter ref="A1:P3"' in detail and "&quot;$&quot;#,##0.00" in styles


@pytest.mark.parametrize(("lane", "missing", "cards_count"), [("daily", 2, 2), ("review", 2, 3), ("hourly", 3, 3)])
def test_a_message_without_its_excel_still_goes_out_and_records_missing_copies(
        settings, session_factory, monkeypatch, lane, missing, cards_count):
    from jx_alert.reports import archive

    def broken(*args, **kwargs):
        raise archive.ArchiveError("disk full")

    monkeypatch.setattr(archive, "save", broken)
    map_operators(settings, {"101": ("ou_op1", "运营甲")})
    enable(settings, hourly={"to_operators": True})
    with session_factory() as db:
        if lane == "hourly":
            result = lanes.run_hourly(db, settings, now=HOUR, runner=runner_for())
        else:
            result = lanes.queue_morning_lane(db, settings, lane, now=SEND, runner=runner_for())
        assert result["status"] == "QUEUED"
        db.commit()
        assert len(rows(db)) == cards_count and rows(db, excel=True) == []
        receipt = db.scalar(select(SyncJob).where(SyncJob.job_type == f"jx_{lane}"))
        assert receipt.metadata_json["missing_attachments"] == missing and receipt.status == "SUCCEEDED"


def test_a_test_send_reaches_every_lead_with_its_excel(settings, session_factory, routing):
    two_leads(settings, routing)
    values = cards.report_cards("广告日报 · 2026-11-22", "**全公司核心指标**\n正文")
    book = lanes.report_book("daily", lane_result("daily"), "**全公司核心指标**\n正文", SEND, title="广告日报 · 2026-11-22")
    with session_factory() as db:
        result = lanes.queue_test(db, settings, "daily", values, now=SEND, preview_id="job-9", stores={},
                                  to_group=False, to_lead=True, mention=False, book=book)
        db.commit()
        assert result["status"] == "QUEUED" and result["cards"] == 2 and result["files"] == 2
        assert routes(db) == [("jx_daily_lead", LEAD, []), ("jx_daily_lead", "ou_op1", [])]
        assert files(db) == [("jx_daily_lead", LEAD, "广告日报_2026-11-22.xlsx"),
                             ("jx_daily_lead", "ou_op1", "广告日报_2026-11-22.xlsx")]
        copy_row = rows(db, excel=True)[0]
        assert copy_row.payload["file"]["path"].startswith("tests/") and copy_row.payload["jx_test"] is True
        assert copy_row.idempotency_key.startswith("jx:test:daily:job-9:") and copy_row.idempotency_key.endswith(":file")
    assert lanes.delivery_window(copy_row.idempotency_key, copy_row.payload, SEND)[0] == "READY"


def test_a_file_from_the_previous_release_loads_with_new_defaults(settings):
    legacy = {lane: {key: value for key, value in values.items() if key not in {"mention_operators", "prompt"}}
              for lane, values in lane_settings.DEFAULTS.items()}
    legacy["daily"]["ai"] = True  # the retired rule-text switch
    write_private(settings_path(settings).with_name("jx-notifications.json"),
                  {"version": 1, "revision": "2" * 64, "updated_at": "2026-11-24T00:00:00+00:00", "lanes": legacy})
    loaded = lane_settings.load(settings)["lanes"]
    assert loaded["review"]["mention_operators"] is True and loaded["daily"]["prompt"] == ""
    assert "ai" not in loaded["daily"]
