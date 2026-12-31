"""A damaged notification policy must not silently re-enable a recipient."""
from pathlib import Path

import pytest

from conftest import write_private
from jx_alert.reports import lanes
from jx_alert.reports import settings as policy
from lane_fakes import HOUR


def test_first_save_still_works_after_a_revision_conflict(settings):
    initial = policy.load(settings)
    assert initial["lanes"] == policy.DEFAULTS
    with pytest.raises(policy.SettingsError) as conflict:
        policy.save(settings, {"revision": "1" * 64, "lanes": initial["lanes"]})
    assert conflict.value.status_code == 409
    assert policy.load(settings) == initial
    for fields in initial["lanes"].values():
        fields["to_group"] = False
    saved = policy.save(settings, {"revision": initial["revision"], "lanes": initial["lanes"]})
    assert policy.load(settings) == saved
    assert all(not fields["to_group"] for fields in saved["lanes"].values())


@pytest.mark.parametrize("data", [None, {}, {"version": 1, "revision": "1" * 64, "lanes": {}}])
def test_corrupt_settings_stop_generation_and_pending_sends(settings, session_factory, data):
    write_private(Path(settings.notification_settings_file), data)
    with session_factory() as db, pytest.raises(policy.SettingsError):
        lanes.run_hourly(db, settings, now=HOUR, runner=lambda *a, **kw: pytest.fail("unexpected run"))
    payload = {"jx_lane": "hourly", "jx_slot": "2026-11-24T14", "jx_created_at": HOUR.isoformat(),
               "delivery": {"role": "jx_hourly_group"}}
    reason = lanes.delivery_blocked(settings, "jx:hourly:2026-11-24T14:x", payload, HOUR)
    assert "通知设置无法核验" in reason


@pytest.mark.parametrize("lane,field", [
    ("daily", None), ("review", "enabled"), ("hourly", "to_group"), ("daily", "to_lead"),
    ("review", "to_operators"), ("hourly", "to_operators"), ("hourly", "end_hour"),
])
def test_missing_lanes_or_routing_fields_rejected_on_disk_and_on_save(settings, lane, field):
    path = Path(settings.notification_settings_file)
    data = policy.load(settings)
    if field is None:
        del data["lanes"][lane]
    else:
        del data["lanes"][lane][field]
    with pytest.raises(policy.SettingsError) as invalid:
        policy.save(settings, {"revision": data["revision"], "lanes": data["lanes"]})
    assert invalid.value.status_code == 400 and not path.exists()
    write_private(path, data)
    with pytest.raises(policy.SettingsError) as unreadable:
        policy.load(settings)
    assert unreadable.value.status_code == 503


def test_empty_lane_patch_cannot_overwrite_private_destinations(settings):
    initial = policy.load(settings)
    initial["lanes"]["hourly"]["to_group"] = False
    saved = policy.save(settings, {"revision": initial["revision"], "lanes": initial["lanes"]})
    with pytest.raises(policy.SettingsError) as invalid:
        policy.save(settings, {"revision": saved["revision"], "lanes": {key: {} for key in policy.LANES}})
    assert invalid.value.status_code == 400 and policy.load(settings) == saved


def test_legacy_daily_mentions_do_not_override_other_switches(settings):
    data = policy.load(settings)
    data["lanes"]["daily"].pop("mention_operators")
    data["lanes"]["daily"]["to_group"] = False
    data["lanes"]["review"]["mention_operators"] = False
    write_private(Path(settings.notification_settings_file), data)
    loaded = policy.load(settings)["lanes"]
    assert loaded["daily"]["mention_operators"] and not loaded["daily"]["to_group"]
    assert not loaded["review"]["mention_operators"]
