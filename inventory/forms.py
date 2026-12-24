from decimal import Decimal

from django import forms
from django.utils.translation import gettext_lazy as _

from locations.models import Location
from locations.services import build_location_tree, flatten_tree

from .models import Category, Product, ProductUnit
from .services import build_category_tree, flatten_category_tree, get_category_descendant_ids


def build_category_choices(
    empty_label=None,
    exclude_ids: set[int] | None = None,
) -> list[tuple[str, str]]:
    """Build indented hierarchical category choices for forms and selects."""
    label = _("— Uncategorized —") if empty_label is None else empty_label
    rows = flatten_category_tree(build_category_tree())
    excluded = exclude_ids or set()
    choices: list[tuple[str, str]] = [("", label)]
    for entry in rows:
        cat = entry["category"]
        if cat.pk in excluded:
            continue
        indent = "— " * entry["depth"]
        choices.append((str(cat.pk), f"{indent}{cat.name}"))
    return choices


def build_location_choices(empty_label=None) -> list[tuple[str, str]]:
    """Build indented hierarchical location choices for forms and selects."""
    label = _("— Unassigned —") if empty_label is None else empty_label
    rows = flatten_tree(build_location_tree())
    choices: list[tuple[str, str]] = [("", label)]
    for entry in rows:
        loc = entry["location"]
        indent = "— " * entry["depth"]
        choices.append((str(loc.pk), f"{indent}{loc.name} [{loc.code}]"))
    return choices


