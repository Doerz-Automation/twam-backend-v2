"""The business profile's ads say which Ad Channels they run in, so the app can
show the latest ad under each channel name."""
import json
from datetime import date, timedelta
from decimal import Decimal

from django.test import Client, TestCase, override_settings

from api.models import (
    Advertisement, AdvertisementChannel, AdvertisementChannelAssignment,
    BusinessProfile, User,
)
from api.utils import API_SECRET_KEY, generate_jwt_token

QUERY = """
query($id: Int!) { getBusinessProfileById(businessId: $id) {
  advertisements { advertismentName channelNames }
} }
"""
TODAY = date.today()


@override_settings(ALLOWED_HOSTS=["*"], API_SECRET_KEY=API_SECRET_KEY)
class BusinessProfileChannelNamesTests(TestCase):

    def setUp(self):
        self.viewer = User.objects.create_user(email="viewer@example.com", password="password")
        self.viewer.role = "user"
        self.viewer.is_active = True
        self.viewer.save()
        owner = User.objects.create_user(email="owner@example.com", password="password")
        owner.role = "business"
        owner.is_active = True
        owner.save()
        self.owner = owner
        self.profile = BusinessProfile.objects.create(
            user=owner, business_name="Shop", latitude=1, longitude=1, payment_methods=[])

    def channel(self, name):
        return AdvertisementChannel.objects.create(
            channel_name=name, city="Toronto", province="Ontario", locality="x",
            latitude=1, longitude=1, price_per_day=10,
            start_date=TODAY - timedelta(days=3), status="active")

    def ad(self, name, *channels):
        ad = Advertisement.objects.create(
            user=self.owner, advertisment_name=name, start_date=TODAY,
            advertisment_cost=Decimal("0.00"), advertisement_status="active")
        for channel in channels:
            AdvertisementChannelAssignment.objects.create(
                advertisement=ad, advertisement_channel=channel)
        return ad

    def fetch(self):
        token = generate_jwt_token(self.viewer)["access"]
        result = Client().post(
            "/graphql", data=json.dumps({"query": QUERY, "variables": {"id": self.profile.id}}),
            content_type="application/json",
            HTTP_X_API_SECRET=API_SECRET_KEY, HTTP_AUTHORIZATION=f"Bearer {token}",
        ).json()
        self.assertNotIn("errors", result, result)
        return {a["advertismentName"]: a["channelNames"]
                for a in result["data"]["getBusinessProfileById"]["advertisements"]}

    def test_each_ad_lists_the_channels_it_runs_in(self):
        food, deals = self.channel("Food Deals"), self.channel("Weekend Deals")
        self.ad("Pizza", food)
        self.ad("Combo", food, deals)
        rows = self.fetch()
        self.assertEqual(rows["Pizza"], ["Food Deals"])
        self.assertEqual(rows["Combo"], ["Food Deals", "Weekend Deals"])

    def test_ad_without_a_channel_has_an_empty_list(self):
        self.ad("Loose")
        self.assertEqual(self.fetch()["Loose"], [])
