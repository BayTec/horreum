import hashlib
import hmac
import io
import json
import os
import subprocess
import sys
import tempfile
import tomllib
from datetime import datetime, timedelta, timezone as dt_timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.management import call_command
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone, translation

from horreum import __version__
from inventory.models import Product, StockEvent, StockLot
from locations.models import Location
from shopping.models import ShoppingListItem
from .models import ApiToken, HouseholdSettings, NotificationDispatch, NotifiedLotState, SavedRecipe, UserPreference
from .notifications import run_expiration_notifications, send_test_notification
from .services import (
    format_localized_quantity,
    format_price,
    format_unit_price,
    get_effective_household_language_code,
    get_user_language_code,
    update_household_currency,
    update_household_language,
    update_household_timezone,
    update_user_language,
)
from .notifications import (
    build_expiration_digest,
    run_expiration_notifications,
    send_email_alert,
    send_ntfy,
    send_webhook,
)
from .services import (
    format_price,
    format_unit_price,
    get_effective_currency_code,
    get_effective_timezone_name,
    get_household_settings,
    update_household_currency,
    update_household_timezone,
)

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


class ExpirationNotificationsTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(
            username="admin",
            email="admin@example.com",
            password="Admin!Password#1",
        )
        self.member = User.objects.create_user(
            username="member",
            password="Member!Password#1",
        )
        self.client.force_login(self.admin)
        self.pantry = Location.objects.create(name="Pantry", kind=Location.Kind.ROOM, code="PANTRY")
        self.milk = Product.objects.create(name="Oat Milk", unit=Product.Unit.L)

    def _mock_ok_response(self):
        resp = MagicMock()
        resp.status = 200
        resp.__enter__.return_value = resp
        resp.__exit__.return_value = False
        return resp

    def test_notification_settings_permissions_validation_and_secrets(self):
        # Non-staff member cannot modify or test notifications
        self.client.force_login(self.member)
        self.assertEqual(self.client.post(reverse("core:notifications_update"), {}).status_code, 403)
        self.assertEqual(
            self.client.post(reverse("core:notifications_test"), {"channel": "ntfy"}).status_code,
            403,
        )
        self.assertEqual(self.client.post(reverse("core:notifications_run"), {}).status_code, 403)

        # Admin saves valid config with secrets
        self.client.force_login(self.admin)
        res = self.client.post(
            reverse("core:notifications_update"),
            {
                "openfoodfacts_enabled": "on",
                "notifications_enabled": "on",
                "notify_days_before": "5",
                "notify_include_expired": "on",
                "notify_check_hour": "9",
                "notify_cooldown_days": "2",
                "ntfy_enabled": "on",
                "ntfy_url": "https://ntfy.example.com/horreum-home",
                "ntfy_token": "tk_secret_1",
                "ntfy_priority": "high",
                "webhook_enabled": "on",
                "webhook_url": "https://hooks.example.com/alert",
                "webhook_secret": "wh_secret_1",
                "email_enabled": "",
                "email_recipients": "home@example.com, alex@example.com",
                "smtp_host": "smtp.example.com",
                "smtp_port": "587",
                "smtp_use_tls": "on",
                "smtp_password": "smtp_secret_1",
            },
            follow=True,
        )
        self.assertRedirects(res, reverse("core:settings"))
        cfg = get_household_settings()
        self.assertTrue(cfg.notifications_enabled)
        self.assertEqual(cfg.notify_days_before, 5)
        self.assertEqual(cfg.ntfy_token, "tk_secret_1")
        self.assertEqual(cfg.webhook_secret, "wh_secret_1")
        self.assertEqual(cfg.smtp_password, "smtp_secret_1")

        # Updating without secret inputs preserves stored secrets
        self.client.post(
            reverse("core:notifications_update"),
            {
                "openfoodfacts_enabled": "on",
                "notifications_enabled": "on",
                "notify_days_before": "7",
                "notify_include_expired": "on",
                "notify_check_hour": "9",
                "notify_cooldown_days": "3",
                "ntfy_enabled": "on",
                "ntfy_url": "https://ntfy.example.com/horreum-home",
                "ntfy_token": "",
                "ntfy_priority": "default",
                "webhook_enabled": "on",
                "webhook_url": "https://hooks.example.com/alert",
                "webhook_secret": "",
                "smtp_port": "587",
                "smtp_use_tls": "on",
            },
        )
        cfg.refresh_from_db()
        self.assertEqual(cfg.notify_days_before, 7)
        self.assertEqual(cfg.ntfy_token, "tk_secret_1")
        self.assertEqual(cfg.webhook_secret, "wh_secret_1")
        self.assertEqual(cfg.smtp_password, "smtp_secret_1")

        # Clear checkbox removes saved token
        self.client.post(
            reverse("core:notifications_update"),
            {
                "notifications_enabled": "on",
                "notify_days_before": "7",
                "notify_check_hour": "9",
                "notify_cooldown_days": "3",
                "ntfy_enabled": "on",
                "ntfy_url": "https://ntfy.example.com/horreum-home",
                "clear_ntfy_token": "on",
                "ntfy_priority": "default",
                "smtp_port": "587",
                "smtp_use_tls": "on",
            },
        )
        cfg.refresh_from_db()
        self.assertEqual(cfg.ntfy_token, "")

        # Enabling TLS + SSL simultaneously is rejected
        bad_res = self.client.post(
            reverse("core:notifications_update"),
            {
                "notify_days_before": "7",
                "notify_check_hour": "9",
                "notify_cooldown_days": "3",
                "smtp_port": "465",
                "smtp_use_tls": "on",
                "smtp_use_ssl": "on",
            },
            follow=True,
        )
        self.assertContains(bad_res, "toast-error")

    def test_channel_senders_ntfy_webhook_and_email(self):
        cfg = get_household_settings()
        cfg.ntfy_url = "https://ntfy.example.com/horreum"
        cfg.ntfy_token = "tok123"
        cfg.ntfy_priority = HouseholdSettings.NtfyPriority.HIGH
        cfg.webhook_url = "https://hooks.example.com/horreum"
        cfg.webhook_secret = "signing-key"
        cfg.email_recipients = "household@example.com"
        cfg.smtp_host = "smtp.example.com"
        cfg.smtp_from_email = "horreum@example.com"
        cfg.save()

        today = timezone.localdate()
        lot = StockLot.objects.create(
            product=self.milk,
            location=self.pantry,
            quantity=Decimal("2.00"),
            expires_at=today + timedelta(days=2),
        )
        entries = [
            {
                "lot": lot,
                "days_until_expiry": 2,
                "stage": NotifiedLotState.AlertStage.EXPIRING,
            }
        ]
        now = timezone.now()
        digest = build_expiration_digest(entries, tz_name="UTC", now=now)

        # ntfy headers + Bearer auth
        captured_ntfy = {}
        def fake_ntfy(req, timeout=10.0):
            captured_ntfy["headers"] = dict(req.header_items())
            captured_ntfy["body"] = req.data.decode("utf-8")
            return self._mock_ok_response()

        with patch("core.notifications.urllib.request.urlopen", side_effect=fake_ntfy):
            send_ntfy(cfg, digest)
        self.assertEqual(captured_ntfy["headers"]["Authorization"], "Bearer tok123")
        self.assertEqual(captured_ntfy["headers"]["Priority"], "high")
        self.assertIn("Oat Milk", captured_ntfy["body"])

        # webhook JSON + HMAC signature
        captured_hook = {}
        def fake_hook(req, timeout=10.0):
            captured_hook["headers"] = dict(req.header_items())
            captured_hook["data"] = req.data
            return self._mock_ok_response()

        with patch("core.notifications.urllib.request.urlopen", side_effect=fake_hook):
            send_webhook(cfg, digest)
        expected_sig = hmac.new(b"signing-key", captured_hook["data"], hashlib.sha256).hexdigest()
        self.assertEqual(captured_hook["headers"]["X-horreum-signature"], f"sha256={expected_sig}")
        hook_json = json.loads(captured_hook["data"].decode("utf-8"))
        self.assertEqual(hook_json["event"], "expiration_alert")
        self.assertIn("text", hook_json)
        self.assertIn("content", hook_json)
        self.assertEqual(len(hook_json["lots"]), 1)

        # email multipart (text + html)
        send_email_alert(cfg, digest)
        self.assertEqual(len(mail.outbox), 1)
        sent_mail = mail.outbox[0]
        self.assertEqual(sent_mail.to, ["household@example.com"])
        self.assertIn("Oat Milk", sent_mail.body)
        self.assertTrue(len(sent_mail.alternatives) == 1)
        self.assertEqual(sent_mail.alternatives[0][1], "text/html")

    def test_scheduler_hour_cooldown_escalation_and_partial_failure(self):
        update_household_timezone("Asia/Tokyo")
        cfg = get_household_settings()
        cfg.notifications_enabled = True
        cfg.notify_days_before = 7
        cfg.notify_include_expired = True
        cfg.notify_check_hour = 8
        cfg.notify_cooldown_days = 3
        cfg.ntfy_enabled = True
        cfg.ntfy_url = "https://ntfy.example.com/topic"
        cfg.webhook_enabled = True
        cfg.webhook_url = "https://hooks.example.com/topic"
        cfg.email_enabled = True
        cfg.email_recipients = "user@example.com"
        cfg.smtp_host = "smtp.example.com"
        cfg.save()

        # 2026-06-15 22:00 UTC is 2026-06-16 07:00 Asia/Tokyo (before check hour 8)
        early_utc = datetime(2026, 6, 15, 22, 0, tzinfo=dt_timezone.utc)
        lot = StockLot.objects.create(
            product=self.milk,
            location=self.pantry,
            quantity=Decimal("1.00"),
            expires_at=datetime(2026, 6, 18).date(),
        )
        skipped_early = run_expiration_notifications(now=early_utc)
        self.assertTrue(skipped_early["skipped"])
        self.assertEqual(skipped_early["reason"], "before_check_hour")

        # 2026-06-15 23:30 UTC is 2026-06-16 08:30 Asia/Tokyo -> runs!
        # Simulate webhook failing while ntfy & email succeed
        due_utc = datetime(2026, 6, 15, 23, 30, tzinfo=dt_timezone.utc)

        def fake_urlopen(req, timeout=10.0):
            if "hooks.example.com" in req.full_url:
                raise RuntimeError("webhook timeout")
            return self._mock_ok_response()

        with patch("core.notifications.urllib.request.urlopen", side_effect=fake_urlopen):
            res_first = run_expiration_notifications(now=due_utc)
        self.assertFalse(res_first["skipped"])
        statuses = {r["channel"]: r["status"] for r in res_first["results"]}
        self.assertEqual(statuses["ntfy"], "sent")
        self.assertEqual(statuses["webhook"], "failed")
        self.assertEqual(statuses["email"], "sent")

        # Second run same Tokyo day skips due to daily guard
        skipped_same_day = run_expiration_notifications(now=due_utc + timedelta(minutes=30))
        self.assertTrue(skipped_same_day["skipped"])
        self.assertEqual(skipped_same_day["reason"], "already_checked_today")

        # Next day (still within 3-day cooldown): ntfy/email skip, webhook retries because it failed
        next_day_utc = due_utc + timedelta(days=1)
        with patch("core.notifications.urllib.request.urlopen", return_value=self._mock_ok_response()):
            res_next = run_expiration_notifications(now=next_day_utc)
        next_statuses = {r["channel"]: r["status"] for r in res_next["results"]}
        self.assertEqual(next_statuses["ntfy"], "skipped")
        self.assertEqual(next_statuses["email"], "skipped")
        self.assertEqual(next_statuses["webhook"], "sent")

        # Expiry escalation (expiring -> expired) re-alerts immediately even inside cooldown
        escalated_utc = datetime(2026, 6, 19, 0, 0, tzinfo=dt_timezone.utc)  # 2026-06-19 09:00 Tokyo
        with patch("core.notifications.urllib.request.urlopen", return_value=self._mock_ok_response()):
            res_esc = run_expiration_notifications(now=escalated_utc)
        esc_statuses = {r["channel"]: r["status"] for r in res_esc["results"]}
        self.assertEqual(esc_statuses["ntfy"], "sent")
        self.assertEqual(esc_statuses["email"], "sent")

        # Changing expires_at re-alerts immediately
        lot.expires_at = datetime(2026, 6, 20).date()
        lot.save(update_fields=["expires_at"])
        with patch("core.notifications.urllib.request.urlopen", return_value=self._mock_ok_response()):
            res_changed = run_expiration_notifications(now=escalated_utc + timedelta(days=1))
        self.assertEqual({r["channel"]: r["status"] for r in res_changed["results"]}["ntfy"], "sent")

        # Management command dry-run with --force
        out = io.StringIO()
        call_command("send_expiry_alerts", "--force", "--dry-run", "--channel", "ntfy", stdout=out)
        self.assertIn("ntfy: dry_run", out.getvalue())

    def test_test_and_manual_run_views_log_dispatches(self):
        cfg = get_household_settings()
        cfg.ntfy_enabled = True
        cfg.ntfy_url = "https://ntfy.example.com/test-topic"
        cfg.save()

        with patch("core.notifications.urllib.request.urlopen", return_value=self._mock_ok_response()):
            test_res = self.client.post(
                reverse("core:notifications_test"),
                {"channel": "ntfy"},
                follow=True,
            )
        self.assertRedirects(test_res, reverse("core:settings"))
        self.assertContains(test_res, "Sent test notification via ntfy.")
        self.assertTrue(
            NotificationDispatch.objects.filter(
                channel=NotificationDispatch.Channel.NTFY,
                is_test=True,
                status=NotificationDispatch.Status.SENT,
            ).exists()
        )
        self.assertContains(test_res, "Recent Notification Log")

        StockLot.objects.create(
            product=self.milk,
            location=self.pantry,
            quantity=Decimal("1.00"),
            expires_at=timezone.localdate() + timedelta(days=1),
        )
        with patch("core.notifications.urllib.request.urlopen", return_value=self._mock_ok_response()):
            run_res = self.client.post(reverse("core:notifications_run"), follow=True)
        self.assertRedirects(run_res, reverse("core:settings"))
        self.assertContains(run_res, "Expiration check sent via 1 channel.")


class CurrencySettingsTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser(
            username="owner",
            email="owner@example.com",
            password="Owner!Password#1",
        )
        self.client.force_login(self.user)

    def test_currency_defaults_updates_and_rejects_invalid(self):
        self.assertEqual(get_effective_currency_code(), "EUR")
        settings_page = self.client.get(reverse("core:settings"))
        self.assertEqual(settings_page.status_code, 200)
        self.assertContains(settings_page, "Display currency")
        self.assertContains(settings_page, "EUR (€)")

        res = self.client.post(
            reverse("core:currency_update"),
            {"currency_code": "USD"},
            follow=True,
        )
        self.assertRedirects(res, reverse("core:settings"))
        self.assertEqual(get_effective_currency_code(), "USD")
        self.assertContains(res, "Display currency set to USD.")
        self.assertContains(res, "USD ($)")

        bad = self.client.post(
            reverse("core:currency_update"),
            {"currency_code": "INVALID"},
            follow=True,
        )
        self.assertRedirects(bad, reverse("core:settings"))
        self.assertEqual(get_effective_currency_code(), "USD")
        self.assertContains(bad, "toast-error")

    def test_format_price_and_unit_price_prefix_and_suffix_currencies(self):
        self.assertEqual(format_price(None, "EUR"), "—")
        self.assertEqual(format_price(Decimal("2.50"), "EUR"), "€2.50")
        self.assertEqual(format_price(Decimal("2.50"), "USD"), "$2.50")
        self.assertEqual(format_price(Decimal("3.20"), "CHF"), "CHF 3.20")
        self.assertEqual(format_price(Decimal("25.00"), "SEK"), "25.00 kr")
        self.assertEqual(format_unit_price(Decimal("0.0025"), "EUR"), "€0.0025")
        self.assertEqual(format_unit_price(Decimal("1.8900"), "EUR"), "€1.89")
        update_household_currency("GBP")
        self.assertEqual(format_price(Decimal("4.99")), "£4.99")

    def test_currency_update_requires_login(self):
        self.client.logout()
        res = self.client.post(reverse("core:currency_update"), {"currency_code": "USD"})
        self.assertEqual(res.status_code, 302)
        self.assertIn(reverse("core:login"), res["Location"])


