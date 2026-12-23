"""Flat list of the application's ``APIRoute``s, for the tests that walk every endpoint.

Recent FastAPI versions keep included routers lazy: ``app.routes`` holds ``_IncludedRouter``
wrappers instead of the routes themselves. This helper unwraps them (``original_router`` plus the
include prefix), so the tests see each METHOD + path regardless of how the router was included.
"""

from dataclasses import dataclass

from fastapi.routing import APIRoute

from app.main import app


@dataclass(frozen=True)
class RouteInfo:
    method: str
    path: str
    route: APIRoute


def _walk(routes, prefix=""):
    for route in routes:
        if isinstance(route, APIRoute):
            yield prefix + route.path, route
        elif hasattr(route, "original_router"):
            extra = getattr(route.include_context, "prefix", "") or ""
            yield from _walk(route.original_router.routes, prefix + extra)


def all_routes() -> list[RouteInfo]:
    found = [
        RouteInfo(method, path, route)
        for path, route in _walk(app.routes)
        for method in sorted(route.methods - {"HEAD", "OPTIONS"})
    ]
    assert found, "route discovery returned nothing: FastAPI changed how routers are stored"
    return found
