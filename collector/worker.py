import logging
import threading
import time
from datetime import UTC, datetime

import httpx
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.database import SessionLocal, engine
from backend.models import AppSettings, Base, SpeedTestResult
from collector import cloudflare, heartbeat, probe

# Ensure tables are created
Base.metadata.create_all(bind=engine)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

_run_lock = threading.Lock()

RETRY_DELAY = 120
TRANSIENT_ERRORS = (httpx.TransportError, cloudflare.StreamsFailedError)


def is_running() -> bool:
    return _run_lock.locked()

def _get_advertised_speeds(db):
    """Read current advertised speeds from AppSettings."""
    adv_down = db.query(AppSettings).filter(AppSettings.key == "advertised_download").first()
    adv_up = db.query(AppSettings).filter(AppSettings.key == "advertised_upload").first()
    return (
        float(adv_down.value) if adv_down and adv_down.value else None,
        float(adv_up.value) if adv_up and adv_up.value else None,
    )

def _get_isp_name(db) -> str | None:
    """Read the current ISP name from AppSettings."""
    setting = db.query(AppSettings).filter(AppSettings.key == "isp_name").first()
    return setting.value.strip() or None if setting and setting.value else None

def run_speedtest():
    """Runs a speedtest unless one is already in progress."""
    if not _run_lock.acquire(blocking=False):
        logger.info("Speedtest already running, skipping.")
        return None
    try:
        return _run_speedtest()
    finally:
        _run_lock.release()


def start_background_run() -> bool:
    """Starts a speedtest in a background thread. Returns False if one is already running."""
    if not _run_lock.acquire(blocking=False):
        return False

    def run_and_release():
        try:
            _run_speedtest()
        finally:
            _run_lock.release()

    threading.Thread(target=run_and_release, daemon=True).start()
    return True


def _measure():
    """Runs cloudflare.run() under the load sampler, retrying once after RETRY_DELAY on a network error."""
    for attempt in (1, 2):
        try:
            with probe.LoadSampler() as load_sampler:
                result = cloudflare.run()
            return result, load_sampler.median
        except TRANSIENT_ERRORS as e:
            if attempt == 2:
                raise
            logger.warning(f"Speedtest attempt failed ({e}), retrying in {RETRY_DELAY} s")
            time.sleep(RETRY_DELAY)


def _run_speedtest():
    """Runs a Cloudflare speed test and logs the result to the DB.

    A network error that survives the retry sends no heartbeat (the check's grace covers one missed run);
    other errors (rate limit, HTTP status, database) ping /fail.
    """
    logger.info("Starting Cloudflare speedtest...")
    try:
        result, loaded_latency = _measure()

        download_mbps = round(result.download_mbps, 2)
        upload_mbps = round(result.upload_mbps, 2)
        ping = round(result.ping_ms, 2)
        server_name = f"Cloudflare ({result.colo})" if result.colo else "Cloudflare"
        server_id = f"cloudflare-{result.colo}" if result.colo else "cloudflare"

        logger.info(f"Download: {download_mbps:.2f} Mbps | Upload: {upload_mbps:.2f} Mbps | Latency: {ping:.1f} ms | Server: {server_name}")

        db: Session = SessionLocal()
        try:
            adv_download, adv_upload = _get_advertised_speeds(db)
            new_result = SpeedTestResult(
                download=download_mbps,
                upload=upload_mbps,
                ping=ping,
                server_name=server_name,
                server_id=server_id,
                advertised_download=adv_download,
                advertised_upload=adv_upload,
                loaded_latency=loaded_latency,
                isp_name=_get_isp_name(db),
                timestamp=datetime.now(UTC).replace(tzinfo=None)
            )
            db.add(new_result)
            db.commit()
            db.refresh(new_result)
            logger.info(f"Speedtest result saved: ID={new_result.id}")
            heartbeat.send()
            return new_result
        except SQLAlchemyError as e:
            logger.error(f"Error saving to database: {e}")
            db.rollback()
            raise
        finally:
            db.close()

    except TRANSIENT_ERRORS as e:
        logger.error(f"Speedtest failed twice with a network error, skipping this run: {e}")
        return None
    except (OSError, RuntimeError, ValueError, httpx.HTTPError, SQLAlchemyError) as e:
        logger.error(f"Speedtest failed: {e}")
        heartbeat.send("fail")
        return None

if __name__ == "__main__":
    # Test run
    run_speedtest()

