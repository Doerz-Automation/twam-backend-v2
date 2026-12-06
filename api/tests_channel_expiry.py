"""When a channel (or an ad) stops running.

expiry_at is what the scheduler acts on: 3 AM Toronto on the day after the end
date (the end date itself is the last full day, so it is inclusive).
"""
import json
from datetime import date, datetime, time, timedelta, timezone as utc
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.test import Client, TestCase, override_settings

from api.master_clock import compute_master_clock_expiry
from api.models import (Advertisement, AdvertisementChannel, AdvertisementChannelAssignment, User)
from api.scheduler import ensure_expiry_at
from api.utils import API_SECRET_KEY, generate_jwt_token

UPDATE = """
mutation Update($input: UpdateAdvertisementChannelInput!) {
  updateAdvertisementChannel(input: $input) { id message }
}
"""


def make_channel(**fields):
    base = dict(
        channel_name="Eat Organics", city="Toronto", province="Ontario", locality="Downtown",
        latitude=43.65, longitude=-79.38, price_per_day=10, start_date=date.today() - timedelta(days=4),
        status="active", timezone="America/Toronto")
    base.update(fields)
    return AdvertisementChannel.objects.create(**base)


class MasterClockTests(TestCase):

    def test_no_end_date_never_expires(self):
        self.assertIsNone(compute_master_clock_expiry(None))

    def test_end_date_is_inclusive_and_expiry_is_3am_toronto_next_day(self):
        # Feb 16 is the last full day; the channel stops at 3 AM Toronto on Feb 17
        expiry = compute_master_clock_expiry(date(2027, 2, 16))
        self.assertEqual(expiry.astimezone(ZoneInfo("America/Toronto")),
                         datetime(2027, 2, 17, 3, 0, tzinfo=ZoneInfo("America/Toronto")))
        self.assertEqual(expiry, datetime(2027, 2, 17, 8, 0, tzinfo=utc.utc))  # winter: UTC-5

    def test_summer_uses_daylight_time(self):
        self.assertEqual(compute_master_clock_expiry(date(2027, 7, 16)),
                         datetime(2027, 7, 17, 7, 0, tzinfo=utc.utc))  # UTC-4


class ExpiryIsAlwaysSetTests(TestCase):
    """A row with an end date can never be saved without an expiry_at."""

    def test_channel_with_no_end_date_has_no_expiry(self):
        ch = make_channel(end_date=None)
        self.assertIsNone(ch.expiry_at)

    def test_channel_with_a_future_end_date_gets_an_expiry(self):
        end = date.today() + timedelta(days=5)
        ch = make_channel(end_date=end)
        self.assertEqual(ch.expiry_at, compute_master_clock_expiry(end))

    def test_channel_with_a_passed_end_date_gets_an_expiry_in_the_past(self):
        end = date.today() - timedelta(days=5)
        ch = make_channel(end_date=end)
        self.assertLess(ch.expiry_at, datetime.now(utc.utc))

    def test_adding_an_end_date_later_through_save_sets_the_expiry(self):
        ch = make_channel(end_date=None)
        ch.end_date = date.today() + timedelta(days=1)
        ch.save()
        ch.refresh_from_db()
        self.assertEqual(ch.expiry_at, compute_master_clock_expiry(ch.end_date))

    def test_partial_save_still_stores_the_expiry(self):
        ch = make_channel(end_date=None)
        ch.end_date = date.today() + timedelta(days=1)
        ch.save(update_fields=["end_date"])
        ch.refresh_from_db()
        self.assertIsNotNone(ch.expiry_at)

    def test_an_explicit_expiry_is_kept(self):
        explicit = datetime(2030, 1, 1, 12, 0, tzinfo=utc.utc)
        ch = make_channel(end_date=date.today() + timedelta(days=1), expiry_at=explicit)
        self.assertEqual(ch.expiry_at, explicit)

    def test_advertisements_get_the_same_guarantee(self):
        owner = User.objects.create_user(email="o@example.com", password="password")
        end = date.today() + timedelta(days=3)
        ad = Advertisement.objects.create(
            user=owner, advertisment_name="Ad", start_date=date.today(), end_date=end,
            advertisment_cost=Decimal("0"), advertisement_status="active")
        self.assertEqual(ad.expiry_at, compute_master_clock_expiry(end))


