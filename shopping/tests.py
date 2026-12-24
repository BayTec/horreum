from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from inventory.models import PriceRecord, Product, ProductUnit, StockEvent, StockLot
from inventory.services import create_product_unit, place_stock
from locations.models import Location

from .models import ShoppingListItem
from .services import (
    add_all_suggestions,
    add_shopping_item,
    clear_checked_items,
    get_shopping_suggestions,
    put_away_checked_items,
    toggle_item_checked,
    update_item_quantity,
)

User = get_user_model()


class ShoppingServiceTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="shopper", password="Shopper!Password#1")
        self.pantry = Location.objects.create(name="Pantry", kind=Location.Kind.ROOM, code="PANTRY")
        self.fridge = Location.objects.create(name="Fridge", kind=Location.Kind.UNIT, code="FRIDGE")
        self.milk = Product.objects.create(
            name="Oat Milk",
            unit=Product.Unit.L,
            min_quantity=Decimal("4"),
            default_location=self.fridge,
            default_shelf_life_days=14,
        )
        self.pasta = Product.objects.create(
            name="Pasta",
            unit=Product.Unit.PACK,
            min_quantity=Decimal("2"),
            default_location=self.pantry,
            default_shelf_life_days=None,
        )
        self.yogurt = Product.objects.create(
            name="Yogurt",
            unit=Product.Unit.PCS,
            min_quantity=Decimal("0"),
            default_location=self.fridge,
        )

    def test_add_shopping_item_merging_and_validation(self):
        # Catalog item merges while unchecked
        item1, created1 = add_shopping_item(product=self.milk, quantity=Decimal("2"), user=self.user)
        item2, created2 = add_shopping_item(
            product=self.milk, quantity=Decimal("1"), notes="Barista", user=self.user
        )
        self.assertTrue(created1)
        self.assertFalse(created2)
        self.assertEqual(item1.pk, item2.pk)
        self.assertEqual(item2.quantity, Decimal("3.00"))
        self.assertEqual(item2.notes, "Barista")

        # Checked item does NOT get merged into
        toggle_item_checked(item=item2)
        item2.refresh_from_db()
        self.assertTrue(item2.checked)
        self.assertIsNotNone(item2.checked_at)
        item3, created3 = add_shopping_item(product=self.milk, quantity=Decimal("1"), user=self.user)
        self.assertTrue(created3)
        self.assertNotEqual(item2.pk, item3.pk)

        # Toggle back unchecks and clears checked_at
        toggle_item_checked(item=item2)
        item2.refresh_from_db()
        self.assertFalse(item2.checked)
        self.assertIsNone(item2.checked_at)

        # Ad-hoc case-insensitive merge
        adhoc1, a1_created = add_shopping_item(name="Lemons", quantity=Decimal("3"), unit="pcs")
        adhoc2, a2_created = add_shopping_item(name="lemons", quantity=Decimal("2"), unit="pcs")
        self.assertTrue(a1_created)
        self.assertFalse(a2_created)
        self.assertEqual(adhoc1.pk, adhoc2.pk)
        self.assertEqual(adhoc2.quantity, Decimal("5.00"))

        with self.assertRaises(ValueError):
            add_shopping_item(name="   ")
        with self.assertRaises(ValueError):
            add_shopping_item(name="Apples", quantity=Decimal("0"))

    def test_update_quantity_and_clear_checked(self):
        item, _ = add_shopping_item(name="Soap", quantity=Decimal("1"))
        update_item_quantity(item=item, quantity=Decimal("4"))
        item.refresh_from_db()
        self.assertEqual(item.quantity, Decimal("4.00"))

        with self.assertRaises(ValueError):
            update_item_quantity(item=item, quantity=Decimal("0"))

        toggle_item_checked(item=item)
        add_shopping_item(name="Sponges", quantity=Decimal("2"))
        deleted = clear_checked_items()
        self.assertEqual(deleted, 1)
        self.assertEqual(ShoppingListItem.objects.count(), 1)

    def test_suggestions_low_stock_expiring_and_exclusions(self):
        today = timezone.localdate()
        # Milk: 1L in stock vs min 4L => deficit 3L (low stock)
        place_stock(product=self.milk, quantity=Decimal("1"), location=self.fridge, expires_at=today + timedelta(days=20))
        # Pasta: 0 in stock vs min 2 => deficit 2 (out of stock, higher priority)
        # Yogurt: 2 expiring soon, 0 fresh => expiring suggestion
        place_stock(product=self.yogurt, quantity=Decimal("2"), location=self.fridge, expires_at=today + timedelta(days=3))

        # Product with expiring batch BUT plenty of fresh stock should NOT be suggested
        cheese = Product.objects.create(name="Cheese", unit=Product.Unit.PACK, min_quantity=Decimal("1"))
        place_stock(product=cheese, quantity=Decimal("1"), location=self.fridge, expires_at=today + timedelta(days=2))
        place_stock(product=cheese, quantity=Decimal("2"), location=self.fridge, expires_at=today + timedelta(days=30))

        suggestions = get_shopping_suggestions()
        names = [s["product"].name for s in suggestions]
        self.assertEqual(names, ["Pasta", "Oat Milk", "Yogurt"])
        self.assertEqual(suggestions[0]["suggested_quantity"], Decimal("2.00"))
        self.assertEqual(suggestions[0]["source"], ShoppingListItem.Source.LOW_STOCK)
        self.assertEqual(suggestions[1]["suggested_quantity"], Decimal("3.00"))
        self.assertEqual(suggestions[2]["source"], ShoppingListItem.Source.EXPIRING)
        self.assertEqual(suggestions[2]["suggested_quantity"], Decimal("2.00"))

        # Adding Pasta removes it from suggestions
        add_shopping_item(product=self.pasta, quantity=Decimal("2"), source=ShoppingListItem.Source.LOW_STOCK)
        remaining = [s["product"].name for s in get_shopping_suggestions()]
        self.assertEqual(remaining, ["Oat Milk", "Yogurt"])

        # Add all remaining
        added = add_all_suggestions(user=self.user)
        self.assertEqual(len(added), 2)
        self.assertEqual(get_shopping_suggestions(), [])

    def test_put_away_place_create_discard_and_keep(self):
        exp = timezone.localdate() + timedelta(days=14)
        catalog_item, _ = add_shopping_item(product=self.milk, quantity=Decimal("2"), user=self.user)
        adhoc_item, _ = add_shopping_item(name="Avocados", quantity=Decimal("3"), unit="pcs", user=self.user)
        discard_item, _ = add_shopping_item(name="Receipt Check", quantity=Decimal("1"), user=self.user)
        keep_item, _ = add_shopping_item(name="Batteries", quantity=Decimal("4"), user=self.user)

        for it in (catalog_item, adhoc_item, discard_item, keep_item):
            toggle_item_checked(item=it)

        result = put_away_checked_items(
            entries=[
                {
                    "item": catalog_item,
                    "action": "place",
                    "quantity": Decimal("2"),
                    "location": self.fridge,
                    "expires_at": exp,
                    "notes": "Fresh batch",
                },
                {
                    "item": adhoc_item,
                    "action": "place",
                    "quantity": Decimal("3"),
                    "location": self.pantry,
                    "expires_at": None,
                    "notes": "",
                    "unit": Product.Unit.PCS,
                },
                {"item": discard_item, "action": "discard"},
                {"item": keep_item, "action": "keep"},
            ],
            user=self.user,
        )
        self.assertEqual(
            result,
            {"placed_count": 2, "discarded_count": 1, "created_products": 1},
        )
        self.assertTrue(Product.objects.filter(name="Avocados").exists())
        self.assertEqual(StockLot.objects.filter(product=self.milk, location=self.fridge).count(), 1)
        self.assertEqual(StockEvent.objects.filter(action=StockEvent.Action.ADD).count(), 2)
        self.assertEqual(list(ShoppingListItem.objects.all()), [keep_item])


class ShoppingViewTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser(
            username="owner",
            email="owner@example.com",
            password="Owner!Password#1",
        )
        self.pantry = Location.objects.create(name="Pantry", kind=Location.Kind.ROOM, code="PANTRY")
        self.milk = Product.objects.create(
            name="Oat Milk",
            unit=Product.Unit.L,
            min_quantity=Decimal("3"),
            default_location=self.pantry,
            default_shelf_life_days=10,
        )
        self.tp = Product.objects.create(
            name="Toilet Paper",
            unit=Product.Unit.ROLL,
            min_quantity=Decimal("4"),
            default_shelf_life_days=None,
        )

    def test_shopping_routes_require_login(self):
        for name in ("shopping:list", "shopping:put_away"):
            with self.subTest(name=name):
                url = reverse(name)
                res = self.client.get(url)
                self.assertRedirects(res, f"{reverse('core:login')}?next={url}")

    def test_htmx_shopping_board_workflows(self):
        self.client.force_login(self.user)

        # Page loads with both low-stock suggestions
        page = self.client.get(reverse("shopping:list"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Oat Milk")
        self.assertContains(page, "Toilet Paper")

        # Add ad-hoc item via HTMX
        add_res = self.client.post(
            reverse("shopping:item_add"),
            {"mode": "adhoc", "name": "Bananas", "quantity": "6", "unit": "pcs", "notes": "Ripe"},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(add_res.status_code, 200)
        self.assertTemplateUsed(add_res, "shopping/partials/board.html")
        self.assertContains(add_res, "Bananas")
        bananas = ShoppingListItem.objects.get(name="Bananas")

        # Step quantity up by 1
        qty_res = self.client.post(
            reverse("shopping:item_quantity", args=[bananas.pk]),
            {"delta": "1"},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(qty_res.status_code, 200)
        bananas.refresh_from_db()
        self.assertEqual(bananas.quantity, Decimal("7.00"))

        # Toggle check
        tog_res = self.client.post(
            reverse("shopping:item_toggle", args=[bananas.pk]),
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(tog_res.status_code, 200)
        bananas.refresh_from_db()
        self.assertTrue(bananas.checked)
        self.assertContains(tog_res, "Put Away (1)")

        # Add single suggestion
        sug_res = self.client.post(
            reverse("shopping:suggestion_add", args=[self.milk.pk]),
            {"quantity": "3", "source": "low_stock"},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(sug_res.status_code, 200)
        self.assertTrue(ShoppingListItem.objects.filter(product=self.milk).exists())

        # Add all remaining suggestions (Toilet Paper)
        all_res = self.client.post(
            reverse("shopping:suggestions_add_all"),
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(all_res.status_code, 200)
        self.assertTrue(ShoppingListItem.objects.filter(product=self.tp).exists())

        # Delete bananas
        del_res = self.client.post(
            reverse("shopping:item_delete", args=[bananas.pk]),
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(del_res.status_code, 200)
        self.assertFalse(ShoppingListItem.objects.filter(pk=bananas.pk).exists())

    def test_put_away_optional_expiry_and_end_to_end(self):
        self.client.force_login(self.user)
        milk_item, _ = add_shopping_item(product=self.milk, quantity=Decimal("3"))
        tp_item, _ = add_shopping_item(product=self.tp, quantity=Decimal("4"))
        toggle_item_checked(item=milk_item)
        toggle_item_checked(item=tp_item)

        get_res = self.client.get(reverse("shopping:put_away"))
        self.assertEqual(get_res.status_code, 200)
        rows_by_id = {row["item"].pk: row for row in get_res.context["rows"]}
        expected_milk_exp = (timezone.localdate() + timedelta(days=10)).isoformat()
        self.assertEqual(rows_by_id[milk_item.pk]["expires_at"], expected_milk_exp)
        self.assertEqual(rows_by_id[tp_item.pk]["expires_at"], "")

        post_res = self.client.post(
            reverse("shopping:put_away"),
            {
                "item_ids": [str(milk_item.pk), str(tp_item.pk)],
                f"action_{milk_item.pk}": "place",
                f"quantity_{milk_item.pk}": "3",
                f"location_{milk_item.pk}": str(self.pantry.pk),
                f"expires_at_{milk_item.pk}": expected_milk_exp,
                f"notes_{milk_item.pk}": "Carton",
                f"action_{tp_item.pk}": "place",
                f"quantity_{tp_item.pk}": "4",
                f"location_{tp_item.pk}": str(self.pantry.pk),
                f"expires_at_{tp_item.pk}": "",
                f"notes_{tp_item.pk}": "",
            },
        )
        self.assertRedirects(post_res, reverse("shopping:list"))
        self.assertEqual(ShoppingListItem.objects.count(), 0)
        self.assertEqual(StockLot.objects.get(product=self.milk).quantity, Decimal("3.00"))
        self.assertIsNone(StockLot.objects.get(product=self.tp).expires_at)

    def test_quick_add_from_product_detail_redirects_back(self):
        self.client.force_login(self.user)
        detail_url = reverse("inventory:product_detail", args=[self.milk.pk])

        # Product detail exposes editable quantity selector in + Shop form
        page = self.client.get(detail_url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'name="quantity"')
        self.assertContains(page, 'shop-quick-add')
        self.assertContains(page, '+ Shop')

        # Adding multiple pieces (4) creates item with exact quantity and shows it in toast
        res = self.client.post(
            reverse("shopping:item_add"),
            {
                "mode": "product",
                "product": self.milk.pk,
                "quantity": "4",
                "next": detail_url,
            },
            follow=True,
        )
        self.assertRedirects(res, detail_url)
        item = ShoppingListItem.objects.get(product=self.milk, checked=False)
        self.assertEqual(item.quantity, Decimal("4.00"))
        self.assertContains(res, "Added 4 L of Oat Milk to your shopping list.")

        # Adding decimal quantity (2.5) merges cleanly to 6.5 L
        res2 = self.client.post(
            reverse("shopping:item_add"),
            {
                "mode": "product",
                "product": self.milk.pk,
                "quantity": "2.5",
                "next": detail_url,
            },
            follow=True,
        )
        self.assertRedirects(res2, detail_url)
        item.refresh_from_db()
        self.assertEqual(item.quantity, Decimal("6.50"))
        self.assertContains(res2, "Updated Oat Milk to 6.5 L.")

    def test_htmx_shopping_action_emits_oob_toast(self):
        self.client.force_login(self.user)
        page = self.client.get(reverse("shopping:list"))
        self.assertContains(page, 'id="toast-region"')
        self.assertNotContains(page, 'hx-swap-oob="true"')

        res = self.client.post(
            reverse("shopping:item_add"),
            {"mode": "adhoc", "name": "Apples", "quantity": "3", "unit": "pcs"},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'id="toast-region"')
        self.assertContains(res, 'hx-swap-oob="true"')
        self.assertContains(res, "Added 3 pcs of Apples to your shopping list.")

    def test_dashboard_includes_shopping_open_count(self):
        self.client.force_login(self.user)
        add_shopping_item(product=self.milk, quantity=Decimal("2"))
        dash = self.client.get(reverse("core:dashboard"))
        self.assertEqual(dash.status_code, 200)
        self.assertEqual(dash.context["summary"]["shopping_open"], 1)
        self.assertContains(dash, "Shopping List (1)")

    def test_shopping_purchase_units_and_put_away_conversion_with_variation(self):
        self.client.force_login(self.user)
        juice = Product.objects.create(
            name="Juice",
            unit=Product.Unit.BOTTLE,
            default_location=self.pantry,
        )
        box = create_product_unit(
            product=juice,
            name="box",
            conversion_factor=Decimal("24"),
            is_default_purchase=True,
        )

        # Adding 1 box and 12 bottles stays as two separate shopping lines
        detail_url = reverse("inventory:product_detail", args=[juice.pk])
        res_box = self.client.post(
            reverse("shopping:item_add"),
            {
                "mode": "product",
                "product": juice.pk,
                "purchase_unit": box.pk,
                "quantity": "1",
                "next": detail_url,
            },
            follow=True,
        )
        self.assertRedirects(res_box, detail_url)
        self.assertContains(res_box, "Added 1 box of Juice to your shopping list.")

        res_base = self.client.post(
            reverse("shopping:item_add"),
            {
                "mode": "product",
                "product": juice.pk,
                "purchase_unit": "",
                "quantity": "12",
            },
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(res_base.status_code, 200)
        self.assertEqual(ShoppingListItem.objects.filter(product=juice).count(), 2)

        box_item = ShoppingListItem.objects.get(product=juice, purchase_unit=box)
        base_item = ShoppingListItem.objects.get(product=juice, purchase_unit__isnull=True)
        self.assertEqual(box_item.display_unit, "box")
        self.assertEqual(base_item.display_unit, "bottle")

        toggle_item_checked(item=box_item)
        toggle_item_checked(item=base_item)

        # Put-away GET must pre-select box for box_item and base ("") for base_item
        get_res = self.client.get(reverse("shopping:put_away"))
        rows_by_id = {row["item"].pk: row for row in get_res.context["rows"]}
        self.assertEqual(rows_by_id[box_item.pk]["selected_purchase_unit_id"], str(box.pk))
        self.assertEqual(rows_by_id[base_item.pk]["selected_purchase_unit_id"], "")

        # Put-away POST converts 1 box -> 24 bottles with variation, and keeps 12 bottles as 12
        post_res = self.client.post(
            reverse("shopping:put_away"),
            {
                "item_ids": [str(box_item.pk), str(base_item.pk)],
                f"action_{box_item.pk}": "place",
                f"quantity_{box_item.pk}": "1",
                f"purchase_unit_{box_item.pk}": str(box.pk),
                f"variation_{box_item.pk}": "Brand A",
                f"location_{box_item.pk}": str(self.pantry.pk),
                f"expires_at_{box_item.pk}": "",
                f"notes_{box_item.pk}": "",
                f"action_{base_item.pk}": "place",
                f"quantity_{base_item.pk}": "12",
                f"purchase_unit_{base_item.pk}": "",
                f"variation_{base_item.pk}": "Brand B",
                f"location_{base_item.pk}": str(self.pantry.pk),
                f"expires_at_{base_item.pk}": "",
                f"notes_{base_item.pk}": "",
            },
        )
        self.assertRedirects(post_res, reverse("shopping:list"))
        self.assertEqual(ShoppingListItem.objects.count(), 0)
        lot_a = StockLot.objects.get(product=juice, variation__name="Brand A")
        lot_b = StockLot.objects.get(product=juice, variation__name="Brand B")
        self.assertEqual(lot_a.quantity, Decimal("24.00"))
        self.assertEqual(lot_b.quantity, Decimal("12.00"))

    def test_put_away_records_price_and_store_with_purchase_unit_conversion(self):
        self.client.force_login(self.user)
        juice = Product.objects.create(
            name="Sparkling Water",
            unit=Product.Unit.BOTTLE,
            default_location=self.pantry,
        )
        pack = create_product_unit(
            product=juice, name="6-pack", conversion_factor=Decimal("6"), is_default_purchase=True
        )
        item, _ = add_shopping_item(product=juice, purchase_unit=pack, quantity=Decimal("2"))
        toggle_item_checked(item=item)

        res = self.client.post(
            reverse("shopping:put_away"),
            {
                "store": "Local Grocer",
                "item_ids": [str(item.pk)],
                f"action_{item.pk}": "place",
                f"quantity_{item.pk}": "2",
                f"purchase_unit_{item.pk}": str(pack.pk),
                f"price_{item.pk}": "4.80",
                f"variation_{item.pk}": "Store Brand",
                f"location_{item.pk}": str(self.pantry.pk),
                f"expires_at_{item.pk}": "",
                f"notes_{item.pk}": "",
            },
        )
        self.assertRedirects(res, reverse("shopping:list"))
        lot = StockLot.objects.get(product=juice)
        self.assertEqual(lot.quantity, Decimal("12.00"))
        self.assertEqual(lot.unit_price, Decimal("0.8000"))
        pr = PriceRecord.objects.get(product=juice)
        self.assertEqual(pr.price, Decimal("4.80"))
        self.assertEqual(pr.base_unit_price, Decimal("0.8000"))
        self.assertEqual(pr.quantity, Decimal("12.00"))
        self.assertEqual(pr.store, "Local Grocer")
        self.assertEqual(pr.unit_label, "6-pack")

    def test_put_away_total_price_mode_with_purchase_unit(self):
        self.client.force_login(self.user)
        water = Product.objects.create(
            name="Sparkling Water",
            unit=Product.Unit.BOTTLE,
            default_location=self.pantry,
        )
        pack = create_product_unit(
            product=water, name="6-pack", conversion_factor=Decimal("6"), is_default_purchase=True
        )
        item, _ = add_shopping_item(product=water, purchase_unit=pack, quantity=Decimal("2"))
        toggle_item_checked(item=item)

        res = self.client.post(
            reverse("shopping:put_away"),
            {
                "store": "Supermarket",
                "item_ids": [str(item.pk)],
                f"action_{item.pk}": "place",
                f"quantity_{item.pk}": "2",
                f"purchase_unit_{item.pk}": str(pack.pk),
                f"price_{item.pk}": "9.60",
                f"price_mode_{item.pk}": "total",
                f"variation_{item.pk}": "Store Brand",
                f"location_{item.pk}": str(self.pantry.pk),
                f"expires_at_{item.pk}": "",
                f"notes_{item.pk}": "",
            },
        )
        self.assertRedirects(res, reverse("shopping:list"))
        lot = StockLot.objects.get(product=water)
        self.assertEqual(lot.quantity, Decimal("12.00"))
        self.assertEqual(lot.unit_price, Decimal("0.8000"))
        self.assertEqual(lot.total_value, Decimal("9.60"))
        pr = PriceRecord.objects.get(product=water)
        self.assertEqual(pr.price, Decimal("4.80"))
        self.assertEqual(pr.base_unit_price, Decimal("0.8000"))
        self.assertEqual(pr.total_spend, Decimal("9.60"))
