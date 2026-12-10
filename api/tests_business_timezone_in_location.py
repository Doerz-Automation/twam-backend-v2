"""The app works out Open / Closing soon / Closed in the business's own time
zone, so every query that returns a business must return that zone."""
import json
from datetime import date
from decimal import Decimal

from django.test import Client, TestCase, override_settings

from api.models import (
    Advertisement, BusinessProfile, ClientProfile, LikedBusinessProfile, User,
)
from api.utils import API_SECRET_KEY, generate_jwt_token

PROFILE = """query($id: Int!) { getBusinessProfileById(businessId: $id) { location { timezoneId } } }"""
NEARBY = """query { getNearbyBusinesses(latitude: 49.28, longitude: -123.12, radiusInKm: 5) {
  businessName location { timezoneId } } }"""
LIKED = """query { getLikedBusinessProfiles { businessName location { timezoneId } } }"""


@override_settings(ALLOWED_HOSTS=["*"], API_SECRET_KEY=API_SECRET_KEY)
class BusinessTimezoneTests(TestCase):

    def setUp(self):
        self.viewer = User.objects.create_user(email="viewer@example.com", password="password")
        self.viewer.role = "user"
        self.viewer.is_active = True
        self.viewer.save()
        owner = User.objects.create_user(email="owner@example.com", password="password")
        owner.role = "business"
        owner.is_active = True
        owner.save()
        self.profile = BusinessProfile.objects.create(
            user=owner, business_name="Vancouver Cafe", latitude=49.28, longitude=-123.12,
            payment_methods=[], timezone_id="America/Vancouver")
        Advertisement.objects.create(
            user=owner, advertisment_name="Offer", start_date=date(2026, 1, 1),
            advertisment_cost=Decimal("0.00"), advertisement_status="active")

    def gql(self, query, variables=None):
        token = generate_jwt_token(self.viewer)["access"]
        result = Client().post(
            "/graphql", data=json.dumps({"query": query, "variables": variables or {}}),
            content_type="application/json",
            HTTP_X_API_SECRET=API_SECRET_KEY, HTTP_AUTHORIZATION=f"Bearer {token}",
        ).json()
        self.assertNotIn("errors", result, result)
        return result["data"]

    def test_profile_by_id_returns_the_businesss_zone(self):
        data = self.gql(PROFILE, {"id": self.profile.id})
        self.assertEqual(data["getBusinessProfileById"]["location"]["timezoneId"], "America/Vancouver")

    def test_nearby_businesses_return_the_zone(self):
        rows = self.gql(NEARBY)["getNearbyBusinesses"]
        self.assertEqual(rows[0]["location"]["timezoneId"], "America/Vancouver")

    def test_saved_businesses_return_the_zone(self):
        client_profile = ClientProfile.objects.create(user=self.viewer)
        LikedBusinessProfile.objects.create(
            profile=client_profile, business_profile=self.profile)
        rows = self.gql(LIKED)["getLikedBusinessProfiles"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["location"]["timezoneId"], "America/Vancouver")
