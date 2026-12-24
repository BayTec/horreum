import io
import json
import urllib.error
from datetime import timedelta
from decimal import Decimal
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.services import get_household_settings
from locations.models import Location

from .barcode_services import (
    barcode_lookup_candidates,
    fetch_openfoodfacts_product,
    is_likely_barcode,
    lookup_barcode,
    normalize_barcode,
    parse_openfoodfacts_payload,
    parse_pack_and_unit,
)
from .models import Category, PriceRecord, Product, ProductUnit, ProductVariation, StockEvent, StockLot
from .services import (
    adjust_lot,
    create_product_unit,
    delete_price_record,
    filter_products,
    format_quantity,
    get_dashboard_summary,
    get_spot_stock,
    move_lot,
    place_stock,
    record_price,
    set_default_product_unit,
    take_stock,
    undo_event,
)
from .stats_services import (
    build_monthly_bar_chart,
    build_price_trend_chart,
    get_household_stats,
    get_product_price_analytics,
    get_product_usage_analytics,
)

User = get_user_model()


class InventoryServiceTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="member", password="Member!Password#1")
        self.pantry = Location.objects.create(name="Pantry", kind=Location.Kind.ROOM, code="PANTRY")
        self.shelf = Location.objects.create(
            name="Shelf A", parent=self.pantry, kind=Location.Kind.SHELF, code="SHF-A"
        )
        self.spot1 = Location.objects.create(
            name="Spot 1", parent=self.shelf, kind=Location.Kind.SPOT, code="SP-1"
        )
        self.spot2 = Location.objects.create(
            name="Spot 2", parent=self.shelf, kind=Location.Kind.SPOT, code="SP-2"
        )
        self.cat_dairy = Category.objects.create(name="Dairy", sort_order=1)
        self.cat_paper = Category.objects.create(name="Household", sort_order=2)
        self.milk = Product.objects.create(
            name="Oat Milk",
            category=self.cat_dairy,
            unit=Product.Unit.L,
            min_quantity=Decimal("2"),
            default_location=self.spot1,
            default_shelf_life_days=14,
        )
        # Non-perishable product with strictly optional default_shelf_life_days=None
        self.tp = Product.objects.create(
            name="Toilet Paper",
            category=self.cat_paper,
            unit=Product.Unit.ROLL,
            min_quantity=Decimal("4"),
            default_shelf_life_days=None,
        )

    def test_format_quantity(self):
        self.assertEqual(format_quantity(Decimal("3.00")), "3")
        self.assertEqual(format_quantity(Decimal("1.50")), "1.5")
        self.assertEqual(format_quantity(Decimal("0.00")), "0")
        self.assertEqual(format_quantity(Decimal("2.25")), "2.25")

    def test_place_stock_merges_matching_lots_and_rejects_non_positive(self):
        today = timezone.localdate()
        exp = today + timedelta(days=10)
        lot1, ev1 = place_stock(
            product=self.milk, quantity=Decimal("2"), location=self.spot1, expires_at=exp, user=self.user
        )
        lot2, ev2 = place_stock(
            product=self.milk, quantity=Decimal("1.5"), location=self.spot1, expires_at=exp, user=self.user
        )
        self.assertEqual(lot1.pk, lot2.pk)
        self.assertEqual(lot2.quantity, Decimal("3.50"))
        self.assertEqual(StockLot.objects.count(), 1)
        self.assertTrue(ev1.undo_payload["created"])
        self.assertFalse(ev2.undo_payload["created"])

        # Different expiry creates a separate lot
        lot3, _ = place_stock(
            product=self.milk,
            quantity=Decimal("1"),
            location=self.spot1,
            expires_at=today + timedelta(days=20),
            user=self.user,
        )
        self.assertNotEqual(lot1.pk, lot3.pk)
        self.assertEqual(StockLot.objects.count(), 2)

        with self.assertRaises(ValueError):
            place_stock(product=self.milk, quantity=Decimal("0"), location=self.spot1)

    def test_take_stock_decrement_and_fractional_depletion(self):
        lot, _ = place_stock(
            product=self.milk, quantity=Decimal("1.5"), location=self.spot1, user=self.user
        )
        remaining, ev1 = take_stock(lot=lot, quantity=Decimal("1"), user=self.user)
        self.assertIsNotNone(remaining)
        self.assertEqual(remaining.quantity, Decimal("0.50"))
        self.assertEqual(ev1.delta, Decimal("-1.00"))

        # Taking 1 from remaining 0.5 depletes and deletes cleanly
        remaining2, ev2 = take_stock(lot=remaining, quantity=Decimal("1"), user=self.user)
        self.assertIsNone(remaining2)
        self.assertEqual(ev2.delta, Decimal("-0.50"))
        self.assertEqual(StockLot.objects.count(), 0)

        # Undo restores deleted lot with 0.50
        undo_event(event=ev2, user=self.user)
        restored = StockLot.objects.get()
        self.assertEqual(restored.quantity, Decimal("0.50"))
        self.assertEqual(restored.location, self.spot1)

    def test_move_lot_relocate_merge_and_partial_split(self):
        exp = timezone.localdate() + timedelta(days=5)
        lot_a, _ = place_stock(
            product=self.milk, quantity=Decimal("3"), location=self.spot1, expires_at=exp, user=self.user
        )

        # Cannot move to the same location
        with self.assertRaises(ValueError):
            move_lot(lot=lot_a, target_location=self.spot1, user=self.user)

        # Full relocate
        moved, ev_reloc = move_lot(lot=lot_a, target_location=self.spot2, user=self.user)
        self.assertEqual(moved.pk, lot_a.pk)
        self.assertEqual(moved.location, self.spot2)
        self.assertEqual(ev_reloc.from_location, self.spot1)
        self.assertEqual(ev_reloc.location, self.spot2)

        # Undo relocate
        undo_event(event=ev_reloc, user=self.user)
        lot_a.refresh_from_db()
        self.assertEqual(lot_a.location, self.spot1)

        # Partial split move to spot2
        split_lot, ev_split = move_lot(
            lot=lot_a, target_location=self.spot2, quantity=Decimal("1"), user=self.user
        )
        lot_a.refresh_from_db()
        self.assertEqual(lot_a.quantity, Decimal("2.00"))
        self.assertEqual(split_lot.quantity, Decimal("1.00"))
        self.assertEqual(split_lot.location, self.spot2)

        # Undo partial split merges back
        undo_event(event=ev_split, user=self.user)
        self.assertEqual(StockLot.objects.count(), 1)
        lot_a.refresh_from_db()
        self.assertEqual(lot_a.quantity, Decimal("3.00"))
        self.assertEqual(lot_a.location, self.spot1)

        # Full merge into existing matching lot at spot2
        place_stock(
            product=self.milk, quantity=Decimal("2"), location=self.spot2, expires_at=exp, user=self.user
        )
        merged, ev_merge = move_lot(lot=lot_a, target_location=self.spot2, user=self.user)
        self.assertEqual(StockLot.objects.count(), 1)
        self.assertEqual(merged.quantity, Decimal("5.00"))

        # Undo merge restores both lots
        undo_event(event=ev_merge, user=self.user)
        self.assertEqual(StockLot.objects.count(), 2)
        self.assertEqual(StockLot.objects.get(location=self.spot1).quantity, Decimal("3.00"))
        self.assertEqual(StockLot.objects.get(location=self.spot2).quantity, Decimal("2.00"))

    def test_adjust_and_undo_all_including_deleted_location(self):
        exp_old = timezone.localdate() + timedelta(days=3)
        exp_new = timezone.localdate() + timedelta(days=12)
        lot, ev_add = place_stock(
            product=self.tp, quantity=Decimal("6"), location=self.spot1, expires_at=exp_old, notes="A", user=self.user
        )

        # Adjust quantity/expiry/notes
        updated, ev_adj = adjust_lot(
            lot=lot, new_quantity=Decimal("8"), expires_at=exp_new, notes="B", user=self.user
        )
        self.assertEqual(updated.quantity, Decimal("8.00"))
        self.assertEqual(updated.expires_at, exp_new)
        self.assertEqual(updated.notes, "B")

        # Undo adjust restores everything
        undo_event(event=ev_adj, user=self.user)
        updated.refresh_from_db()
        self.assertEqual(updated.quantity, Decimal("6.00"))
        self.assertEqual(updated.expires_at, exp_old)
        self.assertEqual(updated.notes, "A")

        # Adjust to 0 deletes lot
        removed, ev_zero = adjust_lot(lot=updated, new_quantity=Decimal("0"), user=self.user)
        self.assertIsNone(removed)
        self.assertEqual(StockLot.objects.count(), 0)

        # Deleting the location before undo must still restore the lot with location=None
        self.spot1.delete()
        undo_event(event=ev_zero, user=self.user)
        restored = StockLot.objects.get()
        self.assertEqual(restored.quantity, Decimal("6.00"))
        self.assertIsNone(restored.location)

        # Double-undo rejected
        with self.assertRaises(ValueError):
            undo_event(event=ev_zero, user=self.user)

        # Undo ADD event
        undo_event(event=ev_add, user=self.user)
        ev_add.refresh_from_db()
        self.assertTrue(ev_add.is_undone)

    def test_filter_products_preserves_exact_total_quantity(self):
        today = timezone.localdate()
        # Two lots of milk: 2 in spot1 (expiring soon), 3 in spot2 (expired) => total MUST be 5
        place_stock(product=self.milk, quantity=Decimal("2"), location=self.spot1, expires_at=today + timedelta(days=3))
        place_stock(product=self.milk, quantity=Decimal("3"), location=self.spot2, expires_at=today - timedelta(days=1))
        # Toilet paper: 1 roll (below min 4, no expiry)
        place_stock(product=self.tp, quantity=Decimal("1"), location=self.spot1, expires_at=None)

        # Location filter at parent Pantry must include both spots and keep milk total == 5
        by_pantry = list(filter_products(location_id=self.pantry.pk))
        milk_row = next(p for p in by_pantry if p.pk == self.milk.pk)
        self.assertEqual(milk_row.total_quantity, Decimal("5.00"))
        self.assertEqual(milk_row.lot_count, 2)

        # Location filter at spot1 must STILL report total_quantity == 5 (Exists, not join filter)
        by_spot1 = list(filter_products(location_id=self.spot1.pk))
        milk_spot1 = next(p for p in by_spot1 if p.pk == self.milk.pk)
        self.assertEqual(milk_spot1.total_quantity, Decimal("5.00"))

        # Status filters
        self.assertEqual(list(filter_products(status="low")), [self.tp])
        self.assertEqual(list(filter_products(status="expiring")), [self.milk])
        self.assertEqual(list(filter_products(status="expired")), [self.milk])
        self.assertEqual(filter_products(status="expiring").first().total_quantity, Decimal("5.00"))
        self.assertEqual(list(filter_products(status="out")), [])

        # Category and search
        self.assertEqual(list(filter_products(category_id=self.cat_paper.pk)), [self.tp])
        self.assertEqual(list(filter_products(search="oat")), [self.milk])

        # Dashboard summary
        summary = get_dashboard_summary()
        self.assertEqual(summary["expired_count"], 1)
        self.assertEqual(summary["expiring_soon_count"], 1)
        self.assertEqual(summary["expiring_soon"], 2)
        self.assertEqual(summary["low_stock"], 1)
        self.assertEqual(summary["total_items"], 3)
        self.assertEqual(summary["total_products"], 2)
        self.assertEqual(summary["locations"], 4)

        # Spot stock child counts at shelf level
        shelf_stock = get_spot_stock(self.shelf)
        self.assertEqual(shelf_stock["child_lot_counts"][self.spot1.pk], 2)
        self.assertEqual(shelf_stock["child_lot_counts"][self.spot2.pk], 1)


class InventoryViewTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser(
            username="owner",
            email="owner@example.com",
            password="Owner!Password#1",
        )
        self.room = Location.objects.create(name="Pantry", kind=Location.Kind.ROOM, code="PANTRY")
        self.spot1 = Location.objects.create(
            name="Spot 1", parent=self.room, kind=Location.Kind.SPOT, code="SP1"
        )
        self.spot2 = Location.objects.create(
            name="Spot 2", parent=self.room, kind=Location.Kind.SPOT, code="SP2"
        )
        self.cat = Category.objects.create(name="Pantry Goods")
        self.pasta = Product.objects.create(
            name="Pasta",
            category=self.cat,
            unit=Product.Unit.PACK,
            min_quantity=Decimal("2"),
            default_location=self.spot1,
        )

    def test_inventory_routes_require_login(self):
        urls = [
            reverse("inventory:list"),
            reverse("inventory:product_create"),
            reverse("inventory:product_detail", args=[self.pasta.pk]),
            reverse("inventory:product_edit", args=[self.pasta.pk]),
            reverse("inventory:category_list"),
        ]
        for url in urls:
            with self.subTest(url=url):
                res = self.client.get(url)
                self.assertRedirects(res, f"{reverse('core:login')}?next={url}")

    def test_product_crud_with_opening_stock(self):
        self.client.force_login(self.user)
        create_res = self.client.post(
            reverse("inventory:product_create"),
            {
                "name": "Rice",
                "category": self.cat.pk,
                "unit": Product.Unit.KG,
                "min_quantity": "1",
                "default_location": self.spot1.pk,
                "default_shelf_life_days": "",  # explicitly optional
                "barcode": "",
                "notes": "Basmati",
                "initial_quantity": "2",
                "initial_location": self.spot1.pk,
                "initial_expires_at": "",
                "initial_notes": "Bag A",
            },
        )
        rice = Product.objects.get(name="Rice")
        self.assertIsNone(rice.default_shelf_life_days)
        self.assertRedirects(create_res, reverse("inventory:product_detail", args=[rice.pk]))
        self.assertEqual(rice.lots.count(), 1)
        self.assertEqual(rice.lots.first().quantity, Decimal("2.00"))

        edit_res = self.client.post(
            reverse("inventory:product_edit", args=[rice.pk]),
            {
                "name": "Jasmine Rice",
                "category": self.cat.pk,
                "unit": Product.Unit.KG,
                "min_quantity": "2",
                "default_location": self.spot2.pk,
                "default_shelf_life_days": "365",
                "barcode": "12345",
                "notes": "",
            },
        )
        self.assertRedirects(edit_res, reverse("inventory:product_detail", args=[rice.pk]))
        rice.refresh_from_db()
        self.assertEqual(rice.name, "Jasmine Rice")
        self.assertEqual(rice.default_shelf_life_days, 365)

        del_res = self.client.post(reverse("inventory:product_delete", args=[rice.pk]))
        self.assertRedirects(del_res, reverse("inventory:list"))
        self.assertFalse(Product.objects.filter(pk=rice.pk).exists())

    def test_category_crud_htmx_and_redirect(self):
        self.client.force_login(self.user)
        add_res = self.client.post(
            reverse("inventory:category_create"),
            {"name": "Snacks", "sort_order": 5},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(add_res.status_code, 200)
        self.assertContains(add_res, "Snacks")
        snacks = Category.objects.get(name="Snacks")

        edit_res = self.client.post(
            reverse("inventory:category_edit", args=[snacks.pk]),
            {"name": "Healthy Snacks", "sort_order": 3},
        )
        self.assertRedirects(edit_res, reverse("inventory:category_list"))
        snacks.refresh_from_db()
        self.assertEqual(snacks.name, "Healthy Snacks")

        del_res = self.client.post(
            reverse("inventory:category_delete", args=[snacks.pk]),
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(del_res.status_code, 200)
        self.assertNotContains(del_res, "Healthy Snacks")

    def test_inventory_list_htmx_filter(self):
        self.client.force_login(self.user)
        place_stock(product=self.pasta, quantity=Decimal("1"), location=self.spot1)

        res = self.client.get(
            reverse("inventory:list"),
            {"status": "low", "q": "pas"},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(res.status_code, 200)
        self.assertTemplateUsed(res, "inventory/partials/product_list.html")
        self.assertContains(res, "Pasta")
        self.assertContains(res, "Low stock")

    def test_spot_detail_place_take_move_adjust_undo_htmx(self):
        self.client.force_login(self.user)

        # Place existing product via HTMX on spot page
        place_res = self.client.post(
            reverse("inventory:stock_place"),
            {
                "context": "spot",
                "location_code": self.spot1.code,
                "location": self.spot1.pk,
                "mode": "existing",
                "product": self.pasta.pk,
                "quantity": "3",
                "expires_at": "",
                "notes": "",
            },
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(place_res.status_code, 200)
        self.assertTemplateUsed(place_res, "inventory/partials/spot_stock_panel.html")
        self.assertContains(place_res, "Pasta")
        self.assertContains(place_res, "Undo")

        lot = StockLot.objects.get(product=self.pasta, location=self.spot1)
        self.assertEqual(lot.quantity, Decimal("3.00"))

        # Quick-create a NEW product directly from spot page
        new_prod_res = self.client.post(
            reverse("inventory:stock_place"),
            {
                "context": "spot",
                "location_code": self.spot1.code,
                "location": self.spot1.pk,
                "mode": "new",
                "new_product_name": "Olive Oil",
                "new_product_unit": Product.Unit.BOTTLE,
                "new_product_category": self.cat.pk,
                "new_product_min_quantity": "1",
                "quantity": "2",
                "expires_at": "",
                "notes": "",
            },
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(new_prod_res.status_code, 200)
        self.assertContains(new_prod_res, "Olive Oil")
        self.assertTrue(Product.objects.filter(name="Olive Oil").exists())

        # Take 1 via HTMX
        take_res = self.client.post(
            reverse("inventory:lot_take", args=[lot.pk]),
            {"context": "spot", "location_code": self.spot1.code, "quantity": "1"},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(take_res.status_code, 200)
        lot.refresh_from_db()
        self.assertEqual(lot.quantity, Decimal("2.00"))
        self.assertContains(take_res, "Undo")

        # Undo that take event
        take_event = StockEvent.objects.filter(action=StockEvent.Action.TAKE).latest("id")
        undo_res = self.client.post(
            reverse("inventory:event_undo", args=[take_event.pk]),
            {"context": "spot", "location_code": self.spot1.code},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(undo_res.status_code, 200)
        lot.refresh_from_db()
        self.assertEqual(lot.quantity, Decimal("3.00"))

        # Adjust lot quantity via HTMX
        adj_res = self.client.post(
            reverse("inventory:lot_adjust", args=[lot.pk]),
            {
                "context": "spot",
                "location_code": self.spot1.code,
                "quantity": "5",
                "expires_at": "",
                "notes": "Counted",
            },
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(adj_res.status_code, 200)
        lot.refresh_from_db()
        self.assertEqual(lot.quantity, Decimal("5.00"))
        self.assertEqual(lot.notes, "Counted")

        # Move lot to spot2 via HTMX
        move_res = self.client.post(
            reverse("inventory:lot_move", args=[lot.pk]),
            {
                "context": "spot",
                "location_code": self.spot1.code,
                "target_location": self.spot2.pk,
                "quantity": "",
            },
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(move_res.status_code, 200)
        lot.refresh_from_db()
        self.assertEqual(lot.location, self.spot2)

        # Spot detail GET renders child lot counts on parent room
        room_res = self.client.get(reverse("qr_spot", args=[self.room.code]))
        self.assertEqual(room_res.status_code, 200)
        self.assertContains(room_res, "Olive Oil")
        self.assertContains(room_res, "Pasta")

    def test_dashboard_shows_live_inventory_cards(self):
        self.client.force_login(self.user)
        today = timezone.localdate()
        place_stock(
            product=self.pasta,
            quantity=Decimal("1"),
            location=self.spot1,
            expires_at=today + timedelta(days=2),
            user=self.user,
        )
        dash = self.client.get(reverse("core:dashboard"))
        self.assertEqual(dash.status_code, 200)
        self.assertEqual(dash.context["summary"]["expiring_soon"], 1)
        self.assertEqual(dash.context["summary"]["low_stock"], 1)
        self.assertEqual(dash.context["summary"]["total_items"], 1)
        self.assertEqual(dash.context["summary"]["locations"], 3)
        self.assertContains(dash, "Expiring &amp; Expired")
        self.assertContains(dash, "Low Stock")
        self.assertContains(dash, "Recent Activity")
        self.assertContains(dash, "Pasta")

    def test_htmx_stock_actions_render_oob_toast_and_get_does_not(self):
        self.client.force_login(self.user)

        # Full-page GETs render static #toast-region without hx-swap-oob
        spot_get = self.client.get(reverse("qr_spot", args=[self.spot1.code]))
        self.assertContains(spot_get, 'id="toast-region"')
        self.assertNotContains(spot_get, 'hx-swap-oob="true"')

        prod_get = self.client.get(reverse("inventory:product_detail", args=[self.pasta.pk]))
        self.assertContains(prod_get, 'id="toast-region"')
        self.assertNotContains(prod_get, 'hx-swap-oob="true"')

        # HTMX place on spot emits OOB bottom overlay toast with Undo
        spot_place = self.client.post(
            reverse("inventory:stock_place"),
            {
                "context": "spot",
                "location_code": self.spot1.code,
                "location": self.spot1.pk,
                "mode": "existing",
                "product": self.pasta.pk,
                "quantity": "2",
                "expires_at": "",
                "notes": "",
            },
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(spot_place.status_code, 200)
        self.assertContains(spot_place, 'id="toast-region"')
        self.assertContains(spot_place, 'hx-swap-oob="true"')
        self.assertContains(spot_place, "toast-undo-btn")
        self.assertContains(spot_place, 'hx-target="#spot-items-section"')

        # HTMX take on product detail emits OOB bottom overlay toast targeting product panel
        lot = StockLot.objects.get(product=self.pasta, location=self.spot1)
        prod_take = self.client.post(
            reverse("inventory:lot_take", args=[lot.pk]),
            {"context": "product", "quantity": "1"},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(prod_take.status_code, 200)
        self.assertContains(prod_take, 'id="toast-region"')
        self.assertContains(prod_take, 'hx-swap-oob="true"')
        self.assertContains(prod_take, "toast-undo-btn")
        self.assertContains(prod_take, 'hx-target="#product-lots-section"')


class RichInventoryModelTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser(
            username="owner",
            email="owner@example.com",
            password="Owner!Password#1",
        )
        self.garage = Location.objects.create(name="Garage", kind=Location.Kind.ROOM, code="GARAGE")
        self.rack = Location.objects.create(
            name="Rack 1", parent=self.garage, kind=Location.Kind.SHELF, code="RACK1"
        )
        self.tools = Category.objects.create(name="Tools", sort_order=1)
        self.hand_tools = Category.objects.create(name="Hand Tools", parent=self.tools, sort_order=1)
        self.power_tools = Category.objects.create(name="Power Tools", parent=self.tools, sort_order=2)
        self.garden = Category.objects.create(name="Garden", sort_order=2)
        self.juice = Product.objects.create(
            name="Juice",
            unit=Product.Unit.BOTTLE,
            default_location=self.garage,
        )

    def test_category_hierarchy_validation_and_filtering(self):
        self.assertEqual(self.hand_tools.full_path, "Tools → Hand Tools")

        # Self-parent cycle rejected
        self.tools.parent = self.tools
        with self.assertRaises(ValidationError):
            self.tools.clean()
        self.tools.parent = None

        # Multi-hop cycle rejected
        self.tools.parent = self.hand_tools
        with self.assertRaises(ValidationError):
            self.tools.clean()
        self.tools.parent = None

        # Case-insensitive duplicate sibling rejected
        dup = Category(name="hand tools", parent=self.tools)
        with self.assertRaises(ValidationError):
            dup.clean()

        # Same subcategory name under a DIFFERENT parent is allowed
        garden_hand_tools = Category(name="Hand Tools", parent=self.garden)
        garden_hand_tools.clean()
        garden_hand_tools.save()
        self.assertEqual(garden_hand_tools.full_path, "Garden → Hand Tools")

        # Filtering by parent includes products from parent + subcategories with exact totals
        wrench = Product.objects.create(name="Wrench", category=self.hand_tools, unit=Product.Unit.PCS)
        drill = Product.objects.create(name="Drill", category=self.power_tools, unit=Product.Unit.PCS)
        place_stock(product=wrench, quantity=Decimal("3"), location=self.garage)
        place_stock(product=wrench, quantity=Decimal("2"), location=self.rack)
        place_stock(product=drill, quantity=Decimal("1"), location=self.garage)

        by_parent = list(filter_products(category_id=self.tools.pk))
        self.assertEqual([p.name for p in by_parent], ["Drill", "Wrench"])
        wrench_row = next(p for p in by_parent if p.pk == wrench.pk)
        self.assertEqual(wrench_row.total_quantity, Decimal("5.00"))

        # Deleting parent promotes children to top-level (SET_NULL)
        self.tools.delete()
        self.hand_tools.refresh_from_db()
        self.assertIsNone(self.hand_tools.parent_id)

    def test_variations_separate_lots_search_move_adjust_and_undo(self):
        lot_a, _ = place_stock(
            product=self.juice,
            quantity=Decimal("12"),
            location=self.garage,
            variation_name="Brand A",
            user=self.user,
        )
        lot_b, _ = place_stock(
            product=self.juice,
            quantity=Decimal("6"),
            location=self.garage,
            variation_name="Brand B",
            user=self.user,
        )
        self.assertNotEqual(lot_a.pk, lot_b.pk)
        self.assertEqual(ProductVariation.objects.filter(product=self.juice).count(), 2)

        # Search by variation name finds Juice with exact total (18, not doubled)
        found = list(filter_products(search="Brand A"))
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].pk, self.juice.pk)
        self.assertEqual(found[0].total_quantity, Decimal("18.00"))

        # Case-insensitive merge stays on same variation
        lot_a2, _ = place_stock(
            product=self.juice,
            quantity=Decimal("4"),
            location=self.garage,
            variation_name="brand a",
            user=self.user,
        )
        self.assertEqual(lot_a2.pk, lot_a.pk)
        self.assertEqual(lot_a2.quantity, Decimal("16.00"))

        # Partial move preserves variation
        moved, ev_move = move_lot(
            lot=lot_a2,
            target_location=self.rack,
            quantity=Decimal("6"),
            user=self.user,
        )
        self.assertEqual(moved.variation.name, "Brand A")
        undo_event(event=ev_move, user=self.user)
        lot_a2.refresh_from_db()
        self.assertEqual(lot_a2.quantity, Decimal("16.00"))

        # Adjust variation and undo restores previous variation
        updated, ev_adj = adjust_lot(
            lot=lot_b,
            new_quantity=Decimal("6"),
            variation_name="Brand C",
            user=self.user,
        )
        self.assertEqual(updated.variation.name, "Brand C")
        undo_event(event=ev_adj, user=self.user)
        updated.refresh_from_db()
        self.assertEqual(updated.variation.name, "Brand B")

        # Deplete + delete variation before undo still restores lot cleanly without crashing
        rem, ev_take = take_stock(lot=updated, quantity=Decimal("6"), user=self.user)
        self.assertIsNone(rem)
        ProductVariation.objects.filter(name="Brand B").delete()
        undo_event(event=ev_take, user=self.user)
        restored = StockLot.objects.get(product=self.juice, location=self.garage, quantity=Decimal("6.00"))
        self.assertIsNone(restored.variation_id)

    def test_purchase_units_conversion_undo_and_views(self):
        self.client.force_login(self.user)

        # Create box = 24 bottles (default)
        box = create_product_unit(
            product=self.juice,
            name="box",
            conversion_factor=Decimal("24"),
            is_default_purchase=True,
        )
        self.assertTrue(box.is_default_purchase)

        # Reject duplicate name and base unit name
        with self.assertRaises(ValueError):
            create_product_unit(product=self.juice, name="BOX", conversion_factor=Decimal("12"))
        with self.assertRaises(ValueError):
            create_product_unit(product=self.juice, name="bottle", conversion_factor=Decimal("1"))

        # Setting another unit as default clears previous default
        six_pack = create_product_unit(
            product=self.juice,
            name="6-pack",
            conversion_factor=Decimal("6"),
            is_default_purchase=False,
        )
        set_default_product_unit(product_unit=six_pack)
        box.refresh_from_db()
        six_pack.refresh_from_db()
        self.assertFalse(box.is_default_purchase)
        self.assertTrue(six_pack.is_default_purchase)

        # Placing 1 box adds 24 bottles; undo removes all 24
        lot, ev_add = place_stock(
            product=self.juice,
            quantity=Decimal("1"),
            location=self.garage,
            variation_name="Brand A",
            purchase_unit=box,
            user=self.user,
        )
        self.assertEqual(lot.quantity, Decimal("24.00"))
        self.assertEqual(ev_add.delta, Decimal("24.00"))
        undo_event(event=ev_add, user=self.user)
        self.assertEqual(StockLot.objects.count(), 0)

        # Fractional 0.5 box adds 12 bottles
        lot_half, _ = place_stock(
            product=self.juice,
            quantity=Decimal("0.5"),
            location=self.garage,
            variation_name="Brand A",
            purchase_unit=box,
            user=self.user,
        )
        self.assertEqual(lot_half.quantity, Decimal("12.00"))

        # Quick +1 keeps the same variation
        self.client.post(
            reverse("inventory:lot_quick_add", args=[lot_half.pk]),
            {"context": "product", "quantity": "1"},
            HTTP_HX_REQUEST="true",
        )
        lot_half.refresh_from_db()
        self.assertEqual(lot_half.quantity, Decimal("13.00"))
        self.assertEqual(lot_half.variation.name, "Brand A")

        # Views expose purchase_units and variations metadata
        detail = self.client.get(reverse("inventory:product_detail", args=[self.juice.pk]))
        self.assertContains(detail, "1 box = 24 bottle")
        self.assertContains(detail, "Brand A")
        spot = self.client.get(reverse("qr_spot", args=[self.garage.code]))
        self.assertContains(spot, "spot-products-meta")
        self.assertContains(spot, "Brand A")

        # View endpoints for adding/setting default/deleting unit & variation
        add_res = self.client.post(
            reverse("inventory:product_unit_add", args=[self.juice.pk]),
            {"name": "tray", "conversion_factor": "12", "is_default_purchase": ""},
        )
        self.assertRedirects(add_res, reverse("inventory:product_detail", args=[self.juice.pk]))
        tray = ProductUnit.objects.get(product=self.juice, name="tray")
        del_res = self.client.post(
            reverse("inventory:product_unit_delete", args=[self.juice.pk, tray.pk])
        )
        self.assertRedirects(del_res, reverse("inventory:product_detail", args=[self.juice.pk]))
        self.assertFalse(ProductUnit.objects.filter(pk=tray.pk).exists())


class BarcodeAndOpenFoodFactsTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser(
            username="owner",
            email="owner@example.com",
            password="Owner!Password#1",
        )
        self.client.force_login(self.user)
        self.pantry = Location.objects.create(name="Pantry", kind=Location.Kind.ROOM, code="PANTRY")
        self.shelf = Location.objects.create(
            name="Shelf A", parent=self.pantry, kind=Location.Kind.SHELF, code="SHF-A"
        )

    def _mock_http_json(self, payload: dict):
        mock_resp = MagicMock()
        mock_resp.read.return_value = json.dumps(payload).encode("utf-8")
        mock_resp.__enter__.return_value = mock_resp
        mock_resp.__exit__.return_value = False
        return mock_resp

    def test_normalization_candidates_and_pack_parsing(self):
        self.assertEqual(normalize_barcode(" 400-1234 567890 "), "4001234567890")
        self.assertTrue(is_likely_barcode("4001234567890"))
        self.assertTrue(is_likely_barcode("01234567"))
        self.assertFalse(is_likely_barcode("SHF-A"))
        self.assertFalse(is_likely_barcode("1234"))

        self.assertEqual(barcode_lookup_candidates("012345678905"), ["012345678905", "0012345678905"])
        self.assertEqual(barcode_lookup_candidates("0012345678905"), ["0012345678905", "012345678905"])

        six_pack = parse_pack_and_unit("6 x 500 ml", "Plastic bottle")
        self.assertEqual(six_pack["unit"], Product.Unit.BOTTLE)
        self.assertEqual(six_pack["purchase_unit_name"], "6-pack")
        self.assertEqual(six_pack["conversion_factor"], Decimal("6"))

        twelve_cans = parse_pack_and_unit("12 x 330 ml", "Aluminium can")
        self.assertEqual(twelve_cans["unit"], Product.Unit.CAN)
        self.assertEqual(twelve_cans["purchase_unit_name"], "12-pack")
        self.assertEqual(twelve_cans["conversion_factor"], Decimal("12"))

        four_rolls = parse_pack_and_unit("4 rolls")
        self.assertEqual(four_rolls["unit"], Product.Unit.ROLL)
        self.assertEqual(four_rolls["purchase_unit_name"], "4-pack")
        self.assertEqual(four_rolls["conversion_factor"], Decimal("4"))

        single_l = parse_pack_and_unit("1 L", "Carton")
        self.assertEqual(single_l["unit"], Product.Unit.BOX)
        self.assertEqual(single_l["purchase_unit_name"], "")

        single_g = parse_pack_and_unit("500 g")
        self.assertEqual(single_g["unit"], Product.Unit.G)
        self.assertEqual(single_g["purchase_unit_name"], "")

    def test_openfoodfacts_parsing_and_error_handling(self):
        payload = {
            "status": 1,
            "product": {
                "product_name": "Sparkling Water",
                "brands": "House Brand, Secondary",
                "quantity": "6 x 500 ml",
                "packaging": "Plastic bottle",
                "categories": "Beverages, Water",
            },
        }
        parsed = parse_openfoodfacts_payload("4001234567890", payload)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["suggested_product_name"], "Sparkling Water")
        self.assertEqual(parsed["suggested_variation_name"], "House Brand")
        self.assertEqual(parsed["suggested_link_variation"], "House Brand Sparkling Water")
        self.assertEqual(parsed["suggested_unit"], Product.Unit.BOTTLE)
        self.assertEqual(parsed["suggested_purchase_unit_name"], "6-pack")
        self.assertEqual(parsed["suggested_conversion_factor"], "6")

        with patch("inventory.barcode_services.urllib.request.urlopen", return_value=self._mock_http_json(payload)):
            data, status, _ = fetch_openfoodfacts_product("4001234567890")
        self.assertEqual(status, "found")
        self.assertEqual(data["suggested_product_name"], "Sparkling Water")

        err_404 = urllib.error.HTTPError("https://example.test", 404, "Not Found", {}, io.BytesIO(b""))
        with patch("inventory.barcode_services.urllib.request.urlopen", side_effect=err_404):
            data, status, _ = fetch_openfoodfacts_product("4009999999999")
        self.assertIsNone(data)
        self.assertEqual(status, "not_found")

        with patch("inventory.barcode_services.urllib.request.urlopen", side_effect=urllib.error.URLError("offline")):
            data, status, _ = fetch_openfoodfacts_product("4009999999999")
        self.assertIsNone(data)
        self.assertEqual(status, "error")

        cfg = get_household_settings()
        cfg.openfoodfacts_enabled = False
        cfg.save(update_fields=["openfoodfacts_enabled"])
        with patch("inventory.barcode_services.urllib.request.urlopen") as mock_open:
            data, status, _ = fetch_openfoodfacts_product("4001234567890")
        self.assertIsNone(data)
        self.assertEqual(status, "disabled")
        mock_open.assert_not_called()

    def test_local_lookup_prefers_variation_and_skips_external(self):
        prod = Product.objects.create(name="Juice", unit=Product.Unit.BOTTLE, barcode="0012345678905")
        var = ProductVariation.objects.create(product=prod, name="Store Brand", barcode="012345678905")

        with patch("inventory.barcode_services.urllib.request.urlopen") as mock_open:
            result = lookup_barcode("0012345678905", fetch_external=True)
        mock_open.assert_not_called()
        self.assertEqual(result["source"], "local")
        self.assertEqual(result["local"]["match_type"], "variation")
        self.assertEqual(result["local"]["variation"], var)

        # Inventory search matches variation barcode
        found = list(filter_products(search="012345678905"))
        self.assertEqual(found, [prod])

    def test_barcode_lookup_api_and_commit_create_and_link(self):
        off_payload = {
            "status": 1,
            "product": {
                "product_name": "Sparkling Water",
                "brands": "House Brand",
                "quantity": "6 x 500 ml",
                "packaging": "bottle",
            },
        }
        with patch("inventory.barcode_services.urllib.request.urlopen", return_value=self._mock_http_json(off_payload)):
            api_res = self.client.get(reverse("inventory:barcode_lookup"), {"code": "4001234567890"})
        self.assertEqual(api_res.status_code, 200)
        api_data = api_res.json()
        self.assertEqual(api_data["source"], "openfoodfacts")
        self.assertEqual(api_data["external"]["suggested_purchase_unit_name"], "6-pack")

        # Detail page renders pre-filled OpenFoodFacts form
        with patch("inventory.barcode_services.urllib.request.urlopen", return_value=self._mock_http_json(off_payload)):
            detail_res = self.client.get(reverse("inventory:barcode_detail", args=["4001234567890"]))
        self.assertEqual(detail_res.status_code, 200)
        self.assertContains(detail_res, "Sparkling Water")
        self.assertContains(detail_res, "House Brand")
        self.assertContains(detail_res, "1 6-pack = 6 bottle")

        # Commit: Create New Product with variation, 6-pack unit, and 2 packs (= 12 bottles)
        commit_res = self.client.post(
            reverse("inventory:barcode_commit", args=["4001234567890"]),
            {
                "action": "create_new",
                "product_name": "Sparkling Water",
                "unit": Product.Unit.BOTTLE,
                "variation_name": "House Brand",
                "new_purchase_unit_name": "6-pack",
                "new_purchase_unit_factor": "6",
                "place_location": self.shelf.pk,
                "place_quantity": "2",
                "place_in_purchase_unit": "1",
            },
        )
        created = Product.objects.get(name="Sparkling Water")
        self.assertRedirects(commit_res, reverse("inventory:product_detail", args=[created.pk]))
        self.assertEqual(created.barcode, "")
        var = ProductVariation.objects.get(product=created, name="House Brand")
        self.assertEqual(var.barcode, "4001234567890")
        pu = ProductUnit.objects.get(product=created, name="6-pack")
        self.assertTrue(pu.is_default_purchase)
        lot = StockLot.objects.get(product=created, variation=var)
        self.assertEqual(lot.quantity, Decimal("12.00"))

        # Local match API & detail page skip external lookup
        with patch("inventory.barcode_services.urllib.request.urlopen") as mock_open:
            local_api = self.client.get(reverse("inventory:barcode_lookup"), {"code": "4001234567890"})
            local_detail = self.client.get(reverse("inventory:barcode_detail", args=["4001234567890"]))
        mock_open.assert_not_called()
        self.assertEqual(local_api.json()["source"], "local")
        self.assertContains(local_detail, "Matched variation")
        self.assertContains(local_detail, "House Brand")

        # Commit: Link another barcode to existing product as a new variation
        link_res = self.client.post(
            reverse("inventory:barcode_commit", args=["4005555666677"]),
            {
                "action": "link_existing",
                "existing_product": created.pk,
                "variation_name": "Spring Water",
                "save_barcode": "1",
                "existing_purchase_unit": pu.pk,
                "place_location": self.shelf.pk,
                "place_quantity": "1",
                "place_in_purchase_unit": "1",
            },
        )
        self.assertRedirects(link_res, reverse("inventory:product_detail", args=[created.pk]))
        spring_var = ProductVariation.objects.get(product=created, name="Spring Water")
        self.assertEqual(spring_var.barcode, "4005555666677")
        self.assertEqual(StockLot.objects.get(product=created, variation=spring_var).quantity, Decimal("6.00"))

    def test_product_variation_add_and_spot_new_product_barcode(self):
        prod = Product.objects.create(name="Coffee", unit=Product.Unit.PACK)
        res = self.client.post(
            reverse("inventory:product_variation_add", args=[prod.pk]),
            {"name": "Dark Roast", "barcode": "500-111222333"},
        )
        self.assertRedirects(res, reverse("inventory:product_detail", args=[prod.pk]))
        self.assertEqual(
            ProductVariation.objects.get(product=prod, name="Dark Roast").barcode,
            "500111222333",
        )

        # Spot place with new product barcode saves on variation when variation_name given
        spot_res = self.client.post(
            reverse("inventory:stock_place"),
            {
                "context": "spot",
                "location_code": self.shelf.code,
                "location": self.shelf.pk,
                "mode": "new",
                "new_product_name": "Pasta",
                "new_product_unit": Product.Unit.PACK,
                "new_product_barcode": "400-888999000",
                "variation_name": "Whole Grain",
                "quantity": "2",
            },
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(spot_res.status_code, 200)
        pasta = Product.objects.get(name="Pasta")
        self.assertEqual(
            ProductVariation.objects.get(product=pasta, name="Whole Grain").barcode,
            "400888999000",
        )


class PriceTrackingAndStatsTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="member", password="Member!Password#1")
        self.client.force_login(self.user)
        self.pantry = Location.objects.create(name="Pantry", kind=Location.Kind.ROOM, code="PANTRY")
        self.shelf = Location.objects.create(
            name="Top Shelf", parent=self.pantry, kind=Location.Kind.SHELF, code="SHF-TOP"
        )
        self.food = Category.objects.create(name="Food", sort_order=1)
        self.dairy = Category.objects.create(name="Dairy", parent=self.food, sort_order=1)
        self.drinks = Category.objects.create(name="Beverages", parent=self.food, sort_order=2)
        self.household = Category.objects.create(name="Household", sort_order=2)
        self.milk = Product.objects.create(
            name="Oat Milk",
            category=self.dairy,
            unit=Product.Unit.L,
            min_quantity=Decimal("2"),
            default_location=self.pantry,
        )
        self.water = Product.objects.create(
            name="Sparkling Water",
            category=self.drinks,
            unit=Product.Unit.BOTTLE,
            default_location=self.pantry,
        )
        self.box = create_product_unit(
            product=self.water, name="6-pack", conversion_factor=Decimal("6"), is_default_purchase=True
        )
        self.tp = Product.objects.create(
            name="Toilet Paper",
            category=self.household,
            unit=Product.Unit.ROLL,
        )

    def test_record_price_conversion_and_validation(self):
        rec = record_price(
            product=self.water,
            price="3.60",
            purchase_unit=self.box,
            variation_name="Store Brand",
            store="Local Grocer",
            user=self.user,
        )
        self.assertEqual(rec.unit_label, "6-pack")
        self.assertEqual(rec.conversion_factor, Decimal("6.00"))
        self.assertEqual(rec.price, Decimal("3.60"))
        self.assertEqual(rec.base_unit_price, Decimal("0.6000"))
        self.assertEqual(rec.variation.name, "Store Brand")
        self.assertEqual(rec.store, "Local Grocer")

        with self.assertRaises(ValueError):
            record_price(product=self.milk, price="0")
        with self.assertRaises(ValueError):
            record_price(product=self.milk, price="-2.50")
        with self.assertRaises(ValueError):
            record_price(product=self.milk, price="abc")
        with self.assertRaises(ValueError):
            record_price(product=self.milk, price="2.00", purchase_unit=self.box)

        delete_price_record(price_record=rec)
        self.assertEqual(PriceRecord.objects.count(), 0)

    def test_place_stock_weighted_average_price_and_undo(self):
        today = timezone.localdate()
        lot, ev1 = place_stock(
            product=self.milk,
            quantity=Decimal("2"),
            location=self.pantry,
            expires_at=today + timedelta(days=10),
            price="2.00",
            store="Corner Market",
            user=self.user,
        )
        self.assertEqual(lot.unit_price, Decimal("2.0000"))
        self.assertEqual(PriceRecord.objects.filter(product=self.milk).count(), 1)

        # Merge 2 more at €4.00 => weighted avg = €3.00
        lot2, ev2 = place_stock(
            product=self.milk,
            quantity=Decimal("2"),
            location=self.pantry,
            expires_at=today + timedelta(days=10),
            price="4.00",
            store="Supermarket",
            user=self.user,
        )
        self.assertEqual(lot.pk, lot2.pk)
        self.assertEqual(lot2.quantity, Decimal("4.00"))
        self.assertEqual(lot2.unit_price, Decimal("3.0000"))
        self.assertEqual(PriceRecord.objects.filter(product=self.milk).count(), 2)

        # Undo second place removes second PriceRecord and restores lot unit_price to €2.00
        undo_event(event=ev2, user=self.user)
        lot.refresh_from_db()
        self.assertEqual(lot.quantity, Decimal("2.00"))
        self.assertEqual(lot.unit_price, Decimal("2.0000"))
        self.assertEqual(PriceRecord.objects.filter(product=self.milk).count(), 1)

        # Undo first place removes lot and remaining PriceRecord
        undo_event(event=ev1, user=self.user)
        self.assertEqual(StockLot.objects.count(), 0)
        self.assertEqual(PriceRecord.objects.count(), 0)

    def test_take_move_and_adjust_preserve_and_restore_unit_price(self):
        lot, _ = place_stock(
            product=self.milk,
            quantity=Decimal("4"),
            location=self.pantry,
            price="2.50",
            user=self.user,
        )
        # Split move copies unit_price to destination lot
        dest, move_ev = move_lot(
            lot=lot, target_location=self.shelf, quantity=Decimal("1"), user=self.user
        )
        self.assertEqual(dest.unit_price, Decimal("2.5000"))
        undo_event(event=move_ev, user=self.user)
        lot.refresh_from_db()
        self.assertEqual(lot.quantity, Decimal("4.00"))

        # Adjust unit_price and undo restores previous unit_price
        _, adj_ev = adjust_lot(
            lot=lot, new_quantity=Decimal("3"), unit_price="3.25", user=self.user
        )
        lot.refresh_from_db()
        self.assertEqual(lot.unit_price, Decimal("3.2500"))
        undo_event(event=adj_ev, user=self.user)
        lot.refresh_from_db()
        self.assertEqual(lot.unit_price, Decimal("2.5000"))

        # Full take & undo restores lot with original unit_price
        _, take_ev = take_stock(lot=lot, quantity=Decimal("4"), user=self.user)
        self.assertEqual(StockLot.objects.count(), 0)
        undo_event(event=take_ev, user=self.user)
        restored = StockLot.objects.get(product=self.milk)
        self.assertEqual(restored.unit_price, Decimal("2.5000"))

    def test_price_analytics_and_chart_edge_cases(self):
        today = timezone.localdate()
        # 0 records
        empty = get_product_price_analytics(self.milk)
        self.assertEqual(empty["count"], 0)
        self.assertFalse(empty["chart"]["has_data"])

        # 1 record
        record_price(
            product=self.milk,
            price="2.00",
            variation_name="Store Brand",
            recorded_at=today - timedelta(days=40),
        )
        single = get_product_price_analytics(self.milk)
        self.assertEqual(single["count"], 1)
        self.assertTrue(single["chart"]["has_data"])
        self.assertTrue(single["chart"]["single_point"])

        # Flat prices with 2 points
        record_price(
            product=self.milk,
            price="2.00",
            variation_name="Store Brand",
            recorded_at=today - timedelta(days=10),
        )
        flat = get_product_price_analytics(self.milk)
        self.assertEqual(flat["change_pct"], Decimal("0.0"))
        self.assertTrue(flat["chart"]["has_data"])
        self.assertEqual(len(flat["chart"]["series"]), 1)

        # Add a higher price for Organic variation
        record_price(
            product=self.milk,
            price="3.00",
            variation_name="Organic",
            recorded_at=today,
        )
        multi = get_product_price_analytics(self.milk)
        self.assertTrue(multi["has_multiple_variations"])
        self.assertEqual(len(multi["chart"]["series"]), 2)
        self.assertEqual(multi["change_pct"], Decimal("50.0"))
        self.assertEqual(multi["min_price"], Decimal("2.0000"))
        self.assertEqual(multi["max_price"], Decimal("3.0000"))

        org_var = ProductVariation.objects.get(product=self.milk, name="Organic")
        filtered = get_product_price_analytics(self.milk, variation_id=org_var.pk)
        self.assertEqual(filtered["count"], 1)
        self.assertEqual(filtered["latest"].base_unit_price, Decimal("3.0000"))

    def test_usage_analytics_timezone_and_undone_exclusion(self):
        from datetime import datetime, timezone as dt_timezone
        from core.services import update_household_timezone

        lot, _ = place_stock(
            product=self.milk, quantity=Decimal("10"), location=self.pantry, user=self.user
        )
        _, ev1 = take_stock(lot=lot, quantity=Decimal("2"), user=self.user)
        _, ev2 = take_stock(lot=lot, quantity=Decimal("3"), user=self.user)
        _, ev_undone = take_stock(lot=lot, quantity=Decimal("1"), user=self.user)
        undo_event(event=ev_undone, user=self.user)

        # Pin ev1 to end of previous month UTC and ev2 to current month
        fixed_utc = datetime(2026, 12, 1, 0, 30, tzinfo=dt_timezone.utc)
        StockEvent.objects.filter(pk=ev1.pk).update(created_at=fixed_utc)
        StockEvent.objects.filter(pk=ev2.pk).update(created_at=fixed_utc)

        update_household_timezone("UTC")
        usage_utc = get_product_usage_analytics(self.milk, months=6)
        self.assertEqual(usage_utc["total_consumed"], Decimal("5.00"))
        self.assertEqual(usage_utc["total_take_events"], 2)
        self.assertGreater(usage_utc["turnover_rate"], Decimal("0"))
        self.assertIsNotNone(usage_utc["days_of_supply"])
        self.assertTrue(usage_utc["chart"]["has_data"])

        # In America/New_York, 2026-12-01 00:30 UTC is 2026-11-30 19:30 local -> falls into Nov bucket
        with timezone.override("America/New_York"):
            usage_ny = get_product_usage_analytics(self.milk, months=6)
        nov_bucket = next(b for b in usage_ny["buckets"] if b["short_label"] == "Nov")
        self.assertEqual(nov_bucket["consumed"], Decimal("5.00"))

        # Zero usage edge case
        empty_usage = get_product_usage_analytics(self.tp, months=3)
        self.assertEqual(empty_usage["total_consumed"], Decimal("0.00"))
        self.assertEqual(empty_usage["turnover_rate"], Decimal("0.00"))
        self.assertIsNone(empty_usage["days_of_supply"])
        self.assertFalse(empty_usage["chart"]["has_data"])

    def test_household_stats_and_category_filtering(self):
        today = timezone.localdate()
        lot_m, _ = place_stock(
            product=self.milk,
            quantity=Decimal("4"),
            location=self.pantry,
            price="2.00",
            store="Local Grocer",
            user=self.user,
        )
        take_stock(lot=lot_m, quantity=Decimal("1"), user=self.user)
        record_price(
            product=self.milk,
            price="2.50",
            recorded_at=today,
            store="Supermarket",
        )
        # Standalone price quote (quantity=None) should NOT inflate total_spend
        # Spend should be 4 * 2.00 = 8.00
        place_stock(
            product=self.tp,
            quantity=Decimal("2"),
            location=self.pantry,
            price="5.00",
            user=self.user,
        )
        # Make milk have an earlier record so it appears in price_movers
        PriceRecord.objects.filter(product=self.milk, price=Decimal("2.00")).update(
            recorded_at=today - timedelta(days=20)
        )

        all_stats = get_household_stats(months=6)
        self.assertEqual(all_stats["total_take_events"], 1)
        self.assertEqual(all_stats["total_spend"], Decimal("18.00"))
        self.assertEqual(len(all_stats["price_mover_rows"]), 1)
        self.assertEqual(all_stats["price_mover_rows"][0]["change_pct"], Decimal("25.0"))

        # Filtering by parent category "Food" includes Dairy (milk) and excludes Household (tp)
        food_stats = get_household_stats(months=6, category_id=self.food.pk)
        self.assertEqual(food_stats["total_spend"], Decimal("8.00"))
        self.assertEqual(len(food_stats["product_usage_rows"]), 1)
        self.assertEqual(food_stats["product_usage_rows"][0]["product"].pk, self.milk.pk)

    def test_views_price_record_htmx_and_stats_page(self):
        # Record standalone price via POST (HTMX)
        add_res = self.client.post(
            reverse("inventory:price_record_add", args=[self.water.pk]),
            {
                "price": "4.20",
                "purchase_unit": self.box.pk,
                "variation_name": "Organic",
                "store": "Corner Market",
            },
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(add_res.status_code, 200)
        self.assertContains(add_res, "Price History")
        self.assertContains(add_res, "Corner Market")
        pr = PriceRecord.objects.get(product=self.water)
        self.assertEqual(pr.base_unit_price, Decimal("0.7000"))

        # Product detail renders price & usage sections and variation filter
        detail_res = self.client.get(reverse("inventory:product_detail", args=[self.water.pk]))
        self.assertEqual(detail_res.status_code, 200)
        self.assertContains(detail_res, "Usage &amp; Turnover")
        self.assertContains(detail_res, "chart-svg")

        # Delete price record via POST (HTMX)
        del_res = self.client.post(
            reverse("inventory:price_record_delete", args=[self.water.pk, pr.pk]),
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(del_res.status_code, 200)
        self.assertEqual(PriceRecord.objects.filter(product=self.water).count(), 0)

        # Stats view requires login and supports months & HTMX
        self.client.logout()
        anon = self.client.get(reverse("inventory:stats"))
        self.assertEqual(anon.status_code, 302)

        self.client.force_login(self.user)
        stats_res = self.client.get(reverse("inventory:stats") + "?months=3")
        self.assertEqual(stats_res.status_code, 200)
        self.assertContains(stats_res, "Stats &amp; Prices")
        self.assertContains(stats_res, "Last 3 mo")

        htmx_stats = self.client.get(
            reverse("inventory:stats") + f"?months=12&category={self.food.pk}",
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(htmx_stats.status_code, 200)
        self.assertContains(htmx_stats, 'id="stats-board"')
        self.assertContains(htmx_stats, "Last 12 mo")

    def test_barcode_commit_records_price_with_or_without_stock(self):
        from .barcode_services import commit_barcode_item

        # Standalone price without stock placement
        out1 = commit_barcode_item(
            barcode="4001112223334",
            action="link_existing",
            user=self.user,
            existing_product=self.water,
            existing_purchase_unit=self.box,
            place_in_purchase_unit=True,
            price="3.00",
            store="Local Grocer",
        )
        self.assertIsNone(out1["lot"])
        self.assertIsNotNone(out1["price_record"])
        self.assertEqual(out1["price_record"].base_unit_price, Decimal("0.5000"))

        # With stock placement
        out2 = commit_barcode_item(
            barcode="4001112223335",
            action="link_existing",
            user=self.user,
            existing_product=self.water,
            existing_purchase_unit=self.box,
            place_quantity="2",
            place_location=self.pantry,
            place_in_purchase_unit=True,
            price="4.80",
            store="Supermarket",
        )
        self.assertEqual(out2["lot"].quantity, Decimal("12.00"))
        self.assertEqual(out2["lot"].unit_price, Decimal("0.8000"))
        self.assertEqual(PriceRecord.objects.filter(product=self.water).count(), 2)

    def test_chart_builders_handle_empty_and_populated_inputs(self):
        empty_price = build_price_trend_chart([], currency_code="EUR", unit_label="L")
        self.assertFalse(empty_price["has_data"])
        empty_bar = build_monthly_bar_chart(
            [{"key": "2026-12", "short_label": "Dec", "full_label": "Dec 2026", "val": 0}],
            value_key="val",
            value_formatter=str,
        )
        self.assertFalse(empty_bar["has_data"])

    def test_place_stock_total_price_mode_and_rounding(self):
        # Even division on base unit: 4 L for €7.56 -> €1.89/L
        lot_even, _ = place_stock(
            product=self.milk,
            quantity=Decimal("4"),
            location=self.pantry,
            price="7.56",
            price_mode="total",
            store="Local Grocer",
            user=self.user,
        )
        self.assertEqual(lot_even.unit_price, Decimal("1.8900"))
        self.assertEqual(lot_even.total_value, Decimal("7.56"))
        pr_even = PriceRecord.objects.get(lot=lot_even)
        self.assertEqual(pr_even.price, Decimal("1.89"))
        self.assertEqual(pr_even.base_unit_price, Decimal("1.8900"))
        self.assertEqual(pr_even.total_spend, Decimal("7.56"))

        # Repeating decimal on base unit: 3 L for €5.00 -> €1.6667/L, total €5.00
        lot_rep, _ = place_stock(
            product=self.milk,
            quantity=Decimal("3"),
            location=self.shelf,
            price="5.00",
            price_mode="total",
            store="Corner Market",
            user=self.user,
        )
        self.assertEqual(lot_rep.unit_price, Decimal("1.6667"))
        self.assertEqual(lot_rep.total_value, Decimal("5.00"))
        pr_rep = PriceRecord.objects.get(lot=lot_rep)
        self.assertEqual(pr_rep.base_unit_price, Decimal("1.6667"))
        self.assertEqual(pr_rep.total_spend, Decimal("5.00"))

        # Purchase unit: 2 x 6-pack for €9.60 total -> €4.80/6-pack, €0.80/bottle, batch €9.60
        lot_pack, _ = place_stock(
            product=self.water,
            quantity=Decimal("2"),
            purchase_unit=self.box,
            location=self.pantry,
            price="9.60",
            price_mode="total",
            store="Supermarket",
            user=self.user,
        )
        self.assertEqual(lot_pack.quantity, Decimal("12.00"))
        self.assertEqual(lot_pack.unit_price, Decimal("0.8000"))
        self.assertEqual(lot_pack.total_value, Decimal("9.60"))
        pr_pack = PriceRecord.objects.get(lot=lot_pack)
        self.assertEqual(pr_pack.price, Decimal("4.80"))
        self.assertEqual(pr_pack.base_unit_price, Decimal("0.8000"))
        self.assertEqual(pr_pack.total_spend, Decimal("9.60"))

        with self.assertRaises(ValueError):
            place_stock(
                product=self.milk,
                quantity=Decimal("2"),
                location=self.pantry,
                price="4.00",
                price_mode="bogus",
                user=self.user,
            )

    def test_stock_value_exact_estimated_variation_and_zero_stock(self):
        # Two priced lots: 2 L @ €2.00 + 2 L @ €3.00 -> €10.00 exact
        place_stock(
            product=self.milk,
            quantity=Decimal("2"),
            location=self.pantry,
            variation_name="Store Brand",
            price="4.00",
            price_mode="total",
            user=self.user,
        )
        place_stock(
            product=self.milk,
            quantity=Decimal("2"),
            location=self.shelf,
            variation_name="Organic",
            price="6.00",
            price_mode="total",
            user=self.user,
        )
        exact = get_product_price_analytics(self.milk)
        self.assertEqual(exact["stock_qty"], Decimal("4.00"))
        self.assertEqual(exact["stock_value"], Decimal("10.00"))
        self.assertFalse(exact["stock_value_is_estimated"])

        # Variation filter calculates value only for that variation
        org_var = ProductVariation.objects.get(product=self.milk, name="Organic")
        org_only = get_product_price_analytics(self.milk, variation_id=org_var.pk)
        self.assertEqual(org_only["stock_qty"], Decimal("2.00"))
        self.assertEqual(org_only["stock_value"], Decimal("6.00"))
        self.assertFalse(org_only["stock_value_is_estimated"])

        # Add unpriced lot -> estimated using avg_price (€2.50/L)
        place_stock(
            product=self.milk,
            quantity=Decimal("2"),
            location=self.pantry,
            variation_name="Classic",
            user=self.user,
        )
        est = get_product_price_analytics(self.milk)
        self.assertEqual(est["stock_qty"], Decimal("6.00"))
        self.assertEqual(est["stock_value"], Decimal("15.00"))
        self.assertTrue(est["stock_value_is_estimated"])

        # Zero stock with price history -> €0.00
        record_price(product=self.tp, price="5.00", user=self.user)
        zero = get_product_price_analytics(self.tp)
        self.assertEqual(zero["stock_qty"], Decimal("0.00"))
        self.assertEqual(zero["stock_value"], Decimal("0.00"))

    def test_total_price_mode_views_and_batch_value_rendering(self):
        # Product create with initial_price_mode=total
        create_res = self.client.post(
            reverse("inventory:product_create"),
            {
                "name": "Coffee",
                "unit": Product.Unit.PACK,
                "min_quantity": "0",
                "initial_quantity": "4",
                "initial_location": self.pantry.pk,
                "initial_price": "18.00",
                "initial_price_mode": "total",
                "initial_store": "Local Grocer",
            },
        )
        coffee = Product.objects.get(name="Coffee")
        self.assertRedirects(create_res, reverse("inventory:product_detail", args=[coffee.pk]))
        coffee_lot = StockLot.objects.get(product=coffee)
        self.assertEqual(coffee_lot.unit_price, Decimal("4.5000"))
        self.assertEqual(coffee_lot.total_value, Decimal("18.00"))

        # Stock place HTMX with price_mode=total
        place_res = self.client.post(
            reverse("inventory:stock_place"),
            {
                "context": "product",
                "mode": "existing",
                "product": self.water.pk,
                "location": self.pantry.pk,
                "quantity": "2",
                "purchase_unit": self.box.pk,
                "price": "9.60",
                "price_mode": "total",
                "store": "Supermarket",
            },
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(place_res.status_code, 200)
        self.assertContains(place_res, "Batch: €9.60")
        self.assertContains(place_res, "Stock Value")
        self.assertContains(place_res, "Total (whole batch)")

        # QR spot page renders batch total and price_mode option
        spot_res = self.client.get(reverse("qr_spot", args=[self.pantry.code]))
        self.assertEqual(spot_res.status_code, 200)
        self.assertContains(spot_res, "Batch: €9.60")
        self.assertContains(spot_res, "Batch: €18.00")
        self.assertContains(spot_res, "Total (whole batch)")

        # Product detail page renders Stock Value card alongside Average
        detail_res = self.client.get(reverse("inventory:product_detail", args=[coffee.pk]))
        self.assertEqual(detail_res.status_code, 200)
        self.assertContains(detail_res, "Stock Value")
        self.assertContains(detail_res, "€18.00")
        self.assertContains(detail_res, "Batch: €18.00")

        # Barcode commit with price_mode=total
        bc_res = self.client.post(
            reverse("inventory:barcode_commit", args=["4009998887776"]),
            {
                "action": "link_existing",
                "existing_product": self.milk.pk,
                "place_location": self.pantry.pk,
                "place_quantity": "3",
                "price": "5.00",
                "price_mode": "total",
                "store": "Corner Market",
            },
        )
        self.assertRedirects(bc_res, reverse("inventory:product_detail", args=[self.milk.pk]))
        milk_lot = StockLot.objects.get(product=self.milk)
        self.assertEqual(milk_lot.unit_price, Decimal("1.6667"))
        self.assertEqual(milk_lot.total_value, Decimal("5.00"))
