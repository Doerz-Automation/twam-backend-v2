"""A business is approved on the strength of its completed profile.

Until the profile steps are finished the admin has nothing to base a decision on:
it is not in the approval requests, and the server refuses to approve it.
"""
import json
from datetime import time

from django.test import Client, TestCase, override_settings

from api.business_profile_rules import missing_profile_fields
from api.models import BusinessCategory, BusinessHours, BusinessProfile, Notification, User
from api.utils import API_SECRET_KEY, generate_jwt_token

REQUESTS = 'query($a: Boolean) { getUsersList(role: "business", isAdminApproved: $a) { id email } }'
APPROVE = "mutation($i: ApproveUserInput!) { approveUser(input: $i) { id message } }"


@override_settings(ALLOWED_HOSTS=["*"], API_SECRET_KEY=API_SECRET_KEY)
class ApprovalAfterProfileTests(TestCase):

    def setUp(self):
        self.admin = User.objects.create_user(email="admin@example.com", password="password")
        self.admin.role, self.admin.is_active = "admin", True
        self.admin.save()
        self.category = BusinessCategory.objects.create(name="Dining")

    def signed_up(self, email, approved=False, verified=True):
        """A business that has verified its email, with the bare sign-up details only."""
        user = User.objects.create_user(email=email, password="password")
        user.role, user.is_active, user.is_verified, user.is_admin_approved = "business", True, verified, approved
        user.save()
        BusinessProfile.objects.create(user=user, business_name=email.split("@")[0], payment_methods=[])
        return user

    def complete(self, user):
        """Fill in every Complete Profile step."""
        profile = user.business_profile
        profile.category = self.category
        profile.subcategories = ["Cafe"]
        profile.description = "A friendly place"
        profile.logo_url = "https://example.com/logo.png"
        profile.address, profile.city, profile.state, profile.zip_code = "1 Main St", "Toronto", "Ontario", "M5V 1A1"
        profile.latitude, profile.longitude = 43.65, -79.38
        profile.phone = "+14165550100"
        profile.payment_methods = ["cash", "card"]
        profile.save()
        BusinessHours.objects.create(business=profile, day="monday", opening_time=time(9), closing_time=time(17))
        return user

    def call(self, query, variables):
        token = generate_jwt_token(self.admin)["access"]
        return Client().post(
            "/graphql", data=json.dumps({"query": query, "variables": variables}),
            content_type="application/json",
            HTTP_X_API_SECRET=API_SECRET_KEY, HTTP_AUTHORIZATION=f"Bearer {token}").json()

    def requests(self):
        result = self.call(REQUESTS, {"a": False})
        self.assertNotIn("errors", result, result)
        return {u["email"] for u in result["data"]["getUsersList"]}

    # ---- the approval list --------------------------------------------------
    def test_a_business_that_only_verified_its_email_is_not_in_the_requests(self):
        self.signed_up("justsignedup@example.com")
        self.assertEqual(self.requests(), set())

    def test_a_half_finished_profile_is_not_in_the_requests(self):
        user = self.signed_up("half@example.com")
        profile = user.business_profile
        profile.address, profile.city, profile.state = "1 Main St", "Toronto", "Ontario"
        profile.save()
        self.assertEqual(self.requests(), set())

    def test_a_business_joins_the_requests_the_moment_its_profile_is_complete(self):
        user = self.signed_up("finishing@example.com")
        self.assertNotIn(user.email, self.requests())
        self.complete(user)
        self.assertIn(user.email, self.requests())

    def test_only_complete_businesses_are_listed_among_several(self):
        done = self.complete(self.signed_up("done@example.com"))
        self.signed_up("notyet@example.com")
        self.assertEqual(self.requests(), {done.email})

    def test_an_unverified_business_is_still_not_listed_even_when_complete(self):
        self.complete(self.signed_up("unverified@example.com", verified=False))
        self.assertEqual(self.requests(), set())

    def test_the_approved_list_is_not_affected(self):
        old = self.signed_up("approvedearlier@example.com", approved=True)  # approved before this rule
        result = self.call(REQUESTS, {"a": True})
        self.assertEqual({u["email"] for u in result["data"]["getUsersList"]}, {old.email})

    # ---- approving ------------------------------------------------------------
    def test_approving_an_incomplete_business_is_refused(self):
        user = self.signed_up("incomplete@example.com")
        result = self.call(APPROVE, {"i": {"userId": user.id}})
        message = json.dumps(result["errors"])
        self.assertIn("has not finished its profile", message)
        self.assertIn("Business category", message)
        user.refresh_from_db()
        self.assertFalse(user.is_admin_approved)
        self.assertFalse(Notification.objects.filter(recipient=user).exists())

    def test_the_refusal_names_only_what_is_still_missing(self):
        user = self.complete(self.signed_up("nearly@example.com"))
        profile = user.business_profile
        profile.logo_url = ""
        profile.save()
        message = json.dumps(self.call(APPROVE, {"i": {"userId": user.id}})["errors"])
        self.assertIn("Logo", message)
        self.assertNotIn("Business category", message)

    def test_approving_a_complete_business_works(self):
        user = self.complete(self.signed_up("ready@example.com"))
        result = self.call(APPROVE, {"i": {"userId": user.id}})
        self.assertNotIn("errors", result, result)
        user.refresh_from_db()
        self.assertTrue(user.is_admin_approved)
        self.assertTrue(Notification.objects.filter(recipient=user, notification_type="business_approved").exists())

    def test_the_rule_names_what_is_missing(self):
        user = self.signed_up("x@example.com")
        self.assertIn("Business hours", missing_profile_fields(user.business_profile))
        self.assertEqual(missing_profile_fields(self.complete(user).business_profile), [])
