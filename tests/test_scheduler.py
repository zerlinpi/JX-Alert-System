"""Scheduler jobs: lanes run independently and just-queued rows are sent at once."""
from contextlib import contextmanager
from datetime import timedelta
from types import SimpleNamespace

from jx_alert import scheduler
from jx_alert.notifications import worker
from jx_alert.reports import lanes, tasks
from jx_alert.storage import db as storage_db
from lane_fakes import HOUR, SEND, runner_for
from test_report_lanes import enable


def wire(monkeypatch, settings, session_factory, *, failing=()):
    monkeypatch.setattr(storage_db, "SessionLocal", session_factory)
    monkeypatch.setattr(storage_db, "engine", session_factory.engine)
    monkeypatch.setattr(scheduler, "load_runtime_settings", lambda: settings)
    lanes_seen, sent = [], []
    fake = runner_for(calls=lanes_seen)

    def run_lane(settings_, lane, config, **kwargs):
        if lane in failing:
            lanes_seen.append(lane)
            raise KeyError("broken")
        return fake(settings_, lane, config, **kwargs)

    monkeypatch.setattr(tasks, "run_lane", run_lane)
    monkeypatch.setattr(worker, "process_outbox_batch", lambda **kwargs: sent.append(kwargs["outbox_ids"]) or {"sent": 1})
    return lanes_seen, sent


def test_morning_job_runs_both_lanes_and_sends_what_it_queued(monkeypatch, settings, session_factory):
    lanes_seen, sent = wire(monkeypatch, settings, session_factory)
    scheduler.morning_job(now=SEND - timedelta(minutes=5))
    assert lanes_seen == [] and sent == []
    scheduler.morning_job(now=SEND)
    assert lanes_seen == ["review", "daily"] and len(sent) == 2
    scheduler.morning_job(now=SEND + timedelta(minutes=5))
    assert lanes_seen == ["review", "daily"]  # already complete for today


def test_one_failing_lane_does_not_stop_the_other(monkeypatch, settings, session_factory):
    lanes_seen, sent = wire(monkeypatch, settings, session_factory, failing={"review"})
    scheduler.morning_job(now=SEND)
    assert lanes_seen == ["review", "daily"] and len(sent) == 1


def test_serial_recovery_rechecks_the_clock_before_the_second_lane(monkeypatch, settings, session_factory):
    lanes_seen, sent = wire(monkeypatch, settings, session_factory)
    moments = iter((SEND, SEND + timedelta(minutes=91)))
    monkeypatch.setattr(scheduler, "datetime", SimpleNamespace(now=lambda tz: next(moments)))
    scheduler.morning_job()
    assert lanes_seen == ["review"] and len(sent) == 1


def test_mariadb_schedules_review_separately_from_daily_and_hourly(monkeypatch, settings):
    jobs, executors = {}, {}

    def capture(**config):
        executors.update(config["executors"])
        return SimpleNamespace(add_job=lambda fn, trigger, **kw: jobs.update({kw["id"]: (fn, trigger, kw)}),
                               start=lambda: None)

    monkeypatch.setattr(storage_db, "engine", SimpleNamespace(dialect=SimpleNamespace(name="mysql")))
    monkeypatch.setattr(scheduler, "get_settings", lambda: settings.model_copy(update={"scheduler_enabled": True}))
    monkeypatch.setattr(scheduler, "init_db", lambda: None)
    monkeypatch.setattr(scheduler, "BlockingScheduler", capture)
    scheduler.main()
    for key, lane, executor in (("morning", "daily", "sparkx"), ("review", "review", "review")):
        fn, cron, options = jobs[key]
        assert fn is scheduler.morning_job and options["kwargs"] == {"lane": lane}
        assert cron.get_next_fire_time(None, SEND - timedelta(minutes=1)) == SEND
        assert options["executor"] == executor and options["max_instances"] == 1
        _, interval, recovery = jobs[key + "_recovery"]
        assert interval.interval == timedelta(minutes=5) and recovery["kwargs"] == options["kwargs"]
        assert recovery["executor"] == executor and recovery["max_instances"] == 1
    assert executors["review"] is not executors[jobs["hourly"][2]["executor"]]


