import os
import subprocess
import sys
import tempfile
from datetime import datetime, timezone as dt_timezone
from decimal import Decimal
from pathlib import Path

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from inventory.models import Product, StockEvent
from .models import HouseholdSettings
from .services import get_effective_timezone_name, update_household_timezone

User = get_user_model()


class HealthAndPWATests(TestCase):
    def test_health_endpoint_accessible_without_users(self):
        response = self.client.get(reverse("core:health"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    def test_manifest_accessible_without_users(self):
        response = self.client.get(reverse("core:manifest"))
        self.assertEqual(response.status_code, 200)
        self.assertIn("application/manifest+json", response["Content-Type"])
        data = response.json()
        self.assertEqual(data["name"], "Horreum")
        self.assertEqual(data["display"], "standalone")
        self.assertEqual(data["start_url"], "/")
        self.assertGreaterEqual(len(data["icons"]), 3)

    def test_service_worker_accessible_without_users(self):
        response = self.client.get(reverse("core:sw"))
        self.assertEqual(response.status_code, 200)
        self.assertIn("application/javascript", response["Content-Type"])
        self.assertEqual(response["Service-Worker-Allowed"], "/")


class FirstRunSetupTests(TestCase):
    def test_redirects_to_setup_when_no_users_exist(self):
        for name in ("core:dashboard", "core:login", "locations:list", "inventory:list", "shopping:list"):
            with self.subTest(url_name=name):
                response = self.client.get(reverse(name))
                self.assertRedirects(response, reverse("core:setup"))

    def test_setup_creates_superuser_and_blocks_revisit(self):
        response = self.client.post(
            reverse("core:setup"),
            {
                "username": "owner",
                "email": "owner@example.com",
                "password": "Str0ng!Password#2026",
                "password_confirm": "Str0ng!Password#2026",
            },
        )
        self.assertRedirects(response, reverse("core:dashboard"))

        user = User.objects.get(username="owner")
        self.assertTrue(user.is_superuser)
        self.assertTrue(user.is_staff)
        self.assertEqual(user.email, "owner@example.com")

        # Authenticated user revisiting /setup/ goes to dashboard
        revisit = self.client.get(reverse("core:setup"))
        self.assertRedirects(revisit, reverse("core:dashboard"))

        # Logged out user revisiting /setup/ goes to login
        self.client.post(reverse("core:logout"))
        revisit_logged_out = self.client.get(reverse("core:setup"))
        self.assertRedirects(revisit_logged_out, reverse("core:login"))

    def test_setup_rejects_mismatched_passwords(self):
        response = self.client.post(
            reverse("core:setup"),
            {
                "username": "owner",
                "password": "Str0ng!Password#2026",
                "password_confirm": "Different!Password#2026",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(User.objects.exists())
        self.assertContains(response, "Passwords do not match.")


class AuthAndHouseholdTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(
            username="admin",
            email="admin@example.com",
            password="Admin!Password#1",
        )
        self.member = User.objects.create_user(
            username="partner",
            password="Partner!Password#1",
        )

    def test_protected_routes_require_login(self):
        for name in (
            "core:dashboard",
            "core:settings",
            "locations:list",
            "locations:scan",
            "inventory:list",
            "shopping:list",
        ):
            with self.subTest(url_name=name):
                url = reverse(name)
                response = self.client.get(url)
                self.assertRedirects(response, f"{reverse('core:login')}?next={url}")

    def test_login_and_post_logout(self):
        response = self.client.post(
            reverse("core:login"),
            {"username": "partner", "password": "Partner!Password#1"},
        )
        self.assertRedirects(response, reverse("core:dashboard"))

        # GET logout must not be allowed
        get_logout = self.client.get(reverse("core:logout"))
        self.assertEqual(get_logout.status_code, 405)

        # POST logout succeeds
        post_logout = self.client.post(reverse("core:logout"))
        self.assertRedirects(post_logout, reverse("core:login"))

    def test_non_staff_cannot_manage_household_users(self):
        self.client.force_login(self.member)
        add_res = self.client.post(
            reverse("core:user_add"),
            {"username": "guest", "password": "Guest!Password#1"},
        )
        self.assertEqual(add_res.status_code, 403)

        del_res = self.client.post(reverse("core:user_delete", args=[self.admin.pk]))
        self.assertEqual(del_res.status_code, 403)
        self.assertTrue(User.objects.filter(pk=self.admin.pk).exists())

    def test_staff_add_and_delete_user_htmx(self):
        self.client.force_login(self.admin)

        add_res = self.client.post(
            reverse("core:user_add"),
            {"username": "kid", "password": "Kid!Password#123", "is_staff": ""},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(add_res.status_code, 200)
        self.assertContains(add_res, "kid")
        kid = User.objects.get(username="kid")
        self.assertFalse(kid.is_staff)

        del_res = self.client.post(
            reverse("core:user_delete", args=[kid.pk]),
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(del_res.status_code, 200)
        self.assertNotContains(del_res, "kid")
        self.assertFalse(User.objects.filter(pk=kid.pk).exists())

    def test_staff_add_and_delete_user_regular_redirect(self):
        self.client.force_login(self.admin)

        add_res = self.client.post(
            reverse("core:user_add"),
            {"username": "roommate", "password": "Roommate!Password#1", "is_staff": "on"},
        )
        self.assertRedirects(add_res, reverse("core:settings"))
        roommate = User.objects.get(username="roommate")
        self.assertTrue(roommate.is_staff)

        del_res = self.client.post(reverse("core:user_delete", args=[roommate.pk]))
        self.assertRedirects(del_res, reverse("core:settings"))
        self.assertFalse(User.objects.filter(pk=roommate.pk).exists())

    def test_cannot_delete_self_or_last_superuser(self):
        self.client.force_login(self.admin)
        self_del = self.client.post(
            reverse("core:user_delete", args=[self.admin.pk]),
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(self_del.status_code, 400)
        self.assertContains(self_del, "cannot remove your own account", status_code=400)
        self.assertTrue(User.objects.filter(pk=self.admin.pk).exists())

        # Promote partner to staff (not superuser) and try deleting the sole superuser
        self.member.is_staff = True
        self.member.save(update_fields=["is_staff"])
        self.client.force_login(self.member)
        last_super_del = self.client.post(
            reverse("core:user_delete", args=[self.admin.pk]),
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(last_super_del.status_code, 400)
        self.assertContains(last_super_del, "last remaining superuser", status_code=400)
        self.assertTrue(User.objects.filter(pk=self.admin.pk).exists())


class SecretKeyPersistenceTests(TestCase):
    def test_auto_generated_secret_key_persists_in_data_dir(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            env = os.environ.copy()
            env.pop("SECRET_KEY", None)
            env["HORREUM_DATA_DIR"] = tmpdir
            env["DJANGO_SETTINGS_MODULE"] = "horreum.settings"

            cmd = [
                sys.executable,
                "-c",
                "from django.conf import settings; print(settings.SECRET_KEY)",
            ]
            first = subprocess.run(cmd, env=env, capture_output=True, text=True, check=True)
            second = subprocess.run(cmd, env=env, capture_output=True, text=True, check=True)

            key_file = Path(tmpdir) / ".secret_key"
            self.assertTrue(key_file.exists())
            first_key = first.stdout.strip()
            second_key = second.stdout.strip()
            self.assertTrue(len(first_key) >= 40)
            self.assertEqual(first_key, second_key)
            self.assertEqual(first_key, key_file.read_text(encoding="utf-8").strip())


class TimezoneAndToastOverlayTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser(
            username="owner",
            email="owner@example.com",
            password="Owner!Password#1",
        )
        self.client.force_login(self.user)

    def test_timezone_defaults_updates_and_rejects_invalid(self):
        self.assertEqual(get_effective_timezone_name(), "UTC")

        settings_page = self.client.get(reverse("core:settings"))
        self.assertEqual(settings_page.status_code, 200)
        self.assertContains(settings_page, "Display &amp; Timezone")
        self.assertContains(settings_page, "UTC (UTC+00:00)")
        self.assertContains(settings_page, 'id="toast-region"')

        # Valid timezone update renders overlay toast
        res = self.client.post(
            reverse("core:timezone_update"),
            {"timezone": "Asia/Tokyo"},
            follow=True,
        )
        self.assertRedirects(res, reverse("core:settings"))
        self.assertEqual(get_effective_timezone_name(), "Asia/Tokyo")
        self.assertEqual(HouseholdSettings.objects.get(pk=1).timezone, "Asia/Tokyo")
        self.assertContains(res, "Display timezone set to Asia/Tokyo.")
        self.assertContains(res, "Asia/Tokyo (UTC+09:00)")
        self.assertContains(res, 'id="toast-region"')

        # Invalid timezone is rejected without altering saved value
        bad_res = self.client.post(
            reverse("core:timezone_update"),
            {"timezone": "Mars/Olympus_Mons"},
            follow=True,
        )
        self.assertRedirects(bad_res, reverse("core:settings"))
        self.assertEqual(get_effective_timezone_name(), "Asia/Tokyo")
        self.assertContains(bad_res, "toast-error")

    def test_utc_storage_and_localized_display_across_timezones(self):
        product = Product.objects.create(name="Coffee", unit=Product.Unit.PACK)
        fixed_utc = datetime(2026, 6, 15, 22, 30, tzinfo=dt_timezone.utc)
        event = StockEvent.objects.create(
            product=product,
            action=StockEvent.Action.ADD,
            delta=Decimal("2.00"),
            user=self.user,
        )
        StockEvent.objects.filter(pk=event.pk).update(created_at=fixed_utc)

        detail_url = reverse("inventory:product_detail", args=[product.pk])
        dashboard_url = reverse("core:dashboard")

        cases = [
            ("UTC", "Jun 15, 22:30"),
            ("Asia/Tokyo", "Jun 16, 07:30"),
            ("America/New_York", "Jun 15, 18:30"),
        ]
        for tz_name, expected in cases:
            with self.subTest(timezone=tz_name):
                update_household_timezone(tz_name)
                dash = self.client.get(dashboard_url)
                detail = self.client.get(detail_url)
                self.assertContains(dash, expected)
                self.assertContains(detail, expected)

                # Middleware must deactivate request timezone afterwards
                self.assertIsNone(timezone._active.value if hasattr(timezone._active, "value") else None)

                # Stored UTC timestamp remains unchanged
                event.refresh_from_db()
                self.assertEqual(event.created_at, fixed_utc)

    def test_timezone_update_requires_login(self):
        self.client.logout()
        url = reverse("core:timezone_update")
        res = self.client.post(url, {"timezone": "Europe/Berlin"})
        self.assertRedirects(res, f"{reverse('core:login')}?next={url}")
