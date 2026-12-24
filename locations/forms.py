from django import forms
from django.utils.translation import gettext_lazy as _

from .models import Location
from .services import build_location_tree, flatten_tree, get_descendant_ids


class LocationForm(forms.ModelForm):
    class Meta:
        model = Location
        fields = ["name", "parent", "kind", "row", "column", "code", "sort_order", "notes"]
        labels = {
            "name": _("Name"),
            "parent": _("Parent location"),
            "kind": _("Type"),
            "row": _("Row"),
            "column": _("Column"),
            "code": _("Code"),
            "sort_order": _("Sort order"),
            "notes": _("Notes"),
        }
        widgets = {
            "name": forms.TextInput(attrs={"placeholder": _("e.g. Pantry, Shelf A, Spot 1-2"), "autofocus": True}),
            "row": forms.TextInput(attrs={"placeholder": _("e.g. 1 or A")}),
            "column": forms.TextInput(attrs={"placeholder": _("e.g. 2 or B")}),
            "code": forms.TextInput(
                attrs={
                    "placeholder": _("Auto-generated if blank (e.g. A3-2)"),
                    "autocapitalize": "characters",
                    "spellcheck": "false",
                }
            ),
            "sort_order": forms.NumberInput(attrs={"min": 0}),
            "notes": forms.Textarea(attrs={"rows": 3, "placeholder": _("Optional notes about this spot")}),
        }
        help_texts = {
            "code": _("Short QR code identifier. Leave blank to auto-generate one."),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["parent"].required = False
        self.fields["code"].required = False
        self.fields["sort_order"].required = False

        excluded_ids: set[int] = set()
        if self.instance and self.instance.pk:
            excluded_ids = get_descendant_ids(self.instance, include_self=True)

        rows = flatten_tree(build_location_tree())
        choices = [("", _("— None (top-level location) —"))]
        valid_pks = []
        for entry in rows:
            loc = entry["location"]
            if loc.pk in excluded_ids:
                continue
            indent = "— " * entry["depth"]
            choices.append((loc.pk, f"{indent}{loc.name} [{loc.code}]"))
            valid_pks.append(loc.pk)

        self.fields["parent"].queryset = Location.objects.filter(pk__in=valid_pks)
        self.fields["parent"].choices = choices

    def clean_sort_order(self):
        return self.cleaned_data.get("sort_order") or 0

    def clean_code(self):
        return (self.cleaned_data.get("code") or "").strip().upper()


class BulkGridForm(forms.Form):
    AXIS_STYLE_CHOICES = [
        ("numeric", _("Numbers (1, 2, 3...)")),
        ("alpha", _("Letters (A, B, C...)")),
    ]

    rows = forms.IntegerField(label=_("Rows"), min_value=1, max_value=20, initial=3)
    cols = forms.IntegerField(label=_("Columns"), min_value=1, max_value=20, initial=4)
    row_style = forms.ChoiceField(label=_("Row style"), choices=AXIS_STYLE_CHOICES, initial="numeric")
    col_style = forms.ChoiceField(label=_("Column style"), choices=AXIS_STYLE_CHOICES, initial="numeric")
    name_prefix = forms.CharField(
        label=_("Name prefix"),
        max_length=60,
        required=False,
        initial="Spot",
        widget=forms.TextInput(attrs={"placeholder": _("e.g. Spot, Bin, Slot")}),
    )
    code_prefix = forms.CharField(
        label=_("Code prefix"),
        max_length=20,
        required=False,
        widget=forms.TextInput(
            attrs={
                "placeholder": _("Optional, e.g. P-A (creates P-A-1-1)"),
                "autocapitalize": "characters",
                "spellcheck": "false",
            }
        ),
        help_text=_("Leave blank to auto-generate short random QR codes."),
    )
    kind = forms.ChoiceField(label=_("Type"), choices=Location.Kind.choices, initial=Location.Kind.SPOT)

    def clean(self):
        cleaned = super().clean()
        rows = cleaned.get("rows")
        cols = cleaned.get("cols")
        if rows and cols and rows * cols > 100:
            raise forms.ValidationError(_("A grid can create at most 100 spots at once."))
        return cleaned
