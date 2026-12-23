from django.contrib.auth.decorators import login_required
from django.shortcuts import render


@login_required
def shopping_list(request):
    return render(
        request,
        "core/coming_soon.html",
        {
            "page_title": "Shopping List",
            "active_nav": "shopping",
            "milestone": "Milestone 4",
            "summary": "Manage your household shopping list with live suggestions from low-stock and expiring items, plus a put-away flow.",
        },
    )
