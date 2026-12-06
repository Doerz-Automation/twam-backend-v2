"""Which channels a business may see and advertise in.

A channel with a province is open only to businesses in that province. A channel
with no province (None or "") is open to everyone. This is the one place that rule
lives: the channel list, the single-channel view and ad create/edit all use it.
(City is deliberately not part of the rule yet; that needs a product decision.)
"""
from django.db.models import Q
from graphql import GraphQLError


CHANNELS_LOCKED_MESSAGE = (
    "Channels are available once your business account has been approved by an admin."
)


def assert_business_may_browse_channels(user):
    """A business sees channels only after an admin has approved it. Admins and
    app users are not affected. Raises the same refusal wherever channels are read."""
    if getattr(user, "role", None) == "business" and not getattr(user, "is_admin_approved", None):
        raise GraphQLError(CHANNELS_LOCKED_MESSAGE)


def channel_is_global(channel) -> bool:
    return not channel.province


def channel_open_to_state(channel, business_state) -> bool:
    """True if a business in `business_state` may use this channel."""
    if channel_is_global(channel):
        return True
    return channel.province.lower() == (business_state or "").lower()


def channels_visible_to_state_q(business_state) -> Q:
    """Queryset filter for the channels open to a business in `business_state`.
    Same rule as channel_open_to_state, for use in a .filter()."""
    return Q(province__isnull=True) | Q(province="") | Q(province__iexact=business_state)


def assert_channels_open_to_business(channels, business_profile, *, existing=False):
    """Refuse the request if any channel is closed to the business's province.

    `existing` is True when the channels are the ones an ad already has (an edit
    that does not change its channels), which gets a message about the ad itself.
    """
    state = getattr(business_profile, "state", None) or ""
    for channel in channels:
        if channel_open_to_state(channel, state):
            continue
        where = f"your business is in {state}" if state else "your business has no province set"
        if existing:
            raise GraphQLError(
                f'This advertisement is in the channel "{channel.channel_name}", which is only '
                f"available to businesses in {channel.province}, and {where}. "
                f"Choose a channel that is available in your province to continue."
            )
        raise GraphQLError(
            f'The channel "{channel.channel_name}" is not available in your province. '
            f"It is only open to businesses in {channel.province}, and {where}."
        )
