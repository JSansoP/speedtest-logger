import logging
import time
from datetime import datetime

from apscheduler.jobstores.base import JobLookupError
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from backend.database import SessionLocal
from backend.latency import ROUND_SECONDS
from backend.models import AppSettings
from reporting.manager import sync_run_reports

from .latency import run_latency_maintenance, run_latency_round
from .worker import run_speedtest

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("Scheduler")

# Global scheduler instance
scheduler = BackgroundScheduler()

def get_interval_from_db():
    db = SessionLocal()
    try:
        interval_setting = db.query(AppSettings).filter(AppSettings.key == "speedtest_interval").first()
        return int(interval_setting.value) if interval_setting else 60
    finally:
        db.close()

SPEEDTEST_MINUTE = 36


def speedtest_trigger(minutes: int) -> IntervalTrigger:
    """Interval anchored at minute SPEEDTEST_MINUTE of the day, so hourly runs land at :36, off the busy top of the hour."""
    return IntervalTrigger(minutes=minutes, start_date=datetime(2026, 1, 1, 0, SPEEDTEST_MINUTE))


def update_speedtest_interval(minutes: int):
    """
    Update the speedtest job schedule dynamically.
    """
    logger.info(f"Dynamically updating speedtest interval to {minutes} minutes")
    try:
        # Check if job exists
        job = scheduler.get_job("speedtest_job")
        if job:
            logger.info(f"Existing job found. Rescheduling. Next run was: {job.next_run_time}")
            scheduler.reschedule_job(
                job_id="speedtest_job",
                trigger=speedtest_trigger(minutes)
            )
            logger.info("Reschedule successful.")
        else:
            logger.warning("Job 'speedtest_job' not found. Creating a new one.")
            scheduler.add_job(
                run_speedtest,
                speedtest_trigger(minutes),
                id="speedtest_job",
                replace_existing=True,
                misfire_grace_time=30
            )
            logger.info("New job created.")
        return True
    except (JobLookupError, ValueError) as e:
        logger.error(f"Failed to update interval: {e}")
        return False

def start_scheduler():
    interval_minutes = get_interval_from_db()
    
    logger.info(f"Starting scheduler: Initial interval is {interval_minutes} minutes")
    
    # We use a unique ID "speedtest_job" so we can find it later
    # We add a 30s grace time for misfires (if the machine is overloaded)
    scheduler.add_job(
        run_speedtest,
        speedtest_trigger(interval_minutes),
        id="speedtest_job",
        replace_existing=True,
        misfire_grace_time=30,
    )
    
    # Check reports every minute
    scheduler.add_job(
        sync_run_reports,
        IntervalTrigger(minutes=1),
        id="reports_job",
        replace_existing=True,
        misfire_grace_time=30,
        next_run_time=datetime.now() # Check first time immediately
    )

    scheduler.add_job(
        run_latency_round,
        IntervalTrigger(seconds=ROUND_SECONDS),
        id="latency_job",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=30,
        next_run_time=datetime.now()
    )

    scheduler.add_job(
        run_latency_maintenance,
        CronTrigger(minute=5),
        id="latency_maintenance_job",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=600,
        next_run_time=datetime.now()
    )

    scheduler.start()
    logger.info(f"Scheduler started with jobs: {[j.id for j in scheduler.get_jobs()]}")
    return scheduler

if __name__ == "__main__":
    start_scheduler()
    try:
        while True:
            time.sleep(1)
    except (KeyboardInterrupt, SystemExit):
        scheduler.shutdown()
