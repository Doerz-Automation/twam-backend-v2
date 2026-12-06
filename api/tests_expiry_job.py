"""The expiry job: ending channels and ads that are past their end date.

Runs on SQLite here because api/expiry.py uses the ORM only (it used to be raw
Postgres SQL that no test could reach).
"""
import json
from datetime import date, datetime, timedelta, timezone as utc
from decimal import Decimal
from unittest.mock import patch

from django.test import Client, TestCase, override_settings

from api import expiry
from api.expiry import expire_due
from api.master_clock import compute_master_clock_expiry
from api.models import (Advertisement, AdvertisementChannel, AdvertisementChannelAssignment, User)
from api.scheduler import update_channel_status
from api.utils import API_SECRET_KEY

TODAY = date.today()


def channel(name, end=None, expiry_at="auto", status="active"):
    ch = AdvertisementChannel.objects.create(
        channel_name=name, city="Toronto", province="Ontario", locality="x", latitude=43.65,
        longitude=-79.38, price_per_day=10, start_date=TODAY - timedelta(days=30),
        end_date=end, status=status, timezone="America/Toronto",
        **({} if expiry_at == "auto" else {"expiry_at": expiry_at}))
    return ch


class JobTestCase(TestCase):

    def setUp(self):
        self.owner = User.objects.create_user(email="owner@example.com", password="password")

    def ad(self, name, end=None, channels=(), status="active"):
        ad = Advertisement.objects.create(
            user=self.owner, advertisment_name=name, start_date=TODAY - timedelta(days=30),
            end_date=end, advertisment_cost=Decimal("0"), advertisement_status=status)
        for ch in channels:
            AdvertisementChannelAssignment.objects.create(advertisement=ad, advertisement_channel=ch)
        return ad

    def status_of(self, obj):
        obj.refresh_from_db()
        return getattr(obj, "status", None) or obj.advertisement_status


class ChannelExpiryTests(JobTestCase):

    def test_channel_without_an_end_date_stays_active_forever(self):
        open_ended = channel("Open ended", end=None)
        expire_due(now=datetime(2099, 1, 1, tzinfo=utc.utc))
        self.assertEqual(self.status_of(open_ended), "active")

    def test_channel_with_a_future_end_date_stays_active(self):
        future = channel("Future", end=TODAY + timedelta(days=3))
        expire_due()
        self.assertEqual(self.status_of(future), "active")

    def test_channel_with_a_passed_end_date_is_ended(self):
        ended = channel("Ended", end=TODAY - timedelta(days=3))
        channel_ids, _ = expire_due()
        self.assertEqual(channel_ids, [ended.id])
        self.assertEqual(self.status_of(ended), "phaseout")

    def test_the_end_date_itself_is_still_running_until_3am_toronto_next_day(self):
        ch = channel("Ends today", end=TODAY)
        due = compute_master_clock_expiry(TODAY)
        expire_due(now=due - timedelta(minutes=1))
        self.assertEqual(self.status_of(ch), "active")
        expire_due(now=due)
        self.assertEqual(self.status_of(ch), "phaseout")

    def test_end_date_added_later_then_passed_ends_the_channel(self):
        """The reported case: no end date at first, an end date added afterwards."""
        ch = channel("Eat Organics", end=None)
        ch.end_date = TODAY - timedelta(days=2)  # an old row path, written around save()
        AdvertisementChannel.objects.filter(pk=ch.pk).update(end_date=ch.end_date, expiry_at=None)
        expire_due()
        self.assertEqual(self.status_of(ch), "phaseout")

    def test_an_already_ended_channel_is_left_alone_and_not_reported_again(self):
        channel("Old", end=TODAY - timedelta(days=9), status="phaseout")
        self.assertEqual(expire_due(), ([], []))

    def test_running_it_twice_moves_nothing_the_second_time(self):
        channel("Ended", end=TODAY - timedelta(days=3))
        first, _ = expire_due()
        second, _ = expire_due()
        self.assertEqual(len(first), 1)
        self.assertEqual(second, [])


