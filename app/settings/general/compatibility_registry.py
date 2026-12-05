from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from app.common.pagination import build_pagination_window

PAGE_SIZE = 5
SUPPORT_FILTERS = frozenset({'all', 'includes-current', 'extended-only'})


def build_compatibility_registry(
    catalog: Sequence[Mapping[str, Any]],
    *,
    search: str | None = None,
    support: str | None = None,
    page: str | None = None,
    selected_key: str | None = None,
    profile_page: str | None = None,
) -> dict[str, Any]:
    """Bounded read-only display projection over the authoritative compatibility catalog."""
    query = (search or '').strip()[:100]
    filter_value = support if support in SUPPORT_FILTERS else 'all'
    needle = query.casefold()
    products = tuple(
        item
        for item in catalog
        if (
            not needle
            or any(
                needle in str(item.get(field, '')).casefold()
                for field in ('product', 'contract_profile', 'capability_summary', 'qualified_versions')
            )
        )
        and (
            filter_value == 'all'
            or (filter_value == 'includes-current' and 'current' in str(item['support_label']).casefold())
            or (
                filter_value == 'extended-only'
                and 'extended' in str(item['support_label']).casefold()
                and 'current' not in str(item['support_label']).casefold()
            )
        )
    )
    total = len(products)
    window = build_pagination_window(total_items=total, page=page, allowed_per_page=(PAGE_SIZE,))
    pages = window.total_pages
    current_page = window.page
    offset = window.offset
    listed = products[offset : offset + PAGE_SIZE]
    selected = next((item for item in listed if item['key'] == selected_key), listed[0] if listed else None)

    qualifications = tuple(selected.get('profiles', ())) if selected else ()
    qualification_total = len(qualifications)
    profile_window = build_pagination_window(
        total_items=qualification_total, page=profile_page, allowed_per_page=(PAGE_SIZE,)
    )
    qualification_pages = profile_window.total_pages
    current_profile_page = profile_window.page
    profile_offset = profile_window.offset

    return {
        'search': query,
        'support': filter_value,
        'page': current_page,
        'pages': pages,
        'total': total,
        'start': window.start_item,
        'end': window.end_item,
        'items': listed,
        'selected': selected,
        'profile_page': current_profile_page,
        'profile_pages': qualification_pages,
        'profile_total': qualification_total,
        'profiles': qualifications[profile_offset : profile_offset + PAGE_SIZE],
        'profile_start': profile_window.start_item,
        'profile_end': profile_window.end_item,
        'page_size': PAGE_SIZE,
    }
