from django.urls import path

from . import views

app_name = "core"

urlpatterns = [
    path("", views.dashboard_view, name="dashboard"),
    path("setup/", views.setup_view, name="setup"),
    path("login/", views.HorreumLoginView.as_view(), name="login"),
    path("logout/", views.HorreumLogoutView.as_view(), name="logout"),
    path("language/", views.set_language_cookie_view, name="set_language_cookie"),
    path("settings/", views.settings_view, name="settings"),
    path("settings/timezone/", views.timezone_update_view, name="timezone_update"),
    path("settings/currency/", views.currency_update_view, name="currency_update"),
    path("settings/language/user/", views.user_language_update_view, name="user_language_update"),
    path("settings/language/household/", views.household_language_update_view, name="household_language_update"),
    path("settings/notifications/", views.notifications_update_view, name="notifications_update"),
    path("settings/notifications/test/", views.notifications_test_view, name="notifications_test"),
    path("settings/notifications/run/", views.notifications_run_view, name="notifications_run"),
    path("settings/users/add/", views.user_add_view, name="user_add"),
    path("settings/users/<int:user_id>/delete/", views.user_delete_view, name="user_delete"),
    path("health/", views.health_view, name="health"),
    path("manifest.webmanifest", views.manifest_view, name="manifest"),
    path("sw.js", views.service_worker_view, name="sw"),
]
