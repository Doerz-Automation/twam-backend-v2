"""A past free daily ad can be reused any number of times. Only an active one
cannot be the source, and a business can only have one active free daily ad."""
import json

from django.test import Client, TestCase, override_settings

from api.models import BusinessProfile, Listings, User
from api.utils import API_SECRET_KEY, generate_jwt_token

CREATE_LISTING = "mutation($input: CreateListingInput!) { createListings(input: $input) { id message } }"
REUSABLE_ADS = "{ getReusableAdvertisements { id } }"


@override_settings(ALLOWED_HOSTS=["*"], API_SECRET_KEY=API_SECRET_KEY)
class UnlimitedReuseTests(TestCase):

    def setUp(self):
        self.business = User.objects.create_user(email="shop@example.com", password="pw-Secret-1")
        self.business.role, self.business.is_active, self.business.is_verified = "business", True, True
        self.business.is_admin_approved = True
        self.business.save()
        BusinessProfile.objects.create(user=self.business, business_name="Shop")
        self.source = Listings.objects.create(
            user=self.business, listing_name="Old deal", listing_status="phaseout")

    def call(self, query, variables=None):
        token = generate_jwt_token(self.business)["access"]
        return Client().post(
            "/graphql", data=json.dumps({"query": query, "variables": variables or {}}),
            content_type="application/json", HTTP_X_API_SECRET=API_SECRET_KEY,
            HTTP_AUTHORIZATION=f"Bearer {token}").json()

    def reuse(self, source=None):
        return self.call(CREATE_LISTING, {"input": {
            "listingName": "Reused deal", "reusedFromId": (source or self.source).id}})

    def phase_out_active(self):
        Listings.objects.filter(user=self.business, listing_status="active").update(listing_status="phaseout")

    def test_the_same_past_listing_can_be_reused_again_and_again(self):
        for _ in range(3):
            result = self.reuse()
            self.assertNotIn("errors", result, result)
            self.phase_out_active()  # the reused copy ends before the next reuse
        self.assertEqual(Listings.objects.filter(reused_from=self.source).count(), 3)

    def test_a_copy_can_itself_be_reused(self):
        first = self.reuse()["data"]["createListings"]["id"]
        self.phase_out_active()
        self.assertNotIn("errors", self.reuse(Listings.objects.get(id=first)))

    def test_an_active_listing_cannot_be_reused(self):
        Listings.objects.filter(id=self.source.id).update(listing_status="active")
        self.assertIn("Cannot reuse an active", json.dumps(self.reuse()))

    def test_only_one_active_free_daily_ad_at_a_time(self):
        self.assertNotIn("errors", self.reuse())
        self.assertIn("already have an active", json.dumps(self.reuse()))  # copy still active

    def test_reusable_advertisements_query_still_works(self):
        result = self.call(REUSABLE_ADS)
        self.assertNotIn("errors", result, result)
