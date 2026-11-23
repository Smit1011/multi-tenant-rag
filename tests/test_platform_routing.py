from __future__ import annotations

from app.api.deps import get_db, get_platform_db, get_current_superadmin
from app.api.v1 import platform, platform_stats


def test_platform_routes_depend_on_platform_db():
    """Verify that all platform endpoints use get_platform_db instead of get_db."""
    all_platform_routes = list(platform.router.routes) + list(platform_stats.router.routes)
    assert len(all_platform_routes) == 7, f"Expected 7 platform routes, found {len(all_platform_routes)}"

    for route in all_platform_routes:
        dependant = getattr(route, "dependant", None)
        assert dependant is not None, f"Route {route.path} has no dependant!"
        
        dep_callables = [d.call for d in dependant.dependencies]
        
        # Verify that get_db is NOT used
        assert get_db not in dep_callables, f"Route {route.path} incorrectly depends on ordinary get_db!"
        # Verify that get_platform_db IS used
        assert get_platform_db in dep_callables, f"Route {route.path} does not depend on get_platform_db!"
        # Verify superadmin auth dependency is present
        assert get_current_superadmin in dep_callables, f"Route {route.path} does not depend on get_current_superadmin!"


def test_get_platform_db_is_guarded_by_superadmin():
    """Verify that get_platform_db requires get_current_superadmin, making it impossible to acquire without superadmin auth."""
    from fastapi.dependencies.utils import get_dependant
    dependant = get_dependant(path="/test", call=get_platform_db)
    dep_callables = [d.call for d in dependant.dependencies]
    assert get_current_superadmin in dep_callables


def test_ordinary_endpoints_never_use_platform_db():
    """Verify that no tenant or public router uses get_platform_db."""
    from app.api.v1 import (
        auth,
        documents,
        tenants,
        folders,
        groups,
        group_members,
        document_acl,
        query,
        audit,
        invites,
    )

    ordinary_routers = [
        auth.router,
        documents.router,
        tenants.router,
        folders.router,
        groups.router,
        group_members.router,
        document_acl.router,
        query.router,
        audit.router,
        invites.router,
    ]

    for router in ordinary_routers:
        for route in router.routes:
            dependant = getattr(route, "dependant", None)
            if not dependant:
                continue
            dep_callables = [d.call for d in dependant.dependencies]
            assert (
                get_platform_db not in dep_callables
            ), f"Ordinary route {route.path} incorrectly depends on get_platform_db!"

