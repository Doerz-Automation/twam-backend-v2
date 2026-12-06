"""Ending channels and advertisements once their end date has passed.

Written with the ORM (no database-specific SQL) so it behaves the same in every
environment and can be tested. It runs from two places, so expiry never depends
on a single background timer being alive:

  * the scheduler, every 30 minutes (api/scheduler.py), and
  * the first API request after the last run was 60+ seconds ago
    (ExpireDueRowsExtension in api/schema.py), a catch-up for servers where the
    scheduler is off, restarted, or running in another container.

Both call update_channel_status(), which is idempotent: a row that has already
been moved is no longer 'active', so nothing runs twice and nobody is notified
twice.
"""
import logging
import threading
import time

from django.conf import settings
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from api.master_clock import compute_master_clock_expiry

logger = logging.getLogger(__name__)


def ensure_expiry_at():
    """Give every channel and ad that has an end_date but no expiry_at its expiry_at.

    Expiry looks at expiry_at, so a row with an end_date and no expiry_at would
    stay 'active' forever. New rows get it from the models' save(); this repairs
    older rows and anything written around save().
    """
    from api.models import Advertisement, AdvertisementChannel

    fixed = 0
    for model in (AdvertisementChannel, Advertisement):
        rows = model.objects.filter(end_date__isnull=False, expiry_at__isnull=True)
        for pk, end_date in list(rows.values_list("pk", "end_date")):
            model.objects.filter(pk=pk).update(expiry_at=compute_master_clock_expiry(end_date))
            fixed += 1
    if fixed:
        logger.warning(f"ensure_expiry_at: set a missing expiry_at on {fixed} row(s)")
    return fixed


def expire_due(now=None):
    """Move every channel and advertisement that is past its end to 'phaseout'.

    Channels go first, so an ad whose last active channel just ended is caught in
    the same pass. Rows are locked (skipping ones another worker already holds), so
    two workers running this at once never move, or report, the same row twice.

    Returns (channel_ids, ad_ids) of the rows moved by this call.
    """
    from api.models import Advertisement, AdvertisementChannel, AdvertisementChannelAssignment

    now = now or timezone.now()
    ensure_expiry_at()

    with transaction.atomic():
        channels = AdvertisementChannel.objects.select_for_update(skip_locked=True).filter(
            status="active", expiry_at__isnull=False, expiry_at__lte=now)
        channel_ids = list(channels.values_list("id", flat=True))
        if channel_ids:
            AdvertisementChannel.objects.filter(id__in=channel_ids).update(
                status="phaseout", updated_at=now)

        # An ad ends at its own expiry, or when none of its channels is still active
        has_active_channel = Exists(AdvertisementChannelAssignment.objects.filter(
            advertisement=OuterRef("pk"), advertisement_channel__status="active"))
        ads = Advertisement.objects.select_for_update(skip_locked=True).filter(
            advertisement_status="active"
        ).filter(
            Q(expiry_at__isnull=False, expiry_at__lte=now) | ~has_active_channel)
        ad_ids = list(ads.values_list("id", flat=True))
        if ad_ids:
            Advertisement.objects.filter(id__in=ad_ids).update(
                advertisement_status="phaseout", updated_at=now)

    return channel_ids, ad_ids


# --- catch-up on API requests ------------------------------------------------

_last_run = 0.0
_lock = threading.Lock()
MIN_SECONDS_BETWEEN_RUNS = 60


def reset_throttle():
    """For tests."""
    global _last_run
    _last_run = 0.0


def expire_due_if_needed():
    """Run the expiry job unless it ran less than a minute ago in this process.
    Never raises: a problem here must not break the request that triggered it."""
    global _last_run
    if not getattr(settings, "EXPIRE_ON_REQUEST", True):
        return
    with _lock:
        now = time.monotonic()
        if _last_run and now - _last_run < MIN_SECONDS_BETWEEN_RUNS:
            return
        _last_run = now
    try:
        from api.scheduler import update_channel_status
        update_channel_status()
    except Exception:  # update_channel_status already logs; belt and braces
        logger.exception("expire_due_if_needed failed")
