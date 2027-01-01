"""Resolve Feishu senders and explicit SparkX profile grants, independent of notification scope."""
from dataclasses import dataclass

from sqlalchemy.exc import SQLAlchemyError

from jx_alert.notifications.routing import load_routing
from jx_alert.reports.recipients import ad_leads, company_leads
from jx_alert.sparkx import stores, write_mode
from jx_alert.sparkx.client import pid

# SparkX write contracts. Shared keyword lists may have additional linked
# profiles which the call does not identify. Do not infer scope from their IDs.
SINGLE = frozenset({"create_portfolio", "create_sp_sb_campaign", "create_sd_campaign",
                    "create_sp_ad_group", "create_sb_ad_group", "create_sd_ad_group",
                    "create_sd_ai_managed_group", "edit_sd_ai_managed_group", "delete_ai_managed_group"})
WRAPPED = frozenset({"save_sp_sb_ai_managed_group", "save_sp_sb_ai_group_schedule"})
SCOPED_TOOLS = SINGLE | WRAPPED | {"batch_update_ads"}


def _ids(values):
    if not isinstance(values, list) or not values or any(not isinstance(v, str) or not pid(v) for v in values):
        return frozenset()
    return frozenset(values) if len(set(values)) == len(values) else frozenset()


def covers(tool, args, profiles):
    """Check the mandatory tool-specific scope *and* every nested profile. Reject the entire batch."""
    if not isinstance(args, dict) or tool not in SCOPED_TOOLS:
        return False
    request = args if tool in SINGLE else args.get("request")
    if not isinstance(request, dict):
        return False
    if tool == "batch_update_ads":
        declared = _ids(request.get("profileIds"))
        groups = [request[key] for key in ("data", "updates", "target", "campaigns") if key in request]
        if len(groups) != 1 or not isinstance(groups[0], list) or not groups[0]:
            return False
        if any(not isinstance(item, dict) or pid(item.get("profileId")) not in declared for item in groups[0]):
            return False
    else:
        declared = _ids([request.get("profileId")])
    if not declared or not declared <= profiles:
        return False
    stack = [args]
    while stack:
        node = stack.pop()
        if isinstance(node, list):
            stack.extend(node)
        elif isinstance(node, dict):
            for key, value in node.items():
                if not isinstance(key, str):
                    return False
                normalized = key.replace("_", "").lower()
                if normalized.endswith("profileid"):
                    if key != "profileId" or pid(value) not in declared:
                        return False
                elif normalized.endswith("profileids"):
                    ids = _ids(value)
                    if key != "profileIds" or not ids or not ids <= declared:
                        return False
                stack.append(value)
    return True


def candidates(settings, directory):
    """Use verified identities, never display names, to join lead and operator mappings."""
    routing = load_routing(settings.feishu_routing_file)
    result = {}

    def add(person, role):
        uid = person["open_id"]
        if uid == settings.feishu_bot_open_id:
            return
        row = result.setdefault(uid, {"id": uid, "name": person["name"] or uid, "role": role, "available": True})
        if role not in row["role"].split("、"):
            row["role"] += "、" + role

    for person in company_leads(settings, routing):
        add(person, "总负责人")
    for person in ad_leads(routing):
        add(person, "广告负责人")
    if directory is not None:
        for profile in directory["profiles"].values():
            for person in profile["operators"]:
                add(person, "运营")
    return result


@dataclass(frozen=True)
class Access:
    sender: str
    name: str
    revision: str
    # None is reserved for already-enabled legacy installations. A configured
    # permission list, even an empty one, never falls back to lead privileges.
    profiles: frozenset[str] | None


def resolve(settings, sender, roster, state):
    if not state["enabled"]:
        return None
    explicit = "grants" in state
    if explicit and sender not in state["grants"]:
        return None
    people = candidates(settings, stores.load(settings) if explicit else None)
    if sender not in people:
        return None
    profiles = None
    if explicit:
        profiles = frozenset(state["grants"][sender]).intersection(roster)
        if not profiles:
            return None
    return Access(sender, people[sender]["name"], state["revision"], profiles)


def current(settings, access, session_factory):
    """Recheck both mappings and permissions just before submitting each write."""
    try:
        state = write_mode.load(settings)
        if not state["enabled"] or state["revision"] != access.revision:
            return False
        roster = {}
        if access.profiles is not None:
            with session_factory() as db:
                roster, _ = stores.latest_roster(db)
        return resolve(settings, access.sender, roster, state) == access
    except (OSError, ValueError, RuntimeError, SQLAlchemyError):
        return False