class AdExpiryTests(JobTestCase):

    def test_ad_past_its_own_end_date_is_ended(self):
        live = channel("Live")
        ad = self.ad("Ended ad", end=TODAY - timedelta(days=2), channels=[live])
        _, ad_ids = expire_due()
        self.assertEqual(ad_ids, [ad.id])
        self.assertEqual(self.status_of(ad), "phaseout")

    def test_ad_with_no_end_date_runs_while_a_channel_is_active(self):
        live = channel("Live")
        ad = self.ad("Open ad", end=None, channels=[live])
        expire_due()
        self.assertEqual(self.status_of(ad), "active")

    def test_ad_ends_in_the_same_pass_as_its_last_channel(self):
        gone = channel("Gone", end=TODAY - timedelta(days=2))
        ad = self.ad("Depends on it", end=None, channels=[gone])
        channel_ids, ad_ids = expire_due()
        self.assertEqual((channel_ids, ad_ids), ([gone.id], [ad.id]))

    def test_ad_on_two_channels_keeps_running_while_one_is_active(self):
        gone = channel("Gone", end=TODAY - timedelta(days=2))
        live = channel("Live")
        ad = self.ad("Two channels", end=None, channels=[gone, live])
        expire_due()
        self.assertEqual(self.status_of(gone), "phaseout")
        self.assertEqual(self.status_of(ad), "active")

    def test_ad_with_an_end_date_but_no_expiry_is_ended(self):
        live = channel("Live")
        ad = self.ad("Old row", end=TODAY - timedelta(days=4), channels=[live])
        Advertisement.objects.filter(pk=ad.pk).update(expiry_at=None)
        expire_due()
        self.assertEqual(self.status_of(ad), "phaseout")


class JobNotifiesOnceTests(JobTestCase):

    def test_owners_of_ended_ads_are_notified_once(self):
        gone = channel("Gone", end=TODAY - timedelta(days=2))
        ad = self.ad("Notify me", channels=[gone])
        with patch("api.tasks.notify_phased_out_ads") as notify:
            update_channel_status()
            update_channel_status()  # a second run finds nothing new
        notify.assert_called_once_with([ad.id])


@override_settings(ALLOWED_HOSTS=["*"], API_SECRET_KEY=API_SECRET_KEY)
class CatchUpOnRequestTests(JobTestCase):
    """The API ends due channels itself, so it does not depend on the scheduler."""

    def setUp(self):
        super().setUp()
        expiry.reset_throttle()
        self.addCleanup(expiry.reset_throttle)

    def request(self):
        return Client().post("/graphql", data=json.dumps({"query": "{ __typename }"}),
                             content_type="application/json", HTTP_X_API_SECRET=API_SECRET_KEY)

    @override_settings(EXPIRE_ON_REQUEST=True)
    def test_the_first_request_ends_a_channel_that_is_past_its_end_date(self):
        ended = channel("Eat Organics", end=TODAY - timedelta(days=2))
        self.assertEqual(self.request().status_code, 200)
        self.assertEqual(self.status_of(ended), "phaseout")

    @override_settings(EXPIRE_ON_REQUEST=True)
    def test_it_runs_at_most_once_a_minute(self):
        with patch("api.scheduler.update_channel_status") as job:
            self.request()
            self.request()
            self.request()
        self.assertEqual(job.call_count, 1)
        expiry.reset_throttle()
        with patch("api.scheduler.update_channel_status") as job:
            self.request()
        self.assertEqual(job.call_count, 1)

    @override_settings(EXPIRE_ON_REQUEST=True)
    def test_a_failure_in_the_job_never_breaks_the_request(self):
        with patch("api.expiry.expire_due", side_effect=RuntimeError("db down")):
            self.assertEqual(self.request().status_code, 200)

    @override_settings(EXPIRE_ON_REQUEST=False)
    def test_it_can_be_switched_off(self):
        ended = channel("Eat Organics", end=TODAY - timedelta(days=2))
        self.request()
        self.assertEqual(self.status_of(ended), "active")
