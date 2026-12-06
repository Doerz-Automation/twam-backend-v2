from django.db import migrations

from api.master_clock import compute_master_clock_expiry


def backfill(apps, schema_editor):
    """Channels and ads that have an end_date but no expiry_at never expire: the
    scheduler only looks at expiry_at. Give them the one their end_date implies."""
    for name in ("AdvertisementChannel", "Advertisement"):
        Model = apps.get_model("api", name)
        rows = Model.objects.filter(end_date__isnull=False, expiry_at__isnull=True)
        for pk, end_date in list(rows.values_list("pk", "end_date")):
            Model.objects.filter(pk=pk).update(expiry_at=compute_master_clock_expiry(end_date))


class Migration(migrations.Migration):

    dependencies = [
        ("api", "0010_business_extra_cover_images"),
    ]

    operations = [
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
