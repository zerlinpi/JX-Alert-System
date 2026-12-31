"""Installing the official SparkX Skills (read and write) and reading them through read_skill."""
import io
import json
import tarfile

import httpx
import pytest

from jx_alert.sparkx import client as sparkx_client, skills
from sparkx_fake import tool

SHA = "b72b914b891ad9ed357dd0a36ab0da53152aae85"
MANIFEST = {"release": "v1.3.7", "updated_at": "2026-11-18", "skills": [
    {"name": "sparkx-query-ads-performance", "version": "1.4.11", "required": True, "mcp_tools": ["get_ads_perf"],
     "path": "sparkx-query-ads-performance", "description": "Query advertising performance metrics."},
    {"name": "sparkx-weekly-ads-report", "version": "1.1.6", "required": False,
     "mcp_tools": ["get_ads_perf", "get_entity_metadata", "get_operation_log"], "path": "sparkx-weekly-ads-report",
     "description": "Weekly recap."},
    {"name": "sparkx-edit-ads", "version": "1.2.0", "required": True, "mcp_tools": ["batch_update_ads"],
     "path": "sparkx-edit-ads", "description": "Edit live ad entities."},
    {"name": "sparkx-promo-prep", "version": "1.0.0", "required": False,
     "mcp_tools": ["get_ads_perf", "batch_update_ads"], "path": "sparkx-promo-prep", "description": "Promo."},
    {"name": "sparkx-query-market-data", "version": "1.0.1", "required": False,
     "mcp_tools": ["get_market_search_perf", "get_peer_benchmark"], "path": "sparkx-query-market-data",
     "description": "SQP / ABA search terms and peer benchmarks."},
    {"name": "sparkx-skill-platform", "version": "0.1.0", "required": False, "mcp_tools": ["list_skills"],
     "path": "sparkx-skill-platform", "description": "Needs a SparkX platform tool JX never offers."}]}
ADS = "sparkx-query-ads-performance"
MARKET = "sparkx-query-market-data"
NEW_READS = {ADS: "get_ads_report", MARKET: "get_aba_search_term_rank"}
V150 = {"release": "v1.5.0", "skills": [
    {**entry, "mcp_tools": [*entry["mcp_tools"], NEW_READS[entry["name"]]]} if entry["name"] in NEW_READS else entry
    for entry in MANIFEST["skills"]]}


def archive(extra=None, manifest=MANIFEST, commit=SHA):
    files = {
        "skills/manifest.json": json.dumps(manifest),
        "skills/sparkx-query-ads-performance/SKILL.md": "# Query Ads Performance Skill\n" + "规则" * 30000,
        "skills/sparkx-query-ads-performance/references/platform-notes.md": "Ratio Metric Display Rule",
        "skills/sparkx-weekly-ads-report/SKILL.md": "# Weekly report",
        "skills/sparkx-edit-ads/SKILL.md": "# Edit ads (write)",
        "skills/sparkx-promo-prep/SKILL.md": "# Promo (write)",
        "skills/sparkx-query-market-data/SKILL.md": "# Query Market and Peer Data",
        "skills/sparkx-skill-platform/SKILL.md": "# Platform",
        "skills/sparkx-query-ads-performance/../../../escape.md": "outside",
        "README.md": "repo readme",
        **(extra or {})}
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz", format=tarfile.PAX_FORMAT, pax_headers={"comment": commit}) as bundle:
        for name, text in files.items():
            data = text.encode("utf-8")
            info = tarfile.TarInfo("SparkXAI-MCP-main/" + name)
            info.size = len(data)
            bundle.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def transport(body, status=200):
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(status, content=body)
    mock = httpx.MockTransport(handler)
    mock.seen = seen
    return mock


def install_fake(settings):
    """The official repository stand-in installed: three read Skills, two write Skills, and one Skill
    that needs a tool JX never offers (listed, not installed)."""
    return skills.install(settings, transport=transport(archive()))


