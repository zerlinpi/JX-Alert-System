"""Official SparkX Skills, installed from SparkXAI/SparkXAI-MCP the way an agent installs them.

"MCP 的 Tool 决定 AI 能拿到什么数据，Skill 决定 AI 把数据用得好不好" (SparkX README).
Every official Skill is installed whose MCP tools this release knows: the read Skills
(the three query Skills and the analyses: weekly/monthly report, structure, product,
ASIN and search-term diagnosis, market data, category scorecard) and, since Nov 2026,
the write Skills (edit ads, create campaigns, managed groups, keyword lists). A Skill
that needs any other tool is listed in the console with the reason but not installed.
Files are kept under ``settings.sparkx_skills_dir`` in a versioned folder that an index
file points to; DeepSeek reads them through the ``read_skill`` tool, as Claude/Codex
load SKILL.md and its references on demand. Nothing is copied into this repository.

The owner switches optional read Skills on and off in the console (``choices.json``);
the official required query Skills always stay on. Write Skills cannot be ticked one by
one: all of them are offered only in write mode (the owner's 「广告写入」 switch, see
write_mode). A run offers DeepSeek only the Skills whose tools SparkX offers this token.
"""
from datetime import datetime, timezone
import io
import json
import logging
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shutil
import tarfile
import time

import httpx

from jx_alert.sparkx.client import READ_TOOLS, WRITE_READS, WRITE_TOOLS
from jx_alert.storage import private_file

_LOG = logging.getLogger(__name__)
REPOSITORY = "SparkXAI/SparkXAI-MCP"
ARCHIVE_URL = "https://codeload.github.com/SparkXAI/SparkXAI-MCP/tar.gz/{ref}"
MANIFEST_URL = "https://raw.githubusercontent.com/SparkXAI/SparkXAI-MCP/{ref}/skills/manifest.json"
MANIFEST_API_URL = f"https://api.github.com/repos/{REPOSITORY}/contents/skills/manifest.json"
MAIN_REF_URL = f"https://api.github.com/repos/{REPOSITORY}/git/ref/heads/main"
MAX_MANIFEST = 512 * 1024
MAX_ARCHIVE = 40 * 1024 * 1024
MAX_FILE = 1024 * 1024
MAX_TOTAL = 24 * 1024 * 1024
TEXT_SUFFIXES = {".md", ".json", ".txt", ".yaml", ".yml", ".csv"}
READ_CHUNK = 40_000
_NAME = re.compile(r"[a-z0-9][a-z0-9-]{1,63}")
_FILE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,120}(?:/[A-Za-z0-9][A-Za-z0-9._-]{0,120}){0,4}")
_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,80}")
_CHECK_INTERVAL = 15 * 60
_FAILURE_INTERVAL = 5 * 60


class SkillsError(RuntimeError):
    def __init__(self, detail="SparkX Skills 无法安装，请稍后重试。", status_code=502):
        super().__init__(detail)
        self.detail, self.status_code = detail, status_code


def _root(settings):
    return Path(getattr(settings, "sparkx_skills_dir", "/app/data/sparkx-skills"))


def _index_path(settings):
    return _root(settings) / "installed.json"


def installed(settings):
    """The active index, or None when nothing (valid) is installed."""
    try:
        data = private_file.read_json(_index_path(settings), max_bytes=512 * 1024)
    except ValueError:
        return None
    if (not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("folder"), str)
            or not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", data["folder"]) or not isinstance(data.get("skills"), list)):
        return None
    if not (_root(settings) / data["folder"]).is_dir():
        return None
    return data


KNOWN_TOOLS = READ_TOOLS | WRITE_TOOLS | WRITE_READS


def _tool_policy():
    """The installed catalog depends on JX's allowlists as well as the upstream commit."""
    return {"read": sorted(READ_TOOLS), "write": sorted(WRITE_TOOLS), "write_reads": sorted(WRITE_READS)}


def _current(index, commit):
    return (index is not None and index.get("catalog_format") == 2 and index.get("commit") == commit
            and index.get("tool_policy") == _tool_policy())


