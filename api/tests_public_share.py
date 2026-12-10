"""Public share pages: what anyone can see without logging in, and only for live content."""
import json
from datetime import date, timedelta
from decimal import Decimal

from django.test import Client, SimpleTestCase, TestCase, override_settings

from api.models import (
    Advertisement, AdvertisementChannel, AdvertisementChannelAssignment,
    AdvertisementFlag, BusinessProfile, Listings, User,
)
from api.public_share import make_slug, share_path, share_url
from api.utils import API_SECRET_KEY

TODAY = date.today()
BASE = "https://web.example.com"

OFFER = """query($id: Int!) { publicOffer(id: $id) {
  id slug shareUrl title description images startDate endDate businessId businessName
  businessShareUrl channelNames } }"""
BUSINESS = """query($id: Int!) { publicBusiness(id: $id) {
  id slug shareUrl name description category city state phone website hours { day isClosed }
  offers { id title } freeDailyAd { title } } }"""
CHANNEL = """query($id: Int!) { publicChannel(id: $id) {
  id slug shareUrl name image city province businessCount offers { id title businessName } } }"""


class SlugTests(SimpleTestCase):

    @override_settings(PUBLIC_WEB_URL=BASE + "/")
    def test_links_use_the_web_domain_and_end_with_the_id(self):
        self.assertEqual(share_path("offers", 123, "20% OFF Coffee & Pastries"), "/offers/20-off-coffee-pastries-123")
        self.assertEqual(share_url("businesses", 4, "Maple Leaf Café"), BASE + "/businesses/maple-leaf-cafe-4")
        self.assertEqual(share_url("channels", 9, "Student Discounts"), BASE + "/channels/student-discounts-9")

    def test_accents_symbols_and_empty_names(self):
        self.assertEqual(make_slug("Crème Brûlée Spécial"), "creme-brulee-special")
        self.assertEqual(share_path("offers", 7, "!!!"), "/offers/7")      # nothing usable -> plain id
        self.assertEqual(share_path("offers", 7, ""), "/offers/7")
        self.assertLessEqual(len(make_slug("a" * 300)), 60)