def manifest_transport(manifest, sha="d" * 40):
    def get(request):
        if str(request.url) == skills.MAIN_REF_URL:
            return httpx.Response(200, json={"ref": "refs/heads/main", "object": {"type": "commit", "sha": sha}})
        assert str(request.url) == skills.MANIFEST_URL.format(ref=sha)
        return httpx.Response(200, json=manifest)

    return httpx.MockTransport(get)


def test_read_and_write_skills_are_installed_and_readable(settings):
    mock = transport(archive())
    index = skills.install(settings, transport=mock)
    assert mock.seen == ["https://codeload.github.com/SparkXAI/SparkXAI-MCP/tar.gz/main"]
    assert [(entry["name"], entry["write"]) for entry in index["skills"]] == [
        ("sparkx-query-ads-performance", False), ("sparkx-weekly-ads-report", False), ("sparkx-edit-ads", True),
        ("sparkx-promo-prep", True), ("sparkx-query-market-data", False)]
    # The whole official list is kept, so the console can say why a Skill is not installed.
    blocked = {entry["name"]: entry["blocked_tools"] for entry in index["catalog"] if not entry["installable"]}
    assert blocked == {"sparkx-skill-platform": ["list_skills"]}
    assert {entry["name"]: entry["kind"] for entry in index["catalog"]}["sparkx-promo-prep"] == "write"
    assert index["release"] == "v1.3.7" and index["commit"] == SHA
    assert "Edit ads (write)" in skills.read(settings, index, "sparkx-edit-ads")
    assert skills.installed(settings)["folder"] == index["folder"]
    first = skills.read(settings, index, "sparkx-query-ads-performance")
    assert first.startswith("[sparkx-query-ads-performance 1.4.11 · SKILL.md · 第 1–40000 字符") and "offset=40000" in first
    rest = skills.read(settings, index, "sparkx-query-ads-performance", "SKILL.md", 40000)
    assert "未读完" not in rest
    assert "Ratio Metric" in skills.read(settings, index, "sparkx-query-ads-performance", "references/platform-notes.md")
    assert "没有文件" in skills.read(settings, index, "sparkx-query-ads-performance", "../../escape.md")
    assert "没有这个 Skill" in skills.read(settings, index, "sparkx-skill-platform")
    # Runs read the write Skills only in write mode (the owner's 「广告写入」 switch, a 负责人 asking).
    read_only = skills.for_agent(settings)
    assert "没有这个 Skill" in skills.read(settings, read_only, "sparkx-edit-ads")
    text = skills.prompt_index(read_only)
    assert "sparkx-weekly-ads-report 1.1.6" in text and "references/platform-notes.md" in text and "edit" not in text
    assert "sparkx-edit-ads" in skills.prompt_index(skills.for_agent(settings, write=True))


def test_reinstall_switches_folders_and_failures_keep_the_old_install(settings):
    first = skills.install(settings, transport=transport(archive()))
    second = skills.install(settings, transport=transport(archive()))
    root = skills._root(settings)
    assert first["folder"] != second["folder"] and (root / first["folder"]).is_dir()
    assert "Ratio Metric" in skills.read(settings, first, "sparkx-query-ads-performance", "references/platform-notes.md")
    with pytest.raises(skills.SkillsError):
        skills.install(settings, transport=transport(b"", status=404))
    with pytest.raises(skills.SkillsError):
        skills.install(settings, transport=transport(b"not a tarball"))
    with pytest.raises(skills.SkillsError):
        skills.install(settings, transport=transport(archive(manifest={"release": "x", "skills": [
            {"name": "sparkx-edit-ads", "path": "sparkx-edit-ads", "mcp_tools": ["batch_update_ads"]}]})))
    assert skills.installed(settings)["folder"] == second["folder"]


