"""The Explore Businesses list returns what the business card shows: the
number of active offers and the extra cover photos."""
import json
from datetime import date
from decimal import Decimal

from django.test import Client, TestCase, override_settings

from api.models import Advertisement, AdvertisementFlag, BusinessProfile, User
from api.utils import API_SECRET_KEY, generate_jwt_token

NEARBY = """
query { getNearbyBusinesses(latitude: 43.55, longitude: -79.58, radiusInKm: 5) {
  businessName coverImage extraCoverImages offerCount
} }
"""


@override_settings(ALLOWED_HOSTS=["*"], API_SECRET_KEY=API_SECRET_KEY)
class NearbyBusinessCardTests(TestCase):

    def setUp(self):
        self.viewer = User.objects.create_user(email="viewer@example.com", password="password")
        self.viewer.role = "user"
        self.viewer.is_active = True
        self.viewer.save()

    def business(self, email, name, **profile):
        user = User.objects.create_user(email=email, password="password")
        user.role = "business"
        user.is_active = True
        user.save()
        BusinessProfile.objects.create(
            user=user, business_name=name, latitude=43.55, longitude=-79.58,
            payment_methods=[], **profile)
        return user

    def ad(self, user, status="active"):
        return Advertisement.objects.create(
            user=user, advertisment_name="Offer", start_date=date(2026, 1, 1),
            advertisment_cost=Decimal("0.00"), advertisement_status=status)

    def fetch(self):
        token = generate_jwt_token(self.viewer)["access"]
        result = Client().post(
            "/graphql", data=json.dumps({"query": NEARBY}),
            content_type="application/json",
            HTTP_X_API_SECRET=API_SECRET_KEY, HTTP_AUTHORIZATION=f"Bearer {token}",
        ).json()
        self.assertNotIn("errors", result, result)
        return {b["businessName"]: b for b in result["data"]["getNearbyBusinesses"]}

    def test_offer_count_counts_only_active_unflagged_offers(self):
        shop = self.business("shop@example.com", "Shop")
        self.ad(shop)
        self.ad(shop)
        self.ad(shop, status="paused")
        flagged = self.ad(shop)
        AdvertisementFlag.objects.create(advertisement=flagged, resolved=False)
        resolved = self.ad(shop)
        AdvertisementFlag.objects.create(advertisement=resolved, resolved=True)
        self.business("empty@example.com", "Empty")

        rows = self.fetch()
        self.assertEqual(rows["Shop"]["offerCount"], 3)  # 2 active + 1 with a resolved flag
        self.assertEqual(rows["Empty"]["offerCount"], 0)

    def test_extra_cover_photos_are_returned(self):
        self.business("gallery@example.com", "Gallery",
                      cover_image="https://x.example.com/1.jpg",
                      extra_cover_images=["https://x.example.com/2.jpg"])
        self.business("bare@example.com", "Bare")
        rows = self.fetch()
        self.assertEqual(rows["Gallery"]["extraCoverImages"], ["https://x.example.com/2.jpg"])
        self.assertEqual(rows["Bare"]["extraCoverImages"], [])


SAVED = """
query { getLikedBusinessProfiles {
  businessName extraCoverImages offerCount listings { listingName listingStatus }
} }
"""


@override_settings(ALLOWED_HOSTS=["*"], API_SECRET_KEY=API_SECRET_KEY)
class SavedBusinessCardTests(NearbyBusinessCardTests):
    """My TWAM > Businesses shows the same card, so it gets the same details."""

    def setUp(self):
        super().setUp()
        from api.models import ClientProfile
        self.client_profile = ClientProfile.objects.create(user=self.viewer)

    def save(self, user):
        from api.models import LikedBusinessProfile
        LikedBusinessProfile.objects.create(
            profile=self.client_profile, business_profile=user.business_profile)

    def fetch_saved(self):
        token = generate_jwt_token(self.viewer)["access"]
        result = Client().post(
            "/graphql", data=json.dumps({"query": SAVED}),
            content_type="application/json",
            HTTP_X_API_SECRET=API_SECRET_KEY, HTTP_AUTHORIZATION=f"Bearer {token}",
        ).json()
        self.assertNotIn("errors", result, result)
        return {b["businessName"]: b for b in result["data"]["getLikedBusinessProfiles"]}

    def test_saved_business_has_offer_count_free_daily_ad_and_extra_photos(self):
        from api.models import Listings
        shop = self.business("saved@example.com", "Saved Shop",
                             extra_cover_images=["https://x.example.com/2.jpg"])
        self.ad(shop)
        self.ad(shop)
        self.ad(shop, status="paused")
        Listings.objects.create(user=shop, listing_name="Daily deal", listing_status="active")
        Listings.objects.create(user=shop, listing_name="Old deal", listing_status="paused")
        plain = self.business("plain@example.com", "Plain Shop")
        other = self.business("other@example.com", "Not Saved")
        self.save(shop)
        self.save(plain)

        rows = self.fetch_saved()
        self.assertEqual(set(rows), {"Saved Shop", "Plain Shop"})
        self.assertEqual(rows["Saved Shop"]["offerCount"], 2)
        self.assertEqual(rows["Saved Shop"]["extraCoverImages"], ["https://x.example.com/2.jpg"])
        self.assertEqual([l["listingName"] for l in rows["Saved Shop"]["listings"]], ["Daily deal"])
        self.assertEqual(rows["Plain Shop"]["offerCount"], 0)
        self.assertEqual(rows["Plain Shop"]["listings"], [])