@override_settings(ALLOWED_HOSTS=["*"], API_SECRET_KEY=API_SECRET_KEY, PUBLIC_WEB_URL=BASE)
class PublicShareTests(TestCase):

    def business(self, email="owner@example.com", name="Maple Leaf Café", **user_flags):
        user = User.objects.create_user(email=email, password="password")
        user.role = "business"
        user.is_active = user_flags.get("is_active", True)
        user.is_admin_approved = user_flags.get("approved", True)
        user.save()
        profile = BusinessProfile.objects.create(
            user=user, business_name=name, description="A local café", city="Ottawa", state="Ontario",
            phone="555-0100", payment_methods=[], latitude=1, longitude=1,
            is_suspended=user_flags.get("suspended", False))
        return user, profile

    def ad(self, user, name="20% OFF Coffee", **kw):
        values = dict(user=user, advertisment_name=name, advertisment_description="Enjoy 20% off",
                      advertisement_image=["https://img.example.com/a.jpg"],
                      start_date=TODAY - timedelta(days=1), end_date=TODAY + timedelta(days=5),
                      advertisment_cost=Decimal("0.00"), advertisement_status="active")
        values.update(kw)
        return Advertisement.objects.create(**values)

    def channel(self, name="Student Discounts", **kw):
        values = dict(channel_name=name, city="Calgary", province="Alberta", locality="x",
                      latitude=1, longitude=1, price_per_day=10,
                      start_date=TODAY - timedelta(days=3), status="active")
        values.update(kw)
        return AdvertisementChannel.objects.create(**values)

    def gql(self, query, id, secret=API_SECRET_KEY):
        # note: no login token is sent
        response = Client().post(
            "/graphql", data=json.dumps({"query": query, "variables": {"id": id}}),
            content_type="application/json", HTTP_X_API_SECRET=secret)
        return response

    def data(self, query, id, field):
        result = self.gql(query, id).json()
        self.assertNotIn("errors", result, result)
        return result["data"][field]

    # ----- offers
    def test_offer_is_public_without_login_and_has_the_share_url(self):
        user, profile = self.business()
        ad = self.ad(user)
        AdvertisementChannelAssignment.objects.create(advertisement=ad, advertisement_channel=self.channel())
        row = self.data(OFFER, ad.id, "publicOffer")
        self.assertEqual(row["title"], "20% OFF Coffee")
        self.assertEqual(row["businessName"], "Maple Leaf Café")
        self.assertEqual(row["channelNames"], ["Student Discounts"])
        self.assertEqual(row["shareUrl"], f"{BASE}/offers/20-off-coffee-{ad.id}")
        self.assertEqual(row["businessShareUrl"], f"{BASE}/businesses/maple-leaf-cafe-{profile.id}")

    def test_offer_that_is_not_live_is_not_public(self):
        user, _ = self.business()
        hidden = {
            "ended": self.ad(user, "Ended", end_date=TODAY - timedelta(days=1)),
            "scheduled": self.ad(user, "Scheduled", start_date=TODAY + timedelta(days=2)),
            "paused": self.ad(user, "Paused", advertisement_status="paused"),
            "flagged": self.ad(user, "Flagged"),
        }
        AdvertisementFlag.objects.create(advertisement=hidden["flagged"], resolved=False)
        for name, ad in hidden.items():
            self.assertIsNone(self.data(OFFER, ad.id, "publicOffer"), name)
        self.assertIsNone(self.data(OFFER, 999999, "publicOffer"))   # unknown id

    def test_offer_of_an_unapproved_or_suspended_business_is_not_public(self):
        for flags in ({"approved": False}, {"suspended": True}, {"is_active": False}):
            user, _ = self.business(email=f"o{len(flags)}{list(flags)[0]}@example.com", **flags)
            self.assertIsNone(self.data(OFFER, self.ad(user).id, "publicOffer"), flags)

    # ----- businesses
    def test_business_page_data_and_no_private_fields(self):
        user, profile = self.business()
        self.ad(user, "Live")
        self.ad(user, "Ended", end_date=TODAY - timedelta(days=2))
        Listings.objects.create(user=user, listing_name="Free coffee", listing_description="d")
        row = self.data(BUSINESS, profile.id, "publicBusiness")
        self.assertEqual(row["name"], "Maple Leaf Café")
        self.assertEqual([o["title"] for o in row["offers"]], ["Live"])
        self.assertEqual(row["freeDailyAd"]["title"], "Free coffee")
        # the schema has no way to ask for email, owner or billing details
        result = self.gql("query { publicBusiness(id: 1) { email } }", 1).json()
        self.assertIn("errors", result)

    def test_hidden_business_is_not_public(self):
        _, unapproved = self.business(approved=False)
        self.assertIsNone(self.data(BUSINESS, unapproved.id, "publicBusiness"))
        self.assertIsNone(self.data(BUSINESS, 424242, "publicBusiness"))

    # ----- channels
    def test_channel_page_lists_only_live_offers_of_visible_businesses(self):
        user, _ = self.business()
        other, _ = self.business(email="two@example.com", name="Hidden Shop", approved=False)
        channel = self.channel()
        live, ended, hidden = self.ad(user, "Live"), self.ad(user, "Ended", end_date=TODAY - timedelta(days=1)), self.ad(other, "Hidden")
        for ad in (live, ended, hidden):
            AdvertisementChannelAssignment.objects.create(advertisement=ad, advertisement_channel=channel)
        row = self.data(CHANNEL, channel.id, "publicChannel")
        self.assertEqual([o["title"] for o in row["offers"]], ["Live"])
        self.assertEqual(row["businessCount"], 1)
        self.assertEqual(row["province"], "Alberta")
        self.assertEqual(row["shareUrl"], f"{BASE}/channels/student-discounts-{channel.id}")

    def test_ended_channel_is_not_public(self):
        self.assertIsNone(self.data(CHANNEL, self.channel(status="ended").id, "publicChannel"))
        self.assertIsNone(self.data(CHANNEL, self.channel("Future", start_date=TODAY + timedelta(days=3)).id, "publicChannel"))

    # ----- access
    def test_missing_api_secret_is_refused(self):
        self.assertEqual(self.gql(OFFER, 1, secret="wrong").status_code, 403)


SHARE = """query($kind: String!, $id: Int!) { shareLink(kind: $kind, id: $id) { kind url title description } }"""


@override_settings(ALLOWED_HOSTS=["*"], API_SECRET_KEY=API_SECRET_KEY, PUBLIC_WEB_URL=BASE)
class ShareLinkTests(PublicShareTests):
    """The app asks the backend for the link, so it is built in one place."""

    def share(self, kind, id):
        response = Client().post(
            "/graphql", data=json.dumps({"query": SHARE, "variables": {"kind": kind, "id": id}}),
            content_type="application/json", HTTP_X_API_SECRET=API_SECRET_KEY).json()
        self.assertNotIn("errors", response, response)
        return response["data"]["shareLink"]

    def test_links_for_all_three_kinds(self):
        user, profile = self.business()
        ad = self.ad(user)
        channel = self.channel()
        AdvertisementChannelAssignment.objects.create(advertisement=ad, advertisement_channel=channel)
        self.assertEqual(self.share("offers", ad.id)["url"], f"{BASE}/offers/20-off-coffee-{ad.id}")
        self.assertEqual(self.share("businesses", profile.id)["url"], f"{BASE}/businesses/maple-leaf-cafe-{profile.id}")
        self.assertEqual(self.share("channels", channel.id)["url"], f"{BASE}/channels/student-discounts-{channel.id}")
        self.assertEqual(self.share("offers", ad.id)["title"], "20% OFF Coffee · Maple Leaf Café")

    def test_nothing_to_share_for_hidden_or_unknown_items(self):
        user, _ = self.business()
        ended = self.ad(user, end_date=TODAY - timedelta(days=1))
        self.assertIsNone(self.share("offers", ended.id))
        self.assertIsNone(self.share("offers", 999999))
        self.assertIsNone(self.share("galaxies", 1))
