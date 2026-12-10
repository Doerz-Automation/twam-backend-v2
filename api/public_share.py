"""Public, shareable views of offers, businesses and channels.

These power the public web pages that a shared TWAM link opens
(``/offers/<slug>-<id>``, ``/businesses/<slug>-<id>``, ``/channels/<slug>-<id>``).
They need no login, so they return only what is meant to be seen by anyone, and
only for content that is live: an approved, active, unsuspended business; an
offer that is active, unflagged and currently running; a channel that is active.
Anything else comes back as ``None`` (the web page then shows "not available").
"""
from typing import List, Optional

import strawberry
from django.conf import settings
from django.db.models import Q
from django.utils import timezone
from django.utils.text import slugify
from strawberry.types import Info

from api.decorators import require_api_secret
from api.models import (
    Advertisement, AdvertisementChannel, AdvertisementChannelAssignment,
    BusinessProfile, Listings,
)

MAX_SLUG_LENGTH = 60
PUBLIC_LIST_LIMIT = 30


# ---------------------------------------------------------------- links

def make_slug(name: Optional[str]) -> str:
    """'Maple Leaf Café – 20% OFF!' -> 'maple-leaf-cafe-20-off' (accents removed)."""
    slug = slugify(name or "")[:MAX_SLUG_LENGTH].strip("-")
    return slug


def share_path(kind: str, pk: int, name: Optional[str]) -> str:
    """The public path for one item: '/offers/maple-leaf-cafe-20-off-123'.
    The number at the end is what is looked up; the slug is only for looks."""
    slug = make_slug(name)
    return f"/{kind}/{slug}-{pk}" if slug else f"/{kind}/{pk}"


def share_url(kind: str, pk: int, name: Optional[str]) -> str:
    base = (getattr(settings, "PUBLIC_WEB_URL", "") or "").rstrip("/")
    return f"{base}{share_path(kind, pk, name)}"


# ----------------------------------------------------------- visibility

def _business_visible(profile: BusinessProfile) -> bool:
    user = profile.user
    return bool(
        user.is_active
        and user.is_admin_approved
        and not profile.is_suspended
        and not profile.is_deactivated
    )


def _live_ads(user):
    """A business's offers that are running today: active, not flagged, not ended."""
    now = timezone.now()
    today = timezone.localdate()
    ads = (
        Advertisement.objects.filter(user=user, advertisement_status="active", start_date__lte=today)
        .filter(Q(expiry_at__isnull=True) | Q(expiry_at__gt=now))
        .filter(Q(end_date__isnull=True) | Q(end_date__gte=today))
        .prefetch_related("flags", "channel_assignments__advertisement_channel")
        .order_by("-id")
    )
    return [ad for ad in ads if not ad.is_flagged]


def _channel_live(channel: AdvertisementChannel) -> bool:
    now = timezone.now()
    return (
        channel.status == "active"
        and channel.start_date <= timezone.localdate()
        and (channel.expiry_at is None or channel.expiry_at > now)
    )


# ---------------------------------------------------------------- types

@strawberry.type
class PublicHours:
    day: str  # 'mon' .. 'sun'
    opening_time: Optional[str]
    closing_time: Optional[str]
    is_closed: bool
    is_24hours: bool
    is_overnight: bool


@strawberry.type
class PublicOffer:
    id: int
    slug: str
    share_url: str
    title: str
    description: Optional[str]
    images: List[str]
    start_date: str
    end_date: Optional[str]
    business_id: int
    business_name: str
    business_logo_url: Optional[str]
    business_share_url: str
    channel_names: List[str]


@strawberry.type
class PublicFreeDailyAd:
    id: int
    title: str
    description: Optional[str]
    images: List[str]


@strawberry.type
class PublicBusiness:
    id: int
    slug: str
    share_url: str
    name: str
    description: Optional[str]
    category: Optional[str]
    subcategories: List[str]
    logo_url: Optional[str]
    cover_image: Optional[str]
    extra_cover_images: List[str]
    address: str
    city: str
    state: str
    phone: Optional[str]
    website: Optional[str]
    timezone_id: str
    hours: List[PublicHours]
    offers: List[PublicOffer]
    free_daily_ad: Optional[PublicFreeDailyAd]


@strawberry.type
class PublicChannel:
    id: int
    slug: str
    share_url: str
    name: str
    image: Optional[str]
    city: Optional[str]
    province: Optional[str]
    locality: Optional[str]
    categories: List[str]
    start_date: str
    end_date: Optional[str]
    business_count: int
    offers: List[PublicOffer]


# ------------------------------------------------------------ builders

def _offer(ad: Advertisement, profile: BusinessProfile) -> PublicOffer:
    return PublicOffer(
        id=ad.id,
        slug=make_slug(ad.advertisment_name),
        share_url=share_url("offers", ad.id, ad.advertisment_name),
        title=ad.advertisment_name,
        description=ad.advertisment_description or None,
        images=[u for u in (ad.advertisement_image or []) if u],
        start_date=ad.start_date.isoformat(),
        end_date=ad.end_date.isoformat() if ad.end_date else None,
        business_id=profile.id,
        business_name=profile.business_name,
        business_logo_url=profile.logo_url or None,
        business_share_url=share_url("businesses", profile.id, profile.business_name),
        channel_names=sorted({
            a.advertisement_channel.channel_name for a in ad.channel_assignments.all()
        }),
    )


_DAY = {"monday": "mon", "tuesday": "tue", "wednesday": "wed", "thursday": "thu",
        "friday": "fri", "saturday": "sat", "sunday": "sun"}


