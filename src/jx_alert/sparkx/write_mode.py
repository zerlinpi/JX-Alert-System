"""The owner's 「广告写入」 switch: SparkX ad changes through the Feishu bot (owner decision, Nov 2026).

Off by default, and off whenever the file cannot be read. Only people explicitly granted a
SparkX profile by the owner may ask the Feishu bot to change its ads. DeepSeek then
gets the write tools and every official write Skill, and a change runs only in the turn where
the requester answered 「确认执行」 to the plan of the previous turn (see ai.agent and
bot_service). Scheduled lanes, console previews and test sends never write.
"""
from datetime import datetime, timezone
from pathlib import Path
import re
import secrets

from jx_alert.storage import private_file

_EMPTY_REVISION = "0" * 64
_REVISION = re.compile(r"[0-9a-f]{64}")
_PERSON = re.compile(r"ou_[A-Za-z0-9_-]{1,197}")
_PROFILE = re.compile(r"[1-9][0-9]{0,19}")
MAX_FILE = 512 * 1024
CONFIRM_WORD = "确认执行"


class WriteModeError(RuntimeError):
    def __init__(self, detail="写入开关无法读取，请联系管理员。", status_code=503):
        super().__init__(detail)
        self.detail, self.status_code = detail, status_code


def _path(settings):
    return Path(getattr(settings, "sparkx_write_file", "/app/data/sparkx-write.json"))


def valid_grants(grants):
    """An empty object explicitly revokes everyone. There is no wildcard."""
    return (isinstance(grants, dict) and len(grants) <= 500 and all(
        isinstance(uid, str) and _PERSON.fullmatch(uid)
        and isinstance(ids, list) and 1 <= len(ids) <= 2000
        and all(isinstance(pid, str) and _PROFILE.fullmatch(pid) for pid in ids)
        and len(set(ids)) == len(ids) for uid, ids in grants.items()
    ) and sum(map(len, grants.values())) <= 8000)


def load(settings):
    """Version 1 is the old lead-only switch. Version 2 always has a complete grant map."""
    try:
        data = private_file.read_json(_path(settings), max_bytes=MAX_FILE)
    except (OSError, ValueError):
        raise WriteModeError() from None
    if data is None:
        return {"revision": _EMPTY_REVISION, "enabled": False, "updated_at": None, "enabled_at": None}
    if (not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] not in (1, 2)
            or not isinstance(data.get("revision"), str)
            or not _REVISION.fullmatch(data["revision"]) or type(data.get("enabled")) is not bool):
        raise WriteModeError()
    state = {"revision": data["revision"], "enabled": data["enabled"], "updated_at": data.get("updated_at"),
             "enabled_at": data.get("enabled_at")}
    if data["version"] == 2:
        if not valid_grants(data.get("grants")):
            raise WriteModeError()
        state["grants"] = data["grants"]
    elif "grants" in data:
        raise WriteModeError()
    return state


def enabled(settings):
    """True only when the owner switched writing on; any doubt means off."""
    try:
        return load(settings)["enabled"]
    except WriteModeError:
        return False


def save(settings, enabled_value, revision, *, grants=None):
    """Change either the switch or the grants under one lock and a shared revision."""
    switch_edit = grants is None and type(enabled_value) is bool
    grants_edit = enabled_value is None and valid_grants(grants)
    if not isinstance(revision, str) or not _REVISION.fullmatch(revision) or not (switch_edit or grants_edit):
        raise WriteModeError("提交的写入设置无效，请刷新。", 400)
    path = _path(settings)
    now = datetime.now(timezone.utc).isoformat()
    try:
        with private_file.locked(path):
            current = load(settings)
            if current["revision"] != revision:
                raise WriteModeError("写入设置已更新，请刷新后重试。", 409)
            if grants is not None:
                enabled_value = current["enabled"]
            else:
                grants = current.get("grants")
            candidate = {"version": 1, "revision": secrets.token_hex(32), "enabled": enabled_value, "updated_at": now,
                         "enabled_at": (current["enabled_at"] if current["enabled"] else now) if enabled_value else None}
            if grants is not None:
                candidate.update(version=2, grants=grants)
            private_file.replace_json(path, candidate)
    except private_file.Busy:
        raise WriteModeError("写入设置正在保存，请稍后刷新。", 409) from None
    except (OSError, ValueError):
        raise WriteModeError("写入设置无法保存，请检查 data 目录权限。", 503) from None
    return {key: value for key, value in candidate.items() if key != "version"}


def confirms(question):
    """Whether a message is exactly 「确认执行」 (spaces and punctuation aside), the explicit yes to a plan.

    Anything longer ("确认执行，但预算改成 50") is a new request: it gets a new plan, not an execution.
    """
    return isinstance(question, str) and re.sub(r"[\W_]+", "", question) == CONFIRM_WORD


# SparkX's two-phase writes return a confirmToken; its Skill says never to log it.
_TOKEN_TEXT = re.compile(r'("confirm_?token"\s*:\s*)"[^"]*"', re.IGNORECASE)
_SECRET_KEYS = {"confirmtoken", "confirm_token"}


def redact(value):
    """A copy of a write request with every confirmToken replaced, for the audit record."""
    if isinstance(value, dict):
        return {key: "***" if isinstance(key, str) and key.lower() in _SECRET_KEYS else redact(item)
                for key, item in value.items()}
    if isinstance(value, list):
        return [redact(item) for item in value]
    return value


def redact_text(text):
    """A SparkX result text with every confirmToken value replaced."""
    return _TOKEN_TEXT.sub(r'\1"***"', text) if isinstance(text, str) else text