def test_status_reports_outdated_skills(settings):
    skills.install(settings, transport=transport(archive()))
    newer = {**MANIFEST, "release": "v1.3.8", "skills": [{**MANIFEST["skills"][0], "version": "1.4.12"},
                                                           MANIFEST["skills"][1]]}
    view = skills.status(settings, check=True, transport=manifest_transport(newer))
    assert view["installed"]["release"] == "v1.3.7" and view["latest"]["outdated"] == ["sparkx-query-ads-performance"]
    assert [row["name"] for row in view["skills"]] == ["sparkx-query-ads-performance", "sparkx-weekly-ads-report",
                                                       "sparkx-edit-ads", "sparkx-promo-prep", "sparkx-query-market-data"]


@pytest.mark.parametrize("result", ["ok", "unavailable", "redirect", "invalid", "oversized", "timeout"])
def test_manual_check_uses_pinned_contents_api_when_raw_is_unreachable(settings, result):
    initial = install_fake(settings)
    weekly = "sparkx-weekly-ads-report"
    skills.save_choices(settings, [weekly], skills.choices(settings)["revision"])
    before = skills.choices(settings)
    head = "d" * 40
    raw_url = skills.MANIFEST_URL.format(ref=head)
    api_url = f"https://api.github.com/repos/SparkXAI/SparkXAI-MCP/contents/skills/manifest.json?ref={head}"
    seen = []

    def get(request):
        assert request.method == "GET"
        url = str(request.url)
        seen.append(url)
        if url == skills.MAIN_REF_URL:
            return httpx.Response(200, json={"ref": "refs/heads/main", "object": {"type": "commit", "sha": head}})
        if url == raw_url:
            raise httpx.ConnectError("DNS unavailable", request=request)
        assert url == api_url
        assert request.headers["accept"] == "application/vnd.github.raw+json"
        if result == "timeout":
            raise httpx.ReadTimeout("timeout", request=request)
        if result == "redirect":
            return httpx.Response(302, headers={"Location": "https://unexpected.invalid/manifest.json"})
        if result == "invalid":
            return httpx.Response(200, content=b"{")
        if result == "oversized":
            # Valid JSON if size enforcement is missing.
            return httpx.Response(200, content=json.dumps(MANIFEST).encode() + b" " * (512 * 1024))
        return httpx.Response(503 if result == "unavailable" else 200, json={**MANIFEST, "release": "v1.4.0"})

    view = skills.status(settings, check=True, transport=httpx.MockTransport(get))
    assert seen == [skills.MAIN_REF_URL, raw_url, api_url]
    if result == "ok":
        assert view["error"] is None and view["latest"]["commit"] == head
        assert view["latest"]["release"] == "v1.4.0" and view["latest"]["revision_changed"]
    else:
        assert view["error"] and view["latest"] is None
    assert skills.installed(settings) == initial and skills.choices(settings) == before
    states = {row["name"]: row["state"] for row in view["catalog"]}
    assert states[weekly] == "off" and states["sparkx-edit-ads"] == "write_off"


@pytest.mark.parametrize("ref", ["main", SHA[:12], SHA.upper()])
def test_unpinned_manifest_never_retries_via_contents_api(ref):
    def get(request):
        assert str(request.url) == skills.MANIFEST_URL.format(ref=ref)
        raise httpx.ConnectError("DNS unavailable", request=request)

    with pytest.raises(skills.SkillsError):
        skills.latest_manifest(ref=ref, transport=httpx.MockTransport(get))


