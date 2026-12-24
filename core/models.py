from django.db import models


class HouseholdSettings(models.Model):
    timezone = models.CharField(
        max_length=64,
        blank=True,
        default="",
        help_text="IANA timezone name for displaying dates and times.",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Household settings"
        verbose_name_plural = "Household settings"

    def __str__(self) -> str:
        return self.timezone or "Default"
