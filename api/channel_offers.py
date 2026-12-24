"""
Which offers app users may see. Every app screen that lists or counts offers
uses is_visible_offer (channel cards and Channel Detail via visible_channel_ads,
and the business page), so all screens count the same offers.
"""
from zoneinfo import ZoneInfo

from django.db.models import Q
from django.utils import timezone
from geopy.distance import geodesic

DEFAULT_TZ = "America/Toronto"


def _local_today(tz_name):
    """Today's date in an IANA timezone (an unknown name falls back to Toronto)."""
    try:
        tz = ZoneInfo(tz_name or DEFAULT_TZ)
    except Exception:
        tz = ZoneInfo(DEFAULT_TZ)
    return timezone.now().astimezone(tz).date()


def offer_has_started(ad):
    """An offer scheduled for a later date is not shown until its start date
    arrives in its own timezone (the same local day billing uses)."""
    return ad.start_date <= _local_today(getattr(ad, "timezone", None))


def started_offer_q(prefix=""):
    """
    SQL version of offer_has_started, for querysets. `prefix` is the path to
    the Advertisement, e.g. "advertisement__" or "user__advertisements__".
    Offers are stored with a handful of timezones, so this builds one
    "start_date <= today there" condition per timezone in use.
    """
    from api.models import Advertisement
    zones = set(Advertisement.objects.values_list("timezone", flat=True).distinct())
    q = Q(**{f"{prefix}start_date__lte": _local_today(DEFAULT_TZ)}) & (
        Q(**{f"{prefix}timezone__isnull": True}) | Q(**{f"{prefix}timezone": ""}))
    for tz_name in zones:
        if tz_name:
            q |= Q(**{f"{prefix}timezone": tz_name,
                      f"{prefix}start_date__lte": _local_today(tz_name)})
    return q


def is_visible_offer(ad):
    """
    An offer app users may see: active, already started (not scheduled for a
    later date), not flagged, and from an active account whose business is
    neither suspended nor deactivated. The SQL version of this rule is in the
    get_near_by_advertisements / liked-offers / offer-count querysets.
    """
    if ad is None or ad.advertisement_status != "active":
        return False
    if not offer_has_started(ad):
        return False
    user = ad.user
    if user is None or not user.is_active:
        return False
    bp = getattr(user, "business_profile", None)
    if bp is None or bp.is_suspended or bp.is_deactivated:
        return False
    return not ad.is_flagged


def visible_channel_ads(channel):
    """
    The channel's visible offers. Reads advertisement_assignments.all(), so a
    prefetch is used when present.
    """
    return [
        a.advertisement for a in channel.advertisement_assignments.all()
        if is_visible_offer(a.advertisement)
    ]


def ad_within_radius(ad, latitude, longitude, radius_in_km):
    """
    Whether the offer's business is within the radius. An offer whose business
    has no map position is kept, the same way the Channel Detail screen keeps it.
    """
    bp = ad.user.business_profile
    if bp.latitude is None or bp.longitude is None:
        return True
    return geodesic((latitude, longitude), (bp.latitude, bp.longitude)).km <= radius_in_km


def shown_channel_ads(channel):
    """
    The offers a channel card counts. getNearbyChannels stores the offers inside
    the searched radius on the channel (_ads_in_radius); anywhere else (e.g.
    liked channels) it is all visible offers. (Strawberry resolves these fields
    with the model instance as self, so this lives here, not on the type.)
    """
    ads = getattr(channel, "_ads_in_radius", None)
    return visible_channel_ads(channel) if ads is None else ads
