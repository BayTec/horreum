import io
import json
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from core.api_tokens import create_api_token
from core.models import ApiToken, HouseholdSettings, SavedRecipe
from inventory.models import Category, Product, StockLot
from locations.models import Location
from shopping.models import ShoppingListItem

User = get_user_model()


class ApiAuthAndOpenApiTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(
            username="api_admin",
            email="admin@example.com",
            password="Admin!Password#1",
        )
        self.member = User.objects.create_user(
            username="api_member",
            password="Member!Password#1",
        )
        self.rw_token, self.rw_raw = create_api_token(
            user=self.admin,
            name="Full Access",
            scope=ApiToken.Scope.READ_WRITE,
        )
        self.ro_token, self.ro_raw = create_api_token(
            user=self.member,
            name="Read Only",
            scope=ApiToken.Scope.READ,
        )

    def _auth(self, raw: str) -> dict:
        return {"HTTP_AUTHORIZATION": f"Bearer {raw}"}

    def test_first_run_returns_503_json_for_api(self):
        User.objects.all().delete()
        res = self.client.get("/api/v1/status")
        self.assertEqual(res.status_code, 503)
        self.assertIn("setup", res.json()["detail"].lower())

    def test_unauthenticated_and_invalid_tokens_rejected(self):
        res = self.client.get("/api/v1/status")
        self.assertEqual(res.status_code, 401)

        res = self.client.get("/api/v1/status", **self._auth("hrm_invalid_token"))
        self.assertEqual(res.status_code, 401)

        # Inactive token rejected
        self.rw_token.is_active = False
        self.rw_token.save(update_fields=["is_active"])
        res = self.client.get("/api/v1/status", **self._auth(self.rw_raw))
        self.assertEqual(res.status_code, 401)

        # Expired token rejected
        expired_tok, expired_raw = create_api_token(
            user=self.admin, name="Expired", expires_in_days=1
        )
        expired_tok.expires_at = timezone.now() - timedelta(minutes=5)
        expired_tok.save(update_fields=["expires_at"])
        res = self.client.get("/api/v1/status", **self._auth(expired_raw))
        self.assertEqual(res.status_code, 401)

    def test_read_only_token_allows_get_and_blocks_writes(self):
        res = self.client.get("/api/v1/status", **self._auth(self.ro_raw))
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data["status"], "ok")
        self.assertEqual(data["version"], "1.6.0")

        res_write = self.client.post(
            "/api/v1/shopping/items",
            data=json.dumps({"name": "Milk"}),
            content_type="application/json",
            **self._auth(self.ro_raw),
        )
        self.assertEqual(res_write.status_code, 403)

    def test_session_auth_and_openapi_docs(self):
        self.client.force_login(self.admin)
        status_res = self.client.get("/api/v1/status")
        self.assertEqual(status_res.status_code, 200)

        docs_res = self.client.get("/api/v1/docs")
        self.assertEqual(docs_res.status_code, 200)

        schema_res = self.client.get("/api/v1/openapi.json")
        self.assertEqual(schema_res.status_code, 200)
        schema = schema_res.json()
        self.assertEqual(schema["info"]["title"], "Horreum API")
        self.assertEqual(schema["info"]["version"], "1.6.0")
        paths = schema["paths"]
        for expected in (
            "/api/v1/status",
            "/api/v1/shopping/items",
            "/api/v1/inventory/products",
            "/api/v1/inventory/stock/place",
            "/api/v1/locations/",
            "/api/v1/ai/pantry-context",
            "/api/v1/ai/meal-suggestions",
        ):
            self.assertIn(expected, paths)


class RestApiEndpointsTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser(
            username="rest_user",
            email="rest@example.com",
            password="Rest!Password#1",
        )
        self.token, self.raw = create_api_token(
            user=self.user,
            name="Automation",
            scope=ApiToken.Scope.READ_WRITE,
        )
        self.headers = {"HTTP_AUTHORIZATION": f"Bearer {self.raw}"}
        self.pantry = Location.objects.create(name="Pantry", kind=Location.Kind.ROOM, code="PNTRY")
        self.shelf = Location.objects.create(
            name="Shelf A", parent=self.pantry, kind=Location.Kind.SHELF, code="SHLFA"
        )
        self.cat = Category.objects.create(name="Dairy")
        self.milk = Product.objects.create(
            name="Whole Milk",
            category=self.cat,
            unit=Product.Unit.L,
            min_quantity=Decimal("2.00"),
            default_location=self.shelf,
            barcode="4001234567890",
        )

    def _post_json(self, url: str, body: dict):
        return self.client.post(
            url,
            data=json.dumps(body),
            content_type="application/json",
            **self.headers,
        )

    def _patch_json(self, url: str, body: dict):
        return self.client.patch(
            url,
            data=json.dumps(body),
            content_type="application/json",
            **self.headers,
        )

    def test_locations_crud_and_qr_lookup(self):
        res = self._post_json(
            "/api/v1/locations/",
            {"name": "Fridge", "kind": "unit", "code": "frdg1"},
        )
        self.assertEqual(res.status_code, 201)
        loc_id = res.json()["id"]
        self.assertEqual(res.json()["code"], "FRDG1")

        StockLot.objects.create(
            product=self.milk,
            location=self.shelf,
            quantity=Decimal("1.50"),
            expires_at=timezone.localdate() + timedelta(days=2),
        )
        detail = self.client.get("/api/v1/locations/pntry", **self.headers)
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(len(detail.json()["children"]), 1)

        shelf_detail = self.client.get("/api/v1/locations/SHLFA", **self.headers)
        self.assertEqual(shelf_detail.status_code, 200)
        self.assertEqual(len(shelf_detail.json()["lots"]), 1)

        del_res = self.client.delete(f"/api/v1/locations/{loc_id}", **self.headers)
        self.assertEqual(del_res.status_code, 204)

    def test_inventory_products_stock_lifecycle_and_barcode(self):
        cat_res = self._post_json("/api/v1/inventory/categories", {"name": "Pantry Dry"})
        self.assertEqual(cat_res.status_code, 201)
        cat_id = cat_res.json()["id"]

        prod_res = self._post_json(
            "/api/v1/inventory/products",
            {
                "name": "Spaghetti",
                "category_id": cat_id,
                "unit": "pack",
                "min_quantity": "2",
                "barcode": "5009876543210",
            },
        )
        self.assertEqual(prod_res.status_code, 201)
        prod_id = prod_res.json()["id"]

        # Place stock
        place_res = self._post_json(
            "/api/v1/inventory/stock/place",
            {
                "product_id": prod_id,
                "quantity": "3",
                "location_id": self.shelf.pk,
                "variation_name": "Bronze Cut",
                "price": "1.80",
            },
        )
        self.assertEqual(place_res.status_code, 201)
        lot_id = place_res.json()["lot"]["id"]
        self.assertEqual(Decimal(place_res.json()["lot"]["quantity"]), Decimal("3.00"))

        # Filter products
        list_res = self.client.get(f"/api/v1/inventory/products?search=Spaghetti", **self.headers)
        self.assertEqual(list_res.status_code, 200)
        self.assertEqual(len(list_res.json()), 1)

        # Take 1 and undo
        take_res = self._post_json(f"/api/v1/inventory/lots/{lot_id}/take", {"quantity": "1"})
        self.assertEqual(take_res.status_code, 200)
        self.assertEqual(Decimal(take_res.json()["lot"]["quantity"]), Decimal("2.00"))
        event_id = take_res.json()["event_id"]

        undo_res = self._post_json(f"/api/v1/inventory/events/{event_id}/undo", {})
        self.assertEqual(undo_res.status_code, 200)
        self.assertEqual(StockLot.objects.get(pk=lot_id).quantity, Decimal("3.00"))

        # Move to pantry root
        move_res = self._post_json(
            f"/api/v1/inventory/lots/{lot_id}/move",
            {"target_location_id": self.pantry.pk, "quantity": "1"},
        )
        self.assertEqual(move_res.status_code, 200)
        moved_lot_id = move_res.json()["lot"]["id"]

        # Adjust moved lot to 2
        adj_res = self._post_json(
            f"/api/v1/inventory/lots/{moved_lot_id}/adjust",
            {"quantity": "2", "notes": "Recounted"},
        )
        self.assertEqual(adj_res.status_code, 200)
        self.assertEqual(Decimal(adj_res.json()["lot"]["quantity"]), Decimal("2.00"))

        # Local barcode lookup
        bc_local = self.client.get("/api/v1/inventory/barcode/4001234567890", **self.headers)
        self.assertEqual(bc_local.status_code, 200)
        self.assertTrue(bc_local.json()["local_match"])
        self.assertEqual(bc_local.json()["product"]["name"], "Whole Milk")

        # External barcode lookup mocked
        with patch(
            "api.routers.inventory.fetch_openfoodfacts_product",
            return_value={"found": True, "product_name": "Tomato Passata"},
        ):
            bc_ext = self.client.get(
                "/api/v1/inventory/barcode/1234567890123?external=true", **self.headers
            )
        self.assertEqual(bc_ext.status_code, 200)
        self.assertFalse(bc_ext.json()["local_match"])
        self.assertEqual(bc_ext.json()["external"]["product_name"], "Tomato Passata")

        # Update & delete product
        patch_res = self._patch_json(
            f"/api/v1/inventory/products/{prod_id}", {"notes": "Whole wheat"}
        )
        self.assertEqual(patch_res.status_code, 200)
        self.assertEqual(patch_res.json()["notes"], "Whole wheat")
        del_res = self.client.delete(f"/api/v1/inventory/products/{prod_id}", **self.headers)
        self.assertEqual(del_res.status_code, 204)

    def test_shopping_crud_suggestions_and_put_away(self):
        # Create ad-hoc item
        res = self._post_json(
            "/api/v1/shopping/items",
            {"name": "Sourdough Bread", "quantity": "1", "unit": "pcs"},
        )
        self.assertEqual(res.status_code, 201)
        item_id = res.json()["id"]

        # Patch & toggle
        patch_res = self._patch_json(
            f"/api/v1/shopping/items/{item_id}", {"quantity": "2", "notes": "Fresh"}
        )
        self.assertEqual(patch_res.status_code, 200)
        self.assertEqual(Decimal(patch_res.json()["quantity"]), Decimal("2.00"))

        toggle_res = self._post_json(f"/api/v1/shopping/items/{item_id}/toggle", {})
        self.assertEqual(toggle_res.status_code, 200)
        self.assertTrue(toggle_res.json()["checked"])

        # Put away into inventory
        pa_res = self._post_json(
            f"/api/v1/shopping/items/{item_id}/put-away",
            {"location_id": self.shelf.pk},
        )
        self.assertEqual(pa_res.status_code, 200)
        self.assertEqual(pa_res.json()["placed_count"], 1)
        self.assertEqual(pa_res.json()["created_products"], 1)
        self.assertFalse(ShoppingListItem.objects.filter(pk=item_id).exists())

        # Suggestions for low-stock Whole Milk
        sugg_res = self.client.get("/api/v1/shopping/suggestions", **self.headers)
        self.assertEqual(sugg_res.status_code, 200)
        self.assertTrue(any(s["product_name"] == "Whole Milk" for s in sugg_res.json()))

        add_all = self._post_json("/api/v1/shopping/suggestions/add-all", {})
        self.assertEqual(add_all.status_code, 200)
        self.assertGreaterEqual(len(add_all.json()), 1)

        # Toggle first & clear checked
        first_id = add_all.json()[0]["id"]
        self._post_json(f"/api/v1/shopping/items/{first_id}/toggle", {})
        clear_res = self._post_json("/api/v1/shopping/clear-checked", {})
        self.assertEqual(clear_res.status_code, 200)
        self.assertEqual(clear_res.json()["deleted_count"], 1)

    def test_ai_endpoints_local_llm_fallback_and_saved_recipes(self):
        pasta = Product.objects.create(name="Pasta", unit=Product.Unit.PACK)
        tomato = Product.objects.create(name="Tomatoes", unit=Product.Unit.CAN)
        StockLot.objects.create(
            product=pasta,
            location=self.shelf,
            quantity=Decimal("2"),
            expires_at=timezone.localdate() + timedelta(days=3),
        )
        StockLot.objects.create(
            product=tomato,
            location=self.shelf,
            quantity=Decimal("1"),
            expires_at=timezone.localdate() + timedelta(days=2),
        )

        ctx_res = self.client.get("/api/v1/ai/pantry-context?expiring_days=7", **self.headers)
        self.assertEqual(ctx_res.status_code, 200)
        ctx = ctx_res.json()
        self.assertEqual(len(ctx["expiring_items"]), 2)
        self.assertIn("Tomatoes", ctx["prompt_text"])

        # Local matcher mode
        local_res = self._post_json(
            "/api/v1/ai/meal-suggestions",
            {"mode": "local", "count": 2, "focus_expiring": True},
        )
        self.assertEqual(local_res.status_code, 200)
        self.assertEqual(local_res.json()["source"], "local")
        self.assertGreaterEqual(len(local_res.json()["recipes"]), 1)

        # Mocked OpenAI-compatible response
        cfg = HouseholdSettings.objects.get_or_create(pk=1)[0]
        cfg.ai_provider = HouseholdSettings.AiProvider.OPENAI_COMPATIBLE
        cfg.ai_base_url = "https://api.openai.com/v1"
        cfg.ai_api_key = "sk-test-key"
        cfg.ai_model = "gpt-4o-mini"
        cfg.save()

        fake_openai_payload = json.dumps(
            {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "recipes": [
                                        {
                                            "title": "AI Tomato Pasta",
                                            "description": "Quick rescue pasta.",
                                            "meal_type": "dinner",
                                            "prep_minutes": 18,
                                            "servings": 2,
                                            "ingredients_have": ["Pasta", "Tomatoes"],
                                            "ingredients_missing": [{"name": "Basil", "quantity": "1", "unit": "bunch"}],
                                            "expiring_used": ["Tomatoes"],
                                            "steps": ["Boil pasta.", "Add tomato sauce."],
                                        }
                                    ]
                                }
                            )
                        }
                    }
                ]
            }
        ).encode("utf-8")

        class _FakeResp:
            def __init__(self, body: bytes):
                self._buf = io.BytesIO(body)

            def read(self):
                return self._buf.read()

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        with patch("core.ai_services.urllib.request.urlopen", return_value=_FakeResp(fake_openai_payload)):
            llm_res = self._post_json(
                "/api/v1/ai/meal-suggestions",
                {"mode": "llm", "count": 1},
            )
        self.assertEqual(llm_res.status_code, 200)
        self.assertEqual(llm_res.json()["source"], "openai_compatible")
        self.assertEqual(llm_res.json()["recipes"][0]["title"], "AI Tomato Pasta")

        # Auto fallback when LLM errors
        with patch("core.ai_services.urllib.request.urlopen", side_effect=OSError("offline")):
            fb_res = self._post_json(
                "/api/v1/ai/meal-suggestions",
                {"mode": "auto", "count": 2},
            )
        self.assertEqual(fb_res.status_code, 200)
        self.assertEqual(fb_res.json()["source"], "local")
        self.assertTrue(fb_res.json()["fallback_reason"])

        # Mocked Anthropic response
        cfg.ai_provider = HouseholdSettings.AiProvider.ANTHROPIC
        cfg.ai_base_url = "https://api.anthropic.com"
        cfg.ai_api_key = "sk-ant-test"
        cfg.ai_model = "claude-3-5-haiku-latest"
        cfg.save()
        fake_anthropic_payload = json.dumps(
            {
                "content": [
                    {
                        "type": "text",
                        "text": '```json\n{"recipes":[{"title":"Claude Pasta","description":"Easy.","meal_type":"dinner","prep_minutes":15,"servings":2,"ingredients_have":["Pasta"],"ingredients_missing":[],"expiring_used":["Pasta"],"steps":["Cook."]}]}\n```',
                    }
                ]
            }
        ).encode("utf-8")
        with patch("core.ai_services.urllib.request.urlopen", return_value=_FakeResp(fake_anthropic_payload)):
            ant_res = self._post_json(
                "/api/v1/ai/meal-suggestions",
                {"mode": "llm", "count": 1},
            )
        self.assertEqual(ant_res.status_code, 200)
        self.assertEqual(ant_res.json()["source"], "anthropic")
        self.assertEqual(ant_res.json()["recipes"][0]["title"], "Claude Pasta")

        # Add missing ingredient to shopping list
        miss_res = self._post_json(
            "/api/v1/ai/meal-suggestions/add-missing",
            {
                "recipe_title": "AI Tomato Pasta",
                "ingredients": [{"name": "Basil", "quantity": "1", "unit": "bunch"}],
            },
        )
        self.assertEqual(miss_res.status_code, 200)
        self.assertEqual(miss_res.json()["added_count"], 1)
        self.assertTrue(ShoppingListItem.objects.filter(name="Basil").exists())

        # Saved recipes CRUD
        save_res = self._post_json(
            "/api/v1/ai/saved-recipes",
            {
                "title": "Saved Pasta",
                "description": "Family favorite",
                "meal_type": "dinner",
                "prep_minutes": 20,
                "servings": 2,
                "steps": ["Cook pasta."],
            },
        )
        self.assertEqual(save_res.status_code, 201)
        recipe_id = save_res.json()["id"]

        list_saved = self.client.get("/api/v1/ai/saved-recipes", **self.headers)
        self.assertEqual(list_saved.status_code, 200)
        self.assertEqual(len(list_saved.json()), 1)

        del_saved = self.client.delete(f"/api/v1/ai/saved-recipes/{recipe_id}", **self.headers)
        self.assertEqual(del_saved.status_code, 204)
        self.assertEqual(SavedRecipe.objects.count(), 0)