def test_official_updates_list_and_add_compatible_skills_without_changing_other_choices(settings):
    install_fake(settings)
    weekly, newer_read, unsupported = "sparkx-weekly-ads-report", "sparkx-new-read", "sparkx-new-unsupported"
    skills.save_choices(settings, [weekly], skills.choices(settings)["revision"])
    newer = {**MANIFEST, "release": "v1.4.0", "skills": [
        {**MANIFEST["skills"][0], "version": "1.4.12"}, MANIFEST["skills"][2], MANIFEST["skills"][3],
        MANIFEST["skills"][4], {"name": newer_read, "path": newer_read, "version": "1.0.0",
                                "mcp_tools": ["get_ads_perf"]},
        {"name": unsupported, "path": unsupported, "version": "1.0.0",
         "mcp_tools": ["get_ads_perf"] * 41 + ["new_upstream_tool"]}]}
    view = skills.status(settings, check=True, transport=manifest_transport(newer))
    latest = view["latest"]
    assert latest["added"] == [newer_read]
    assert latest["updated"] == ["sparkx-query-ads-performance"]
    assert latest["outdated"] == [newer_read, "sparkx-query-ads-performance"]
    assert latest["removed"] == [weekly]
    assert latest["blocked"] == [{"name": unsupported, "version": "1.0.0", "tools": ["new_upstream_tool"]}]
    assert not any(row["name"] == newer_read for row in view["catalog"])  # Checking never installs.

    extra = {f"skills/{newer_read}/SKILL.md": "New analysis", f"skills/{unsupported}/SKILL.md": "Unsupported"}
    selected = skills.install(settings, transport=transport(archive(extra=extra, manifest=newer)))
    assert "New analysis" in skills.read(settings, skills.for_agent(settings), newer_read)
    assert {row["name"] for row in selected["skills"]} >= {newer_read, "sparkx-edit-ads"}
    assert {row["name"] for row in skills.for_agent(settings)["skills"]}.isdisjoint({weekly, unsupported,
                                                                                   "sparkx-edit-ads"})

    # The console only submits installed optional read names. A disappeared Skill remains
    # disabled if the official manifest restores it after the owner's next save.
    skills.save_choices(settings, [newer_read], skills.choices(settings)["revision"])
    restored = {**newer, "release": "v1.4.1", "skills": [*newer["skills"], MANIFEST["skills"][1]]}
    skills.install(settings, transport=transport(archive(extra=extra, manifest=restored)))
    assert skills.choices(settings)["disabled"] == [newer_read, weekly]
    states = {row["name"]: row["state"] for row in skills.status(settings)["catalog"]}
    assert states[newer_read] == states[weekly] == "off"
    assert states[unsupported] == "unsupported" and states["sparkx-edit-ads"] == "write_off"


def test_optional_skills_can_be_switched_off_but_required_ones_stay_on(settings):
    install_fake(settings)
    current = skills.choices(settings)
    assert current["disabled"] == [] and current["revision"] == "0" * 64
    skills.save_choices(settings, ["sparkx-weekly-ads-report"], current["revision"])
    agent_index = skills.for_agent(settings)
    assert [entry["name"] for entry in agent_index["skills"]] == ["sparkx-query-ads-performance",
                                                                  "sparkx-query-market-data"]
    assert "没有这个 Skill" in skills.read(settings, agent_index, "sparkx-weekly-ads-report")
    with pytest.raises(skills.SkillsError) as exc:
        skills.save_choices(settings, ["sparkx-query-ads-performance"], skills.choices(settings)["revision"])
    assert exc.value.status_code == 400 and "基础查询" in exc.value.detail
    with pytest.raises(skills.SkillsError) as exc:
        skills.save_choices(settings, ["sparkx-promo-prep"], skills.choices(settings)["revision"])
    assert exc.value.status_code == 400 and "广告写入" in exc.value.detail  # write Skills follow the switch
    with pytest.raises(skills.SkillsError) as exc:
        skills.save_choices(settings, ["sparkx-skill-platform"], skills.choices(settings)["revision"])  # not installed
    assert exc.value.status_code == 400
    with pytest.raises(skills.SkillsError) as exc:
        skills.save_choices(settings, [], "1" * 64)
    assert exc.value.status_code == 409
    skills.save_choices(settings, [], skills.choices(settings)["revision"])
    assert len(skills.for_agent(settings)["skills"]) == 3
    assert len(skills.for_agent(settings, write=True)["skills"]) == 5  # the switch enables every write Skill
    reads = ["get_ads_perf", "get_entity_metadata", "get_operation_log"]
    states = {row["name"]: (row["state"], row["tools"]) for row in skills.status(settings, offered=reads)["catalog"]}
    assert states["sparkx-query-market-data"] == ("missing_tools", ["get_market_search_perf", "get_peer_benchmark"])
    assert states["sparkx-promo-prep"] == ("write_off", ["batch_update_ads"]) and states["sparkx-weekly-ads-report"][0] == "on"
    assert states["sparkx-skill-platform"] == ("unsupported", ["list_skills"])
    writing = {row["name"]: (row["state"], row["tools"]) for row in skills.status(
        settings, offered=reads, write_on=True)["catalog"]}
    assert writing["sparkx-promo-prep"] == ("missing_tools", ["batch_update_ads"])
    assert skills.status(settings, offered=[*reads, "batch_update_ads"], write_on=True)["catalog"][2]["state"] == "on"