@override_settings(ALLOWED_HOSTS=["*"], API_SECRET_KEY=API_SECRET_KEY)
class UpdatingTheEndDateTests(TestCase):
    """The admin edits the channel: adding, moving or removing its end date."""

    def setUp(self):
        self.admin = User.objects.create_user(email="admin@example.com", password="password")
        self.admin.role, self.admin.is_active = "admin", True
        self.admin.save()
        self.channel = make_channel(end_date=None)  # runs until stopped

    def update(self, **fields):
        token = generate_jwt_token(self.admin)["access"]
        result = Client().post(
            "/graphql",
            data=json.dumps({"query": UPDATE, "variables": {"input": {"id": self.channel.id, **fields}}}),
            content_type="application/json",
            HTTP_X_API_SECRET=API_SECRET_KEY, HTTP_AUTHORIZATION=f"Bearer {token}").json()
        self.assertNotIn("errors", result, result)
        self.channel.refresh_from_db()

    def test_adding_an_end_date_to_an_open_ended_channel_sets_its_expiry(self):
        end = date.today() + timedelta(days=1)
        self.update(endDate=str(end))
        self.assertEqual(self.channel.end_date, end)
        self.assertEqual(self.channel.expiry_at, compute_master_clock_expiry(end))
        self.assertEqual(self.channel.status, "active")  # not over yet

    def test_moving_the_end_date_moves_the_expiry(self):
        self.update(endDate=str(date.today() + timedelta(days=1)))
        later = date.today() + timedelta(days=9)
        self.update(endDate=str(later))
        self.assertEqual(self.channel.expiry_at, compute_master_clock_expiry(later))

    def test_removing_the_end_date_makes_it_open_ended_again(self):
        self.update(endDate=str(date.today() + timedelta(days=1)))
        self.update(endDate=None)
        self.assertIsNone(self.channel.end_date)
        self.assertIsNone(self.channel.expiry_at)

    def test_an_edit_that_leaves_the_end_date_out_keeps_the_expiry(self):
        end = date.today() + timedelta(days=4)
        self.update(endDate=str(end))
        self.update(channelName="Renamed")
        self.assertEqual(self.channel.expiry_at, compute_master_clock_expiry(end))


@override_settings(ALLOWED_HOSTS=["*"], API_SECRET_KEY=API_SECRET_KEY)
class ShorteningAChannelShortensItsAdsTests(TestCase):

    def test_an_ad_cut_short_by_its_channel_also_gets_the_earlier_expiry(self):
        admin = User.objects.create_user(email="admin@example.com", password="password")
        admin.role, admin.is_active = "admin", True
        admin.save()
        owner = User.objects.create_user(email="owner@example.com", password="password")
        channel = make_channel(end_date=date.today() + timedelta(days=30))
        ad = Advertisement.objects.create(
            user=owner, advertisment_name="Long ad", start_date=date.today() - timedelta(days=1),
            end_date=date.today() + timedelta(days=20), advertisment_cost=Decimal("0"),
            advertisement_status="active")
        AdvertisementChannelAssignment.objects.create(advertisement=ad, advertisement_channel=channel)

        new_end = date.today() + timedelta(days=5)
        token = generate_jwt_token(admin)["access"]
        result = Client().post(
            "/graphql",
            data=json.dumps({"query": UPDATE, "variables": {"input": {"id": channel.id, "endDate": str(new_end)}}}),
            content_type="application/json",
            HTTP_X_API_SECRET=API_SECRET_KEY, HTTP_AUTHORIZATION=f"Bearer {token}").json()
        self.assertNotIn("errors", result, result)

        ad.refresh_from_db()
        self.assertEqual(ad.end_date, new_end)
        self.assertEqual(ad.expiry_at, compute_master_clock_expiry(new_end))


class RepairingOldRowsTests(TestCase):
    """Rows saved before expiry_at existed, or around save(), are repaired by the scheduler."""

    def test_ensure_expiry_at_fills_missing_values_and_leaves_the_rest(self):
        no_end = make_channel(channel_name="Open ended", end_date=None)
        ended = make_channel(channel_name="Ended long ago", end_date=date.today() - timedelta(days=60))
        future = make_channel(channel_name="Ends soon", end_date=date.today() + timedelta(days=6))
        explicit = datetime(2030, 1, 1, 12, 0, tzinfo=utc.utc)
        kept = make_channel(channel_name="Explicit", end_date=date.today() + timedelta(days=2), expiry_at=explicit)
        # simulate old rows written without the guard
        AdvertisementChannel.objects.filter(id__in=[ended.id, future.id]).update(expiry_at=None)

        self.assertEqual(ensure_expiry_at(), 2)

        for ch in (no_end, ended, future, kept):
            ch.refresh_from_db()
        self.assertIsNone(no_end.expiry_at)
        self.assertEqual(ended.expiry_at, compute_master_clock_expiry(ended.end_date))
        self.assertLess(ended.expiry_at, datetime.now(utc.utc))  # so the scheduler now ends it
        self.assertEqual(future.expiry_at, compute_master_clock_expiry(future.end_date))
        self.assertEqual(kept.expiry_at, explicit)