def catalog(manifest):
    """Every well-formed manifest entry with its kind: read (only read tools), write (needs a write tool
    of WRITE_TOOLS) or unsupported (a tool this release never offers; not installed)."""
    skills = manifest.get("skills") if isinstance(manifest, dict) else None
    if not isinstance(skills, list):
        raise SkillsError("SparkX Skills 清单格式无法识别。")
    found = []
    for entry in skills:
        if not isinstance(entry, dict):
            continue
        name, path, tools = entry.get("name"), entry.get("path"), entry.get("mcp_tools")
        if (isinstance(name, str) and _NAME.fullmatch(name) and isinstance(path, str) and _NAME.fullmatch(path)
                and isinstance(tools, list) and tools and all(isinstance(tool, str) for tool in tools)):
            tools = list(dict.fromkeys(tools))
            scopes = entry.get("scopes", [])
            if not isinstance(scopes, list) or not all(isinstance(scope, str) for scope in scopes):
                raise SkillsError("官方 Skill 的权限清单格式无法识别。")
            kind = "read" if set(tools) <= READ_TOOLS else "write" if set(tools) <= KNOWN_TOOLS else "unsupported"
            found.append({"name": name, "path": path, "version": str(entry.get("version") or "")[:20],
                          "description": str(entry.get("description") or "")[:600],
                          "scopes": list(dict.fromkeys(scopes)),
                          "mcp_tools": [tool[:80] for tool in tools[:40]],
                          "required": entry.get("required") is True, "kind": kind,
                          "installable": kind != "unsupported",
                          "write_tools": [tool for tool in tools if tool in WRITE_TOOLS],
                          "blocked_tools": [tool[:80] for tool in tools if tool not in KNOWN_TOOLS][:40]})
    return found


def selected(manifest):
    """The manifest entries to install: read Skills and, since Nov 2026, write Skills (``write``: True).

    Write Skills stay unused until the owner switches 「广告写入」 on (see for_agent).
    """
    return [{**{key: value for key, value in entry.items()
                if key not in {"installable", "blocked_tools", "kind", "write_tools"}},
             "write": entry["kind"] == "write"}
            for entry in catalog(manifest) if entry["installable"]]


# ---------------------------------------------------------------- the owner's choices

def _choices_path(settings):
    return _root(settings) / "choices.json"


_EMPTY = "0" * 64