def test_a_run_offers_only_skills_whose_tools_this_token_gets(settings, monkeypatch):
    """Market-data Skills need extra SparkX scopes: without those tools DeepSeek is not pointed at them."""
    import anyio

    from jx_alert.ai import agent
    from jx_alert.sparkx import stores
    from sparkx_fake import FakeSparkX, ScriptedDeepSeek, install, reply

    index = install_fake(settings)
    assert [entry["name"] for entry in skills.usable(index, [])["skills"]] == [entry["name"] for entry in index["skills"]]
    install(monkeypatch, FakeSparkX(), agent)
    client = ScriptedDeepSeek([reply("好的。")])
    seen = {}

    def messages_for(context):
        seen["skills"] = [entry["name"] for entry in context["skills"]["skills"]]
        return [{"role": "system", "content": skills.prompt_index(context["skills"])}, {"role": "user", "content": "x"}]

    async def conversation():
        return await agent.run_task(settings, client, token="synthetic-sparkx-token", messages_for=messages_for,
                                    now=None, directory=stores.load(settings), need_roster=False, max_tool_calls=2,
                                    max_rounds=2, skills_index=index)

    anyio.run(conversation)
    assert seen["skills"] == ["sparkx-query-ads-performance", "sparkx-weekly-ads-report"]
    assert "sparkx-query-market-data" not in client.requests[0]["messages"][0]["content"]


@pytest.mark.parametrize("write", [False, True])
def test_v150_only_adds_reads_with_explicit_read_only_hint(write):
    for name in NEW_READS.values():
        assert sparkx_client.offered(tool(name, True), write=write)
        assert name not in sparkx_client.WRITE_TOOLS | sparkx_client.WRITE_READS
        for hint in (None, False, 1):
            assert not sparkx_client.offered(tool(name, hint), write=write)
    assert not sparkx_client.offered(tool("get_dsp_perf", True), write=write)


def test_v150_core_performance_stays_available_without_report_lists(settings):
    index = skills.install(settings, transport=transport(archive(manifest=V150)))
    perf_only = ["get_ads_perf"]
    session = skills.usable(skills.for_agent(settings), perf_only)
    assert [(entry["name"], entry["mcp_tools"]) for entry in session["skills"]] == [(ADS, perf_only)]
    assert "Query Ads Performance Skill" in skills.read(settings, session, ADS)
    prompt = skills.prompt_index(session)
    assert "仅调用本次会话实际提供的工具" in prompt and "get_ads_perf" in prompt and "get_ads_report" not in prompt
    state = {entry["name"]: entry for entry in skills.status(settings, offered=perf_only)["catalog"]}
    assert state[ADS]["state"] == "on" and not state[ADS]["tools"]
    assert state[MARKET]["state"] == "missing_tools" and "get_aba_search_term_rank" in state[MARKET]["tools"]
    assert not skills.usable(index, ["get_ads_report"])["skills"]
    full = skills.usable(skills.for_agent(settings), sparkx_client.READ_TOOLS)
    assert {entry["name"] for entry in full["skills"]} == {ADS, MARKET, "sparkx-weekly-ads-report"}
    assert all(name in skills.prompt_index(full) for name in NEW_READS.values())
    assert skills.installed(settings) == index


