"""An admin can end any channel at any point, and the businesses are told."""
import json
from datetime import date, timedelta
from decimal import Decimal

from django.test import Client, TestCase, override_settings

from api.models import (Advertisement, AdvertisementChannel, AdvertisementChannelAssignment, Notification, User)
from api.utils import API_SECRET_KEY, generate_jwt_token

END = """
mutation($id: Int!, $reason: String) {
  endAdvertisementChannel(channelId: $id, reason: $reason) { id message }
}
"""
TODAY = date.today()


@override_settings(ALLOWED_HOSTS=["*"], API_SECRET_KEY=API_SECRET_KEY)
class EndChannelTests(TestCase):

    def make_user(self, email, role):
        u = User.objects.create_user(email=email, password="password")
        u.role, u.is_active = role, True
        u.save()
        return u

    def setUp(self):
        self.admin = self.make_user("admin@example.com", "admin")
        self.owner_a = self.make_user("a@example.com", "business")
        self.owner_b = self.make_user("b@example.com", "business")
        self.bystander = self.make_user("c@example.com", "business")

    def channel(self, name="Eat Organics", start=None, end=None, status="active"):
        return AdvertisementChannel.objects.create(
            channel_name=name, city="Toronto", province="Ontario", locality="x", latitude=43.65,
            longitude=-79.38, price_per_day=10, start_date=start or TODAY - timedelta(days=10),
            end_date=end, status=status, timezone="America/Toronto")

    def ad(self, owner, name, channels, start=None, end=None, status="active"):
        ad = Advertisement.objects.create(
            user=owner, advertisment_name=name, start_date=start or TODAY - timedelta(days=5),
            end_date=end, advertisment_cost=Decimal("0"), advertisement_status=status)
        for ch in channels:
            AdvertisementChannelAssignment.objects.create(advertisement=ad, advertisement_channel=ch)
        return ad

    def call(self, user, channel, reason=None):
        token = generate_jwt_token(user)["access"]
        return Client().post(
            "/graphql",
            data=json.dumps({"query": END, "variables": {"id": channel.id, "reason": reason}}),
            content_type="application/json",
            HTTP_X_API_SECRET=API_SECRET_KEY, HTTP_AUTHORIZATION=f"Bearer {token}").json()

    def fresh(self, *objs):
        for o in objs:
            o.refresh_from_db()

    # ---- the channel itself -------------------------------------------------
    def test_admin_ends_a_channel_with_no_end_date(self):
        ch = self.channel(end=None)
        result = self.call(self.admin, ch)
        self.assertNotIn("errors", result, result)
        self.fresh(ch)
        self.assertEqual(ch.status, "phaseout")
        self.assertEqual(ch.end_date, TODAY)  # today still counts as a running day
        self.assertIsNotNone(ch.expiry_at)

    def test_admin_ends_a_channel_whose_end_date_is_far_away(self):
        ch = self.channel(end=TODAY + timedelta(days=90))
        self.assertNotIn("errors", self.call(self.admin, ch))
        self.fresh(ch)
        self.assertEqual((ch.status, ch.end_date), ("phaseout", TODAY))

    def test_a_channel_that_has_not_started_is_cancelled_and_never_billed(self):
        ch = self.channel(start=TODAY + timedelta(days=5), end=TODAY + timedelta(days=20))
        self.assertNotIn("errors", self.call(self.admin, ch))
        self.fresh(ch)
        self.assertEqual(ch.status, "phaseout")
        self.assertLess(ch.end_date, ch.start_date)  # no day of it is ever billed

    def test_only_admins_can_end_a_channel(self):
        ch = self.channel()
        result = self.call(self.owner_a, ch)
        self.assertIn("Only admins", json.dumps(result["errors"]))
        self.fresh(ch)
        self.assertEqual(ch.status, "active")

    def test_a_channel_that_already_ended_cannot_be_ended_again(self):
        ch = self.channel(status="phaseout", end=TODAY - timedelta(days=3))
        self.assertIn("already ended", json.dumps(self.call(self.admin, ch)["errors"]))

    def test_unknown_channel_is_an_error(self):
        ghost = AdvertisementChannel(id=999999)
        self.assertIn("not found", json.dumps(self.call(self.admin, ghost)["errors"]))

    # ---- the ads ------------------------------------------------------------
    def test_an_ad_on_only_this_channel_ends_with_it(self):
        ch = self.channel()
        ad = self.ad(self.owner_a, "Only here", [ch], end=TODAY + timedelta(days=30))
        self.call(self.admin, ch)
        self.fresh(ad)
        self.assertEqual(ad.advertisement_status, "phaseout")

    def test_an_ad_that_also_runs_on_another_channel_carries_on_there(self):
        ch, other = self.channel(), self.channel("Other", end=TODAY + timedelta(days=60))
        ad = self.ad(self.owner_a, "Two channels", [ch, other], end=TODAY + timedelta(days=30))
        self.call(self.admin, ch)
        self.fresh(ad)
        self.assertEqual(ad.advertisement_status, "active")

    def test_an_ad_running_past_the_new_end_is_cut_back_to_it(self):
        ch = self.channel()
        ad = self.ad(self.owner_a, "Long", [ch], end=TODAY + timedelta(days=30))
        self.call(self.admin, ch)
        self.fresh(ad)
        self.assertEqual(ad.end_date, TODAY)

    def test_ads_on_other_channels_are_untouched(self):
        ch, other = self.channel(), self.channel("Other")
        elsewhere = self.ad(self.bystander, "Elsewhere", [other], end=TODAY + timedelta(days=30))
        self.call(self.admin, ch)
        self.fresh(elsewhere, other)
        self.assertEqual((other.status, elsewhere.advertisement_status), ("active", "active"))

    # ---- the notifications --------------------------------------------------
    def test_each_business_with_an_ad_in_the_channel_gets_one_notification(self):
        ch = self.channel()
        self.ad(self.owner_a, "A one", [ch])
        self.ad(self.owner_a, "A two", [ch])
        self.ad(self.owner_b, "B one", [ch])
        self.call(self.admin, ch, reason="Closing this region")

        mine = Notification.objects.filter(notification_type="channel_ended_by_admin")
        self.assertEqual(mine.filter(recipient=self.owner_a).count(), 1)
        self.assertEqual(mine.filter(recipient=self.owner_b).count(), 1)
        self.assertEqual(mine.filter(recipient=self.bystander).count(), 0)
        note = mine.get(recipient=self.owner_a)
        self.assertEqual(note.channel_id, ch.id)
        self.assertIn("Eat Organics", note.title)
        self.assertIn("Closing this region", note.message)
        self.assertIn("A one", note.message)
        self.assertIn("A two", note.message)

    def test_the_notification_says_which_ads_ended_and_which_carry_on(self):
        ch, other = self.channel(), self.channel("Other", end=TODAY + timedelta(days=60))
        self.ad(self.owner_a, "Ends here", [ch])
        self.ad(self.owner_a, "Carries on", [ch, other])
        self.call(self.admin, ch)
        message = Notification.objects.get(recipient=self.owner_a, notification_type="channel_ended_by_admin").message
        self.assertIn('"Ends here" has ended', message)
        self.assertIn('"Carries on" continues on your other channels', message)

    def test_a_channel_nobody_advertised_in_ends_without_notifications(self):
        ch = self.channel()
        result = self.call(self.admin, ch)
        self.assertNotIn("errors", result, result)
        self.assertEqual(Notification.objects.filter(notification_type="channel_ended_by_admin").count(), 0)

    def test_ads_that_had_already_ended_are_not_part_of_it(self):
        ch = self.channel()
        self.ad(self.owner_b, "Done long ago", [ch], status="phaseout", end=TODAY - timedelta(days=9))
        self.call(self.admin, ch)
        self.assertFalse(Notification.objects.filter(recipient=self.owner_b).exists())

    def test_no_notification_is_sent_when_the_end_is_refused(self):
        ch = self.channel()
        self.ad(self.owner_a, "A", [ch])
        self.call(self.owner_a, ch)  # not an admin
        self.assertEqual(Notification.objects.count(), 0)
