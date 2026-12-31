"""Scheduler: 08:30 daily report and review, hourly monitor, outbox worker (Beijing time).

Each job re-reads the owner's switches on every run, so enabling a lane or
choosing a recipient in the console needs no restart. On MariaDB the morning review
has its own executor so its first read does not wait for the daily report.
"""
from datetime import datetime, timezone
import logging

from apscheduler.executors.pool import ThreadPoolExecutor
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from jx_alert.config import get_settings, load_runtime_settings
from jx_alert.storage.db import init_db

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("jx_alert.scheduler")
_HOURLY_MINUTE = 5
_QUIET = {"DISABLED", "WAITING", "ALREADY_COMPLETE", "RETRY_LATER", "DELIVERY_DISABLED", "OUTSIDE_HOURS",
          "NOT_SCHEDULED_TODAY", "NO_RECIPIENT", "NO_FINDINGS", "SPARKX_NOT_CONFIGURED", "DEEPSEEK_NOT_CONFIGURED"}


def _deliver(ids):
    """Send just-queued rows now, in bounded batches, without draining unrelated backlog."""
    from jx_alert.notifications.worker import process_outbox_batch

    ids = [value for value in dict.fromkeys(ids or []) if type(value) is int and value > 0]
    sent = 0
    for offset in range(0, len(ids), 5):
        sent += process_outbox_batch(batch_size=5, outbox_ids=ids[offset:offset + 5]).get("sent", 0)
    return sent


def morning_job(*, lane=None, now=None):
    """One morning lane, or both in review-first order when running serially."""
    from jx_alert.reports.lanes import BEIJING, GENERATE_UNTIL, OPENS, queue_morning_lane
    from jx_alert.storage.db import SessionLocal, engine
    from jx_alert.storage.job_lock import JobAlreadyRunning, database_job_lock

    for name in ((lane,) if lane else ("review", "daily")):
        clock = now or datetime.now(timezone.utc)
        if not OPENS <= clock.astimezone(BEIJING).time() < GENERATE_UNTIL:
            return
        try:
            with database_job_lock(engine, f"jx_{name}"), SessionLocal() as db:
                result = queue_morning_lane(db, load_runtime_settings(), name, now=clock)
                db.commit()
            if result["status"] not in _QUIET:
                logger.info("Lane %s status=%s error=%s queued=%s sent=%s", name, result["status"],
                            result.get("error"), len(result.get("outbox_ids") or []), _deliver(result.get("outbox_ids")))
        except JobAlreadyRunning:
            continue
        except Exception as exc:  # noqa: BLE001 - one lane must not stop the other.
            logger.error("Lane %s failed: %s", name, type(exc).__name__)


def hourly_job(*, now=None):
    from jx_alert.reports.lanes import BEIJING, run_hourly
    from jx_alert.storage.db import SessionLocal, engine
    from jx_alert.storage.job_lock import JobAlreadyRunning, database_job_lock

    clock = now or datetime.now(timezone.utc)
    # A late callback from the previous hour must not claim the new slot before :05.
    if clock.astimezone(BEIJING).minute < _HOURLY_MINUTE:
        return
    try:
        with database_job_lock(engine, "jx_hourly"), SessionLocal() as db:
            result = run_hourly(db, load_runtime_settings(), now=clock)
            db.commit()
        if result["status"] not in _QUIET:
            logger.info("Hourly monitor status=%s error=%s queued=%s sent=%s", result["status"], result.get("error"),
                        len(result.get("outbox_ids") or []), _deliver(result.get("outbox_ids")))
    except JobAlreadyRunning:
        return
    except Exception as exc:  # noqa: BLE001
        logger.error("Hourly monitor failed: %s", type(exc).__name__)


def outbox_job():
    from jx_alert.notifications.worker import process_outbox_batch

    try:
        result = process_outbox_batch(batch_size=5)
        if result.get("claimed") or result.get("unknown"):
            logger.info("Feishu outbox batch: %s", result)
    except Exception as exc:  # noqa: BLE001
        logger.error("Feishu outbox failed: %s", type(exc).__name__)


def skills_job():
    """Keep the official catalog current even if nobody opens the console."""
    from jx_alert.sparkx import skills

    try:
        result = skills.sync(get_settings())
        if result["state"] == "updated":
            logger.info("Official Skills updated to %s", result.get("commit"))
    except skills.SkillsError as exc:
        logger.warning("Official Skills sync unavailable: %s", exc.detail)


def main():
    from jx_alert.storage.db import engine

    settings = get_settings()
    if not settings.scheduler_enabled:
        logger.info("SCHEDULER_ENABLED=false; scheduler process exits without starting jobs.")
        return
    init_db()
    executors = {"default": ThreadPoolExecutor(max_workers=2), "sparkx": ThreadPoolExecutor(max_workers=1)}
    morning_jobs = [("morning", None, "sparkx")]
    if engine.dialect.name in {"mysql", "mariadb"}:
        executors["review"] = ThreadPoolExecutor(max_workers=1)
        morning_jobs = [("morning", "daily", "sparkx"), ("review", "review", "review")]
    beijing = "Asia/Shanghai"
    scheduler = BlockingScheduler(timezone=beijing, executors=executors)
    for job_id, lane, executor in morning_jobs:
        options = dict(kwargs={"lane": lane}, executor=executor, max_instances=1, coalesce=True)
        scheduler.add_job(morning_job, CronTrigger(hour=8, minute=30, timezone=beijing), id=job_id,
                          misfire_grace_time=1800, **options)
        scheduler.add_job(morning_job, IntervalTrigger(minutes=5), id=f"{job_id}_recovery",
                          misfire_grace_time=120, **options)
    scheduler.add_job(hourly_job, CronTrigger(minute=_HOURLY_MINUTE, timezone=beijing), id="hourly",
                      executor="sparkx", max_instances=1, coalesce=True, misfire_grace_time=1200)
    scheduler.add_job(hourly_job, CronTrigger(minute="15-55/10", timezone=beijing), id="hourly_recovery",
                      executor="sparkx", max_instances=1, coalesce=True, misfire_grace_time=120)
    scheduler.add_job(outbox_job, IntervalTrigger(seconds=10), id="feishu_outbox", max_instances=1, coalesce=True,
                      misfire_grace_time=30)
    scheduler.add_job(skills_job, IntervalTrigger(hours=1), id="official_skills", next_run_time=datetime.now(timezone.utc),
                      max_instances=1, coalesce=True, misfire_grace_time=600)
    logger.info("Scheduler started (Beijing time, dry_run=%s, delivery=%s)", settings.app_dry_run,
                settings.delivery_enabled())
    scheduler.start()


if __name__ == "__main__":
    main()