def test_first_agent_install_shares_checks_with_scheduler_and_retries_on_failure(settings):
    mock = upstream(SHA, b"", status=502)
    assert skills.ensure(settings, transport=mock) is None and skills.ensure(settings, transport=mock) is None
    assert mock.seen == [skills.MAIN_REF_URL]
    fresh = upstream(SHA, archive())
    assert skills.sync(settings, force=True, transport=fresh)["state"] == "updated"
    assert skills.ensure(settings, transport=fresh)["commit"] == SHA and len(fresh.seen) == 2


def test_check_finds_new_official_commit_even_when_all_skill_versions_are_unchanged(settings):
    initial = install_fake(settings)
    latest = skills.status(settings, check=True, transport=manifest_transport(MANIFEST))["latest"]
    assert latest["outdated"] == [] and latest["revision_changed"] and latest["commit"] != initial["commit"]
    assert skills.installed(settings)["folder"] == initial["folder"]


def upstream(commit, body, *, status=200):
    seen = []

    def handle(request):
        seen.append(str(request.url))
        if str(request.url) == skills.MAIN_REF_URL:
            return httpx.Response(status, json={"ref": "refs/heads/main", "object": {"type": "commit", "sha": commit}})
        assert str(request.url) == skills.ARCHIVE_URL.format(ref=commit)
        return httpx.Response(200, content=body)

    mock = httpx.MockTransport(handle)
    mock.seen = seen
    return mock


def test_sync_tracks_new_and_edited_documents_at_exact_commit_and_keeps_choices(settings):
    initial = install_fake(settings)
    weekly = "sparkx-weekly-ads-report"
    new_read = {"name": "sparkx-new-read", "path": "sparkx-new-read", "mcp_tools": ["get_ads_perf"],
                "scopes": ["sparkx:read"]}
    skills.save_choices(settings, [weekly], skills.choices(settings)["revision"])
    official = {**MANIFEST, "skills": [*MANIFEST["skills"][:3], *MANIFEST["skills"][4:], new_read]}
    updated_docs = {f"skills/{weekly}/SKILL.md": "Revised weekly report",
                    "skills/sparkx-new-read/SKILL.md": "New read", "skills/sparkx-new-read/references/usage.md": "Usage",
                    "skills/sparkx-skill-platform/references/scopes.md": "Platform"}
    sha = "b" * 40
    mock = upstream(sha, archive(updated_docs, official, sha))
    result = skills.sync(settings, transport=mock)
    assert mock.seen == [skills.MAIN_REF_URL, skills.ARCHIVE_URL.format(ref=sha)]
    assert result["state"] == "updated" and result["commit"] == sha
    assert result["last_update"]["added"] == ["sparkx-new-read"]
    assert result["last_update"]["updated"] == ["sparkx-skill-platform", weekly]
    assert result["last_update"]["removed"] == ["sparkx-promo-prep"]
    view = skills.status(settings)
    assert view["sync"] == result and view["choices"]["disabled"] == [weekly]
    rows = {row["name"]: row for row in view["catalog"]}
    assert rows["sparkx-new-read"]["scopes"] == ["sparkx:read"] and rows["sparkx-new-read"]["reference_count"] == 1
    assert rows["sparkx-skill-platform"]["state"] == "unsupported" and rows["sparkx-skill-platform"]["reference_count"] == 1
    assert "没有这个 Skill" in skills.read(settings, skills.installed(settings), "sparkx-skill-platform")
    assert rows[weekly]["state"] == "off" and "Weekly report" in skills.read(settings, initial, weekly)
    assert "Revised weekly report" in skills.read(settings, skills.installed(settings), weekly)
    assert skills.sync(settings, transport=mock)["state"] == "recent" and len(mock.seen) == 2
    assert skills.sync(settings, force=True, transport=mock)["state"] == "current"
    assert len(mock.seen) == 3 and skills.status(settings)["sync"]["last_update"] == result["last_update"]


