"""Ending a channel: by editing its end date, or by an admin ending it right now."""
import logging
import zoneinfo
from datetime import timedelta

from django.db.models import Max
from django.utils import timezone

from api.master_clock import compute_master_clock_expiry

logger = logging.getLogger(__name__)

# Ads that are running or scheduled (not already ended)
LIVE_AD_STATUSES = ("active", "pending")


def shorten_ads_for_channel_end(channel, new_end_date, original_end_date):
    """If a channel's end date moved earlier, shorten the ads on it that run past it.

    An ad linked to Channel 1 (now ending Mar 10) AND Channel 2 (ending Mar 26)
    is only shortened to Mar 26, not Mar 10, because Channel 2 is still running; an
    ad that also has a channel with no end date is left alone.
    Returns how many ads were shortened.
    """
    from api.models import AdvertisementChannelAssignment

    if new_end_date is None or not (original_end_date is None or new_end_date < original_end_date):
        return 0

    shortened = 0
    affected_assignments = AdvertisementChannelAssignment.objects.filter(
        advertisement_channel=channel,
        advertisement__advertisement_status="active",
        advertisement__end_date__gt=new_end_date,
    )
    for assignment in affected_assignments:
        affected_ad = assignment.advertisement
        other_channels = affected_ad.channel_assignments.exclude(advertisement_channel=channel)

        # A sibling channel with no end date: the ad is not constrained
        if other_channels.filter(
            advertisement_channel__end_date__isnull=True,
            advertisement_channel__status="active",
        ).exists():
            logger.info(
                f'Ad "{affected_ad.advertisment_name}" (ID: {affected_ad.id}) '
                f"skipped cascade: still linked to an ongoing channel.")
            continue

        # The furthest end date among the other active channels
        other_max_end = other_channels.filter(
            advertisement_channel__status="active",
        ).aggregate(max_end=Max("advertisement_channel__end_date"))["max_end"]

        safe_end = other_max_end if other_max_end is not None and other_max_end > new_end_date else new_end_date

        if affected_ad.end_date > safe_end:
            affected_ad.end_date = safe_end
            # expiry_at must follow end_date, or the ad would keep running past it
            affected_ad.expiry_at = compute_master_clock_expiry(safe_end)
            affected_ad.save(update_fields=["end_date", "expiry_at", "updated_at"])
            shortened += 1
            logger.info(
                f'Ad "{affected_ad.advertisment_name}" (ID: {affected_ad.id}) end_date shortened to '
                f"{safe_end} (channel now ends {new_end_date}, other channels end {other_max_end}).")
    return shortened


def end_channel_now(channel, now=None):
    """Stop a channel immediately. Returns its new end date.

    A channel that has started keeps today as its last day (today's ads ran), so
    billing stays correct. One that has not started yet never ran: it gets an end
    date before its start date, so no day of it is ever billed.
    """
    now = now or timezone.now()
    tz = zoneinfo.ZoneInfo(channel.timezone or "America/Toronto")
    today_local = now.astimezone(tz).date()

    if channel.start_date <= today_local:
        # an end date already earlier than today (the job just has not run yet) stays
        new_end = channel.end_date if channel.end_date and channel.end_date < today_local else today_local
    else:
        new_end = channel.start_date - timedelta(days=1)

    channel.end_date = new_end
    channel.expiry_at = now  # it stops now, not at 3 AM tomorrow
    channel.status = "phaseout"
    # a discount that was waiting to take effect never will
    channel.pending_apply_discount = None
    channel.pending_discount_price = None
    channel.pending_discount_start_date = None
    channel.pending_discount_end_date = None
    channel.pending_discount_effective_at = None
    channel.save()
    return new_end


def _names(items, limit=3):
    items = list(items)
    shown = ", ".join(f'"{n}"' for n in items[:limit])
    return shown + (f" and {len(items) - limit} more" if len(items) > limit else "")


def notify_businesses_of_channel_end(channel, ad_ids, reason=None):
    """Tell every business that had a running or scheduled ad in the channel.

    One notification per business, saying which of its ads ended with the channel
    and which carry on in its other channels. Call after the ads' statuses have
    been brought up to date.
    """
    from api.models import Advertisement
    from api.notification_service import create_notification

    by_owner = {}
    for ad in Advertisement.objects.filter(id__in=ad_ids).select_related("user"):
        by_owner.setdefault(ad.user, []).append(ad)

    reason_text = f" Reason: {reason}" if reason else ""
    sent = 0
    for owner, ads in by_owner.items():
        ended = [a.advertisment_name for a in ads if a.advertisement_status != "active"]
        continuing = [a.advertisment_name for a in ads if a.advertisement_status == "active"]
        parts = [f'The channel "{channel.channel_name}" was ended by an administrator.{reason_text}']
        if ended:
            parts.append(f"Your {'ad' if len(ended) == 1 else 'ads'} {_names(ended)} "
                         f"{'has' if len(ended) == 1 else 'have'} ended with it.")
        if continuing:
            parts.append(f"Your {'ad' if len(continuing) == 1 else 'ads'} {_names(continuing)} "
                         f"{'continues' if len(continuing) == 1 else 'continue'} on your other channels.")
        try:
            create_notification(
                recipient=owner,
                notification_type="channel_ended_by_admin",
                title=f'Channel "{channel.channel_name}" has ended',
                message=" ".join(parts),
                channel_id=channel.id,
                recipient_role="business",
            )
            sent += 1
        except Exception as e:  # one failed notification must not stop the rest
            logger.error(f"Failed to notify {owner.id} of channel {channel.id} ending: {e}")
    return sent
