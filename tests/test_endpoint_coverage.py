"""Guard: every routed METHOD + path must be listed in ``endpoint_coverage.COVERED_ENDPOINTS``."""

from pathlib import Path

from endpoint_coverage import COVERED_ENDPOINTS
from route_inventory import all_routes

TESTS_DIR = Path(__file__).parent


def routed_endpoints() -> set[tuple[str, str]]:
    return {(info.method, info.path) for info in all_routes()}


def test_every_endpoint_has_an_entry_in_the_covered_list():
    untested = sorted(routed_endpoints() - set(COVERED_ENDPOINTS))
    assert not untested, (
        "Endpoints without tests: write them, then list them in tests/endpoint_coverage.py: "
        f"{untested}"
    )


def test_covered_list_has_no_stale_entries():
    stale = sorted(set(COVERED_ENDPOINTS) - routed_endpoints())
    assert not stale, f"Listed in tests/endpoint_coverage.py but no longer routed: {stale}"


def test_every_listed_test_module_exists():
    missing = sorted(
        {name for modules in COVERED_ENDPOINTS.values() for name in modules if not (TESTS_DIR / f"{name}.py").exists()}
    )
    assert not missing, f"Test modules named in the covered list do not exist: {missing}"


def test_every_entry_names_at_least_one_test_module():
    assert [key for key, modules in COVERED_ENDPOINTS.items() if not modules] == []
