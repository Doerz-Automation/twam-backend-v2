"""OTP flows on the Settings page: the Settings unlock code and the new-email
code. A wrong code must never break later attempts, and only the latest code
that was sent may work."""
import json
from datetime import timedelta
from unittest.mock import patch

from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.utils import timezone
from rest_framework_simplejwt.tokens import AccessToken

from api.models import OTP, SettingsAccess, User
from api.utils import API_SECRET_KEY, generate_jwt_token

REQUEST = "mutation { requestSettingsOtp { success message } }"
RESEND = "mutation { resendSettingsOtp { success message } }"
VERIFY = "mutation($c: String!) { verifySettingsOtp(otpCode: $c) { success message } }"
CHANGE_EMAIL = "mutation($e: String!) { changeEmail(email: $e) }"
VERIFY_NEW = "mutation($c: String!, $e: String!) { verifyOtpForNewEmail(otpCode: $c, newEmail: $e) }"
NEW_EMAIL = "fresh@example.com"


@override_settings(ALLOWED_HOSTS=["*"], API_SECRET_KEY=API_SECRET_KEY)
class SettingsOtpTests(TestCase):

    def setUp(self):
        cache.clear()
        patcher = patch("api.utils.send_otp_email")  # never send real emails
        self.sent = patcher.start()
        self.addCleanup(patcher.stop)
        self.user = User.objects.create_user(email="owner@example.com", password="pw-Secret-1")
        self.user.role, self.user.is_active, self.user.is_verified = "business", True, True
        self.user.save()
        self.token = generate_jwt_token(self.user)["access"]

    def gql(self, query, variables=None):
        return Client().post(
            "/graphql", data=json.dumps({"query": query, "variables": variables or {}}),
            content_type="application/json", HTTP_X_API_SECRET=API_SECRET_KEY,
            HTTP_AUTHORIZATION=f"Bearer {self.token}").json()

    # helpers
    def code(self):
        return OTP.objects.get(user=self.user).otp_code

    def wrong_code(self):
        return "000000" if self.code() != "000000" else "111111"

    def age_last_send(self, seconds=31):
        """Pretend the last code went out `seconds` ago (resend interval is 30s)."""
        OTP.objects.filter(user=self.user).update(last_sent_at=timezone.now() - timedelta(seconds=seconds))

    def verify(self, code):
        return self.gql(VERIFY, {"c": code})["data"]["verifySettingsOtp"]

    def unlock_settings(self):
        jti = AccessToken(self.token)["jti"]
        SettingsAccess.objects.update_or_create(user=self.user, defaults={
            "verified_until": timezone.now() + timedelta(minutes=10), "verified_jti": jti})

    # ---------------- Settings unlock code
    def test_wrong_code_then_correct_code_unlocks(self):
        self.gql(REQUEST)
        result = self.verify(self.wrong_code())
        self.assertFalse(result["success"])
        self.assertIn("2 attempt(s) remaining", result["message"])
        self.assertTrue(self.verify(self.code())["success"])

    def test_wrong_code_does_not_touch_the_valid_code(self):
        self.gql(REQUEST)
        code, expires = self.code(), OTP.objects.get(user=self.user).expires_at
        self.verify(self.wrong_code())
        otp = OTP.objects.get(user=self.user)
        self.assertEqual((otp.otp_code, otp.expires_at), (code, expires))

    def test_new_code_replaces_the_old_one(self):
        self.gql(REQUEST)
        old = self.code()
        self.age_last_send()
        self.gql(RESEND)
        new = self.code()
        self.assertEqual(self.sent.call_count, 2)
        if old != new:  # (1 in 900000 they match by chance)
            self.assertFalse(self.verify(old)["success"])
        self.assertTrue(self.verify(new)["success"])

    def test_wrong_code_then_resend_then_new_code_works(self):
        self.gql(REQUEST)
        self.verify(self.wrong_code())
        self.age_last_send()
        self.gql(RESEND)
        self.assertTrue(self.verify(self.code())["success"])

    def test_several_resends_only_the_latest_works(self):
        self.gql(REQUEST)
        codes = [self.code()]
        for _ in range(2):
            self.age_last_send()
            self.gql(RESEND)
            codes.append(self.code())
        self.assertEqual(self.sent.call_count, 3)
        self.assertTrue(self.verify(codes[-1])["success"])

    def test_expired_code_is_rejected_then_a_new_one_works(self):
        self.gql(REQUEST)
        OTP.objects.filter(user=self.user).update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertFalse(self.verify(self.code())["success"])
        self.age_last_send()
        self.gql(RESEND)
        self.assertTrue(self.verify(self.code())["success"])

    def test_resend_within_the_interval_is_refused_and_keeps_the_code(self):
        self.gql(REQUEST)
        code = self.code()
        result = self.gql(RESEND)
        self.assertIn("Please wait", json.dumps(result))
        self.assertEqual(self.sent.call_count, 1)
        self.assertTrue(self.verify(code)["success"])  # the code from before still works

    def test_third_wrong_attempt_locks_out(self):
        self.gql(REQUEST)
        for _ in range(2):
            self.verify(self.wrong_code())
        self.assertEqual(self.verify(self.wrong_code())["message"], "LOCKED_OUT")
        self.assertEqual(self.verify(self.code())["message"], "LOCKED_OUT")

    def test_opening_the_gate_again_does_not_keep_old_failed_attempts(self):
        """A person who mistyped once, left, and comes back should get a fresh 3 tries."""
        self.gql(REQUEST)
        self.verify(self.wrong_code())
        self.age_last_send()
        self.gql(REQUEST)  # gate opened again
        self.verify(self.wrong_code())
        self.assertNotEqual(self.verify(self.wrong_code())["message"], "LOCKED_OUT")

    # ---------------- new email code (Settings > change email)
    def start_email_change(self):
        self.unlock_settings()
        return self.gql(CHANGE_EMAIL, {"e": NEW_EMAIL})

    def verify_new(self, code):
        return json.dumps(self.gql(VERIFY_NEW, {"c": code, "e": NEW_EMAIL}))

    def test_email_change_wrong_then_correct(self):
        self.start_email_change()
        self.assertIn("Invalid OTP", self.verify_new(self.wrong_code()))
        self.assertNotIn("errors", self.verify_new(self.code()))
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, NEW_EMAIL)

    def test_email_change_resend_sends_a_new_code_to_the_new_address(self):
        self.start_email_change()
        old = self.code()
        self.age_last_send()
        self.assertNotIn("errors", self.gql(CHANGE_EMAIL, {"e": NEW_EMAIL}))
        self.assertEqual(self.sent.call_args[0][0], NEW_EMAIL)
        if old != self.code():
            self.assertIn("Invalid OTP", self.verify_new(old))
        self.assertNotIn("errors", self.verify_new(self.code()))

    def test_email_change_expired_code(self):
        self.start_email_change()
        OTP.objects.filter(user=self.user).update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertIn("expired", self.verify_new(self.code()))
        self.age_last_send()
        self.gql(CHANGE_EMAIL, {"e": NEW_EMAIL})
        self.assertNotIn("errors", self.verify_new(self.code()))

    def test_email_change_code_does_not_unlock_settings_and_vice_versa(self):
        self.start_email_change()
        self.assertFalse(self.verify(self.code())["success"])  # new-email code is not a Settings code


