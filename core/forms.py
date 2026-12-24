from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.password_validation import validate_password
from django.utils.translation import gettext_lazy as _

from .models import ApiToken, HouseholdSettings
from .notifications import parse_email_recipients, validate_http_url
from .services import (
    CURRENCY_CHOICES,
    get_supported_languages,
    get_timezone_choices,
    is_valid_currency,
    is_valid_language,
    is_valid_timezone,
    normalize_language_code,
)

User = get_user_model()


class SetupForm(forms.Form):
    username = forms.CharField(
        label=_("Username"),
        max_length=150,
        widget=forms.TextInput(
            attrs={
                "autocomplete": "username",
                "placeholder": _("admin"),
                "autofocus": True,
            }
        ),
    )
    email = forms.EmailField(
        label=_("Email"),
        required=False,
        widget=forms.EmailInput(
            attrs={
                "autocomplete": "email",
                "placeholder": _("you@example.com (optional)"),
            }
        ),
    )
    language = forms.ChoiceField(
        label=_("Household language"),
        required=False,
        choices=(),
    )
    password = forms.CharField(
        label=_("Password"),
        strip=False,
        widget=forms.PasswordInput(
            attrs={
                "autocomplete": "new-password",
                "placeholder": _("Create a strong password"),
            }
        ),
    )
    password_confirm = forms.CharField(
        label=_("Confirm password"),
        strip=False,
        widget=forms.PasswordInput(
            attrs={
                "autocomplete": "new-password",
                "placeholder": _("Repeat password"),
            }
        ),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["language"].choices = get_supported_languages()

    def clean_language(self):
        raw = (self.cleaned_data.get("language") or "").strip()
        if not raw:
            return ""
        clean = normalize_language_code(raw)
        if not clean:
            raise forms.ValidationError(_("Select a valid language."))
        return clean

    def clean_username(self):
        username = self.cleaned_data["username"].strip()
        if User.objects.filter(username=username).exists():
            raise forms.ValidationError(_("That username is already taken."))
        return username

    def clean(self):
        cleaned = super().clean()
        password = cleaned.get("password")
        password_confirm = cleaned.get("password_confirm")
        if password and password_confirm and password != password_confirm:
            self.add_error("password_confirm", _("Passwords do not match."))
        elif password:
            temp_user = User(
                username=cleaned.get("username", ""),
                email=cleaned.get("email", ""),
            )
            try:
                validate_password(password, user=temp_user)
            except forms.ValidationError as exc:
                self.add_error("password", exc)
        return cleaned


class LoginForm(AuthenticationForm):
    username = forms.CharField(
        label=_("Username"),
        max_length=150,
        widget=forms.TextInput(
            attrs={
                "autocomplete": "username",
                "placeholder": _("Username"),
                "autofocus": True,
            }
        ),
    )
    password = forms.CharField(
        label=_("Password"),
        strip=False,
        widget=forms.PasswordInput(
            attrs={
                "autocomplete": "current-password",
                "placeholder": _("Password"),
            }
        ),
    )


class HouseholdUserCreateForm(forms.Form):
    username = forms.CharField(
        label=_("Username"),
        max_length=150,
        widget=forms.TextInput(
            attrs={
                "autocomplete": "off",
                "placeholder": _("e.g. alex"),
            }
        ),
    )
    password = forms.CharField(
        label=_("Password"),
        strip=False,
        widget=forms.PasswordInput(
            attrs={
                "autocomplete": "new-password",
                "placeholder": _("Password"),
            }
        ),
    )
    is_staff = forms.BooleanField(
        label=_("Household admin (can manage members)"),
        required=False,
    )

    def clean_username(self):
        username = self.cleaned_data["username"].strip()
        if not username:
            raise forms.ValidationError(_("Username is required."))
        if User.objects.filter(username=username).exists():
            raise forms.ValidationError(_("A member with that username already exists."))
        return username

    def clean_password(self):
        password = self.cleaned_data["password"]
        temp_user = User(username=self.cleaned_data.get("username", ""))
        validate_password(password, user=temp_user)
        return password


class TimezoneSettingsForm(forms.Form):
    timezone = forms.ChoiceField(label=_("Display timezone"), choices=())

    def __init__(self, *args, current_tz: str | None = None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["timezone"].choices = get_timezone_choices(current_tz=current_tz)

    def clean_timezone(self):
        tz_name = (self.cleaned_data["timezone"] or "").strip()
        if not is_valid_timezone(tz_name):
            raise forms.ValidationError(_("Select a valid timezone."))
        return tz_name


class CurrencySettingsForm(forms.Form):
    currency_code = forms.ChoiceField(label=_("Display currency"), choices=CURRENCY_CHOICES)

    def clean_currency_code(self):
        code = (self.cleaned_data["currency_code"] or "").strip().upper()
        if not is_valid_currency(code):
            raise forms.ValidationError(_("Select a valid currency."))
        return code


class HouseholdLanguageForm(forms.Form):
    language = forms.ChoiceField(label=_("Household default language"), choices=())

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["language"].choices = get_supported_languages()

    def clean_language(self):
        code = (self.cleaned_data["language"] or "").strip()
        if not is_valid_language(code):
            raise forms.ValidationError(_("Select a valid language."))
        return normalize_language_code(code)


class UserLanguageForm(forms.Form):
    language = forms.ChoiceField(label=_("Your language"), required=False, choices=())

    def __init__(self, *args, household_language_label: str = "English", **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["language"].choices = [
            ("", _("Use household default (%(language)s)") % {"language": household_language_label}),
            *get_supported_languages(),
        ]

    def clean_language(self):
        raw = (self.cleaned_data.get("language") or "").strip()
        if raw == "":
            return ""
        if not is_valid_language(raw):
            raise forms.ValidationError(_("Select a valid language."))
        return normalize_language_code(raw)


class NotificationSettingsForm(forms.Form):
    openfoodfacts_enabled = forms.BooleanField(
        label=_("Enable OpenFoodFacts barcode auto-fill"),
        required=False,
    )
    notifications_enabled = forms.BooleanField(
        label=_("Enable scheduled expiration alerts"),
        required=False,
    )
    notify_days_before = forms.IntegerField(
        label=_("Days before expiry"),
        min_value=0,
        max_value=365,
        initial=7,
        widget=forms.NumberInput(attrs={"min": 0, "max": 365, "inputmode": "numeric"}),
    )
    notify_include_expired = forms.BooleanField(
        label=_("Include already expired batches"),
        required=False,
        initial=True,
    )
    notify_check_hour = forms.IntegerField(
        label=_("Daily check hour (local)"),
        min_value=0,
        max_value=23,
        initial=8,
        widget=forms.NumberInput(attrs={"min": 0, "max": 23, "inputmode": "numeric"}),
    )
    notify_cooldown_days = forms.IntegerField(
        label=_("Repeat cooldown (days)"),
        min_value=1,
        max_value=30,
        initial=3,
        widget=forms.NumberInput(attrs={"min": 1, "max": 30, "inputmode": "numeric"}),
    )

    # ntfy
    ntfy_enabled = forms.BooleanField(label=_("Enable ntfy alerts"), required=False)
    ntfy_url = forms.CharField(
        label=_("ntfy topic URL"),
        max_length=500,
        required=False,
        widget=forms.URLInput(attrs={"placeholder": "https://ntfy.example.com/horreum-alerts"}),
    )
    ntfy_token = forms.CharField(
        label=_("Access token"),
        max_length=255,
        required=False,
        widget=forms.PasswordInput(
            render_value=False,
            attrs={"placeholder": _("Leave blank to keep saved token"), "autocomplete": "new-password"},
        ),
    )
    clear_ntfy_token = forms.BooleanField(label=_("Clear saved ntfy token"), required=False)
    ntfy_priority = forms.ChoiceField(
        label=_("Priority"),
        choices=HouseholdSettings.NtfyPriority.choices,
        required=False,
        initial=HouseholdSettings.NtfyPriority.DEFAULT,
    )

    # Webhook
    webhook_enabled = forms.BooleanField(label=_("Enable webhook alerts"), required=False)
    webhook_url = forms.CharField(
        label=_("Webhook URL"),
        max_length=500,
        required=False,
        widget=forms.URLInput(attrs={"placeholder": "https://hooks.example.com/horreum"}),
    )
    webhook_secret = forms.CharField(
        label=_("HMAC signing secret"),
        max_length=255,
        required=False,
        widget=forms.PasswordInput(
            render_value=False,
            attrs={"placeholder": _("Leave blank to keep saved secret"), "autocomplete": "new-password"},
        ),
    )
    clear_webhook_secret = forms.BooleanField(label=_("Clear saved webhook secret"), required=False)

    # Email / SMTP
    email_enabled = forms.BooleanField(label=_("Enable email alerts"), required=False)
    email_recipients = forms.CharField(
        label=_("Recipient email(s)"),
        max_length=500,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "household@example.com, alex@example.com"}),
    )
    smtp_host = forms.CharField(
        label=_("SMTP host"),
        max_length=255,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": _("Optional — falls back to EMAIL_HOST env var")}),
    )
    smtp_port = forms.IntegerField(
        label=_("SMTP port"),
        min_value=1,
        max_value=65535,
        required=False,
        initial=587,
        widget=forms.NumberInput(attrs={"min": 1, "max": 65535, "inputmode": "numeric"}),
    )
    smtp_username = forms.CharField(
        label=_("SMTP username"),
        max_length=255,
        required=False,
        widget=forms.TextInput(attrs={"autocomplete": "off"}),
    )
    smtp_password = forms.CharField(
        label=_("SMTP password"),
        max_length=255,
        required=False,
        widget=forms.PasswordInput(
            render_value=False,
            attrs={"placeholder": _("Leave blank to keep saved password"), "autocomplete": "new-password"},
        ),
    )
    clear_smtp_password = forms.BooleanField(label=_("Clear saved SMTP password"), required=False)
    smtp_use_tls = forms.BooleanField(label=_("Use STARTTLS"), required=False, initial=True)
    smtp_use_ssl = forms.BooleanField(label=_("Use SSL/TLS"), required=False, initial=False)
    smtp_from_email = forms.EmailField(
        label=_("From email"),
        max_length=255,
        required=False,
        widget=forms.EmailInput(attrs={"placeholder": _("horreum@example.com (optional)")}),
    )

    def clean_ntfy_url(self):
        value = (self.cleaned_data.get("ntfy_url") or "").strip()
        if not value:
            return ""
        try:
            return validate_http_url(value)
        except ValueError as exc:
            raise forms.ValidationError(str(exc)) from exc

    def clean_webhook_url(self):
        value = (self.cleaned_data.get("webhook_url") or "").strip()
        if not value:
            return ""
        try:
            return validate_http_url(value)
        except ValueError as exc:
            raise forms.ValidationError(str(exc)) from exc

    def clean_email_recipients(self):
        value = (self.cleaned_data.get("email_recipients") or "").strip()
        if not value:
            return ""
        try:
            return ", ".join(parse_email_recipients(value))
        except ValueError as exc:
            raise forms.ValidationError(str(exc)) from exc

    def clean_smtp_port(self):
        return self.cleaned_data.get("smtp_port") or 587

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("smtp_use_tls") and cleaned.get("smtp_use_ssl"):
            self.add_error("smtp_use_ssl", _("Enable either STARTTLS or SSL/TLS, not both."))
        return cleaned


class ApiTokenCreateForm(forms.Form):
    EXPIRY_CHOICES = [
        ("", _("Never expires")),
        ("30", _("30 days")),
        ("90", _("90 days")),
        ("365", _("1 year")),
    ]

    name = forms.CharField(
        label=_("Token name"),
        max_length=100,
        widget=forms.TextInput(attrs={"placeholder": _("e.g. Home Assistant, Shopping App")}),
    )
    scope = forms.ChoiceField(
        label=_("Permissions"),
        choices=ApiToken.Scope.choices,
        initial=ApiToken.Scope.READ_WRITE,
    )
    expires_in_days = forms.ChoiceField(
        label=_("Expiration"),
        choices=EXPIRY_CHOICES,
        required=False,
        initial="",
    )

    def clean_name(self):
        value = (self.cleaned_data.get("name") or "").strip()
        if not value:
            raise forms.ValidationError(_("Enter a token name."))
        return value

    def clean_expires_in_days(self):
        raw = (self.cleaned_data.get("expires_in_days") or "").strip()
        if not raw:
            return None
        try:
            days = int(raw)
        except ValueError as exc:
            raise forms.ValidationError(_("Select a valid expiration.")) from exc
        if days not in (30, 90, 365):
            raise forms.ValidationError(_("Select a valid expiration."))
        return days


class AiSettingsForm(forms.Form):
    ai_provider = forms.ChoiceField(
        label=_("AI provider"),
        choices=HouseholdSettings.AiProvider.choices,
        initial=HouseholdSettings.AiProvider.DISABLED,
    )
    ai_base_url = forms.CharField(
        label=_("API base URL"),
        max_length=500,
        required=False,
        widget=forms.URLInput(
            attrs={"placeholder": _("Optional — e.g. http://ollama:11434/v1 or https://api.openai.com/v1")}
        ),
    )
    ai_api_key = forms.CharField(
        label=_("API key"),
        max_length=255,
        required=False,
        widget=forms.PasswordInput(
            render_value=False,
            attrs={"placeholder": _("Leave blank to keep saved key (optional for local Ollama)"), "autocomplete": "new-password"},
        ),
    )
    clear_ai_api_key = forms.BooleanField(label=_("Clear saved API key"), required=False)
    ai_model = forms.CharField(
        label=_("Model name"),
        max_length=120,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": _("e.g. gpt-4o-mini, llama3.2, claude-3-5-haiku-latest")}),
    )
    ai_dietary_notes = forms.CharField(
        label=_("Household dietary notes"),
        max_length=300,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": _("e.g. vegetarian, no peanuts, kid-friendly")}),
    )

    def clean_ai_base_url(self):
        value = (self.cleaned_data.get("ai_base_url") or "").strip()
        if not value:
            return ""
        try:
            return validate_http_url(value)
        except ValueError as exc:
            raise forms.ValidationError(str(exc)) from exc


class MealSuggestionForm(forms.Form):
    MEAL_TYPE_CHOICES = [
        ("any", _("Any meal")),
        ("breakfast", _("Breakfast")),
        ("lunch", _("Lunch")),
        ("dinner", _("Dinner")),
        ("snack", _("Snack")),
        ("dessert", _("Dessert")),
    ]
    MODE_CHOICES = [
        ("auto", _("Automatic (AI if configured, else local)")),
        ("local", _("Local pantry matcher (offline)")),
        ("llm", _("External AI provider only")),
    ]

    meal_type = forms.ChoiceField(label=_("Meal type"), choices=MEAL_TYPE_CHOICES, initial="any")
    max_prep_minutes = forms.IntegerField(
        label=_("Max prep time (min)"),
        required=False,
        min_value=5,
        max_value=240,
        widget=forms.NumberInput(attrs={"min": 5, "max": 240, "placeholder": _("Any"), "inputmode": "numeric"}),
    )
    servings = forms.IntegerField(
        label=_("Servings"),
        min_value=1,
        max_value=20,
        initial=2,
        widget=forms.NumberInput(attrs={"min": 1, "max": 20, "inputmode": "numeric"}),
    )
    count = forms.IntegerField(
        label=_("Suggestions"),
        min_value=1,
        max_value=6,
        initial=3,
        widget=forms.NumberInput(attrs={"min": 1, "max": 6, "inputmode": "numeric"}),
    )
    expiring_days = forms.IntegerField(
        label=_("Expiring window (days)"),
        min_value=0,
        max_value=60,
        initial=7,
        widget=forms.NumberInput(attrs={"min": 0, "max": 60, "inputmode": "numeric"}),
    )
    focus_expiring = forms.BooleanField(
        label=_("Prioritize soon-to-expire ingredients"),
        required=False,
        initial=True,
    )
    include_missing_ingredients = forms.BooleanField(
        label=_("Allow recipes with missing items to buy"),
        required=False,
        initial=True,
    )
    dietary_preferences = forms.CharField(
        label=_("Dietary preferences"),
        max_length=200,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": _("e.g. vegetarian, vegan, quick")}),
    )
    custom_prompt = forms.CharField(
        label=_("Extra instructions (AI)"),
        max_length=300,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": _("e.g. one-pot meal, spicy, high protein")}),
    )
    mode = forms.ChoiceField(label=_("Engine"), choices=MODE_CHOICES, initial="auto")