def test_roster_snapshot_is_committed_under_its_own_short_lock(monkeypatch, session_factory):
    from jx_alert.sparkx import stores
    from jx_alert.storage.job_lock import JobAlreadyRunning

    bound = SimpleNamespace(dialect=SimpleNamespace(name="mariadb"))
    report_session = SimpleNamespace(get_bind=lambda: SimpleNamespace(engine=bound))
    calls = []

    @contextmanager
    def lock(engine, name, *, pin_connection):
        assert engine is bound and name == "jx_roster" and pin_connection
        calls.append(name)
        if len(calls) == 2:
            raise JobAlreadyRunning()
        with session_factory.engine.connect() as connection:
            yield connection

    monkeypatch.setattr(lanes, "database_job_lock", lock)
    stores_seen = {"101": {"name": "A"}}
    remember = lanes._remember(report_session, SEND)
    remember(stores_seen)
    remember({"102": {"name": "B"}})
    with session_factory() as reader:
        assert stores.latest_roster(reader)[0] == stores_seen
    assert len(calls) == 2


def test_hourly_job(monkeypatch, settings, session_factory):
    enable(settings, hourly={"enabled": True})
    lanes_seen, sent = wire(monkeypatch, settings, session_factory)
    scheduler.hourly_job(now=HOUR.replace(minute=0))
    scheduler.hourly_job(now=HOUR - timedelta(seconds=1))
    assert lanes_seen == [] and sent == []
    scheduler.hourly_job(now=HOUR)
    scheduler.hourly_job(now=HOUR + timedelta(minutes=10))
    assert lanes_seen == ["hourly"] and len(sent) == 1


def test_hourly_recovery_waits_for_backoff_then_retries_once(monkeypatch, settings, session_factory):
    enable(settings, hourly={"enabled": True})
    lanes_seen, sent = wire(monkeypatch, settings, session_factory)
    with monkeypatch.context() as patch:
        patch.setattr(tasks, "run_lane", runner_for(calls=lanes_seen, error=ValueError("invalid response")))
        scheduler.hourly_job(now=HOUR)
    scheduler.hourly_job(now=HOUR + timedelta(minutes=10))
    assert lanes_seen == ["hourly"] and not sent
    for offset in (20, 30, 40, 50):
        scheduler.hourly_job(now=HOUR + timedelta(minutes=offset))
    assert lanes_seen == ["hourly", "hourly"] and len(sent) == 1


def scheduled_jobs(monkeypatch, settings):
    jobs = {}
    capture = SimpleNamespace(add_job=lambda fn, trigger, **kw: jobs.update({kw["id"]: (fn, trigger, kw)}),
                              start=lambda: None)
    monkeypatch.setattr(scheduler, "get_settings", lambda: settings.model_copy(update={"scheduler_enabled": True}))
    monkeypatch.setattr(scheduler, "init_db", lambda: None)
    monkeypatch.setattr(scheduler, "BlockingScheduler", lambda **kw: capture)
    scheduler.main()
    return jobs


def test_hourly_recovery_is_anchored_after_the_primary_run(monkeypatch, settings):
    jobs = scheduled_jobs(monkeypatch, settings)
    start = HOUR.replace(minute=0)
    for key, minutes in (("hourly", [5, 65]), ("hourly_recovery", [15, 25, 35, 45, 55, 75])):
        fn, trigger, options = jobs[key]
        assert fn is scheduler.hourly_job and options["executor"] == "sparkx"
        assert options["max_instances"] == 1 and options["coalesce"]
        previous = None
        for minute in minutes:
            previous = trigger.get_next_fire_time(previous, previous or start)
            assert previous == start + timedelta(minutes=minute)
            assert previous.utcoffset() == timedelta(hours=8)


def test_official_catalog_sync_runs_on_startup_and_hourly(monkeypatch, settings):
    from jx_alert.sparkx import skills

    calls = []
    monkeypatch.setattr(skills, "sync", lambda config: calls.append(config) or {"state": "current"})
    jobs = scheduled_jobs(monkeypatch, settings)
    fn, trigger, options = jobs["official_skills"]
    assert trigger.interval == timedelta(hours=1) and options["next_run_time"].utcoffset() == timedelta(0)
    assert options["max_instances"] == 1 and options.get("executor") != "sparkx"
    fn()
    assert len(calls) == 1