def choices(settings):
    """{"revision", "disabled": [names], "updated_at"}: optional Skills the owner switched off."""
    try:
        data = private_file.read_json(_choices_path(settings), max_bytes=64 * 1024)
    except ValueError:
        raise SkillsError("Skills 启用设置无法读取，请检查 data 目录权限。", 503) from None
    if data is None:
        return {"revision": _EMPTY, "disabled": [], "updated_at": None}
    disabled = data.get("disabled") if isinstance(data, dict) else None
    if (not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("revision"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", data["revision"]) or not isinstance(disabled, list)
            or not all(isinstance(name, str) and _NAME.fullmatch(name) for name in disabled)):
        raise SkillsError("Skills 启用设置无法读取，请检查 data 目录权限。", 503)
    return {"revision": data["revision"], "disabled": sorted(set(disabled)), "updated_at": data.get("updated_at")}


def save_choices(settings, disabled, revision):
    """Switch optional installed Skills off (the others on). Required Skills cannot be switched off."""
    index = installed(settings)
    if not index:
        raise SkillsError("请先安装官方 Skills。", 409)
    names = {entry["name"]: entry for entry in index["skills"]}
    if (not isinstance(disabled, list) or len(disabled) > 100
            or not all(isinstance(name, str) and name in names for name in disabled)):
        raise SkillsError("选择的 Skill 无效，请刷新后重试。", 400)
    if any(names[name].get("required") and not names[name].get("write") for name in disabled):
        raise SkillsError("基础查询 Skill 不能停用：DeepSeek 查询 SparkX 前必须读取它们。", 400)
    if any(names[name].get("write") for name in disabled):
        raise SkillsError("写入 Skill 随「广告写入」开关一起启用或停用，不能单独勾选。", 400)
    path = _choices_path(settings)
    try:
        with private_file.locked(path):
            current = choices(settings)
            if current["revision"] != revision:
                raise SkillsError("Skills 设置已更新，请刷新后重新选择。", 409)
            # The console only sends visible switches. Remember decisions when official Skills disappear
            # or stop being optional, so a later release cannot silently turn them back on.
            switchable = {name for name, entry in names.items() if not entry.get("required") and not entry.get("write")}
            unavailable = set(current["disabled"]) - switchable
            candidate = {"version": 1, "revision": secrets.token_hex(32),
                         "disabled": sorted(set(disabled) | unavailable),
                         "updated_at": datetime.now(timezone.utc).isoformat()}
            private_file.replace_json(path, candidate)
    except private_file.Busy:
        raise SkillsError("Skills 设置正在保存，请稍后刷新。", 409) from None
    except (OSError, ValueError):
        raise SkillsError("Skills 启用设置无法保存，请检查 data 目录权限。", 503) from None
    return candidate


def _keep(index, names):
    return {**index, "skills": [entry for entry in index["skills"] if entry["name"] in names]}


def for_agent(settings, *, write=False):
    """The installed Skills for one run: read Skills the owner left on (required ones always), plus
    every write Skill only in write mode (owner decision, Nov 2026: the switch enables all of them)."""
    index = ensure(settings)
    if not index:
        return index
    try:
        off = set(choices(settings)["disabled"])
    except SkillsError:
        off = set()  # unreadable choices: offer every installed read Skill rather than none
    return _keep(index, {entry["name"] for entry in index["skills"]
                         if (write if entry.get("write") else entry.get("required") or entry["name"] not in off)})


def _missing_tools(entry, offered):
    if offered is None:
        return []
    tools = entry.get("mcp_tools") or []
    # v1.5 adds independent report lists. Ordinary performance queries still
    # work with get_ads_perf alone. Do not relax other Skills or dependencies.
    core = (entry["name"] == "sparkx-query-ads-performance" and entry.get("required")
            and "get_ads_perf" in tools and "get_ads_perf" in offered)
    return [tool for tool in tools if tool not in offered and not (core and tool == "get_ads_report")]


def usable(index, tool_names):
    """Scope the prompt to this session's tools without modifying the installed catalog."""
    if not index or not tool_names:
        return index
    offered = set(tool_names)
    available = []
    for entry in index["skills"]:
        if not _missing_tools(entry, offered):
            tools = [tool for tool in entry["mcp_tools"] if tool in offered]
            available.append({**entry, "mcp_tools": tools})
    return {**index, "skills": available}


def _download(ref, transport):
    url = ARCHIVE_URL.format(ref=ref)
    try:
        with httpx.Client(timeout=httpx.Timeout(60.0), follow_redirects=False, trust_env=False,
                          transport=transport) as client:
            with client.stream("GET", url) as response:
                if response.status_code != 200:
                    raise SkillsError(f"下载 SparkX Skills 失败（GitHub 返回 {response.status_code}）。")
                body = bytearray()
                for chunk in response.iter_bytes():
                    body.extend(chunk)
                    if len(body) > MAX_ARCHIVE:
                        raise SkillsError("SparkX Skills 压缩包过大，已停止下载。")
                return bytes(body)
    except httpx.HTTPError:
        raise SkillsError("服务器无法连接 GitHub（codeload.github.com），SparkX Skills 未更新。") from None


def _extract(archive):
    """(manifest, {skill path: {relative file: text}}, commit) from the GitHub tarball, read in memory."""
    try:
        bundle = tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz")
    except (tarfile.TarError, OSError, EOFError):
        raise SkillsError("SparkX Skills 压缩包无法读取。") from None
    with bundle:
        commit = bundle.pax_headers.get("comment") if isinstance(bundle.pax_headers, dict) else None
        files, manifest, total = {}, None, 0
        for member in bundle.getmembers():
            parts = PurePosixPath(member.name).parts
            if len(parts) < 3 or parts[1] != "skills" or ".." in parts or not member.isfile():
                continue
            if member.size > MAX_FILE:
                continue
            if parts[2:] == ("manifest.json",):
                stream = bundle.extractfile(member)
                try:
                    manifest = json.loads(stream.read().decode("utf-8")) if stream else None
                except (ValueError, UnicodeDecodeError):
                    raise SkillsError("SparkX Skills 清单无法解析。") from None
                continue
            if len(parts) < 4 or PurePosixPath(member.name).suffix.lower() not in TEXT_SUFFIXES:
                continue
            relative = "/".join(parts[3:])
            if not _FILE.fullmatch(relative):
                continue
            total += member.size
            if total > MAX_TOTAL:
                raise SkillsError("SparkX Skills 内容超出大小上限。")
            stream = bundle.extractfile(member)
            if stream is None:
                continue
            try:
                files.setdefault(parts[2], {})[relative] = stream.read().decode("utf-8")
            except UnicodeDecodeError:
                continue
    if manifest is None:
        raise SkillsError("压缩包中没有 skills/manifest.json。")
    sha = commit.strip() if isinstance(commit, str) and re.fullmatch(r"\s*[0-9a-f]{40}\s*", commit) else None
    return manifest, files, sha


def _publish(settings, ref, transport, *, expected_commit=None):
    """Prepare a complete generation, then replace the active index. Caller holds the index lock."""
    try:
        manifest, files, commit = _extract(_download(expected_commit or ref, transport))
    except (tarfile.TarError, EOFError, OSError):
        raise SkillsError("SparkX Skills 压缩包无法读取。") from None
    if expected_commit and commit != expected_commit:
        raise SkillsError("Skills 压缩包版本与官方提交不一致。")
    entries = catalog(manifest)
    names = {entry["name"] for entry in entries}
    if len(entries) != len(manifest["skills"]) or len(names) != len(entries):
        raise SkillsError("官方清单有重复或无效的 Skill。")
    chosen = selected(manifest)
    if any(not files.get(entry["path"], {}).get("SKILL.md", "").strip() for entry in chosen):
        raise SkillsError("官方压缩包缺少清单中的 Skill 正文。")
    if not any(not entry["write"] for entry in chosen):
        raise SkillsError("官方清单中没有可安装的只读 Skill。")
    reference_counts = {entry["name"]: sum(path.startswith("references/") for path in files.get(entry["path"], {}))
                        for entry in entries}
    listed = [{**{key: value for key, value in entry.items() if key != "path"},
               "reference_count": reference_counts[entry["name"]]} for entry in entries]
    release = str(manifest.get("release") or "")[:20]
    root = _root(settings)
    folder = re.sub(r"[^A-Za-z0-9._-]", "-", f"{release or ref}-{(commit or secrets.token_hex(4))[:7]}")[:60]
    folder += "-" + secrets.token_hex(3)
    staging = root / ("." + folder)
    destination = root / folder
    previous = installed(settings)
    try:
        for entry in chosen:
            texts = files[entry.pop("path")]
            for relative, text in texts.items():
                target = staging / entry["name"] / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text, encoding="utf-8")
            entry["files"] = sorted(texts)
            entry["reference_count"] = reference_counts[entry["name"]]
        if previous:
            # Existing runs pin a folder while they read references across multiple model turns.
            os.utime(root / previous["folder"])
        staging.rename(destination)
        index = {"version": 1, "catalog_format": 2, "source": REPOSITORY, "ref": ref, "commit": commit, "release": release,
                 "manifest_updated_at": str(manifest.get("updated_at") or "")[:20],
                 "installed_at": datetime.now(timezone.utc).isoformat(), "folder": folder, "skills": chosen,
                 "catalog": listed, "tool_policy": _tool_policy()}
        try:
            private_file.replace_json(_index_path(settings), index)
        except (OSError, ValueError):
            shutil.rmtree(destination, ignore_errors=True)
            raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    try:
        cutoff = time.time() - 24 * 60 * 60
        for old in root.iterdir():
            if (old != destination and re.fullmatch(r"[A-Za-z0-9._-]+-[a-f0-9]{7}-[a-f0-9]{6}", old.name)
                    and old.is_dir() and not old.is_symlink() and old.stat().st_mtime < cutoff):
                shutil.rmtree(old, ignore_errors=True)
    except OSError:
        _LOG.warning("SparkX Skills: could not clean up a retired generation")
    _LOG.info("SparkX Skills installed: release %s, %d skills", release or ref, len(chosen))
    return index