def test_sync_reparses_legacy_index_at_same_sha_once(settings):
    index = install_fake(settings)
    index.pop("catalog_format")
    for entry in index["catalog"]:
        entry.pop("scopes")
        entry.pop("reference_count")
    skills.private_file.replace_json(skills._index_path(settings), index)
    mock = upstream(SHA, archive())
    result = skills.sync(settings, transport=mock)
    assert result["state"] == "updated" and result["last_update"]["updated"] == []
    assert skills.status(settings)["catalog"][0]["reference_count"] == 1 and len(mock.seen) == 2
    assert skills.sync(settings, force=True, transport=mock)["state"] == "current" and len(mock.seen) == 3


def test_same_commit_reindexes_after_local_read_policy_change_once_and_preserves_choices(settings, monkeypatch):
    install_fake(settings)
    skills.save_choices(settings, [MARKET], skills.choices(settings)["revision"])
    before = skills.choices(settings)
    mock = upstream(SHA, archive(manifest=V150))
    with monkeypatch.context() as old:
        old.setattr(skills, "READ_TOOLS", skills.READ_TOOLS - set(NEW_READS.values()))
        old.setattr(skills, "KNOWN_TOOLS", skills.KNOWN_TOOLS - set(NEW_READS.values()))
        assert skills.sync(settings, transport=mock)["state"] == "updated"
        states = {row["name"]: row["state"] for row in skills.status(settings)["catalog"]}
        assert states[ADS] == states[MARKET] == "unsupported"
    # The local upgrade must bypass both the 15-minute check cache and the same-commit fast path.
    result = skills.sync(settings, transport=mock)
    assert result["state"] == "updated" and result["last_update"]["updated"] == [ADS, MARKET]
    states = {row["name"]: row["state"] for row in skills.status(settings)["catalog"]}
    assert states[ADS] == "on" and states[MARKET] == "off"
    assert skills.choices(settings) == before
    assert skills.sync(settings, transport=mock)["state"] == "recent"
    assert skills.sync(settings, force=True, transport=mock)["state"] == "current"
    assert mock.seen.count(skills.ARCHIVE_URL.format(ref=SHA)) == 2


@pytest.mark.parametrize("problem", ["wrong_commit", "missing_body", "offline"])
def test_failed_sync_keeps_last_good_and_retries(settings, problem):
    first = install_fake(settings)
    sha = "c" * 40
    body = archive() if problem == "wrong_commit" else archive({"skills/sparkx-edit-ads/SKILL.md": ""}, commit=sha)
    mock = upstream(sha, body, status=503 if problem == "offline" else 200)
    with pytest.raises(skills.SkillsError):
        skills.sync(settings, transport=mock)
    before = len(mock.seen)
    assert skills.status(settings)["sync"]["state"] == "failed" and skills.installed(settings)["folder"] == first["folder"]
    assert skills.sync(settings, transport=mock)["state"] == "recent" and len(mock.seen) == before
    assert skills.sync(settings, force=True, transport=upstream(sha, archive(commit=sha)))["commit"] == sha


def test_shared_sync_lock_skips_concurrent_download(settings):
    mock = upstream(SHA, archive())
    with skills.private_file.locked(skills._index_path(settings)):
        assert skills.sync(settings, force=True, transport=mock)["state"] == "busy" and not mock.seen
        with pytest.raises(skills.SkillsError) as exc:
            skills.install(settings, transport=mock)
        assert exc.value.status_code == 409 and not mock.seen
    assert skills.sync(settings, transport=mock)["state"] == "updated" and len(mock.seen) == 2