def _hours(profile: BusinessProfile) -> List[PublicHours]:
    rows = []
    for h in profile.business_hours.all():
        rows.append(PublicHours(
            day=_DAY.get(h.day, h.day[:3]),
            opening_time=h.opening_time.strftime("%H:%M") if h.opening_time else None,
            closing_time=h.closing_time.strftime("%H:%M") if h.closing_time else None,
            is_closed=bool(h.is_closed),
            is_24hours=bool(getattr(h, "is_24hours", False)),
            is_overnight=bool(getattr(h, "is_overnight", False)),
        ))
    return rows


def load_offer(id: int) -> Optional[PublicOffer]:
    ad = (
        Advertisement.objects.select_related("user__business_profile")
        .prefetch_related("flags", "channel_assignments__advertisement_channel")
        .filter(id=id).first()
    )
    if ad is None or not hasattr(ad.user, "business_profile"):
        return None
    profile = ad.user.business_profile
    if not _business_visible(profile):
        return None
    if ad.id not in {a.id for a in _live_ads(ad.user)}:
        return None
    return _offer(ad, profile)


def load_business(id: int) -> Optional[PublicBusiness]:
    profile = (
        BusinessProfile.objects.select_related("user", "category")
        .prefetch_related("business_hours").filter(id=id).first()
    )
    if profile is None or not _business_visible(profile):
        return None
    listing = (
        Listings.objects.filter(user=profile.user, listing_status="active")
        .order_by("-id").first()
    )
    if listing is not None and listing.is_flagged:
        listing = None
    return PublicBusiness(
        id=profile.id,
        slug=make_slug(profile.business_name),
        share_url=share_url("businesses", profile.id, profile.business_name),
        name=profile.business_name,
        description=profile.description or None,
        category=profile.category.name if profile.category else None,
        subcategories=list(getattr(profile, "subcategories", None) or []),
        logo_url=profile.logo_url or None,
        cover_image=profile.cover_image or None,
        extra_cover_images=[u for u in (profile.extra_cover_images or []) if u],
        address=profile.address or "",
        city=profile.city,
        state=profile.state,
        phone=profile.phone or None,
        website=profile.website or None,
        timezone_id=profile.timezone_id,
        hours=_hours(profile),
        offers=[_offer(ad, profile) for ad in _live_ads(profile.user)[:PUBLIC_LIST_LIMIT]],
        free_daily_ad=(
            PublicFreeDailyAd(
                id=listing.id, title=listing.listing_name,
                description=listing.listing_description or None,
                images=[u for u in (listing.listing_image or []) if u],
            ) if listing else None
        ),
    )


def load_channel(id: int) -> Optional[PublicChannel]:
    channel = AdvertisementChannel.objects.prefetch_related("business_categories").filter(id=id).first()
    if channel is None or not _channel_live(channel):
        return None
    assignments = (
        AdvertisementChannelAssignment.objects.filter(advertisement_channel=channel)
        .select_related("advertisement__user__business_profile").order_by("-advertisement_id")
    )
    offers, businesses = [], set()
    for a in assignments:
        ad = a.advertisement
        if not hasattr(ad.user, "business_profile"):
            continue
        profile = ad.user.business_profile
        if not _business_visible(profile) or ad.id not in {x.id for x in _live_ads(ad.user)}:
            continue
        businesses.add(profile.id)
        if len(offers) < PUBLIC_LIST_LIMIT:
            offers.append(_offer(ad, profile))
    return PublicChannel(
        id=channel.id,
        slug=make_slug(channel.channel_name),
        share_url=share_url("channels", channel.id, channel.channel_name),
        name=channel.channel_name,
        image=channel.channel_image or None,
        city=channel.city,
        province=channel.province,
        locality=channel.locality,
        categories=[c.name for c in channel.business_categories.all()],
        start_date=channel.start_date.isoformat(),
        end_date=channel.end_date.isoformat() if channel.end_date else None,
        business_count=len(businesses),
        offers=offers,
    )


@strawberry.type
class ShareLink:
    kind: str  # 'offers' | 'businesses' | 'channels'
    url: str
    title: str
    description: Optional[str]


# --------------------------------------------------------------- query

@strawberry.type
class PublicShareQuery:

    @strawberry.field
    @require_api_secret
    def public_offer(self, info: Info, id: int) -> Optional[PublicOffer]:
        return load_offer(id)

    @strawberry.field
    @require_api_secret
    def public_business(self, info: Info, id: int) -> Optional[PublicBusiness]:
        return load_business(id)

    @strawberry.field
    @require_api_secret
    def public_channel(self, info: Info, id: int) -> Optional[PublicChannel]:
        return load_channel(id)

    @strawberry.field
    @require_api_secret
    def share_link(self, info: Info, kind: str, id: int) -> Optional[ShareLink]:
        """The public link (and the title / short text) to share for one item.
        ``None`` when it can't be shared: unknown, ended, hidden or restricted."""
        if kind == "offers":
            item = load_offer(id)
            return item and ShareLink(
                kind=kind, url=item.share_url, description=item.description,
                title=f"{item.title} · {item.business_name}")
        if kind == "businesses":
            item = load_business(id)
            return item and ShareLink(
                kind=kind, url=item.share_url, title=item.name,
                description=item.description or item.category)
        if kind == "channels":
            item = load_channel(id)
            return item and ShareLink(
                kind=kind, url=item.share_url, title=item.name,
                description=f"Channel{' · ' + item.province if item.province else ''}")
        return None