def install(settings, *, ref="main", transport=None):
    """Install a specified upstream ref under the same process-shared lock as automatic sync."""
    if not isinstance(ref, str) or not _REF.fullmatch(ref) or ".." in ref:
        raise SkillsError("Skills 版本参数无效。", 400)
    try:
        with private_file.locked(_index_path(settings)):
            return _publish(settings, ref, transport)
    except private_file.Busy:
        raise SkillsError("Skills 正在由另一个进程安装，请稍后刷新。", 409) from None
    except (OSError, ValueError):
        raise SkillsError("Skills 无法写入运行目录，请检查 data 目录权限。", 503) from None


def ensure(settings, *, transport=None):
    """Return the active snapshot immediately, or bootstrap through the process-shared sync."""
    index = installed(settings)
    if index is not None:
        return index
    try:
        sync(settings, transport=transport)
    except SkillsError as exc:
        _LOG.warning("SparkX Skills auto-install failed: %s", exc.detail)
    return installed(settings)


def _read_manifest(client, url, **kwargs):
    with client.stream("GET", url, **kwargs) as response:
        if response.status_code != 200:
            raise SkillsError(f"读取官方清单失败（GitHub 返回 {response.status_code}）。")
        body = bytearray()
        for chunk in response.iter_bytes():
            if len(body) + len(chunk) > MAX_MANIFEST:
                raise SkillsError("官方清单超过大小上限。")
            body.extend(chunk)
    return json.loads(body)


