"""A business can register with a unit number, so two businesses at the same
street address can be told apart."""
import json
from unittest.mock import patch

from django.core.cache import cache
from django.test import Client, TestCase, override_settings

from api.models import BusinessProfile
from api.utils import API_SECRET_KEY

REGISTER = """mutation($input: RegisterInput!) { register(input: $input) { id } }"""


@override_settings(ALLOWED_HOSTS=["*"], API_SECRET_KEY=API_SECRET_KEY)
class BusinessUnitTests(TestCase):

    def setUp(self):
        cache.clear()
        patcher = patch("api.utils.send_otp_email")  # never send real emails
        patcher.start()
        self.addCleanup(patcher.stop)

    def register(self, email, **extra):
        payload = {
            "email": email, "password": "Passw0rd!x", "firstName": "A", "lastName": "B",
            "personalPhone": "+14165550100", "role": "business", "businessName": "Shop",
            "businessAddress": "230 Lakeshore Road East, Mississauga, Ontario L5G 1G7",
        }
        payload.update(extra)
        return Client().post(
            "/graphql",
            data=json.dumps({"query": REGISTER, "variables": {"input": payload}}),
            content_type="application/json",
            HTTP_X_API_SECRET=API_SECRET_KEY,
        ).json()

    def profile(self, email):
        return BusinessProfile.objects.get(user__email=email)

    def test_unit_is_saved_with_the_address(self):
        result = self.register("unit@example.com", businessUnit="  Unit 5 ")
        self.assertNotIn("errors", result, result)
        self.assertEqual(self.profile("unit@example.com").address2, "Unit 5")

    def test_unit_is_optional(self):
        result = self.register("nounit@example.com")
        self.assertNotIn("errors", result, result)
        self.assertEqual(self.profile("nounit@example.com").address2, "")

    def test_two_businesses_can_share_an_address_with_different_units(self):
        self.assertNotIn("errors", self.register("a@example.com", businessUnit="Unit 1"))
        self.assertNotIn("errors", self.register("b@example.com", businessUnit="Unit 2"))
        self.assertEqual(self.profile("a@example.com").address, self.profile("b@example.com").address)
        self.assertNotEqual(self.profile("a@example.com").address2, self.profile("b@example.com").address2)
