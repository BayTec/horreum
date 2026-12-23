from django.contrib.auth.decorators import login_required
from django.shortcuts import render


@login_required
def inventory_list(request):
    return render(
        request,
        "core/coming_soon.html",
        {
            "page_title": "Inventory",
            "active_nav": "inventory",
            "milestone": "Milestone 3",
            "summary": "Track products, stock lots across spots, optional expiration dates, and instant take/place/move history with undo.",
        },
    )
