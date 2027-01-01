"""Owner console: login, CSRF, write-only secrets, store directory, Skills and live previews."""
import re
import threading
import time
from datetime import datetime, timezone

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from jx_alert import admin_feishu
from jx_alert.admin_console import SESSION, ConsoleProxy, OwnerConsole
from jx_alert.console_auth import OwnerPassword, SessionStore, create_owner_credentials
from jx_alert.sparkx import skills as skill_store
from jx_alert.sparkx import stores
from lane_fakes import ROSTER, runner_for

ORIGIN = "https://jx.example"
PASSWORD = "correct horse battery staple"
LAN_ORIGIN = "https://192.168.110.28:19441"
LAN_PROXY = "172.29.61.10"
LAN_USER = "192.168.110.42"


@pytest.fixture
def drafts():
    return []


@pytest.fixture
def gate():
    """Previews finish at once unless a test clears this gate to keep one running."""
    event = threading.Event()
    event.set()
    yield event
    event.set()


@pytest.fixture
def console(settings, session_factory, tmp_path, drafts, gate, monkeypatch):
    secrets = tmp_path / "secrets"
    create_owner_credentials(secrets / "owner.json", PASSWORD)
    configured = settings.model_copy(update={"console_public_url": ORIGIN})
    fake = runner_for()
    # The tools this token gets in write mode (the console asks SparkX live; no network in tests).
    monkeypatch.setattr("jx_alert.admin_console.offered_tool_names", lambda settings_, write=True: [
        "batch_update_ads", "get_ads_perf", "get_entity_metadata", "get_operation_log", "get_user_authorized_context"])

    def runner(settings_, lane, config, **kwargs):
        drafts.append(dict(config))
        gate.wait(10)
        return fake(settings_, lane, config, **kwargs)

    app = OwnerConsole(configured, OwnerPassword(secrets / "owner.json"), SessionStore(secrets / "sessions.sqlite3"),
                       session_factory=session_factory, runner=runner)
    client = TestClient(Starlette(routes=app.routes()), base_url=ORIGIN)
    client.owner_console = app
    return client


