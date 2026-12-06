"""A business can have a Main Photo (coverImage) plus up to 4 more cover photos."""
import json

from django.test import Client, TestCase, override_settings

from api.models import BusinessProfile, User
from api.utils import API_SECRET_KEY, generate_jwt_token

UPDATE = """
mutation($input: BusinessProfileUpdateInput!) {
  updateBusinessProfile(input: $input) { coverImage }
}
"""
READ = "query { getBusinessProfile { coverImage extraCoverImages } }"


def photo(n):
    return f"https://bucket.example.com/cover-{n}.jpg"


@override_settings(ALLOWED_HOSTS=["*"], API_SECRET_KEY=API_SECRET_KEY)
class CoverPhotoTests(TestCase):

    def setUp(self):
        self.user = User.objects.create_user(email="shop@example.com", password="password")
        self.user.role = "business"
        self.user.is_active = True
        self.user.save()
        self.profile = BusinessProfile.objects.create(user=self.user, business_name="Shop")

    def call(self, query, variables=None):
        token = generate_jwt_token(self.user)["access"]
        return Client().post(
            "/graphql",
            data=json.dumps({"query": query, "variables": variables or {}}),
            content_type="application/json",
            HTTP_X_API_SECRET=API_SECRET_KEY,
            HTTP_AUTHORIZATION=f"Bearer {token}",
        ).json()

    def test_main_photo_plus_four_more_are_saved_in_order(self):
        extras = [photo(i) for i in range(2, 6)]
        result = self.call(UPDATE, {"input": {"coverImage": photo(1), "extraCoverImages": extras}})
        self.assertNotIn("errors", result, result)
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.cover_image, photo(1))
        self.assertEqual(self.profile.extra_cover_images, extras)
        read = self.call(READ)["data"]["getBusinessProfile"]
        self.assertEqual(read["coverImage"], photo(1))
        self.assertEqual(read["extraCoverImages"], extras)

    def test_more_than_five_photos_are_refused(self):
        result = self.call(UPDATE, {"input": {"extraCoverImages": [photo(i) for i in range(2, 7)]}})
        self.assertIn("up to 5 cover photos", json.dumps(result), result)
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.extra_cover_images, [])

    def test_non_https_photo_is_refused(self):
        result = self.call(UPDATE, {"input": {"extraCoverImages": ["javascript:alert(1)"]}})
        self.assertIn("uploaded images", json.dumps(result), result)

    def test_sending_a_shorter_list_removes_photos(self):
        self.profile.extra_cover_images = [photo(2), photo(3)]
        self.profile.save()
        self.call(UPDATE, {"input": {"extraCoverImages": [photo(3)]}})
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.extra_cover_images, [photo(3)])

    def test_leaving_the_field_out_keeps_the_photos(self):
        self.profile.extra_cover_images = [photo(2)]
        self.profile.save()
        self.call(UPDATE, {"input": {"description": "new text"}})
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.extra_cover_images, [photo(2)])
