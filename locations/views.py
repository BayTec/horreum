from django.contrib.auth.decorators import login_required
from django.shortcuts import render


@login_required
def location_list(request):
    return render(
        request,
        "core/coming_soon.html",
        {
            "page_title": "Locations",
            "active_nav": "locations",
            "milestone": "Milestone 2",
            "summary": "Manage your flexible location tree (rooms, shelves, spots, bins), bulk-create shelf grids, and print SVG QR labels.",
        },
    )


@login_required
def scan_qr(request):
    return render(
        request,
        "core/coming_soon.html",
        {
            "page_title": "Scan QR Code",
            "active_nav": "scan",
            "milestone": "Milestone 2",
            "summary": "Scan shelf-spot QR codes directly from your phone camera or the in-app scanner to jump straight to take and place flows.",
        },
    )
