"""When a business's profile counts as complete.

The same fields the portal asks for in "Complete Profile" (the frontend's
isBusinessProfileComplete / getMissingBusinessProfileFields). The billing card is
not part of it: it is added after the admin approves the business.
"""


def missing_profile_fields(profile) -> list:
    """Names of the profile fields a business has not filled in yet; empty means complete."""
    if profile is None:
        return ["Business profile"]
    checks = [
        ("Business category", profile.category_id),
        ("Business subcategories", profile.subcategories),
        ("Business name", profile.business_name),
        ("Description", profile.description),
        ("Logo", profile.logo_url),
        ("Address", profile.address),
        ("City", profile.city),
        ("Province", profile.state),
        ("Postal code", profile.zip_code),
        ("Map location", profile.latitude and profile.longitude),
        ("Phone number", profile.phone),
        ("Payment options", profile.payment_methods),
        ("Business hours", profile.business_hours.exists()),
    ]
    return [label for label, value in checks if not value]


def is_profile_complete(profile) -> bool:
    return not missing_profile_fields(profile)