def latest_manifest(*, ref="main", transport=None):
    """Check the same pinned version on GitHub's API if the raw host is unreachable."""
    try:
        with httpx.Client(timeout=20.0, follow_redirects=False, trust_env=False, transport=transport) as client:
            try:
                return _read_manifest(client, MANIFEST_URL.format(ref=ref))
            except httpx.TransportError:
                if not re.fullmatch(r"[0-9a-f]{40}", ref):
                    raise
                return _read_manifest(client, MANIFEST_API_URL, params={"ref": ref},
                                      headers={"Accept": "application/vnd.github.raw+json"})
    except httpx.HTTPError:
        raise SkillsError("服务器无法连接 GitHub，无法检查 Skills 更新。") from None
    except ValueError:
        raise SkillsError("官方清单无法解析。") from None


def _latest_commit(transport):
    try:
        with httpx.Client(timeout=20.0, follow_redirects=False, trust_env=False, transport=transport) as client:
            response = client.get(MAIN_REF_URL)
        if response.status_code != 200:
            raise SkillsError(f"检查官方 Skills 版本失败（GitHub 返回 {response.status_code}）。")
        ref = response.json()
        obj = ref.get("object") if isinstance(ref, dict) and ref.get("ref") == "refs/heads/main" else None
        sha = obj.get("sha") if isinstance(obj, dict) and obj.get("type") == "commit" else None
        if isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{40}", sha):
            return sha
    except httpx.HTTPError:
        raise SkillsError("服务器无法连接 GitHub，无法检查 Skills 更新。") from None
    except ValueError:
        pass
    raise SkillsError("无法识别官方 Skills 提交版本。")


def _sync_record(settings):
    try:
        state = private_file.read_json(_root(settings) / "sync.json", max_bytes=128 * 1024)
    except ValueError:
        state = None
    return state if isinstance(state, dict) else {}


def _same_documents(root, previous, index, name):
    old = root / previous["folder"] / name
    new = root / index["folder"] / name
    if not old.is_dir() or not new.is_dir():
        return not old.exists() and not new.exists()  # Two catalog-only entries.
    try:
        old_files = {path.relative_to(old) for path in old.rglob("*") if path.is_file()}
        new_files = {path.relative_to(new) for path in new.rglob("*") if path.is_file()}
        return old_files == new_files and all((old / path).read_bytes() == (new / path).read_bytes() for path in old_files)
    except OSError:
        return False


def _changes(settings, previous, index):
    old = {entry["name"]: entry for entry in (previous or {}).get("catalog", [])}
    new = {entry["name"]: entry for entry in index["catalog"]}
    updated = [name for name in new.keys() & old.keys()
               if (any(new[name].get(key) != value for key, value in old[name].items())
                   or not _same_documents(_root(settings), previous, index, name))]
    return {"added": sorted(new.keys() - old.keys()), "updated": sorted(updated),
            "removed": sorted(old.keys() - new.keys())}