class CategoryForm(forms.ModelForm):
    class Meta:
        model = Category
        fields = ["name", "parent", "sort_order"]
        labels = {
            "name": _("Name"),
            "parent": _("Parent category"),
            "sort_order": _("Sort order"),
        }
        widgets = {
            "name": forms.TextInput(attrs={"placeholder": _("e.g. Tools, Hand Tools, Dairy"), "autofocus": True}),
            "sort_order": forms.NumberInput(attrs={"min": 0}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["parent"].required = False
        exclude_ids: set[int] = set()
        if self.instance and self.instance.pk:
            exclude_ids = get_category_descendant_ids(self.instance, include_self=True)
        self.fields["parent"].queryset = Category.objects.all()
        self.fields["parent"].choices = build_category_choices(
            _("— None (top-level) —"),
            exclude_ids=exclude_ids,
        )

    def clean_sort_order(self):
        return self.cleaned_data.get("sort_order") or 0


class ProductForm(forms.ModelForm):
    class Meta:
        model = Product
        fields = [
            "name",
            "category",
            "unit",
            "min_quantity",
            "default_location",
            "default_shelf_life_days",
            "barcode",
            "notes",
        ]
        labels = {
            "name": _("Name"),
            "category": _("Category"),
            "unit": _("Unit"),
            "min_quantity": _("Minimum quantity"),
            "default_location": _("Default location"),
            "default_shelf_life_days": _("Default shelf life (days)"),
            "barcode": _("Barcode"),
            "notes": _("Notes"),
        }
        widgets = {
            "name": forms.TextInput(attrs={"placeholder": _("e.g. Oat Milk, Pasta, Toilet Paper"), "autofocus": True}),
            "min_quantity": forms.NumberInput(attrs={"min": 0, "step": "any", "inputmode": "decimal"}),
            "default_shelf_life_days": forms.NumberInput(
                attrs={"min": 1, "placeholder": _("Optional — leave blank if variable or non-perishable"), "inputmode": "numeric"}
            ),
            "barcode": forms.TextInput(attrs={"placeholder": _("Optional EAN / UPC"), "inputmode": "numeric"}),
            "notes": forms.Textarea(attrs={"rows": 3, "placeholder": _("Optional notes (brand, size, storage tips)")}),
        }
        help_texts = {
            "min_quantity": _("Set above 0 to flag this product as low stock when total quantity drops below it."),
            "default_shelf_life_days": _("Optional. If set, suggests an expiry date when placing new batches."),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["category"].required = False
        self.fields["category"].queryset = Category.objects.all()
        self.fields["category"].choices = build_category_choices(_("— Uncategorized —"))
        self.fields["default_location"].required = False
        self.fields["default_location"].queryset = Location.objects.all()
        self.fields["default_location"].choices = build_location_choices(_("— None —"))
        self.fields["default_shelf_life_days"].required = False
        self.fields["min_quantity"].required = False

    def clean_min_quantity(self):
        value = self.cleaned_data.get("min_quantity")
        return value if value is not None else 0


PRICE_MODE_CHOICES = [
    ("unit", _("Per unit")),
    ("total", _("Total")),
]


class ProductCreateForm(ProductForm):
    initial_quantity = forms.DecimalField(
        label=_("Opening quantity"),
        max_digits=10,
        decimal_places=2,
        min_value=0,
        required=False,
        widget=forms.NumberInput(attrs={"min": 0, "step": "any", "placeholder": _("Optional, e.g. 2"), "inputmode": "decimal"}),
    )
    initial_location = forms.ModelChoiceField(
        label=_("Spot / location"),
        queryset=Location.objects.all(),
        required=False,
    )
    initial_expires_at = forms.DateField(
        label=_("Expiry date"),
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    initial_notes = forms.CharField(
        label=_("Batch note"),
        max_length=240,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": _("Optional note for this batch")}),
    )
    initial_variation = forms.CharField(
        label=_("Brand / variation"),
        max_length=120,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": _("Optional, e.g. Store Brand, Organic")}),
    )
    initial_price = forms.DecimalField(
        label=_("Purchase price"),
        max_digits=10,
        decimal_places=2,
        min_value=Decimal("0.01"),
        required=False,
        widget=forms.NumberInput(
            attrs={"min": "0.01", "step": "any", "placeholder": _("Optional, e.g. 2.49"), "inputmode": "decimal"}
        ),
    )
    initial_price_mode = forms.ChoiceField(
        label=_("Price applies to"),
        choices=PRICE_MODE_CHOICES,
        initial="unit",
        required=False,
    )
    initial_store = forms.CharField(
        label=_("Store"),
        max_length=120,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": _("Optional, e.g. Local Grocer")}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["initial_location"].choices = build_location_choices(_("— Unassigned —"))


class PlaceStockForm(forms.Form):
    MODE_CHOICES = [
        ("existing", _("Existing product")),
        ("new", _("New product")),
    ]

    mode = forms.ChoiceField(choices=MODE_CHOICES, initial="existing", required=False)
    product = forms.ModelChoiceField(queryset=Product.objects.all(), required=False)
    new_product_name = forms.CharField(max_length=160, required=False)
    new_product_unit = forms.ChoiceField(choices=Product.Unit.choices, initial=Product.Unit.PCS, required=False)
    new_product_category = forms.ModelChoiceField(queryset=Category.objects.all(), required=False)
    new_product_min_quantity = forms.DecimalField(
        max_digits=10,
        decimal_places=2,
        min_value=0,
        required=False,
    )
    new_product_shelf_life_days = forms.IntegerField(min_value=1, required=False)
    new_product_barcode = forms.CharField(max_length=64, required=False)
    location = forms.ModelChoiceField(queryset=Location.objects.all(), required=False)
    quantity = forms.DecimalField(max_digits=10, decimal_places=2, min_value=0.01, initial=1)
    purchase_unit = forms.ModelChoiceField(queryset=ProductUnit.objects.all(), required=False)
    variation_name = forms.CharField(max_length=120, required=False)
    expires_at = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}))
    notes = forms.CharField(max_length=240, required=False)
    price = forms.DecimalField(
        max_digits=10,
        decimal_places=2,
        min_value=Decimal("0.01"),
        required=False,
    )
    price_mode = forms.ChoiceField(
        choices=PRICE_MODE_CHOICES,
        initial="unit",
        required=False,
    )
    store = forms.CharField(max_length=120, required=False)

    def clean(self):
        cleaned = super().clean()
        mode = cleaned.get("mode") or "existing"
        cleaned["mode"] = mode

        if mode == "new":
            name = (cleaned.get("new_product_name") or "").strip()
            if not name:
                self.add_error("new_product_name", _("Enter a product name."))
            cleaned["new_product_name"] = name
            cleaned["new_product_unit"] = cleaned.get("new_product_unit") or Product.Unit.PCS
            cleaned["new_product_min_quantity"] = cleaned.get("new_product_min_quantity") or 0
        else:
            if not cleaned.get("product"):
                self.add_error("product", _("Select a product to place."))

        return cleaned


class MoveLotForm(forms.Form):
    target_location = forms.ModelChoiceField(queryset=Location.objects.all(), required=False)
    quantity = forms.DecimalField(max_digits=10, decimal_places=2, min_value=0.01, required=False)


class AdjustLotForm(forms.Form):
    quantity = forms.DecimalField(max_digits=10, decimal_places=2, min_value=0)
    variation_name = forms.CharField(max_length=120, required=False)
    unit_price = forms.DecimalField(
        max_digits=12,
        decimal_places=4,
        min_value=Decimal("0"),
        required=False,
    )
    expires_at = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}))
    notes = forms.CharField(max_length=240, required=False)


class PriceRecordForm(forms.Form):
    price = forms.DecimalField(
        label=_("Price"),
        max_digits=10,
        decimal_places=2,
        min_value=Decimal("0.01"),
        widget=forms.NumberInput(attrs={"min": "0.01", "step": "any", "placeholder": _("e.g. 2.49"), "inputmode": "decimal"}),
    )
    purchase_unit = forms.ModelChoiceField(queryset=ProductUnit.objects.all(), required=False)
    variation_name = forms.CharField(max_length=120, required=False)
    store = forms.CharField(max_length=120, required=False)
    recorded_at = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}))
    notes = forms.CharField(max_length=240, required=False)


class ProductUnitForm(forms.Form):
    name = forms.CharField(
        label=_("Unit name"),
        max_length=40,
        widget=forms.TextInput(attrs={"placeholder": _("e.g. box, crate, 6-pack"), "list": "common-pack-units"}),
    )
    conversion_factor = forms.DecimalField(
        label=_("Conversion factor"),
        max_digits=10,
        decimal_places=2,
        min_value=Decimal("0.01"),
        widget=forms.NumberInput(attrs={"min": "0.01", "step": "any", "placeholder": _("e.g. 24"), "inputmode": "decimal"}),
    )
    is_default_purchase = forms.BooleanField(label=_("Default purchase unit"), required=False)
