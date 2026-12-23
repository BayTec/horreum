import re

from django.core.exceptions import ValidationError
from django.db import models
from django.urls import reverse

CODE_PATTERN = re.compile(r"^[A-Z0-9_-]+$")


class Location(models.Model):
    class Kind(models.TextChoices):
        ROOM = "room", "Room / Area"
        UNIT = "unit", "Storage Unit"
        SHELF = "shelf", "Shelf / Level"
        SPOT = "spot", "Spot / Position"
        CONTAINER = "container", "Container / Bin"

    name = models.CharField(max_length=120)
    parent = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="children",
    )
    kind = models.CharField(
        max_length=20,
        choices=Kind.choices,
        default=Kind.SPOT,
    )
    row = models.CharField(max_length=20, blank=True, default="")
    column = models.CharField(max_length=20, blank=True, default="")
    code = models.CharField(max_length=32, unique=True, db_index=True, blank=True)
    notes = models.TextField(blank=True, default="")
    sort_order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["sort_order", "row", "column", "name"]

    def __str__(self) -> str:
        return self.name

    def clean(self):
        super().clean()
        normalized = (self.code or "").strip().upper()
        if normalized and not CODE_PATTERN.match(normalized):
            raise ValidationError(
                {"code": "Code may only contain letters, numbers, hyphens, and underscores."}
            )
        self.code = normalized

        if self.parent_id and self.pk:
            if self.parent_id == self.pk:
                raise ValidationError(
                    {"parent": "A location cannot be placed inside itself or one of its descendants."}
                )
            visited = {self.pk}
            current = self.parent
            while current is not None:
                if current.pk in visited:
                    raise ValidationError(
                        {"parent": "A location cannot be placed inside itself or one of its descendants."}
                    )
                visited.add(current.pk)
                current = current.parent

    def save(self, *args, **kwargs):
        self.code = (self.code or "").strip().upper()
        if not self.code:
            from .services import generate_unique_code

            self.code = generate_unique_code()
        super().save(*args, **kwargs)

    def breadcrumb(self) -> list["Location"]:
        trail = []
        visited = set()
        current = self
        while current is not None and current.pk not in visited:
            visited.add(current.pk)
            trail.append(current)
            current = current.parent
        trail.reverse()
        return trail

    @property
    def full_path(self) -> str:
        return " → ".join(loc.name for loc in self.breadcrumb())

    @property
    def position_label(self) -> str:
        row = self.row.strip()
        col = self.column.strip()
        if row and col:
            return f"Row {row} · Col {col}"
        if row:
            return f"Row {row}"
        if col:
            return f"Col {col}"
        return ""

    def get_absolute_url(self) -> str:
        return reverse("qr_spot", kwargs={"code": self.code})
