from apscheduler.schedulers.background import BackgroundScheduler
from django.utils import timezone
import atexit
import logging

logger = logging.getLogger(__name__)


# Expiry itself lives in api/expiry.py (database-independent and tested). The
# scheduler runs it every 30 minutes; the API also runs it on the first request
# after a quiet minute, so ended channels and ads never depend on this timer.
from api.expiry import ensure_expiry_at, expire_due  # noqa: E402,F401


def update_channel_status():
    """
    Status update job: ends every channel and ad that is past its end date
    (channels first, so an ad whose last channel just ended is caught in the same
    pass), then tells the owners of the ads that were ended.
    """
    try:
        from api.tasks import notify_phased_out_ads

        channel_ids, ad_ids = expire_due()
        if channel_ids or ad_ids:
            logger.info(
                f"Status update complete → channels: {len(channel_ids)} | ads: {len(ad_ids)}"
            )
        if ad_ids:
            notify_phased_out_ads(ad_ids)

    except Exception as e:
        logger.error(f"Error in update_channel_status: {e}", exc_info=True)


def start_scheduler():

    scheduler = BackgroundScheduler(timezone="UTC")

    # Runs at 19:00 UTC = midnight ET (UTC-5) — earliest Canadian timezone to cross midnight
    # Channels in later timezones (e.g. PT, UTC-8) are evaluated correctly because
    # the SQL uses AT TIME ZONE per-row; re-running earlier simply evaluates those
    # channels and finds they haven't expired yet (no false positives).
    scheduler.add_job(
        update_channel_status,
        'cron',
        minute='0,30', # Runs every hour on the hour and half-hour
        id='channel_status_update',
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        name='Update Channel & Ad Status (UTC Exact Expiry)'
    )

    # Monthly Billing Job: Runs at 00:00 UTC on the 1st of every month
    from api.tasks import run_monthly_billing
    scheduler.add_job(
        run_monthly_billing,
        'cron',
        day='1',
        hour=0,
        minute=0,
        id='monthly_billing_job',
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        name='Run Monthly Billing (1st of Month)'
    )

    # Grace Period Enforcement: Runs daily at 00:05 UTC
    from api.tasks import enforce_expired_grace_periods
    scheduler.add_job(
        enforce_expired_grace_periods,
        'cron',
        hour=0,
        minute=5,
        id='grace_period_enforcement',
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        name='Enforce Expired Grace Periods (Daily)'
    )

    # Pending Discount Activation: Runs every 30 mins to catch local midnights globally
    from api.tasks import apply_pending_discount_changes
    scheduler.add_job(
        apply_pending_discount_changes,
        'cron',
        minute='0,30',
        id='apply_pending_discounts',
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        name='Apply Pending Discount Changes'
    )

    # Discount Expiry: Runs daily at 00:10 UTC to deactivate expired discount windows
    from api.tasks import expire_channel_discounts
    scheduler.add_job(
        expire_channel_discounts,
        'cron',
        hour=0,
        minute=10,
        id='expire_channel_discounts',
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        name='Expire Channel Discounts (Daily)'
    )

    # Phase-out Warnings: Runs every 30 mins 
    # Notifies businesses about channels and ads expiring in EXACTLY 11.5 - 12 hours
    from api.tasks import send_phaseout_warnings
    scheduler.add_job(
        send_phaseout_warnings,
        'cron',
        minute='0,30',
        id='phaseout_warnings',
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        name='Phase-out 12-Hour Warnings'
    )

    # Discount Expiry Reminders: Runs daily at 06:05 UTC
    # Notifies businesses when a channel's discount ends tomorrow
    from api.tasks import send_discount_expiry_reminders
    scheduler.add_job(
        send_discount_expiry_reminders,
        'cron',
        hour=6,
        minute=5,
        id='discount_expiry_reminders',
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        name='Discount Expiry Reminders (Daily)'
    )

    try:
        scheduler.start()
        logger.info('=' * 60)
        logger.info('APScheduler started successfully')
        logger.info('Scheduled jobs:')
        for job in scheduler.get_jobs():
            logger.info(f'  - {job.name} (ID: {job.id}) - Next run: {job.next_run_time}')
        logger.info('=' * 60)
    except Exception as e:
        logger.error(f'Failed to start APScheduler: {str(e)}')

    # Run immediately on startup — catches any channels/ads that expired while
    # the server was down
    try:
        logger.info('Running startup status check...')
        update_channel_status()
        logger.info('Startup status check complete.')
    except Exception as e:
        logger.error(f'Startup update_channel_status failed: {str(e)}', exc_info=True)

    # Apply any pending discounts that are due at startup
    try:
        from api.tasks import apply_pending_discount_changes
        logger.info('Running startup pending discount check...')
        apply_pending_discount_changes()
        logger.info('Startup pending discount check complete.')
    except Exception as e:
        logger.error(f'Startup apply_pending_discount_changes failed: {str(e)}', exc_info=True)

    # Expire any discounts that passed their end date while server was down
    try:
        from api.tasks import expire_channel_discounts
        logger.info('Running startup discount expiry check...')
        expire_channel_discounts()
        logger.info('Startup discount expiry check complete.')
    except Exception as e:
        logger.error(f'Startup expire_channel_discounts failed: {str(e)}', exc_info=True)

    # Shutdown scheduler gracefully on app exit
    atexit.register(lambda: scheduler.shutdown() if scheduler.running else None)


def trigger_channel_status_update():
    logger.info('Manually triggering channel status update')
    update_channel_status()

def trigger_channel_status_update():
    logger.info('Manually triggering channel status update')
    update_channel_status()
