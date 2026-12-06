"""A business can browse channels only once an admin has approved it."""
import json
from datetime import date, timedelta

from django.test import Client, TestCase, override_settings

from api.channel_access import CHANNELS_LOCKED_MESSAGE
from api.models import AdvertisementChannel, BusinessProfile, User
from api.utils import API_SECRET_KEY, generate_jwt_token

TODAY = date.today()
QUERIES = {
    "the channel list": ('query { getAdvertisementChannels(status: "active") { id } }', {}),
    "one channel": ("query($i: Int!) { getAdvertisementChannel(id: $i) { id } }", "ID"),
    "a channel with its ads": ("query($i: Int!) { getChannelWithAdvertisements(channelId: $i) { id } }", "ID"),
    "a channel (app view)": ("query($i: ID!) { getChannelById(channelId: $i) { id } }", "ID_STR"),
    "channels near me": ("query { getNearbyChannels(latitude: 43.6, longitude: -79.3, radiusInKm: 50) { id } }", {}),
}


@override_settings(ALLOWED_HOSTS=["*"], API_SECRET_KEY=API_SECRET_KEY)
class ChannelsNeedApprovalTests(TestCase):

    def person(self, email, role, approved):
        user = User.objects.create_user(email=email, password="password")
        user.role, user.is_active, user.is_verified, user.is_admin_approved = role, True, True, approved
        user.save()
        if role == "business":
            BusinessProfile.objects.create(user=user, business_name=email, state="Ontario", payment_methods=[])
        return user

    def setUp(self):
        self.channel = AdvertisementChannel.objects.create(
            channel_name="Eat Organics", city="Toronto", province="Ontario", locality="x", latitude=43.6,
            longitude=-79.3, price_per_day=10, start_date=TODAY - timedelta(days=3), status="active")

    def run_query(self, user, name):
        query, variables = QUERIES[name]
        if variables == "ID":
            variables = {"i": self.channel.id}
        elif variables == "ID_STR":
            variables = {"i": str(self.channel.id)}
        token = generate_jwt_token(user)["access"]
        return Client().post(
            "/graphql", data=json.dumps({"query": query, "variables": variables}),
            content_type="application/json",
            HTTP_X_API_SECRET=API_SECRET_KEY, HTTP_AUTHORIZATION=f"Bearer {token}").json()

    def test_a_business_waiting_for_approval_cannot_browse_any_channel_view(self):
        for approved in (False, None):  # waiting, or sent back for review
            user = self.person(f"waiting{approved}@example.com", "business", approved)
            for name in QUERIES:
                result = self.run_query(user, name)
                self.assertIn(CHANNELS_LOCKED_MESSAGE, json.dumps(result.get("errors")),
                              f"{name} (approved={approved}): {result}")

    def test_an_approved_business_can_browse(self):
        user = self.person("approved@example.com", "business", True)
        for name in ("the channel list", "one channel", "a channel with its ads"):
            result = self.run_query(user, name)
            self.assertNotIn("errors", result, f"{name}: {result}")
        listed = self.run_query(user, "the channel list")["data"]["getAdvertisementChannels"]
        self.assertEqual([c["id"] for c in listed], [str(self.channel.id)])

    def test_admins_are_not_affected(self):
        admin = self.person("admin@example.com", "admin", None)
        for name in ("the channel list", "one channel", "a channel with its ads"):
            result = self.run_query(admin, name)
            self.assertNotIn("errors", result, f"{name}: {result}")

    def test_app_users_are_not_affected(self):
        consumer = self.person("consumer@example.com", "user", True)
        for name in ("a channel (app view)", "channels near me"):
            result = self.run_query(consumer, name)
            self.assertNotIn(CHANNELS_LOCKED_MESSAGE, json.dumps(result.get("errors")), f"{name}: {result}")

    def test_a_business_is_unlocked_the_moment_it_is_approved(self):
        user = self.person("later@example.com", "business", False)
        self.assertIn("errors", self.run_query(user, "the channel list"))
        user.is_admin_approved = True
        user.save()
        self.assertNotIn("errors", self.run_query(user, "the channel list"))
