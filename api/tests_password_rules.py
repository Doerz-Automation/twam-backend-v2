"""New passwords must follow the rules in AUTH_PASSWORD_VALIDATORS wherever
they are set: sign-up, change password and reset password."""
import json
from unittest.mock import patch

from django.core.cache import cache
from django.test import Client, TestCase, override_settings

from api.models import User
from api.utils import API_SECRET_KEY, generate_jwt_token

REGISTER = "mutation($i: RegisterInput!) { register(input: $i) { id } }"
CHANGE = "mutation($i: ChangePasswordInput!) { changePassword(input: $i) }"
RESET = "mutation($id: Int!, $p: String!) { resetPassword(userId: $id, newPassword: $p) { success } }"

SHORT, NUMERIC, COMMON = "abc12", "48271950362", "password"
GOOD = "plum-Harbor-83"


@override_settings(ALLOWED_HOSTS=["*"], API_SECRET_KEY=API_SECRET_KEY)
class PasswordRuleTests(TestCase):

    def setUp(self):
        cache.clear()
        patcher = patch("api.utils.send_otp_email")  # never send real emails
        patcher.start()
        self.addCleanup(patcher.stop)
        self.user = User.objects.create_user(email="sam.rider@example.com", password="old-Secret-1",
                                             first_name="Sam", last_name="Rider")
        self.user.role, self.user.is_active, self.user.is_verified = "user", True, True
        self.user.save()

    def gql(self, query, variables, auth=False):
        headers = {"HTTP_X_API_SECRET": API_SECRET_KEY}
        if auth:
            headers["HTTP_AUTHORIZATION"] = f"Bearer {generate_jwt_token(self.user)['access']}"
        return Client().post("/graphql", data=json.dumps({"query": query, "variables": variables}),
                             content_type="application/json", **headers).json()

    def register(self, password, email="new.person@example.com"):
        return self.gql(REGISTER, {"i": {
            "email": email, "password": password, "firstName": "New", "lastName": "Person",
            "personalPhone": "+14165550100", "role": "user", "gender": "other",
            "dateOfBirth": "1990-01-01"}})

    def change(self, password):
        return self.gql(CHANGE, {"i": {"currentPassword": "old-Secret-1", "newPassword": password}}, auth=True)

    def reset(self, password):
        return self.gql(RESET, {"id": self.user.id, "p": password}, auth=True)

    def assert_rejected(self, result, text):
        self.assertIn("errors", result, result)
        self.assertIn(text, json.dumps(result))

    # sign-up
    def test_register_rejects_short_numeric_and_common(self):
        self.assert_rejected(self.register(SHORT), "too short")
        self.assert_rejected(self.register(NUMERIC), "entirely numeric")
        self.assert_rejected(self.register(COMMON), "too common")
        self.assertFalse(User.objects.filter(email="new.person@example.com").exists())

    def test_password_similar_to_name_or_email_is_allowed(self):
        self.assertNotIn("errors", self.register("newperson1", email="newperson@example.com"))

    def test_register_accepts_a_good_password(self):
        self.assertNotIn("errors", self.register(GOOD))
        self.assertTrue(User.objects.filter(email="new.person@example.com").exists())

    # change password
    def test_change_password_rejects_weak_and_keeps_the_old_one(self):
        for weak, text in ((SHORT, "too short"), (NUMERIC, "entirely numeric"), (COMMON, "too common")):
            self.assert_rejected(self.change(weak), text)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("old-Secret-1"))

    def test_change_password_accepts_a_good_password(self):
        self.assertNotIn("errors", self.change(GOOD))
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(GOOD))

    # reset password
    def test_reset_password_rejects_weak_and_keeps_the_old_one(self):
        for weak, text in ((SHORT, "too short"), (NUMERIC, "entirely numeric"), (COMMON, "too common")):
            self.assert_rejected(self.reset(weak), text)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("old-Secret-1"))

    def test_reset_password_accepts_a_good_password(self):
        self.assertNotIn("errors", self.reset(GOOD))
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(GOOD))
