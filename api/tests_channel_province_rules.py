"""A channel limited to a province is open only to businesses in that province.

Enforced where an ad is created and where it is edited (including moving it to
another channel), on top of the channel list and single-channel view.
City is deliberately not part of the rule.
"""
import json
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.test import Client, TestCase, override_settings

from api.models import (Advertisement, AdvertisementChannel, AdvertisementChannelAssignment,
                        BusinessProfile, User)
from api.utils import API_SECRET_KEY, generate_jwt_token

TODAY = date.today()

CREATE = "mutation($i: AdvertisementInput!) { createAdvertisement(input: $i) { id message } }"
UPDATE = "mutation($i: UpdateAdvertisementInput!) { updateAdvertisement(input: $i) { id message } }"
LIST = 'query { getAdvertisementChannels(status: "active") { id channelName } }'
ONE = "query($i: Int!) { getAdvertisementChannel(id: $i) { id channelName } }"


@override_settings(ALLOWED_HOSTS=["*"], API_SECRET_KEY=API_SECRET_KEY)
class ChannelProvinceRulesTests(TestCase):

    def business(self, email, state, city):
        user = User.objects.create_user(email=email, password="password")
        user.role, user.is_active, user.is_admin_approved, user.is_verified = "business", True, True, True
        user.save()
        BusinessProfile.objects.create(
            user=user, business_name=email.split("@")[0], state=state, city=city, payment_methods=[])
        return user

    def channel(self, name, province, city="Toronto"):
        return AdvertisementChannel.objects.create(
            channel_name=name, city=city, province=province, locality="x", latitude=1, longitude=1,
            price_per_day=10, start_date=TODAY - timedelta(days=3), status="active")

    def setUp(self):
        self.calgary = self.business("calgary@example.com", "Alberta", "Calgary")
        self.toronto = self.business("toronto@example.com", "Ontario", "Toronto")
        self.alberta = self.channel("Student Discounts", "Alberta", "Calgary")
        self.ontario = self.channel("Ontario Weekly", "Ontario", "Toronto")
        self.ottawa = self.channel("Ottawa Weekly", "Ontario", "Ottawa")
        self.global_none = self.channel("Everywhere", None, None)
        self.global_blank = self.channel("Everywhere (blank)", "", "")

    def call(self, user, query, variables):
        token = generate_jwt_token(user)["access"]
        with patch("api.mutation.create_stripe_customer", return_value="cus_test"):
            return Client().post(
                "/graphql", data=json.dumps({"query": query, "variables": variables}),
                content_type="application/json",
                HTTP_X_API_SECRET=API_SECRET_KEY, HTTP_AUTHORIZATION=f"Bearer {token}").json()

    def create(self, user, *channels):
        return self.call(user, CREATE, {"i": {
            "advertismentName": "New ad", "advertismentDescription": "d",
            "advertisementImage": ["https://example.com/a.png"], "channelIds": [c.id for c in channels],
            "advertismentCost": 10, "startDate": str(TODAY + timedelta(days=1)),
            "endDate": str(TODAY + timedelta(days=6))}})

    def update(self, user, ad, **fields):
        return self.call(user, UPDATE, {"i": {"id": ad.id, **fields}})

    def existing_ad(self, user, *channels, name="Existing ad"):
        ad = Advertisement.objects.create(
            user=user, advertisment_name=name, start_date=TODAY + timedelta(days=1),
            end_date=TODAY + timedelta(days=6), advertisment_cost=Decimal("0"),
            advertisement_status="active")
        for ch in channels:
            AdvertisementChannelAssignment.objects.create(advertisement=ad, advertisement_channel=ch)
        return ad

    def channel_ids_of(self, ad):
        return set(ad.channel_assignments.values_list("advertisement_channel_id", flat=True))

    # ---- creating ----------------------------------------------------------
    def test_alberta_business_can_advertise_in_an_alberta_channel(self):
        result = self.create(self.calgary, self.alberta)
        self.assertNotIn("errors", result, result)
        self.assertEqual(Advertisement.objects.filter(user=self.calgary).count(), 1)

    def test_ontario_business_cannot_advertise_in_an_alberta_channel(self):
        result = self.create(self.toronto, self.alberta)
        message = json.dumps(result["errors"])
        self.assertIn("not available in your province", message)
        self.assertIn("Alberta", message)
        self.assertIn("Ontario", message)
        self.assertEqual(Advertisement.objects.filter(user=self.toronto).count(), 0)

    def test_toronto_business_can_advertise_in_any_ontario_channel(self):
        """No city rule yet: the Ottawa channel is open to a Toronto business."""
        for channel in (self.ontario, self.ottawa):
            result = self.create(self.toronto, channel)
            self.assertNotIn("errors", result, result)

    def test_any_business_can_advertise_in_a_global_channel(self):
        for user in (self.calgary, self.toronto):
            for channel in (self.global_none, self.global_blank):
                user.advertisements.all().delete()
                result = self.create(user, channel)
                self.assertNotIn("errors", result, result)

    def test_province_comparison_ignores_letter_case(self):
        shouting = self.business("shout@example.com", "ONTARIO", "Toronto")
        self.assertNotIn("errors", self.create(shouting, self.ontario))

    def test_one_restricted_channel_blocks_the_whole_request(self):
        result = self.create(self.toronto, self.ontario, self.alberta)
        self.assertIn("not available in your province", json.dumps(result["errors"]))
        self.assertEqual(Advertisement.objects.filter(user=self.toronto).count(), 0)

    def test_a_business_with_no_province_cannot_use_a_province_channel(self):
        nowhere = self.business("nowhere@example.com", "", "")
        result = self.create(nowhere, self.ontario)
        self.assertIn("no province set", json.dumps(result["errors"]))
        self.assertNotIn("errors", self.create(nowhere, self.global_none))

    # ---- editing -----------------------------------------------------------
    def test_editing_an_ad_that_sits_in_an_alberta_channel_is_blocked_for_ontario(self):
        ad = self.existing_ad(self.toronto, self.alberta)
        result = self.update(self.toronto, ad, advertismentName="Renamed")
        self.assertIn("only available to businesses in Alberta", json.dumps(result["errors"]))
        ad.refresh_from_db()
        self.assertEqual(ad.advertisment_name, "Existing ad")  # nothing was saved

    def test_changing_an_ad_to_a_restricted_channel_is_blocked(self):
        ad = self.existing_ad(self.toronto, self.ontario)
        result = self.update(self.toronto, ad, channelIds=[self.alberta.id])
        self.assertIn("not available in your province", json.dumps(result["errors"]))
        self.assertEqual(self.channel_ids_of(ad), {self.ontario.id})

    def test_adding_a_restricted_channel_next_to_an_allowed_one_is_blocked(self):
        ad = self.existing_ad(self.toronto, self.ontario)
        result = self.update(self.toronto, ad, channelIds=[self.ontario.id, self.alberta.id])
        self.assertIn("errors", result)
        self.assertEqual(self.channel_ids_of(ad), {self.ontario.id})

    def test_moving_an_out_of_province_ad_to_an_allowed_channel_is_allowed(self):
        ad = self.existing_ad(self.toronto, self.alberta)
        result = self.update(self.toronto, ad, channelIds=[self.ontario.id])
        self.assertNotIn("errors", result, result)
        self.assertEqual(self.channel_ids_of(ad), {self.ontario.id})

    def test_editing_an_ad_in_an_allowed_channel_still_works(self):
        ad = self.existing_ad(self.toronto, self.ontario)
        result = self.update(self.toronto, ad, advertismentName="Renamed")
        self.assertNotIn("errors", result, result)
        ad.refresh_from_db()
        self.assertEqual(ad.advertisment_name, "Renamed")

    def test_an_alberta_business_can_edit_and_move_within_alberta_and_global(self):
        ad = self.existing_ad(self.calgary, self.alberta)
        self.assertNotIn("errors", self.update(self.calgary, ad, advertismentName="Renamed"))
        self.assertNotIn("errors", self.update(self.calgary, ad, channelIds=[self.global_none.id]))

    # ---- the existing view rules are unchanged ------------------------------
    def test_the_channel_list_still_hides_other_provinces(self):
        names = {c["channelName"] for c in self.call(self.toronto, LIST, {})["data"]["getAdvertisementChannels"]}
        self.assertEqual(names, {"Ontario Weekly", "Ottawa Weekly", "Everywhere", "Everywhere (blank)"})
        names = {c["channelName"] for c in self.call(self.calgary, LIST, {})["data"]["getAdvertisementChannels"]}
        self.assertEqual(names, {"Student Discounts", "Everywhere", "Everywhere (blank)"})

    def test_opening_another_provinces_channel_is_still_refused(self):
        result = self.call(self.toronto, ONE, {"i": self.alberta.id})
        self.assertIn("Province mismatch", json.dumps(result["errors"]))
        self.assertNotIn("errors", self.call(self.toronto, ONE, {"i": self.ontario.id}))
        self.assertNotIn("errors", self.call(self.toronto, ONE, {"i": self.global_none.id}))