def sync(settings, *, force=False, transport=None):
    """Check official main and publish a pinned snapshot once across scheduler, browsers and releases."""
    path = _root(settings) / "sync.json"
    try:
        with private_file.locked(_index_path(settings)):
            index, last = installed(settings), _sync_record(settings)
            checked_at = datetime.now(timezone.utc)
            try:
                elapsed = (checked_at - datetime.fromisoformat(last["checked_at"])).total_seconds()
            except (KeyError, TypeError, ValueError):
                elapsed = -1
            failed = last.get("state") == "failed"
            if (not force and 0 <= elapsed < (_FAILURE_INTERVAL if failed else _CHECK_INTERVAL)
                    and (failed or _current(index, last.get("commit")))):
                return {**last, "state": "recent"}
            record = {"checked_at": checked_at.isoformat(), "commit": (index or {}).get("commit"), "error": None,
                      "last_update": last.get("last_update")}
            try:
                head = _latest_commit(transport)
                if _current(index, head):
                    record["state"] = "current"
                else:
                    updated = _publish(settings, "main", transport, expected_commit=head)
                    record.update(state="updated", commit=head,
                                  last_update={"commit": head, "at": updated["installed_at"],
                                               **_changes(settings, index, updated)})
            except SkillsError as exc:
                private_file.replace_json(path, {**record, "state": "failed", "error": exc.detail})
                raise
            private_file.replace_json(path, record)
            return record
    except private_file.Busy:
        return {**_sync_record(settings), "state": "busy"}
    except (OSError, ValueError):
        raise SkillsError("Skills 同步记录或目录无法写入，请检查 data 目录权限。", 503) from None


def _kind(entry):
    """read / write / unsupported, also for catalogs saved before write Skills were installed."""
    if entry.get("kind") in {"read", "write", "unsupported"}:
        return entry["kind"]
    tools = set(entry.get("mcp_tools") or ())
    return "read" if tools <= READ_TOOLS else "write" if tools <= KNOWN_TOOLS else "unsupported"


def _state(entry, installed_names, off, offered, write_on):
    """(state, tools) of one catalog entry for the console."""
    kind = _kind(entry)
    if kind == "unsupported":
        return "unsupported", entry.get("blocked_tools") or [
            tool for tool in entry.get("mcp_tools") or () if tool not in KNOWN_TOOLS]
    if entry["name"] not in installed_names:
        return "not_installed", []
    if kind == "write" and not write_on:
        return "write_off", [tool for tool in entry.get("mcp_tools") or () if tool in WRITE_TOOLS]
    if kind == "read" and not entry.get("required") and entry["name"] in off:
        return "off", []
    missing = _missing_tools(entry, offered)
    return ("missing_tools" if missing else "on"), missing