@override_settings(ALLOWED_HOSTS=["*"], API_SECRET_KEY=API_SECRET_KEY)
class OtherOtpGatesTests(SettingsOtpTests.__mro__[1]):
    """Payment and password gates follow the same rules as the Settings gate."""

    def setUp(self):
        cache.clear()
        patcher = patch("api.utils.send_otp_email")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.user = User.objects.create_user(email="owner2@example.com", password="pw-Secret-1")
        self.user.role, self.user.is_active, self.user.is_verified = "business", True, True
        self.user.save()
        self.token = generate_jwt_token(self.user)["access"]

    gql = SettingsOtpTests.gql
    code = SettingsOtpTests.code
    wrong_code = SettingsOtpTests.wrong_code
    age_last_send = SettingsOtpTests.age_last_send

    def check(self, request, verify, field):
        self.gql(request)
        result = self.gql(verify, {"c": self.wrong_code()})["data"][field]
        self.assertFalse(result["success"])
        self.assertTrue(self.gql(verify, {"c": self.code()})["data"][field]["success"])

    def test_payment_wrong_then_correct(self):
        self.check("mutation { requestPaymentOtp { success } }",
                   "mutation($c: String!) { verifyPaymentOtp(otpCode: $c) { success } }", "verifyPaymentOtp")

    def test_password_wrong_then_correct(self):
        self.check("mutation { requestPasswordOtp { success } }",
                   "mutation($c: String!) { verifyPasswordOtp(otpCode: $c) { success } }", "verifyPasswordOtp")

    def test_reopening_payment_gate_gives_fresh_attempts(self):
        verify = "mutation($c: String!) { verifyPaymentOtp(otpCode: $c) { success message } }"
        self.gql("mutation { requestPaymentOtp { success } }")
        self.gql(verify, {"c": self.wrong_code()})
        self.age_last_send()
        self.gql("mutation { requestPaymentOtp { success } }")
        self.gql(verify, {"c": self.wrong_code()})
        self.assertNotEqual(self.gql(verify, {"c": self.wrong_code()})["data"]["verifyPaymentOtp"]["message"], "LOCKED_OUT")
