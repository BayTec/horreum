import json

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import Location
from .services import (
    build_location_tree,
    bulk_create_grid,
    flatten_tree,
    get_descendants,
    get_qr_url,
    render_qr_svg,
    resolve_scan_target,
)

User = get_user_model()


class LocationModelTests(TestCase):
    def test_auto_code_generation_and_normalization(self):
        room = Location.objects.create(name="Pantry", kind=Location.Kind.ROOM)
        self.assertEqual(len(room.code), 6)
        self.assertTrue(room.code.isupper())

        custom = Location.objects.create(name="Shelf A", kind=Location.Kind.SHELF, code="  a1-2 ")
        self.assertEqual(custom.code, "A1-2")
        self.assertEqual(custom.get_absolute_url(), "/q/A1-2/")

    def test_invalid_code_rejected_by_clean(self):
        loc = Location(name="Bad", code="bad code!")
        with self.assertRaises(ValidationError) as ctx:
            loc.full_clean()
        self.assertIn("code", ctx.exception.message_dict)

    def test_full_path_and_position_label(self):
        room = Location.objects.create(name="Kitchen", kind=Location.Kind.ROOM)
        shelf = Location.objects.create(name="Shelf A", parent=room, kind=Location.Kind.SHELF)
        spot = Location.objects.create(
            name="Spot 2-B",
            parent=shelf,
            kind=Location.Kind.SPOT,
            row="2",
            column="B",
        )
        self.assertEqual(spot.full_path, "Kitchen → Shelf A → Spot 2-B")
        self.assertEqual(spot.position_label, "Row 2 · Col B")

        row_only = Location.objects.create(name="RowOnly", row="3")
        col_only = Location.objects.create(name="ColOnly", column="C")
        self.assertEqual(row_only.position_label, "Row 3")
        self.assertEqual(col_only.position_label, "Col C")
        self.assertEqual(room.position_label, "")

    def test_prevents_self_parent_and_multihop_cycles(self):
        root = Location.objects.create(name="Room", kind=Location.Kind.ROOM)
        mid = Location.objects.create(name="Shelf", parent=root, kind=Location.Kind.SHELF)
        leaf = Location.objects.create(name="Spot", parent=mid, kind=Location.Kind.SPOT)

        root.parent = root
        with self.assertRaises(ValidationError) as ctx:
            root.clean()
        self.assertIn("parent", ctx.exception.message_dict)

        root.parent = leaf
        with self.assertRaises(ValidationError) as ctx:
            root.clean()
        self.assertIn("parent", ctx.exception.message_dict)


class LocationServiceTests(TestCase):
    def setUp(self):
        self.pantry = Location.objects.create(name="Pantry", kind=Location.Kind.ROOM, code="PANTRY")
        self.shelf = Location.objects.create(
            name="Shelf A",
            parent=self.pantry,
            kind=Location.Kind.SHELF,
            code="SHF-A",
        )
        self.garage = Location.objects.create(name="Garage", kind=Location.Kind.ROOM, code="GARAGE")

    def test_build_location_tree_and_search(self):
        spot = Location.objects.create(
            name="Pasta Bin",
            parent=self.shelf,
            kind=Location.Kind.SPOT,
            code="PASTA1",
        )
        flat = flatten_tree(build_location_tree())
        self.assertEqual([e["location"] for e in flat], [self.garage, self.pantry, self.shelf, spot])
        self.assertEqual([e["depth"] for e in flat], [0, 0, 1, 2])

        # Search keeps ancestor chain
        filtered = flatten_tree(build_location_tree(search="pasta"))
        self.assertEqual([e["location"] for e in filtered], [self.pantry, self.shelf, spot])

    def test_get_descendants(self):
        spot = Location.objects.create(name="Bin 1", parent=self.shelf, kind=Location.Kind.SPOT)
        self.assertEqual(get_descendants(self.pantry, include_self=True), [self.pantry, self.shelf, spot])
        self.assertEqual(get_descendants(self.pantry, include_self=False), [self.shelf, spot])

    def test_bulk_create_grid_numeric_and_alpha(self):
        created_num = bulk_create_grid(
            self.shelf,
            rows=2,
            cols=3,
            row_style="numeric",
            col_style="numeric",
            name_prefix="Spot",
            code_prefix="p a",
        )
        self.assertEqual(len(created_num), 6)
        self.assertEqual(created_num[0].name, "Spot 1-1")
        self.assertEqual(created_num[0].code, "P-A-1-1")
        self.assertEqual(created_num[-1].name, "Spot 2-3")
        self.assertEqual(created_num[-1].code, "P-A-2-3")

        created_alpha = bulk_create_grid(
            self.garage,
            rows=2,
            cols=2,
            row_style="alpha",
            col_style="numeric",
            name_prefix="Crate",
            code_prefix="GAR",
            kind=Location.Kind.CONTAINER,
        )
        self.assertEqual([c.name for c in created_alpha], ["Crate A1", "Crate A2", "Crate B1", "Crate B2"])
        self.assertEqual([c.code for c in created_alpha], ["GAR-A1", "GAR-A2", "GAR-B1", "GAR-B2"])
        self.assertTrue(all(c.kind == Location.Kind.CONTAINER for c in created_alpha))

    def test_bulk_create_grid_rejects_over_100(self):
        with self.assertRaises(ValueError):
            bulk_create_grid(self.shelf, rows=11, cols=10)

    def test_qr_url_and_svg_and_resolve(self):
        with override_settings(HORREUM_BASE_URL="https://horreum.home"):
            url = get_qr_url(self.shelf)
        self.assertEqual(url, "https://horreum.home/q/SHF-A/")

        svg = render_qr_svg(url)
        self.assertIn("<svg", svg)
        self.assertIn('class="qr-svg"', svg)

        self.assertEqual(resolve_scan_target("https://horreum.home/q/shf-a/"), self.shelf)
        self.assertEqual(resolve_scan_target("/q/SHF-A"), self.shelf)
        self.assertEqual(resolve_scan_target("shf-a"), self.shelf)
        self.assertIsNone(resolve_scan_target("NO-SUCH-CODE"))
        self.assertIsNone(resolve_scan_target(""))
        self.assertIsNone(resolve_scan_target("http://example.com/not-a-spot"))


class LocationViewTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser(
            username="owner",
            email="owner@example.com",
            password="Owner!Password#1",
        )
        self.room = Location.objects.create(name="Pantry", kind=Location.Kind.ROOM, code="PANTRY")
        self.shelf = Location.objects.create(
            name="Shelf A",
            parent=self.room,
            kind=Location.Kind.SHELF,
            code="SHF-A",
        )

    def test_all_location_routes_require_login(self):
        urls = [
            reverse("locations:list"),
            reverse("locations:create"),
            reverse("locations:labels"),
            reverse("locations:scan"),
            reverse("qr_spot", args=[self.shelf.code]),
            reverse("locations:edit", args=[self.shelf.code]),
            reverse("locations:bulk_grid", args=[self.shelf.code]),
            reverse("locations:qr_svg", args=[self.shelf.code]),
        ]
        for url in urls:
            with self.subTest(url=url):
                res = self.client.get(url)
                self.assertRedirects(res, f"{reverse('core:login')}?next={url}")

    def test_list_htmx_search_and_dashboard_count(self):
        self.client.force_login(self.user)
        dash = self.client.get(reverse("core:dashboard"))
        self.assertEqual(dash.status_code, 200)
        self.assertEqual(dash.context["summary"]["locations"], 2)

        htmx_res = self.client.get(
            reverse("locations:list"),
            {"q": "shelf"},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(htmx_res.status_code, 200)
        self.assertTemplateUsed(htmx_res, "locations/partials/location_tree.html")
        self.assertContains(htmx_res, "Shelf A")
        self.assertContains(htmx_res, "Pantry")

    def test_create_with_parent_edit_and_delete_cascade(self):
        self.client.force_login(self.user)
        create_res = self.client.post(
            reverse("locations:create"),
            {
                "name": "Top Bin",
                "parent": self.shelf.pk,
                "kind": Location.Kind.CONTAINER,
                "row": "1",
                "column": "A",
                "code": "top-bin",
                "sort_order": 1,
                "notes": "Dry goods",
            },
        )
        self.assertRedirects(create_res, "/q/TOP-BIN/")
        created = Location.objects.get(code="TOP-BIN")
        self.assertEqual(created.parent, self.shelf)

        # Edit form must exclude self and descendants from parent choices
        edit_page = self.client.get(reverse("locations:edit", args=[self.room.code]))
        parent_ids = {pk for pk, _ in edit_page.context["form"].fields["parent"].choices if pk}
        self.assertNotIn(self.room.pk, parent_ids)
        self.assertNotIn(self.shelf.pk, parent_ids)
        self.assertNotIn(created.pk, parent_ids)

        # Update name
        edit_res = self.client.post(
            reverse("locations:edit", args=[created.code]),
            {
                "name": "Renamed Bin",
                "parent": self.shelf.pk,
                "kind": Location.Kind.CONTAINER,
                "row": "1",
                "column": "A",
                "code": "TOP-BIN",
                "sort_order": 1,
                "notes": "",
            },
        )
        self.assertRedirects(edit_res, "/q/TOP-BIN/")
        created.refresh_from_db()
        self.assertEqual(created.name, "Renamed Bin")

        # Deleting shelf cascades child and redirects to parent room
        del_res = self.client.post(reverse("locations:delete", args=[self.shelf.code]))
        self.assertRedirects(del_res, "/q/PANTRY/")
        self.assertFalse(Location.objects.filter(pk__in=[self.shelf.pk, created.pk]).exists())

    def test_spot_detail_canonical_redirect_and_shelf_grid(self):
        self.client.force_login(self.user)
        bulk_create_grid(self.shelf, rows=2, cols=2, code_prefix="S")

        # Lowercase redirects to canonical uppercase URL
        lower_res = self.client.get("/q/shf-a/")
        self.assertRedirects(lower_res, "/q/SHF-A/")

        detail = self.client.get("/q/SHF-A/")
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, "Pantry")
        self.assertContains(detail, "Shelf A")
        self.assertContains(detail, "Spot 1-1")
        self.assertContains(detail, "shelf-grid")

    def test_bulk_grid_view(self):
        self.client.force_login(self.user)
        res = self.client.post(
            reverse("locations:bulk_grid", args=[self.shelf.code]),
            {
                "rows": 2,
                "cols": 3,
                "row_style": "alpha",
                "col_style": "numeric",
                "name_prefix": "Slot",
                "code_prefix": "PA",
                "kind": Location.Kind.SPOT,
            },
        )
        self.assertRedirects(res, "/q/SHF-A/")
        self.assertEqual(self.shelf.children.count(), 6)

    def test_qr_svg_endpoint(self):
        self.client.force_login(self.user)
        res = self.client.get(reverse("locations:qr_svg", args=[self.shelf.code]))
        self.assertEqual(res.status_code, 200)
        self.assertIn("image/svg+xml", res["Content-Type"])
        self.assertIn(b"<svg", res.content)

    def test_label_sheet_filters(self):
        self.client.force_login(self.user)
        spot = Location.objects.create(
            name="Spot 1",
            parent=self.shelf,
            kind=Location.Kind.SPOT,
            code="SP1",
        )
        other = Location.objects.create(name="Basement", kind=Location.Kind.ROOM, code="BSMT")

        # Root + spots_only
        res_branch = self.client.get(
            reverse("locations:labels"),
            {"root": self.room.code, "spots_only": "1", "size": "compact"},
        )
        self.assertEqual(res_branch.status_code, 200)
        self.assertEqual(len(res_branch.context["labels"]), 1)
        self.assertEqual(res_branch.context["labels"][0]["location"], spot)
        self.assertContains(res_branch, "label-size-compact")

        # Explicit codes
        res_codes = self.client.get(
            reverse("locations:labels"),
            {"codes": f"{other.code},{self.shelf.code}", "size": "large"},
        )
        self.assertEqual(res_codes.status_code, 200)
        returned_codes = {item["location"].code for item in res_codes.context["labels"]}
        self.assertEqual(returned_codes, {other.code, self.shelf.code})
        self.assertContains(res_codes, "label-size-large")

    def test_scan_page_and_resolve_json_and_form(self):
        self.client.force_login(self.user)
        scan_page = self.client.get(reverse("locations:scan"))
        self.assertEqual(scan_page.status_code, 200)
        self.assertContains(scan_page, "html5-qrcode.min.js")

        # JSON success
        ok_json = self.client.post(
            reverse("locations:scan_resolve"),
            data=json.dumps({"code": "https://horreum.local/q/shf-a/"}),
            content_type="application/json",
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(ok_json.status_code, 200)
        self.assertEqual(
            ok_json.json(),
            {"ok": True, "url": "/q/SHF-A/", "code": "SHF-A", "name": "Shelf A"},
        )

        # JSON not found
        miss_json = self.client.post(
            reverse("locations:scan_resolve"),
            data=json.dumps({"code": "UNKNOWN"}),
            content_type="application/json",
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(miss_json.status_code, 404)
        self.assertFalse(miss_json.json()["ok"])

        # Form POST success & miss
        ok_form = self.client.post(reverse("locations:scan_resolve"), {"code": "shf-a"})
        self.assertRedirects(ok_form, "/q/SHF-A/")

        miss_form = self.client.post(reverse("locations:scan_resolve"), {"code": "NOPE"})
        self.assertRedirects(miss_form, reverse("locations:scan"))

    def test_scan_resolve_routes_ean_barcodes_to_barcode_detail(self):
        self.client.force_login(self.user)

        json_res = self.client.post(
            reverse("locations:scan_resolve"),
            data=json.dumps({"code": "400-1234567890"}),
            content_type="application/json",
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(json_res.status_code, 200)
        data = json_res.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["kind"], "barcode")
        self.assertEqual(data["url"], "/inventory/barcode/4001234567890/")

        form_res = self.client.post(reverse("locations:scan_resolve"), {"code": "4001234567890"})
        self.assertRedirects(
            form_res,
            "/inventory/barcode/4001234567890/",
            fetch_redirect_response=False,
        )