def status(settings, *, check=False, transport=None, offered=None, write_on=False):
    """Console view: installed Skills, the whole official catalog with each Skill's state, update check.

    ``offered`` (tool names SparkX offers this token, or None when unknown) shows which switched-on
    Skills cannot be used yet. States: on, off, missing_tools, not_installed, write_off (a write
    Skill while 「广告写入」 is off), unsupported (needs a tool this release never offers).
    """
    index = installed(settings)
    view = {"installed": None, "skills": [], "catalog": [], "choices": None, "latest": None, "error": None,
            "sync": _sync_record(settings),
            "offered_tools": sorted(offered) if offered is not None else None}
    try:
        current = choices(settings)
    except SkillsError as exc:
        current, view["error"] = {"revision": _EMPTY, "disabled": []}, exc.detail
    view["choices"] = {"revision": current["revision"], "disabled": current["disabled"]}
    if index:
        view["installed"] = {key: index.get(key) for key in ("release", "commit", "ref", "installed_at",
                                                             "manifest_updated_at")}
        view["skills"] = [{key: entry.get(key) for key in ("name", "version", "description", "mcp_tools", "required",
                                                             "write", "scopes", "reference_count")} for entry in index["skills"]]
        listed = index.get("catalog") or index["skills"]
        names, off = {entry["name"] for entry in index["skills"]}, set(current["disabled"])
        for entry in listed:
            state, tools = _state(entry, names, off, offered, write_on)
            view["catalog"].append({key: entry.get(key) for key in ("name", "version", "description", "mcp_tools",
                                                                    "required", "scopes", "reference_count")}
                                   | {"write": _kind(entry) == "write", "state": state, "tools": tools})
    if check:
        try:
            head = _latest_commit(transport)
            manifest = latest_manifest(ref=head, transport=transport)
            upstream = {entry["name"]: entry for entry in catalog(manifest)}
            current = {entry["name"]: entry.get("version") for entry in view["skills"]}
            compatible = {name: entry["version"] for name, entry in upstream.items() if entry["installable"]}
            added = sorted(compatible.keys() - current.keys())
            updated = sorted(name for name in compatible.keys() & current.keys() if compatible[name] != current[name])
            view["latest"] = {"release": str(manifest.get("release") or "")[:20],
                              "commit": head, "revision_changed": not index or head != index.get("commit"),
                              "updated_at": str(manifest.get("updated_at") or "")[:20],
                              "outdated": sorted(added + updated), "added": added, "updated": updated,
                              "removed": sorted(current.keys() - upstream.keys()),
                              "blocked": [{"name": name, "version": entry["version"], "tools": entry["blocked_tools"]}
                                          for name, entry in sorted(upstream.items()) if not entry["installable"]]}
        except SkillsError as exc:
            view["error"] = exc.detail
    return view


def prompt_index(index):
    """The Skill list placed in the agent's system prompt (name, version, description, files)."""
    if not index:
        return ""
    lines = ["仅调用本次会话实际提供的工具。官方 Skill 提及但本次未提供的工具及其专属查询不可用。"]
    for entry in index["skills"]:
        files = [name for name in entry.get("files", []) if name != "SKILL.md"]
        shown = "、".join(files[:12]) + ("…" if len(files) > 12 else "")
        lines.append(f"- {entry['name']} {entry.get('version') or ''}（工具：{'、'.join(entry['mcp_tools'])}）："
                     f"{entry.get('description') or ''}" + (f"\n  参考文件：{shown}" if shown else ""))
    return "\n".join(lines)


def read(settings, index, skill, file="SKILL.md", offset=0):
    """Text of one installed Skill file, in chunks; the agent's read_skill tool."""
    if not index:
        return "SparkX Skills 尚未安装，请直接按工具说明调用。"
    entry = next((item for item in index["skills"] if item["name"] == skill), None)
    if entry is None:
        return "没有这个 Skill。已安装：" + "、".join(item["name"] for item in index["skills"])
    file = (file or "SKILL.md").strip().lstrip("./")
    if file not in entry.get("files", []):
        return f"{skill} 中没有文件 {file[:120]}。可读文件：" + "、".join(entry.get("files", []))
    if type(offset) is not int or offset < 0:
        offset = 0
    try:
        text = (_root(settings) / index["folder"] / skill / file).read_text(encoding="utf-8")
    except OSError:
        return "Skill 文件暂时无法读取。"
    chunk = text[offset:offset + READ_CHUNK]
    header = (f"[{skill} {entry.get('version') or ''} · {file} · 第 {offset + 1}–{offset + len(chunk)} 字符，"
              f"共 {len(text)} 字符]\n")
    tail = (f"\n[未读完：继续读取请传 offset={offset + len(chunk)}]" if offset + len(chunk) < len(text) else "")
    return header + chunk + tail


if __name__ == "__main__":
    import sys

    from jx_alert.config import get_settings

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    if sys.argv[1:2] == ["install"]:
        settings = get_settings()
        if sys.argv[2:3] and sys.argv[2] != "main":
            result = install(settings, ref=sys.argv[2])
        else:
            if sync(settings, force=True)["state"] == "busy":
                sys.exit("Skills 正在同步。")
            result = installed(settings)
        print(json.dumps({"release": result["release"], "commit": result["commit"],
                          "skills": [(entry["name"], entry["version"]) for entry in result["skills"]]},
                         ensure_ascii=False))
    else:
        print(json.dumps(status(get_settings(), check=True), ensure_ascii=False, indent=1))
