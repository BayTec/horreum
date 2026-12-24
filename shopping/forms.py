from decimal import Decimal

from django import forms
from django.utils.translation import gettext_lazy as _

from inventory.models import Product, ProductUnit


class AddShoppingItemForm(forms.Form):
    MODE_CHOICES = [
        ("adhoc", _("Quick item")),
        ("product", _("From catalog")),
    ]

    mode = forms.ChoiceField(choices=MODE_CHOICES, initial="adhoc", required=False)
    product = forms.ModelChoiceField(queryset=Product.objects.all(), required=False)
    purchase_unit = forms.ModelChoiceField(queryset=ProductUnit.objects.all(), required=False)
    name = forms.CharField(max_length=160, required=False)
    quantity = forms.DecimalField(
        max_digits=10,
        decimal_places=2,
        min_value=Decimal("0.01"),
        initial=Decimal("1"),
        required=False,
    )
    unit = forms.CharField(max_length=20, required=False)
    notes = forms.CharField(max_length=240, required=False)

    def clean(self):
        cleaned = super().clean()
        mode = cleaned.get("mode")
        if not mode:
            mode = "product" if cleaned.get("product") else "adhoc"
        cleaned["mode"] = mode

        qty = cleaned.get("quantity")
        cleaned["quantity"] = qty if qty is not None else Decimal("1")

        if mode == "product":
            if not cleaned.get("product"):
                self.add_error("product", _("Select a product to add."))
        else:
            name = (cleaned.get("name") or "").strip()
            if not name:
                self.add_error("name", _("Enter an item name."))
            cleaned["name"] = name

        return cleaned
