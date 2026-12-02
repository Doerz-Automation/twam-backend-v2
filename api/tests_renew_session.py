"""Consumer app users stay signed in: a refresh token renews the session,
and the session still ends when the account is switched off or the password changes."""
import json
from datetime import datetime, timedelta, timezone

from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from rest_framework_simplejwt.tokens import RefreshToken

from api.models import User
from api.utils import API_SECRET_KEY, generate_jwt_token

RENEW = """mutation($t: String!) { renewSession(refreshToken: $t) { accessToken refreshToken } }"""


@override_settings(ALLOWED_HOSTS=["*"], API_SECRET_KEY=API_SECRET_KEY)
class RenewSessionTests(TestCase):

    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(email="rider@example.com", password="pw")
        self.user.role, self.user.is_active, self.user.is_verified = "user", True, True
        self.user.save()

    def renew(self, token, **headers):
        return Client().post(
            "/graphql",
            data=json.dumps({"query": RENEW, "variables": {"t": token}}),
            content_type="application/json",
            HTTP_X_API_SECRET=API_SECRET_KEY, **headers,
        ).json()

    def test_regular_user_session_lasts_about_six_months(self):
        exp = datetime.fromtimestamp(RefreshToken(generate_jwt_token(self.user)["refresh"])["exp"], timezone.utc)
        self.assertGreater(exp, datetime.now(timezone.utc) + timedelta(days=170))

    def test_business_session_keeps_the_short_lifetime(self):
        self.user.role = "business"
        self.user.save()
        exp = datetime.fromtimestamp(RefreshToken(generate_jwt_token(self.user)["refresh"])["exp"], timezone.utc)
        self.assertLess(exp, datetime.now(timezone.utc) + timedelta(days=8))

    def test_renew_returns_a_new_working_pair(self):
        result = self.renew(generate_jwt_token(self.user)["refresh"])
        self.assertNotIn("errors", result, result)
        new = result["data"]["renewSession"]
        self.assertTrue(new["accessToken"] and new["refreshToken"])
        self.assertNotIn("errors", self.renew(new["refreshToken"]))  # the new one renews again

    def test_a_refresh_token_works_once(self):
        old = generate_jwt_token(self.user)["refresh"]
        self.assertNotIn("errors", self.renew(old))
        self.assertIn("Invalid refresh token", json.dumps(self.renew(old)))

    def test_garbage_token_is_rejected(self):
        self.assertIn("Invalid refresh token", json.dumps(self.renew("nope")))

    def test_deactivated_account_cannot_renew(self):
        old = generate_jwt_token(self.user)["refresh"]
        self.user.is_active = False
        self.user.save()
        self.assertIn("Invalid refresh token", json.dumps(self.renew(old)))

    def test_business_account_cannot_renew_from_the_mobile_app(self):
        self.user.role = "business"
        self.user.save()
        result = self.renew(generate_jwt_token(self.user)["refresh"], HTTP_X_CLIENT_APP="mobile")
        self.assertIn("errors", result)
