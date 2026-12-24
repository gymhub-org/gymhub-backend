"""Authentication matrix for every route, derived from the dependencies FastAPI resolves.

Each route is classified by walking its dependency tree: ``get_current_user`` (any signed-in
user), ``get_current_root_user`` (root only) or neither (public). The public set is written out
explicitly, so a new route that forgets its auth dependency fails here instead of shipping open.
Dependencies run before the body is validated, so these calls need no valid payload.
"""

import pytest
from app import auth
from route_inventory import all_routes

BAD_TOKEN = {"Authorization": "Bearer not-a-valid-token"}

# Routes that are public on purpose (login flow, health probe, OAuth callback, public catalog).
PUBLIC_ROUTES = {
    ("POST", "/auth/google"),
    ("POST", "/auth/refresh"),
    ("POST", "/auth/logout"),
    ("GET", "/auth/health/callback"),
    ("GET", "/health"),
    ("GET", "/locales"),
    ("GET", "/muscles"),
}


def _dependency_calls(dependant):
    for sub in dependant.dependencies:
        yield sub.call
        yield from _dependency_calls(sub)


def _classify():
    routes = {}
    for info in all_routes():
        calls = set(_dependency_calls(info.route.dependant))
        if auth.get_current_root_user in calls:
            kind = "root"
        elif auth.get_current_user in calls:
            kind = "user"
        else:
            kind = "public"
        routes[(info.method, info.path)] = kind
    return routes


ROUTES = _classify()
PROTECTED = sorted(key for key, kind in ROUTES.items() if kind != "public")
ROOT_ONLY = sorted(key for key, kind in ROUTES.items() if kind == "root")




def _fill(path: str) -> str:
    out, inside = [], False
    for ch in path:
        if ch == "{":
            inside = True
            out.append("some-id")
        elif ch == "}":
            inside = False
        elif not inside:
            out.append(ch)
    return "".join(out)


def test_public_routes_are_exactly_the_expected_ones():
    assert {key for key, kind in ROUTES.items() if kind == "public"} == PUBLIC_ROUTES


@pytest.mark.anyio
@pytest.mark.parametrize("headers", [{}, BAD_TOKEN], ids=["no-token", "invalid-token"])
@pytest.mark.parametrize("method,path", PROTECTED, ids=[f"{m} {p}" for m, p in PROTECTED])
async def test_protected_route_rejects_missing_and_bad_tokens(client, method, path, headers):
    response = await client.request(method, _fill(path), headers=headers)
    assert response.status_code == 401, response.text


@pytest.mark.anyio
@pytest.mark.parametrize("method,path", ROOT_ONLY, ids=[f"{m} {p}" for m, p in ROOT_ONLY])
async def test_root_route_refuses_a_regular_user(client, auth_headers, method, path):
    response = await client.request(method, _fill(path), headers=auth_headers)
    assert response.status_code == 403, response.text
