"""The All Channels card and the Channel Detail screen count the same offers:
active, not flagged, and from an active, non-suspended, non-deactivated business
(api/channel_offers.py). The card counts the offers inside the searched radius."""
import json
from datetime import date, timedelta
from decimal import Decimal

from django.test import Client, TestCase, override_settings

from api.models import (
    Advertisement, AdvertisementChannel, AdvertisementChannelAssignment,
    AdvertisementFlag, BusinessProfile, User,
)
from api.utils import API_SECRET_KEY, generate_jwt_token

TODAY = date.today()
HERE = (43.6500, -79.3800)  # downtown Toronto
NEARBY_QUERY = """
query($lat: Float!, $lng: Float!, $r: Float!) {
  getNearbyChannels(latitude: $lat, longitude: $lng, radiusInKm: $r) {
    id advertisements { id } businessProfiles { businessName }
  }
}
"""
DETAIL_QUERY = """
query($id: ID!) { getChannelById(channelId: $id) {
  advertisements { id businessProfile { latitude longitude } }
} }
"""


BUSINESS_QUERY = """
query($id: Int!) { getBusinessProfileById(businessId: $id) {
  advertisements { advertismentName }
} }
"""
NEARBY_OFFERS_QUERY = """
query($lat: Float!, $lng: Float!) {
  getNearByAdvertisements(latitude: $lat, longitude: $lng, radiusInKm: 5) { advertismentName }
}
"""


@override_settings(ALLOWED_HOSTS=["*"], API_SECRET_KEY=API_SECRET_KEY)
class ChannelOfferCountTests(TestCase):

    def setUp(self):
        self.viewer = User.objects.create_user(email="viewer@example.com", password="password")
        self.viewer.role = "user"
        self.viewer.is_active = True
        self.viewer.save()
        self.channel = AdvertisementChannel.objects.create(
            channel_name="Food Deals", city="Toronto", province="Ontario", locality="x",
            latitude=HERE[0], longitude=HERE[1], price_per_day=10,
            start_date=TODAY - timedelta(days=3), status="active")

    def business(self, name, lat=HERE[0], lng=HERE[1], **profile):
        user = User.objects.create_user(email=f"{name}@example.com", password="password")
        user.role = "business"
        user.is_active = True
        user.save()
        BusinessProfile.objects.create(
            user=user, business_name=name, latitude=lat, longitude=lng,
            payment_methods=[], **profile)
        return user

    def offer(self, owner, name, status="active", start=TODAY):
        ad = Advertisement.objects.create(
            user=owner, advertisment_name=name, start_date=start,
            advertisment_cost=Decimal("0.00"), advertisement_status=status)
        AdvertisementChannelAssignment.objects.create(
            advertisement=ad, advertisement_channel=self.channel)
        return ad

    def post(self, query, variables):
        token = generate_jwt_token(self.viewer)["access"]
        result = Client().post(
            "/graphql", data=json.dumps({"query": query, "variables": variables}),
            content_type="application/json",
            HTTP_X_API_SECRET=API_SECRET_KEY, HTTP_AUTHORIZATION=f"Bearer {token}",
        ).json()
        self.assertNotIn("errors", result, result)
        return result["data"]

    def card(self, radius_km=3):
        rows = self.post(NEARBY_QUERY, {"lat": HERE[0], "lng": HERE[1], "r": radius_km})
        return next(c for c in rows["getNearbyChannels"] if c["id"] == str(self.channel.id))

    def detail_ids(self):
        rows = self.post(DETAIL_QUERY, {"id": str(self.channel.id)})
        return {str(a["id"]) for a in rows["getChannelById"]["advertisements"]}

    def test_hidden_offers_are_counted_on_neither_screen(self):
        good = self.offer(self.business("Good"), "Pizza")
        self.offer(self.business("Paused"), "Old", status="phaseout")
        self.offer(self.business("Banned", is_suspended=True), "Suspended")
        self.offer(self.business("Closed", is_deactivated=True), "Deactivated")
        flagged = self.offer(self.business("Flagged"), "Flagged")
        AdvertisementFlag.objects.create(advertisement=flagged, title="x")
        gone = self.business("Gone")
        gone.is_active = False
        gone.save()
        self.offer(gone, "Inactive account")
        # scheduled for a later date: billing has not started, so not shown yet
        self.offer(self.business("Later"), "Starts soon", start=TODAY + timedelta(days=2))

        card = self.card()
        self.assertEqual({str(a["id"]) for a in card["advertisements"]}, {str(good.id)})
        self.assertEqual([b["businessName"] for b in card["businessProfiles"]], ["Good"])
        self.assertEqual(self.detail_ids(), {str(good.id)})

    def test_card_counts_offers_inside_the_radius_like_the_detail_screen(self):
        near = self.offer(self.business("Near"), "Near offer")
        # about 20 km away: outside 3 km, inside 50 km
        far = self.offer(self.business("Far", lat=43.8300, lng=-79.3800), "Far offer")

        self.assertEqual({str(a["id"]) for a in self.card(3)["advertisements"]}, {str(near.id)})
        self.assertEqual(
            {str(a["id"]) for a in self.card(50)["advertisements"]}, {str(near.id), str(far.id)})
        # the detail screen gets every visible offer and filters by the same radius
        self.assertEqual(self.detail_ids(), {str(near.id), str(far.id)})

    # An offer scheduled for a later date is hidden everywhere in the app until
    # its start date (client: billing follows the schedule).
    def test_business_page_hides_offers_scheduled_for_later(self):
        owner = self.business("Grocer")
        self.offer(owner, "Running now")
        self.offer(owner, "Starts in two days", start=TODAY + timedelta(days=2))
        rows = self.post(BUSINESS_QUERY, {"id": owner.business_profile.id})
        names = [a["advertismentName"] for a in rows["getBusinessProfileById"]["advertisements"]]
        self.assertEqual(names, ["Running now"])

    def test_offers_list_hides_offers_scheduled_for_later(self):
        owner = self.business("Grocer")
        self.offer(owner, "Running now")
        self.offer(owner, "Starts in two days", start=TODAY + timedelta(days=2))
        rows = self.post(NEARBY_OFFERS_QUERY, {"lat": HERE[0], "lng": HERE[1]})
        names = [a["advertismentName"] for a in rows["getNearByAdvertisements"]]
        self.assertEqual(names, ["Running now"])