class VersionSyncTests(TestCase):
    def test_pyproject_version_matches_package_version(self):
        pyproject_path = Path(__file__).resolve().parent.parent / "pyproject.toml"
        data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
        self.assertEqual(__version__, "1.6.0")
        self.assertEqual(data["project"]["version"], __version__)

    def test_settings_displays_current_version(self):
        user = User.objects.create_user(
            username="viewer",
            password="Viewer!Password#1",
        )
        self.client.force_login(user)
        res = self.client.get(reverse("core:settings"))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, f"v{__version__}")


class InternationalizationTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(
            username="admin_i18n",
            email="admin@example.com",
            password="Admin!Password#1",
        )
        self.member = User.objects.create_user(
            username="member_i18n",
            password="Member!Password#1",
        )

    def test_language_precedence_unauthenticated_and_authenticated(self):
        login_url = reverse("core:login")
        dash_url = reverse("core:dashboard")

        # Default English when no household/cookie/header set
        res = self.client.get(login_url)
        self.assertEqual(res.headers.get("Content-Language"), "en")
        self.assertContains(res, '<html lang="en">')
        self.assertContains(res, "Sign in")

        # Browser Accept-Language: de fallback on login
        res = self.client.get(login_url, HTTP_ACCEPT_LANGUAGE="de-DE,de;q=0.9,en;q=0.5")
        self.assertEqual(res.headers.get("Content-Language"), "de")
        self.assertContains(res, '<html lang="de">')
        self.assertContains(res, "Anmelden")

        # Household default language overrides browser Accept-Language
        update_household_language("de")
        res = self.client.get(login_url, HTTP_ACCEPT_LANGUAGE="en-US,en;q=0.9")
        self.assertEqual(res.headers.get("Content-Language"), "de")
        self.assertContains(res, "Anmelden")

        # Unauthenticated language cookie overrides household default on /login/
        cookie_res = self.client.post(
            reverse("core:set_language_cookie"),
            {"language": "en", "next": login_url},
        )
        self.assertRedirects(cookie_res, login_url)
        res = self.client.get(login_url)
        self.assertEqual(res.headers.get("Content-Language"), "en")
        self.assertContains(res, "Sign in")

        # Logged-in member follows household default (de) even with en cookie
        self.client.force_login(self.member)
        res = self.client.get(dash_url)
        self.assertEqual(res.headers.get("Content-Language"), "de")
        self.assertContains(res, '<html lang="de">')
        self.assertContains(res, "Startseite")

        # Per-user override (en) overrides household default (de)
        update_user_language(self.member, "en")
        res = self.client.get(dash_url)
        self.assertEqual(res.headers.get("Content-Language"), "en")
        self.assertContains(res, "Home")

        # Clearing per-user override falls back to household default (de)
        update_user_language(self.member, "")
        self.assertEqual(get_user_language_code(self.member), "")
        res = self.client.get(dash_url)
        self.assertEqual(res.headers.get("Content-Language"), "de")
        self.assertContains(res, "Startseite")

        # Middleware deactivates active language cleanly after request (falls back to default 'en')
        from django.utils.translation import trans_real
        self.assertIsNone(getattr(trans_real._active, "value", None))

    def test_language_update_permissions_and_views(self):
        # Non-staff member can update own language
        self.client.force_login(self.member)
        res = self.client.post(
            reverse("core:user_language_update"),
            {"language": "de"},
            follow=True,
        )
        self.assertRedirects(res, reverse("core:settings"))
        self.assertEqual(get_user_language_code(self.member), "de")
        self.assertContains(res, "Deine Sprache wurde auf Deutsch gesetzt.")

        # Non-staff member cannot update household default language
        res_forbidden = self.client.post(
            reverse("core:household_language_update"),
            {"language": "de"},
        )
        self.assertEqual(res_forbidden.status_code, 403)
        self.assertEqual(get_effective_household_language_code(), "en")

        # Admin can update household default language
        self.client.force_login(self.admin)
        res_admin = self.client.post(
            reverse("core:household_language_update"),
            {"language": "de"},
            follow=True,
        )
        self.assertRedirects(res_admin, reverse("core:settings"))
        self.assertEqual(get_effective_household_language_code(), "de")
        self.assertContains(res_admin, "Standardsprache des Haushalts auf Deutsch gesetzt.")

        # Admin can reset user language override back to household default
        res_reset = self.client.post(
            reverse("core:user_language_update"),
            {"language": ""},
            follow=True,
        )
        self.assertRedirects(res_reset, reverse("core:settings"))
        self.assertContains(res_reset, "Deine Sprache folgt nun dem Haushaltsstandard (Deutsch).")

    def test_german_setup_language_switcher(self):
        User.objects.all().delete()
        setup_url = reverse("core:setup")
        self.client.post(
            reverse("core:set_language_cookie"),
            {"language": "de", "next": setup_url},
        )
        res = self.client.get(setup_url)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.headers.get("Content-Language"), "de")
        self.assertContains(res, "Willkommen bei Horreum")
        self.assertContains(res, "Admin-Konto erstellen")

    def test_german_l10n_formatting_and_canonical_inputs(self):
        update_household_language("de")
        update_household_currency("EUR")
        update_household_timezone("UTC")

        loc = Location.objects.create(name="Pantry", kind=Location.Kind.SHELF, code="P1")
        prod = Product.objects.create(
            name="Hafermilch",
            unit=Product.Unit.L,
            min_quantity=Decimal("2.50"),
            default_location=loc,
        )
        lot = StockLot.objects.create(
            product=prod,
            location=loc,
            quantity=Decimal("1.50"),
            unit_price=Decimal("2.5000"),
            expires_at=datetime(2026, 12, 31).date(),
        )
        fixed_utc = datetime(2026, 6, 15, 22, 30, tzinfo=dt_timezone.utc)
        ev = StockEvent.objects.create(
            product=prod,
            location=loc,
            lot=lot,
            action=StockEvent.Action.ADD,
            delta=Decimal("1.50"),
            user=self.admin,
        )
        StockEvent.objects.filter(pk=ev.pk).update(created_at=fixed_utc)

        ShoppingListItem.objects.create(
            product=prod,
            name=prod.name,
            quantity=Decimal("1.50"),
            checked=True,
        )

        # Direct service formatting in German vs English
        with translation.override("de"):
            self.assertEqual(format_localized_quantity(Decimal("1.50")), "1,5")
            self.assertEqual(format_price(Decimal("2.50"), "EUR"), "2,50 €")
            self.assertEqual(format_price(Decimal("1234.50"), "EUR"), "1.234,50 €")
            self.assertEqual(format_unit_price(Decimal("0.0025"), "EUR"), "0,0025 €")

        with translation.override("en"):
            self.assertEqual(format_localized_quantity(Decimal("1.50")), "1.5")
            self.assertEqual(format_price(Decimal("2.50"), "EUR"), "€2.50")

        self.client.force_login(self.admin)

        # Dashboard: German text, event datetime, decimal quantity, short date
        dash = self.client.get(reverse("core:dashboard"))
        self.assertEqual(dash.status_code, 200)
        self.assertContains(dash, "Startseite")
        self.assertContains(dash, "15. Jun, 22:30")
        self.assertContains(dash, "1,5")
        self.assertContains(dash, "31.12.2026")

        # Product detail: German display values AND canonical dot-decimal inputs + ISO dates
        detail = self.client.get(reverse("inventory:product_detail", args=[prod.pk]))
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, "Chargen")
        self.assertContains(detail, "31.12.2026")
        self.assertContains(detail, "2,50 €")
        self.assertContains(detail, 'value="1.5"')
        self.assertContains(detail, 'max="1.5"')
        self.assertContains(detail, 'value="2026-12-31"')
        self.assertNotContains(detail, 'value="1,5"')
        self.assertNotContains(detail, 'max="1,5"')

        # Put-away: German UI AND canonical number input value
        put_away = self.client.get(reverse("shopping:put_away"))
        self.assertEqual(put_away.status_code, 200)
        self.assertContains(put_away, "Erledigte Artikel einräumen")
        self.assertContains(put_away, 'value="1.5"')
        self.assertNotContains(put_away, 'value="1,5"')

        # Smoke-check remaining key pages render cleanly in German
        for url in [
            reverse("core:settings"),
            reverse("inventory:list"),
            reverse("inventory:stats"),
            reverse("inventory:category_list"),
            reverse("locations:list"),
            reverse("locations:scan"),
            reverse("shopping:list"),
        ]:
            with self.subTest(url=url):
                r = self.client.get(url)
                self.assertEqual(r.status_code, 200)
                self.assertEqual(r.headers.get("Content-Language"), "de")
                self.assertContains(r, '<html lang="de">')

    def test_notifications_respect_household_language(self):
        update_household_language("de")
        update_household_timezone("UTC")
        cfg = HouseholdSettings.objects.get_or_create(pk=1)[0]
        cfg.notifications_enabled = True
        cfg.webhook_enabled = True
        cfg.webhook_url = "https://hooks.example.com/horreum"
        cfg.save()

        loc = Location.objects.create(name="Kühlschrank", code="K1")
        prod = Product.objects.create(name="Milch", unit=Product.Unit.L)
        exp_date = datetime(2026, 6, 18).date()
        StockLot.objects.create(
            product=prod,
            location=loc,
            quantity=Decimal("1.50"),
            expires_at=exp_date,
        )

        captured_digests = []

        def fake_webhook(settings_obj, digest):
            captured_digests.append(digest)

        with patch.dict(
            "core.notifications.CHANNEL_SENDERS",
            {NotificationDispatch.Channel.WEBHOOK: fake_webhook},
        ):
            run_expiration_notifications(
                force=True,
                now=datetime(2026, 6, 15, 10, 0, tzinfo=dt_timezone.utc),
            )
            send_test_notification("webhook")

        self.assertEqual(len(captured_digests), 2)
        alert_digest, test_digest = captured_digests
        self.assertIn("läuft bald ab", alert_digest["title"])
        self.assertIn("1,5 L", alert_digest["body"])
        self.assertIn("18.06.2026", alert_digest["body"])
        # Machine-readable webhook JSON keeps canonical ISO date & dot-decimal quantity
        lot_json = alert_digest["webhook_payload"]["lots"][0]
        self.assertEqual(lot_json["expires_at"], "2026-06-18")
        self.assertEqual(lot_json["quantity"], "1.5")

        self.assertEqual(test_digest["title"], "Horreum: Testbenachrichtigung")
        self.assertIn("korrekt eingerichtet", test_digest["body"])

    def test_compile_translations_check_passes(self):
        call_command("compile_translations", "--check")


class ApiTokensAndMealsUiTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(
            username="meals_admin",
            email="admin@example.com",
            password="Admin!Password#1",
        )
        self.member = User.objects.create_user(
            username="meals_member",
            password="Member!Password#1",
        )
        self.fridge = Location.objects.create(name="Fridge", code="FRDG")
        self.eggs = Product.objects.create(name="Eggs", unit=Product.Unit.PCS)
        self.cheese = Product.objects.create(name="Cheese", unit=Product.Unit.G)
        StockLot.objects.create(
            product=self.eggs,
            location=self.fridge,
            quantity=Decimal("6"),
            expires_at=timezone.localdate() + timedelta(days=2),
        )
        StockLot.objects.create(
            product=self.cheese,
            location=self.fridge,
            quantity=Decimal("200"),
            expires_at=timezone.localdate() + timedelta(days=5),
        )

    def test_api_token_create_one_time_reveal_and_revoke_permissions(self):
        self.client.force_login(self.member)
        res = self.client.post(
            reverse("core:api_token_create"),
            {"name": "Phone App", "scope": "read", "expires_in_days": "30"},
            follow=True,
        )
        self.assertRedirects(res, reverse("core:settings"))
        self.assertContains(res, "New token created")
        self.assertContains(res, "hrm_")
        token = ApiToken.objects.get(name="Phone App")

        # Raw token is cleared on reload
        reload_res = self.client.get(reverse("core:settings"))
        self.assertNotContains(reload_res, "New token created")

        # Admin can revoke member's token
        self.client.force_login(self.admin)
        rev = self.client.post(
            reverse("core:api_token_revoke", args=[token.pk]),
            follow=True,
        )
        self.assertRedirects(rev, reverse("core:settings"))
        self.assertFalse(ApiToken.objects.filter(pk=token.pk).exists())

    def test_ai_settings_key_preservation_and_connection_test(self):
        # Non-admin blocked
        self.client.force_login(self.member)
        denied = self.client.post(
            reverse("core:ai_settings_update"),
            {"ai_provider": "openai_compatible", "ai_api_key": "sk-no"},
        )
        self.assertEqual(denied.status_code, 403)

        # Admin saves config with API key
        self.client.force_login(self.admin)
        res = self.client.post(
            reverse("core:ai_settings_update"),
            {
                "ai_provider": "openai_compatible",
                "ai_base_url": "https://api.openai.com/v1",
                "ai_api_key": "sk-secret-123",
                "ai_model": "gpt-4o-mini",
                "ai_dietary_notes": "vegetarian",
            },
            follow=True,
        )
        self.assertRedirects(res, reverse("core:settings"))
        cfg = HouseholdSettings.objects.get(pk=1)
        self.assertEqual(cfg.ai_api_key, "sk-secret-123")

        # Updating without re-entering key preserves saved key
        self.client.post(
            reverse("core:ai_settings_update"),
            {
                "ai_provider": "openai_compatible",
                "ai_base_url": "https://api.openai.com/v1",
                "ai_api_key": "",
                "ai_model": "gpt-4o",
                "ai_dietary_notes": "vegetarian",
            },
        )
        cfg.refresh_from_db()
        self.assertEqual(cfg.ai_api_key, "sk-secret-123")
        self.assertEqual(cfg.ai_model, "gpt-4o")

        with patch("core.views.test_ai_connection", return_value={"ok": True, "provider": "openai_compatible", "model": "gpt-4o", "reply": "OK"}):
            test_res = self.client.post(reverse("core:ai_settings_test"), follow=True)
        self.assertRedirects(test_res, reverse("core:settings"))
        self.assertContains(test_res, "AI connection succeeded")

    def test_meals_page_suggest_save_delete_add_missing_and_german(self):
        self.client.force_login(self.admin)
        page = self.client.get(reverse("core:meals"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Meal Ideas")
        self.assertContains(page, "Eggs")

        # HTMX local suggestion
        sugg = self.client.post(
            reverse("core:meals_suggest"),
            {
                "meal_type": "any",
                "servings": "2",
                "count": "3",
                "expiring_days": "7",
                "focus_expiring": "on",
                "include_missing_ingredients": "on",
                "mode": "local",
            },
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(sugg.status_code, 200)
        self.assertContains(sugg, "Local pantry matcher")
        self.assertContains(sugg, "Omelette")

        # Add missing ingredient via HTMX
        add_res = self.client.post(
            reverse("core:meals_add_missing"),
            {"recipe_title": "Omelette", "name": "Chives", "quantity": "1", "unit": "bunch"},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(add_res.status_code, 200)
        self.assertTrue(ShoppingListItem.objects.filter(name="Chives").exists())

        # Save & delete recipe via HTMX
        payload = json.dumps(
            {
                "title": "Cheese Omelette",
                "description": "Fluffy eggs",
                "meal_type": "breakfast",
                "prep_minutes": 10,
                "servings": 2,
                "ingredients_have": ["Eggs", "Cheese"],
                "ingredients_missing": [],
                "expiring_used": ["Eggs"],
                "steps": ["Whisk eggs.", "Cook with cheese."],
            }
        )
        save_res = self.client.post(
            reverse("core:saved_recipe_add"),
            {"recipe_json": payload, "source_label": "Local matcher"},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(save_res.status_code, 200)
        self.assertContains(save_res, "Cheese Omelette")
        recipe = SavedRecipe.objects.get(title="Cheese Omelette")

        del_res = self.client.post(
            reverse("core:saved_recipe_delete", args=[recipe.pk]),
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(del_res.status_code, 200)
        self.assertFalse(SavedRecipe.objects.filter(pk=recipe.pk).exists())

        # German rendering check for /meals/ and /settings/
        update_household_language("de")
        de_meals = self.client.get(reverse("core:meals"))
        self.assertEqual(de_meals.status_code, 200)
        self.assertContains(de_meals, "Mahlzeiten-Ideen")
        de_settings = self.client.get(reverse("core:settings"))
        self.assertEqual(de_settings.status_code, 200)
        self.assertContains(de_settings, "REST-API &amp; Zugriffstokens")
        self.assertContains(de_settings, "KI-Mahlzeitenvorschläge")