def login(client, origin=ORIGIN):
    page = client.get("/console/login")
    token = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
    response = client.post("/console/login", data={"csrf": token, "password": PASSWORD}, headers={"origin": origin},
                           follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == "/console/"
    csrf = re.search(r'name="jx-console-csrf" content="([0-9a-f]{64})"', client.get("/console/").text).group(1)
    return {"origin": origin, "x-csrf-token": csrf}


def _forwarded(ip):
    return {"x-forwarded-for": ip, "x-real-ip": ip, "x-forwarded-proto": "https"}


def _proxied_console(console, *, peer=LAN_PROXY, gateway="192.168.110.1/24", trusted=LAN_PROXY):
    owner = console.owner_console
    configured = owner.settings.model_copy(update={
        "console_public_url": LAN_ORIGIN, "console_lan_gateway": gateway, "console_forwarded_allow_ips": trusted,
    })
    app = OwnerConsole(configured, owner.password, owner.sessions, session_factory=owner.session_factory,
                       runner=owner.runner)
    proxy = ConsoleProxy(Starlette(routes=app.routes()), trusted_hosts=trusted)
    return TestClient(proxy, client=(peer, 1234), base_url=LAN_ORIGIN, headers=_forwarded(LAN_USER))


def test_lan_entry_issues_an_isolated_session_and_requires_csrf_for_writes(console):
    client = _proxied_console(console)
    assert client.get("/console/api/overview").status_code == 401
    entry = client.get("/console/login", follow_redirects=False)
    assert entry.status_code == 303 and entry.headers["location"] == "/console/"
    home = client.get("/console/", follow_redirects=False)
    assert home.status_code == 200
    token = client.cookies[SESSION]
    assert not console.owner_console.sessions.valid(token)
    assert client.get("/console", follow_redirects=False).status_code == 200 and client.cookies[SESSION] == token
    csrf = client.get("/console/api/overview").json()["csrf"]
    assert f'name="jx-console-csrf" content="{csrf}"' in home.text
    path = "/console/api/reports"
    reports = client.get(path).json()
    payload = {"revision": reports["revision"], "lanes": reports["lanes"]}
    payload["lanes"]["daily"]["prompt"] = "内网保存测试"
    headers = {"origin": LAN_ORIGIN, "x-csrf-token": csrf}
    assert client.post(path, json=payload, headers={"origin": LAN_ORIGIN}).status_code == 403
    assert client.post(path, json=payload, headers={**headers, "origin": ORIGIN}).status_code == 403
    saved = client.post(path, json=payload, headers=headers)
    assert saved.status_code == 200 and saved.json()["lanes"]["daily"]["prompt"] == "内网保存测试"


def test_lan_session_cannot_follow_a_browser_offsite_but_password_login_still_works(console):
    client = _proxied_console(console)
    assert client.get("/console/").status_code == 200
    token = client.cookies[SESSION]
    csrf = client.get("/console/api/overview").json()["csrf"]
    for ip in ("192.168.110.1", "192.168.110.28", "192.168.110.0", "192.168.110.255",
               "172.29.61.11", "192.168.111.42", "203.0.113.42"):
        client.headers.update(_forwarded(ip))
        assert client.get("/console/api/overview").status_code == 401, ip
        home = client.get("/console/", follow_redirects=False)
        assert home.status_code == 303 and home.headers["location"] == "/console/login", ip
    assert client.post("/console/logout", headers={"origin": LAN_ORIGIN, "x-csrf-token": csrf},
                       follow_redirects=False).status_code == 401
    login(client, origin=LAN_ORIGIN)
    assert client.cookies[SESSION] != token and console.owner_console.sessions.valid(client.cookies[SESSION])
    assert client.get("/console/api/overview").status_code == 200


def test_lan_requires_one_consistent_forwarded_address_from_the_trusted_proxy(console):
    client = _proxied_console(console)
    assert client.get("/console/").status_code == 200
    forwarded = _forwarded(LAN_USER)
    for name in forwarded:
        assert client.headers.pop(name)
        assert client.get("/console/api/overview").status_code == 401, name
        client.headers.update(forwarded)
        duplicate = [(name, forwarded[name]), (name, forwarded[name])]
        assert client.get("/console/api/overview", headers=duplicate).status_code == 401, name
    for bad in ({"x-real-ip": "203.0.113.42"}, {"x-forwarded-for": f"203.0.113.42, {LAN_USER}"},
                {"x-forwarded-for": f"{LAN_USER}, {LAN_PROXY}"}, {"x-forwarded-for": "invalid"}):
        assert client.get("/console/api/overview", headers=bad).status_code == 401, bad
    assert client.get("/console/", headers={"x-forwarded-proto": "http"}).status_code == 400
    assert client.get("/console/", headers={"host": "evil.example"}).status_code == 400
    for peer in ("172.29.61.11", "203.0.113.42", LAN_USER):
        direct = _proxied_console(console, peer=peer)
        direct.cookies.update(client.cookies)
        assert direct.get("/console/api/overview").status_code == 401, peer
        assert direct.get("/console/", follow_redirects=False).status_code == 303, peer


def test_disabled_or_misconfigured_lan_falls_back_to_password(console):
    for invalid in ({"gateway": ""}, {"gateway": "invalid"}, {"gateway": "192.168.110.1/16"},
                    {"gateway": "192.168.111.1/24"}, {"gateway": "192.168.110.28/24"},
                    {"trusted": "*"}, {"trusted": f"{LAN_PROXY},127.0.0.1"}):
        client = _proxied_console(console, **invalid)
        page = client.get("/console/login", follow_redirects=False)
        assert page.status_code == 200 and 'name="password"' in page.text, invalid
        assert client.get("/console/", follow_redirects=False).status_code == 303, invalid
        assert client.get("/console/api/overview").status_code == 401, invalid


def test_lan_logout_revokes_the_token_and_waits_for_explicit_reentry(console):
    client = _proxied_console(console)
    client.get("/console/")
    token = client.cookies[SESSION]
    csrf = client.get("/console/api/overview").json()["csrf"]
    response = client.post("/console/logout", headers={"origin": LAN_ORIGIN, "x-csrf-token": csrf},
                           follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == "/console/login?signed_out=1"
    page = client.get(response.headers["location"], follow_redirects=False)
    assert page.status_code == 200 and "重新进入" in page.text and 'action="/console/"' in page.text
    assert SESSION not in client.cookies
    replay = {"cookie": f"{SESSION}={token}"}
    assert client.get("/console/api/overview", headers=replay).status_code == 401
    assert client.get("/console/").status_code == 200 and client.cookies[SESSION] != token


def test_login_is_required_and_rejects_wrong_passwords(console):
    assert console.get("/console/", follow_redirects=False).headers["location"] == "/console/login"
    assert console.get("/console/api/overview").status_code == 401
    page = console.get("/console/login")
    token = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
    wrong = console.post("/console/login", data={"csrf": token, "password": "x" * 20}, headers={"origin": ORIGIN})
    assert wrong.status_code == 403 and "口令不正确" in wrong.text
    foreign = console.post("/console/login", data={"csrf": token, "password": PASSWORD},
                           headers={"origin": "https://evil.example"})
    assert foreign.status_code == 403


def test_overview_and_csrf_protected_writes(console, settings):
    headers = login(console)
    overview = console.get("/console/api/overview").json()
    assert overview["sparkx"]["configured"] and overview["deepseek"]["configured"]
    assert all(lane["enabled"] for lane in overview["lanes"].values()) and overview["lanes"]["hourly"]["start_hour"] == 9
    assert overview["skills"] == {"installed": False, "release": None, "count": 0}
    assert overview["feishu"]["group"] == "日报群" and overview["feishu"]["ad_lead"] is True
    assert re.fullmatch(r"[0-9a-f]{64}", overview["csrf"])
    reports = console.get("/console/api/reports").json()
    lanes = reports["lanes"]
    assert lanes["review"]["mention_operators"] is True and lanes["review"]["to_operators"] is True
    assert "高花费零出单" in reports["default_prompts"]["review"] and reports["max_prompt"] == 4000
    lanes["hourly"]["mention_operators"] = False
    lanes["daily"]["prompt"] = "重点看 TACOS"
    assert overview["lanes"]["review"]["weekly"] == lanes["review"]["weekly"]
    lanes["review"]["weekly"] = not lanes["review"]["weekly"]
    assert console.post("/console/api/reports", json={"revision": reports["revision"], "lanes": lanes},
                        headers={"origin": ORIGIN}).status_code == 403
    saved = console.post("/console/api/reports", json={"revision": reports["revision"], "lanes": lanes}, headers=headers)
    assert saved.status_code == 200 and saved.json()["lanes"]["hourly"]["mention_operators"] is False
    assert saved.json()["lanes"]["daily"]["prompt"] == "重点看 TACOS"
    updated = console.get("/console/api/overview").json()["lanes"]["review"]
    assert updated["weekly"] == lanes["review"]["weekly"] and "prompt" not in updated
    lanes["daily"]["unknown_switch"] = True
    rejected = console.post("/console/api/reports", json={"revision": saved.json()["revision"], "lanes": lanes},
                            headers=headers)
    assert rejected.status_code == 400


def test_overview_distinguishes_generation_from_feishu_delivery(console, session_factory):
    from jx_alert.notifications.outbox import NotificationOutbox, enqueue_notification
    from jx_alert.storage.models import SyncJob

    target = {"role": "jx_review_lead", "receive_id": "ou_ad_lead", "receive_id_type": "open_id"}
    initial = ("DELIVERED", "REJECTED", "REJECTED", "SKIPPED", "EXPIRED", "DELIVERY_UNKNOWN", "DEAD")
    with session_factory() as db:
        originals = []
        for index, state in enumerate(initial):
            original = enqueue_notification(db, idempotency_key=f"jx:review:slot:recipient:{index}", text="复盘",
                                            delivery=target)
            original.status = state
            originals.append(original)
        old = originals[1]
        child = enqueue_notification(db, idempotency_key=old.idempotency_key + ":plain-fallback", text="复盘",
                                     delivery=target, extra={"jx_fallback_for": old.id})
        unrelated = originals[2]
        enqueue_notification(db, idempotency_key=unrelated.idempotency_key + ":plain-fallback", text="其他内容",
                             delivery={**target, "receive_id": "ou_other"}, extra={"jx_fallback_for": unrelated.id}
                             ).status = "DELIVERED"
        ids = [item.id for item in originals]
        db.add(SyncJob(job_type="jx_review", status="SUCCEEDED", metadata_json={
            "outbox_ids": ids + [ids[0], 999], "report_date": "2026-12-02", "day": "2026-12-04", "missing_attachments": 1}))
        child_id = child.id
        db.commit()

    login(console)
    latest = console.get("/console/api/overview").json()["lanes"]["review"]["last"]
    assert latest["status"] == "SUCCEEDED" and latest["report_date"] == "2026-12-02"
    assert latest["delivery"] == {"total": 8, "delivered": 1, "pending": 1, "rejected": 1, "skipped": 1,
                                   "expired": 1, "uncertain": 1, "failed": 1, "missing": 1, "missing_attachments": 1}
    with session_factory() as db:
        db.get(NotificationOutbox, child_id).status = "DELIVERED"
        db.commit()
    result = console.get("/console/api/overview").json()["lanes"]["review"]["last"]["delivery"]
    assert result == {**{key: value for key, value in latest["delivery"].items() if key != "pending"},
                      "delivered": 2, "text_delivered": 1}
    listing = {row["id"]: row for row in console.get("/console/api/deliveries").json()["rows"]}
    assert listing[child_id]["lane"] == "异常复盘（文本补发）"
    assert listing[ids[1]]["status"] == "REJECTED"


def test_overview_includes_hourly_reason_and_measured_duration(console, session_factory):
    from jx_alert.storage.models import SyncJob

    login(console)
    with session_factory() as db:
        db.add(SyncJob(job_type="jx_hourly", status="SUCCEEDED", metadata_json={
            "outbox_ids": [], "findings": 0, "dropped": 0, "sparkx_calls": 3}))
        db.commit()
        previous = console.get("/console/api/overview").json()["lanes"]["hourly"]["last"]
        assert previous["reason"] == "NO_FINDINGS" and previous["elapsed_seconds"] is None
        db.add(SyncJob(job_type="jx_hourly", status="SUCCEEDED", metadata_json={
            "outbox_ids": [], "findings": 2, "dropped": 0, "sparkx_calls": 6, "elapsed_seconds": 64,
            "reason": "UNROUTED", "message": "没有可用收件人。"}))
        db.commit()
    current = console.get("/console/api/overview").json()["lanes"]["hourly"]["last"]
    assert current["findings"] == 2 and current["elapsed_seconds"] == 64
    assert current["reason"] == "UNROUTED" and current["message"] == "没有可用收件人。"
    assert current["queued"] == 0 and current["delivery"] == {}


def test_legacy_no_findings_requires_positive_evidence_and_no_conflicting_reason():
    from jx_alert.admin_console import _run_reason

    old = {"outbox_ids": [], "findings": 0, "dropped": 0, "sparkx_calls": 2}
    assert _run_reason("review", "SUCCEEDED", old) is None
    assert _run_reason("hourly", "FAILED", old) is None
    for key in old:
        assert _run_reason("hourly", "SUCCEEDED", {k: v for k, v in old.items() if k != key}) is None
    for changes in ({"outbox_ids": [0]}, {"findings": 2}, {"dropped": 1}, {"sparkx_calls": 0},
                    {"findings": False}, {"sparkx_calls": True}, {"error": "TIMEOUT"}, {"elapsed_seconds": 0}):
        assert _run_reason("hourly", "SUCCEEDED", {**old, **changes}) is None
    assert _run_reason("hourly", "SUCCEEDED", {**old, "reason": "FILTERED"}) == "FILTERED"


def test_secrets_are_write_only(console):
    headers = login(console)
    view = console.get("/console/api/sparkx").json()
    saved = console.post("/console/api/sparkx", json={"revision": view["revision"], "token": "new-sparkx-token"},
                         headers=headers)
    assert saved.status_code == 200 and "new-sparkx-token" not in saved.text and saved.json()["token_source"] == "console"
    deepseek = console.get("/console/api/deepseek").json()
    saved = console.post("/console/api/deepseek", json={"revision": deepseek["revision"], "api_key": "sk-new-key-123",
                                                         "model": "deepseek-flash", "timeout": 180, "thinking": False},
                         headers=headers)
    assert saved.status_code == 200 and "sk-new-key-123" not in saved.text and saved.json()["thinking"] is False


def test_store_directory_lists_the_roster_and_saves_verified_operators(console, session_factory, monkeypatch, settings):
    with session_factory() as db:
        stores.record_roster(db, ROSTER, datetime.now(timezone.utc))
        db.commit()
    headers = login(console)
    view = console.get("/console/api/stores").json()
    assert len(view["rows"]) == 7 and [row["short_name"] for row in view["rows"]][:2] == ["Campx", "FITFIZZ"]
    assert all(row["monitored"] and row["operators"] == [] for row in view["rows"])
    assert set(view["rows"][0]) == {"profile_id", "name", "short_name", "country", "country_label", "store_type",
                                    "authorized", "monitored", "operators"}  # operators are assigned by hand only
    assert console.post("/console/api/stores/suggestions/apply", json={"revision": view["revision"]},
                        headers=headers).status_code == 404
    monkeypatch.setattr(admin_feishu, "verified_people",
                        lambda settings_, ids: [{"open_id": uid, "name": "皮泽霖"} for uid in ids])
    saved = console.post("/console/api/stores/save", json={"revision": view["revision"], "changes": {
        "101": {"monitored": True, "operator_ids": ["ou_op1"]}, "105": {"monitored": False, "operator_ids": []}}},
        headers=headers)
    assert saved.status_code == 200
    rows = {row["profile_id"]: row for row in saved.json()["rows"]}
    assert rows["101"]["operators"] == [{"id": "ou_op1", "name": "皮泽霖"}] and rows["105"]["monitored"] is False
    stale = console.post("/console/api/stores/save", json={"revision": view["revision"], "changes": {
        "101": {"monitored": True, "operator_ids": []}}}, headers=headers)
    assert stale.status_code == 409


def test_existing_vhost_routes_reach_a_clear_answer(console):
    root = console.get("/", follow_redirects=False)
    assert root.status_code == 302 and root.headers["location"] == "/console/"
    for path in ("/mcp", "/authorize", "/oauth/owner", "/.well-known/oauth-protected-resource/mcp"):
        response = console.post(path) if path == "/mcp" else console.get(path)
        assert response.status_code == 410 and "SparkX MCP" in response.json()["error"]
    assert console.get("/anything-else").status_code == 404


def wait_for(console, job):
    for _ in range(100):
        state = console.get("/console/api/reports/preview", params={"job": job}).json()
        if state["status"] != "running":
            return state
        time.sleep(0.05)
    raise AssertionError("preview did not finish")


def test_live_preview_runs_in_the_background_and_is_read_only(console, session_factory, drafts):
    headers = login(console)
    started = console.post("/console/api/reports/preview", json={"lane": "daily"}, headers=headers)
    assert started.status_code == 200 and started.json()["lane"] == "daily" and started.json()["reused"] is False
    state = wait_for(console, started.json()["job"])
    assert state["status"] == "done"
    result = state["result"]
    assert result["cards"][0]["header"]["title"]["content"] == "广告日报 · 2026-11-22"
    assert "全公司核心指标" in result["text"] and result["info"]["profiles"] == 7 and result["info"]["sparkx_calls"] == 4
    assert result["info"]["mentions"] == [] and "audience" not in result["info"]
    with session_factory() as db:
        from jx_alert.notifications.outbox import NotificationOutbox
        assert db.query(NotificationOutbox).count() == 0
    # Opening the same preview again shows the finished result; only 「重新生成」 runs DeepSeek again.
    again = console.post("/console/api/reports/preview", json={"lane": "daily"}, headers=headers).json()
    assert again["job"] == started.json()["job"] and again["reused"] is True and again["status"] == "done"
    assert len(drafts) == 1
    fresh = console.post("/console/api/reports/preview", json={"lane": "daily", "fresh": True}, headers=headers).json()
    assert fresh["job"] != started.json()["job"] and fresh["reused"] is False
    assert wait_for(console, fresh["job"])["status"] == "done" and len(drafts) == 2
    latest = console.get("/console/api/reports/preview", params={"lane": "daily"}).json()
    assert latest["job"] == fresh["job"] and latest["status"] == "done"
    assert console.get("/console/api/reports/preview", params={"lane": "review"}).json() == {"job": None, "status": None}
    draft = console.post("/console/api/reports/preview", json={"lane": "hourly", "draft": {"high_spend": 55, "prompt": "简短"}},
                         headers=headers)
    assert wait_for(console, draft.json()["job"])["status"] == "done"
    assert drafts[-1]["high_spend"] == 55 and drafts[-1]["prompt"] == "简短"  # unsaved form values are previewed
    assert console.post("/console/api/reports/preview", json={"lane": "other"}, headers=headers).status_code == 400
    assert console.post("/console/api/reports/preview", json={"lane": "hourly", "draft": {"low_spend": 99}},
                        headers=headers).status_code == 400  # low spend must stay below high spend
    assert console.get("/console/api/reports/preview", params={"job": "missing"}).status_code == 404


def test_mapping_change_expires_old_preview_and_blocks_its_test_send(console, settings, session_factory, drafts):
    from jx_alert.notifications.outbox import NotificationOutbox

    headers = login(console)
    path = "/console/api/reports/preview"
    old = console.post(path, json={"lane": "review"}, headers=headers).json()["job"]
    initial = wait_for(console, old)
    assert initial["status"] == "done" and "未映射运营" in initial["result"]["text"]

    directory = stores.load(settings)
    stores.save(settings, {"101": {"monitored": True, "operators": [
        {"open_id": "ou_stephen", "name": "Stephen"}]}}, directory["revision"])

    assert console.get(path, params={"lane": "review"}).json() == {"job": None, "status": None}
    stale = console.get(path, params={"job": old}).json()
    assert stale["status"] == "failed" and stale["result"] is None and "重新生成" in stale["error"]
    send = console.post("/console/api/reports/test-send", headers=headers,
                        json={"job": old, "to_group": False, "to_lead": True, "mention": False})
    assert send.status_code == 409 and "重新生成" in send.json()["error"]
    with session_factory() as db:
        assert db.query(NotificationOutbox).count() == 0

    current = console.post(path, json={"lane": "review"}, headers=headers).json()
    assert current["job"] != old and not current["reused"]
    assert "Stephen" in wait_for(console, current["job"])["result"]["text"] and len(drafts) == 2


def test_preview_caches_revision_used_to_render_after_analysis(console, settings, gate, drafts):
    headers = login(console)
    path = "/console/api/reports/preview"
    gate.clear()
    running = console.post(path, json={"lane": "review"}, headers=headers).json()
    assert running["status"] == "running"

    directory = stores.load(settings)
    stores.save(settings, {"101": {"monitored": True, "operators": [
        {"open_id": "ou_stephen", "name": "Stephen"}]}}, directory["revision"])
    gate.set()

    completed = wait_for(console, running["job"])
    assert completed["status"] == "done" and "Stephen" in completed["result"]["text"]
    current = console.post(path, json={"lane": "review"}, headers=headers).json()
    assert current["job"] == running["job"] and current["reused"] and len(drafts) == 1


def test_reopening_a_running_preview_follows_it_instead_of_starting_another(console, drafts, gate):
    headers = login(console)
    gate.clear()  # DeepSeek is still working
    first = console.post("/console/api/reports/preview", json={"lane": "review"}, headers=headers).json()
    assert first["status"] == "running" and first["started_at"]
    reopened = console.post("/console/api/reports/preview", json={"lane": "review"}, headers=headers).json()
    assert reopened["job"] == first["job"] and reopened["reused"] is True and reopened["current"] is True
    edited = console.post("/console/api/reports/preview", json={"lane": "review", "draft": {"prompt": "只看 ACOS"}},
                          headers=headers).json()
    assert edited["job"] == first["job"] and edited["current"] is False  # the drawer says it shows older settings
    regenerate = console.post("/console/api/reports/preview", json={"lane": "review", "fresh": True}, headers=headers).json()
    assert regenerate["job"] == first["job"]  # never two DeepSeek runs of one lane at a time
    other = console.post("/console/api/reports/preview", json={"lane": "daily"}, headers=headers)
    # One preview at a time: they share the SparkX token with the scheduled lanes.
    assert other.status_code == 409 and "异常复盘" in other.json()["error"]
    gate.set()
    assert wait_for(console, first["job"])["status"] == "done"
    daily = console.post("/console/api/reports/preview", json={"lane": "daily"}, headers=headers).json()
    assert wait_for(console, daily["job"])["status"] == "done" and len(drafts) == 2
    assert console.post("/console/api/reports/preview", json={"lane": "review", "fresh": "yes"},
                        headers=headers).status_code == 400


def test_a_finished_preview_can_be_sent_as_a_test(console, session_factory, settings):
    from jx_alert.notifications.outbox import NotificationOutbox

    headers = login(console)
    job = console.post("/console/api/reports/preview", json={"lane": "review"}, headers=headers).json()["job"]
    assert wait_for(console, job)["status"] == "done"
    body = {"job": job, "to_group": True, "to_lead": True, "mention": False}
    sent = console.post("/console/api/reports/test-send", json=body, headers=headers)
    assert sent.status_code == 200 and sent.json()["status"] == "QUEUED" and sent.json()["sent"] == ["group", "lead"]
    assert sent.json()["cards"] == 2 and sent.json()["files"] == 1
    with session_factory() as db:
        queued = db.query(NotificationOutbox).order_by(NotificationOutbox.id).all()
        # Only the private full review is followed by an Excel copy.
        assert [(row.payload["delivery"]["role"], row.payload["transport"]) for row in queued] == [
            ("jx_review_group", "app"), ("jx_review_lead", "app"), ("jx_review_lead", "app_file")]
        assert all(row.idempotency_key.startswith(f"jx:test:review:{job}:") for row in queued)
        # Owner (Nov 2026): no 测试 wording in the message or the file; the keys and folder tell it apart.
        title = queued[0].payload["card"]["header"]["title"]["content"]
        assert title.startswith("广告异常复盘") and "测试" not in title
        assert queued[0].payload["jx_review_notice"] is True
        excel = queued[2].payload["file"]
        assert excel["name"] == "广告异常复盘_2026-11-22.xlsx" and excel["path"].startswith("tests/")
    assert console.post("/console/api/reports/test-send", json=body, headers=headers).json()["status"] == "ALREADY_QUEUED"
    assert wait_for(console, job)["sent"] == ["group", "lead"]
    deliveries = console.get("/console/api/deliveries").json()["rows"]
    assert deliveries[0]["lane"] == "异常复盘（测试）" and deliveries[0]["test"] is True
    assert deliveries[0]["title"] == "Excel：" + excel["name"]
    # The saved Excel copies are listed and can be downloaded; nothing outside the archive can be.
    archive_rows = console.get("/console/api/archive").json()["rows"]
    assert [(row["name"], row["lane_label"]) for row in archive_rows] == [(excel["name"], "测试发送")]
    download = console.get("/console/api/archive/file", params={"path": excel["path"]})
    assert download.status_code == 200 and download.content[:2] == b"PK"
    assert download.headers["content-type"].startswith("application/vnd.openxmlformats-officedocument.spreadsheetml")
    assert "filename*=UTF-8''" in download.headers["content-disposition"]
    for bad in ("../secrets/sparkx.json", "tests/2026-11/../../x.xlsx", "/etc/passwd", "daily/2026-11/missing.xlsx"):
        assert console.get("/console/api/archive/file", params={"path": bad}).status_code == 404
    assert console.post("/console/api/reports/test-send", json={**body, "to_group": False, "to_lead": False},
                        headers=headers).status_code == 400
    assert console.post("/console/api/reports/test-send", json={**body, "card": {}}, headers=headers).status_code == 400
    assert console.post("/console/api/reports/test-send", json={**body, "job": "missing"}, headers=headers).status_code == 404
    assert console.post("/console/api/reports/test-send", json=body, headers={"origin": ORIGIN}).status_code == 403
    console.owner_console.settings = console.owner_console.settings.model_copy(update={"app_dry_run": True})
    dry = console.post("/console/api/reports/test-send", json=body, headers=headers)
    assert dry.status_code == 409 and "演练模式" in dry.json()["error"]


def test_skills_status_and_install(console, monkeypatch):
    headers = login(console)
    view = console.get("/console/api/skills").json()
    assert view["installed"] is None and "get_ads_perf" in view["read_tools"] and "batch_update_ads" not in view["read_tools"]
    monkeypatch.setattr(skill_store, "sync", lambda settings, force: (_ for _ in ()).throw(skill_store.SkillsError("离线")))
    failed = console.post("/console/api/skills/install", json={}, headers=headers)
    assert failed.status_code == 502 and failed.json()["error"] == "离线"


def test_skills_sync_uses_official_source_and_keeps_catalog_on_failure(console, settings, monkeypatch):
    from test_skills import install_fake

    install_fake(settings)
    path = "/console/api/skills/sync"
    calls = []

    def sync(_settings, *, force):
        calls.append(force)
        if force:
            raise skill_store.SkillsError("官方目录暂时无法访问")
        return {"state": "current", "commit": "a" * 40}

    monkeypatch.setattr(skill_store, "sync", sync)
    assert console.post(path, json={}).status_code == 401
    headers = login(console)
    assert console.post(path, json={}, headers={"origin": ORIGIN}).status_code == 403
    for invalid in ({"force": "true"}, {"url": "https://example.org/catalog"}):
        assert console.post(path, json=invalid, headers=headers).status_code == 400
    assert not calls
    current = console.post(path, json={}, headers=headers).json()
    assert current["sync"]["state"] == "current" and current["catalog"]
    failure = console.post(path, json={"force": True}, headers=headers).json()
    assert failure["catalog"] == current["catalog"] and failure["sync"]["error"] == "官方目录暂时无法访问"
    assert failure["sync"]["state"] == "error" and calls == [False, True]


def test_optional_skills_can_be_switched_off_and_on(console, settings):
    """Owner (Nov 2026): every official Skill is installed; optional read Skills can be ticked on or off,
    the write Skills follow the 「广告写入」 switch."""
    from test_skills import install_fake

    install_fake(settings)
    headers = login(console)
    view = console.get("/console/api/skills").json()
    states = {entry["name"]: entry["state"] for entry in view["catalog"]}
    assert states == {"sparkx-query-ads-performance": "on", "sparkx-weekly-ads-report": "on",
                      "sparkx-edit-ads": "write_off", "sparkx-promo-prep": "write_off",
                      "sparkx-query-market-data": "missing_tools", "sparkx-skill-platform": "unsupported"}
    assert view["offered_tools"] == ["batch_update_ads", "get_ads_perf", "get_entity_metadata", "get_operation_log",
                                     "get_user_authorized_context"]
    assert "batch_update_ads" in view["write_tools"] and "batch_update_ads" not in view["read_tools"]
    body = {"revision": view["choices"]["revision"], "disabled": ["sparkx-weekly-ads-report"]}
    saved = console.post("/console/api/skills/choices", json=body, headers=headers)
    assert saved.status_code == 200 and saved.json()["choices"]["disabled"] == ["sparkx-weekly-ads-report"]
    assert {entry["name"]: entry["state"] for entry in saved.json()["catalog"]}["sparkx-weekly-ads-report"] == "off"
    assert console.post("/console/api/skills/choices", json=body, headers=headers).status_code == 409  # stale revision
    locked = {"revision": saved.json()["choices"]["revision"], "disabled": ["sparkx-query-ads-performance"]}
    assert console.post("/console/api/skills/choices", json=locked, headers=headers).status_code == 400
    writer = {"revision": saved.json()["choices"]["revision"], "disabled": ["sparkx-promo-prep"]}
    refused = console.post("/console/api/skills/choices", json=writer, headers=headers)
    assert refused.status_code == 400 and "广告写入" in refused.json()["error"]
    unknown = {"revision": saved.json()["choices"]["revision"], "disabled": ["sparkx-skill-platform"]}  # never installed
    assert console.post("/console/api/skills/choices", json=unknown, headers=headers).status_code == 400
    assert console.post("/console/api/skills/choices", json=body, headers={"origin": ORIGIN}).status_code == 403


WRITE_PATH = "/console/api/sparkx/write"


@pytest.fixture
def write_directory(settings, session_factory):
    with session_factory() as db:
        stores.record_roster(db, ROSTER, datetime.now(timezone.utc))
        db.commit()
    return stores.save(settings, {
        "101": {"monitored": False, "operators": [{"open_id": "ou_op1", "name": "运营甲"}]},
        "999": {"monitored": True, "operators": []},  # local mapping outside the authorized roster
    }, stores.load(settings)["revision"])


def test_the_ad_write_switch_needs_a_confirmation_and_lists_every_attempt(console, settings, session_factory,
                                                                         write_directory):
    """Enabling requires an explicit grant, the owner password and confirmation."""
    from jx_alert.storage.models import SyncJob
    from test_skills import install_fake

    install_fake(settings)
    headers = login(console)
    view = console.get("/console/api/sparkx/write").json()
    assert view["enabled"] is False and view["revision"] == "0" * 64 and view["leads"] == ["老板", "广告主管"]
    assert view["offered_write_tools"] == ["batch_update_ads"] and view["log"] == []
    assert console.get("/console/api/overview").json()["writes"] == {"enabled": False}
    assert view["permissions"]["configured"] is False and view["permissions"]["grants"] == {}
    grant = {"grants": {"ou_adlead": ["101"]}, "revision": view["revision"], "confirmed": True, "password": PASSWORD}
    toggle = {"enabled": True, "revision": view["revision"], "confirmed": True, "password": PASSWORD}
    assert console.post(WRITE_PATH, json=toggle, headers=headers).status_code == 400
    saved = console.post(WRITE_PATH, json=grant, headers=headers)
    assert saved.status_code == 200 and saved.json()["enabled"] is False
    assert console.post(WRITE_PATH, json=toggle, headers=headers).status_code == 409
    unconfirmed = {**toggle, "revision": saved.json()["revision"], "confirmed": False}
    refused = console.post("/console/api/sparkx/write", json=unconfirmed, headers=headers)
    assert refused.status_code == 400 and "勾选确认" in refused.json()["error"]
    assert console.post("/console/api/sparkx/write", json={**unconfirmed, "confirmed": True},
                        headers={"origin": ORIGIN}).status_code == 403  # no CSRF token
    assert console.post(WRITE_PATH, json={**unconfirmed, "extra": 1}, headers=headers).status_code == 400
    on = console.post("/console/api/sparkx/write", json={**unconfirmed, "confirmed": True}, headers=headers)
    assert on.status_code == 200 and on.json()["enabled"] is True and on.json()["enabled_at"]
    assert on.json()["permissions"]["grants"] == grant["grants"]
    stale_edit = {**grant, "revision": saved.json()["revision"], "grants": {}}
    assert console.post(WRITE_PATH, json=stale_edit, headers=headers).status_code == 409
    stale = console.post("/console/api/sparkx/write", json={"enabled": False, "revision": view["revision"],
                                                            "confirmed": False}, headers=headers)
    assert stale.status_code == 409
    states = {entry["name"]: entry["state"] for entry in console.get("/console/api/skills").json()["catalog"]}
    assert states["sparkx-edit-ads"] == "on" and states["sparkx-promo-prep"] == "on"
    with session_factory() as db:
        db.add(SyncJob(job_type="sparkx_write", status="EXECUTED", metadata_json={
            "tool": "batch_update_ads", "requester": "老板", "request": {"profileId": 101, "request": {
                "confirmToken": "***"}}, "result": '{"status":"SUCCESS"}'}))
        db.commit()
    log = console.get("/console/api/sparkx/write").json()["log"]
    assert [(row["tool"], row["status_label"], row["requester"]) for row in log] == [("batch_update_ads", "已执行", "老板")]
    assert '"confirmToken": "***"' in log[0]["request"]
    off = console.post("/console/api/sparkx/write", json={"enabled": False, "revision": on.json()["revision"],
                                                          "confirmed": False}, headers=headers)
    assert off.status_code == 200 and off.json()["enabled"] is False and off.json()["enabled_at"] is None
    assert off.json()["permissions"]["grants"] == grant["grants"]


def test_lan_access_does_not_authorize_ad_write_changes_without_the_owner_password(console, write_directory, settings):
    from pathlib import Path

    client = _proxied_console(console)
    assert client.get("/console/").status_code == 200
    headers = {"origin": LAN_ORIGIN, "x-csrf-token": client.get("/console/api/overview").json()["csrf"]}
    before = client.get(WRITE_PATH).json()
    grant = {"grants": {"ou_op1": ["101"]}, "revision": before["revision"], "confirmed": True}
    assert client.post(WRITE_PATH, headers=headers, json={**grant, "confirmed": False,
                                                        "password": PASSWORD}).status_code == 400
    for fields in ({}, {"password": "incorrect owner password"}):
        assert client.post(WRITE_PATH, headers=headers, json={**grant, **fields}).status_code == 403
    assert client.get(WRITE_PATH).json()["revision"] == before["revision"]
    saved = client.post(WRITE_PATH, headers=headers, json={**grant, "password": PASSWORD})
    assert saved.status_code == 200 and saved.json()["permissions"]["grants"] == grant["grants"]
    assert PASSWORD not in saved.text and PASSWORD not in Path(settings.sparkx_write_file).read_text(encoding="utf-8")
    toggle = {"enabled": True, "revision": saved.json()["revision"], "confirmed": True}
    for fields in ({}, {"password": "incorrect owner password"}):
        assert client.post(WRITE_PATH, headers=headers, json={**toggle, **fields}).status_code == 403
    assert client.get(WRITE_PATH).json()["enabled"] is False


def test_write_grants_are_explicit_per_person_and_independent_of_monitoring(console, write_directory, settings):
    headers = login(console)
    view = console.get(WRITE_PATH).json()
    scope = view["permissions"]
    assert scope["error"] is None
    people = {row["id"]: row["name"] for row in scope["people"] if row["available"]}
    assert people == {"ou_lead": "老板", "ou_adlead": "广告主管", "ou_op1": "运营甲"}
    assert {row["profile_id"] for row in scope["stores"] if row["authorized"]} == set(ROSTER)
    grants = {"ou_lead": ["101", "102"], "ou_op1": ["101"], "ou_adlead": ["201"]}
    payload = {"revision": view["revision"], "grants": grants, "confirmed": True, "password": PASSWORD}
    saved = console.post(WRITE_PATH, headers=headers, json=payload)
    assert saved.status_code == 200 and saved.json()["permissions"]["configured"] is True
    assert console.get(WRITE_PATH).json()["permissions"]["grants"] == grants
    assert stores.load(settings) == write_directory
    toggle = {"enabled": True, "revision": saved.json()["revision"], "confirmed": True, "password": PASSWORD}
    on = console.post(WRITE_PATH, headers=headers, json=toggle).json()
    assert on["enabled"] is True
    cleared = console.post(WRITE_PATH, headers=headers, json={**payload, "grants": {}, "revision": on["revision"]})
    assert cleared.status_code == 200
    empty = console.get(WRITE_PATH).json()
    assert empty["permissions"]["grants"] == {} and empty["permissions"]["configured"] is True
    assert console.post(WRITE_PATH, headers=headers, json={**toggle, "revision": empty["revision"]}).status_code == 400


def test_invalid_write_grants_are_rejected_atomically(console, write_directory):
    headers = login(console)
    revision = console.get(WRITE_PATH).json()["revision"]
    payload = {"revision": revision, "confirmed": True, "password": PASSWORD}
    for grants in ({"ou_unknown": ["101"]}, {"ou_op2": ["101"]}, {"ou_op1": ["101", "999"]},
                   {"ou_op1": ["101", "101"]}, {"ou_op1": ["0101"]}, {"ou_lead": ["*"]}, {"ou_lead": [101]},
                   {"ou_op1": []}, {"运营甲": ["101"]}, None):
        response = console.post(WRITE_PATH, headers=headers, json={**payload, "grants": grants})
        assert response.status_code == 400, grants
    after = console.get(WRITE_PATH).json()
    assert after["revision"] == revision and after["permissions"]["configured"] is False


def test_removed_operators_and_expired_store_authorizations_can_be_cleared(console, write_directory, settings,
                                                                         session_factory):
    headers = login(console)
    grant = {"grants": {"ou_op1": ["101"]}, "revision": console.get(WRITE_PATH).json()["revision"],
             "confirmed": True, "password": PASSWORD}
    assert console.post(WRITE_PATH, headers=headers, json=grant).status_code == 200
    stores.save(settings, {"101": {"monitored": True, "operators": []}}, write_directory["revision"])
    with session_factory() as db:
        stores.record_roster(db, {"102": ROSTER["102"]}, datetime.now(timezone.utc))
        db.commit()
    view = console.get(WRITE_PATH).json()
    scope = view["permissions"]
    assert not next(row for row in scope["people"] if row["id"] == "ou_op1")["available"]
    assert not next(row for row in scope["stores"] if row["profile_id"] == "101")["authorized"]
    toggle = {"enabled": True, "confirmed": True, "revision": view["revision"], "password": PASSWORD}
    assert console.post(WRITE_PATH, headers=headers, json=toggle).status_code == 400
    cleared = console.post(WRITE_PATH, headers=headers, json={**grant, "grants": {}, "revision": view["revision"]})
    assert cleared.status_code == 200 and cleared.json()["permissions"]["grants"] == {}


def test_a_used_session_is_renewed_and_an_idle_one_ends(tmp_path):
    """Owner (Nov 2026): the console logged out after 30 minutes even while in use."""
    from jx_alert import console_auth

    now = [1_000_000.0]
    store = SessionStore(tmp_path / "sessions.sqlite3", clock=lambda: now[0])
    token = store.new()
    for _ in range(20):  # 20 working hours, one request each hour: still logged in
        now[0] += 3600
        assert store.valid(token)
    other = store.new()
    now[0] += console_auth.SESSION_IDLE + 1  # half a day without any request
    assert not store.valid(other)
    used = store.new()
    for _ in range(7 * 24):
        now[0] += 3600
        store.valid(used)
    assert not store.valid(used)  # at most 7 days after the login
    assert console_auth.SESSION_TTL == console_auth.SESSION_MAX


def test_sessions_of_the_previous_release_keep_working(tmp_path):
    import sqlite3
    from contextlib import closing
    from jx_alert import console_auth

    path = tmp_path / "sessions.sqlite3"
    store = SessionStore(path, clock=lambda: 1_000.0)
    token = store.new()  # creates the file with both tables
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DELETE FROM session_starts")  # a session written by the old release: no start time
        db.execute("UPDATE sessions SET expires = ?", (1_000.0 + console_auth.LEGACY_TTL,))
        # The old release inserts two values into the unchanged sessions table; that still works.
        db.execute("INSERT INTO sessions VALUES (?, ?)", ("x" * 64, 2_000.0))
    later = SessionStore(path, clock=lambda: 1_000.0 + 1200)
    assert later.valid(token)  # renewed instead of ending after 30 minutes
    assert SessionStore(path, clock=lambda: 1_000.0 + 6 * 3600).valid(token)
