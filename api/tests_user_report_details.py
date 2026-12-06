"""Admin > Reports > User Review Summary: one user's reports in full."""
import json
from datetime import date, timedelta
from decimal import Decimal

from django.test import Client, TestCase, override_settings
from django.utils import timezone

from api.models import (Advertisement, AdvertisementReports, BusinessProfile, ListingReports,
                        Listings, User)
from api.utils import API_SECRET_KEY, generate_jwt_token

DETAILS = """
query($id: Int!) { getUserReportDetails(userId: $id) {
  userName email totalReports reportsPerWeek pendingCount ignoredCount resolvedCount
  reports { reportId type itemId itemTitle businessName reason status dateCreated }
} }
"""


@override_settings(ALLOWED_HOSTS=["*"], API_SECRET_KEY=API_SECRET_KEY)
class UserReportDetailsTests(TestCase):

    def make_user(self, email, role, first="A", last="B"):
        u = User.objects.create_user(email=email, password="password")
        u.role, u.is_active, u.first_name, u.last_name = role, True, first, last
        u.save()
        return u

    def setUp(self):
        self.admin = self.make_user("admin@example.com", "admin")
        self.reporter = self.make_user("reporter@example.com", "user", "Rita", "Reporter")
        owner = self.make_user("owner@example.com", "business")
        BusinessProfile.objects.create(user=owner, business_name="Cafe One", payment_methods=[])
        self.ad = Advertisement.objects.create(
            user=owner, advertisment_name="Half price lunch", start_date=date(2026, 1, 1),
            advertisment_cost=Decimal("0.00"), advertisement_status="active")
        self.listing = Listings.objects.create(user=owner, listing_name="Free coffee")

    def call(self, user, user_id):
        token = generate_jwt_token(user)["access"]
        return Client().post(
            "/graphql", data=json.dumps({"query": DETAILS, "variables": {"id": user_id}}),
            content_type="application/json",
            HTTP_X_API_SECRET=API_SECRET_KEY, HTTP_AUTHORIZATION=f"Bearer {token}").json()

    def test_admin_sees_every_report_the_user_submitted(self):
        AdvertisementReports.objects.create(
            advertisement=self.ad, user=self.reporter, reason="Misleading", status="pending", report_id="REP-AD-1")
        old = ListingReports.objects.create(
            listing=self.listing, user=self.reporter, reason="Spam", status="resolved", report_id="REP-LS-1")
        ListingReports.objects.filter(id=old.id).update(created_at=timezone.now() - timedelta(days=20))

        result = self.call(self.admin, self.reporter.id)
        self.assertNotIn("errors", result, result)
        d = result["data"]["getUserReportDetails"]
        self.assertEqual((d["userName"], d["email"]), ("Rita Reporter", "reporter@example.com"))
        self.assertEqual((d["totalReports"], d["reportsPerWeek"]), (2, 1))
        self.assertEqual((d["pendingCount"], d["ignoredCount"], d["resolvedCount"]), (1, 0, 1))
        newest, oldest = d["reports"]
        self.assertEqual((newest["type"], newest["itemTitle"], newest["businessName"], newest["status"]),
                         ("Advertisement", "Half price lunch", "Cafe One", "pending"))
        self.assertEqual((oldest["type"], oldest["itemTitle"]), ("Listing", "Free coffee"))

    def test_only_that_users_reports_are_returned(self):
        other = self.make_user("other@example.com", "user")
        AdvertisementReports.objects.create(
            advertisement=self.ad, user=other, reason="Not mine", status="pending", report_id="REP-AD-2")
        d = self.call(self.admin, self.reporter.id)["data"]["getUserReportDetails"]
        self.assertEqual(d["totalReports"], 0)
        self.assertEqual(d["reports"], [])

    def test_non_admins_are_refused(self):
        result = self.call(self.reporter, self.reporter.id)
        self.assertIn("admin", json.dumps(result["errors"]))
        self.assertIsNone(result["data"])

    def test_unknown_user_is_an_error(self):
        result = self.call(self.admin, 999999)
        self.assertIn("User not found", json.dumps(result["errors"]))
