"""Record REAL Google Health API responses for later anonymization (unit 0).

Run it locally, once, as the project owner::

    cd backend
    python scripts/health_capture.py

The script prints an authorize URL, you log in with your browser, and it then
calls the endpoints the migration needs (see
``docs/new-implementations/migration-google-health-api.md``). Every response
(status, a subset of headers, body) is written RAW to
``backend/.health-capture/raw/``. That folder is git-ignored and contains
personal data: it must never be committed. Use ``health_anonymize.py``
afterwards to produce the committed fixtures.

Endpoint paths and parameters were checked against the official reference
(https://developers.google.com/health/reference/rest/v4/...):

* ``GET  /v4/users/me/identity``
* ``GET  /v4/users/me/dataTypes/{type}/dataPoints`` (``filter``, ``pageSize``,
  ``pageToken``); ``exercise``/``sleep`` pages hold at most 25 points
* ``GET  /v4/users/me/dataTypes/exercise/dataPoints/{id}:exportExerciseTcx?alt=media``
* ``POST /v4/users/me/dataTypes/{type}/dataPoints:dailyRollUp`` with a
  ``range`` of civil dates; at most 14 days for ``total-calories`` and
  ``active-minutes``, 90 days for the rest

Credentials come from ``GOOGLE_HEALTH_CLIENT_ID`` and
``GOOGLE_HEALTH_CLIENT_SECRET`` (environment or ``backend/.env``) and are
never printed. Access and refresh tokens stay in memory unless
``--save-token`` is given, in which case they go to the git-ignored
``backend/.health-capture/token.json``.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import secrets
import stat
import sys
import threading
import time
import urllib.parse
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parent.parent
CAPTURE_DIR = BACKEND_DIR / ".health-capture"
RAW_DIR = CAPTURE_DIR / "raw"
TOKEN_FILE = CAPTURE_DIR / "token.json"

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API_BASE = "https://health.googleapis.com/v4/users/me"

REDIRECT_HOST = "localhost"
REDIRECT_PORT = 8765
REDIRECT_URI = f"http://{REDIRECT_HOST}:{REDIRECT_PORT}/callback"
CALLBACK_TIMEOUT_SECONDS = 300

SCOPE_PREFIX = "https://www.googleapis.com/auth/"
SCOPES = [
    f"{SCOPE_PREFIX}googlehealth.activity_and_fitness.readonly",
    f"{SCOPE_PREFIX}googlehealth.sleep.readonly",
    f"{SCOPE_PREFIX}googlehealth.health_metrics_and_measurements.readonly",
    f"{SCOPE_PREFIX}googlehealth.location.readonly",
]

# Data types captured through ``dailyRollUp`` (7 days, one bucket per day).
ROLLUP_TYPES = [
    "steps",
    "distance",
    "total-calories",
    "floors",
    "active-minutes",
]
# ``active-minutes`` and ``total-calories`` accept at most 14 days per call.
# ``daily-resting-heart-rate`` does not support ``dailyRollUp`` (the API answers
# 400 UNSUPPORTED_DATA_TYPE_ACTION); only ``list`` and ``reconcile`` work.
HISTORY_PROBE_DAYS = (365, 456, 548, 639, 730, 1095, 1825)
EXERCISE_PAGE_SIZE = 25
SLEEP_PAGE_SIZE = 25
TCX_MAX_ATTEMPTS = 15
REQUEST_PAUSE_SECONDS = 0.3
REQUEST_TIMEOUT_SECONDS = 60

# Response headers worth keeping (rate-limit info, content type, request ids).
_KEPT_HEADER_PREFIXES = ("x-", "ratelimit", "retry-after")
_KEPT_HEADERS = {"content-type", "content-length", "date", "content-disposition"}


# --------------------------------------------------------------------------
# OAuth
# --------------------------------------------------------------------------


def _pkce_pair() -> tuple[str, str]:
    """Return a PKCE ``(code_verifier, code_challenge)`` pair (S256)."""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def build_authorize_url(client_id: str, state: str, code_challenge: str) -> str:
    """Build the Google consent URL with every scope the migration needs."""
    params = {
        "client_id": client_id,
        "redirect_uri": REDIRECT_URI,
        "response_type": "code",
        "scope": " ".join(SCOPES),
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    return f"{AUTH_URL}?{urllib.parse.urlencode(params)}"


class _CallbackResult:
    """Mutable holder shared between the HTTP handler and the main thread."""

    def __init__(self, expected_state: str) -> None:
        self.expected_state = expected_state
        self.code: str | None = None
        self.error: str | None = None
        self.done = threading.Event()


def _make_handler(result: _CallbackResult) -> type[BaseHTTPRequestHandler]:
    class CallbackHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 (stdlib naming)
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != "/callback":
                self.send_error(404)
                return
            query = urllib.parse.parse_qs(parsed.query)
            state = query.get("state", [""])[0]
            if not secrets.compare_digest(state, result.expected_state):
                result.error = "state mismatch (possible forged callback)"
            elif "error" in query:
                result.error = f"authorization error: {query['error'][0]}"
            elif "code" not in query:
                result.error = "callback without authorization code"
            else:
                result.code = query["code"][0]
            body = (
                "Authorization failed. You can close this tab."
                if result.error
                else "Authorization received. You can close this tab."
            )
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(body.encode("utf-8"))
            result.done.set()

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            """Silence request logging: the callback URL carries the code."""

    return CallbackHandler


def wait_for_authorization_code(expected_state: str) -> str:
    """Serve the loopback callback until the code arrives or time runs out."""
    result = _CallbackResult(expected_state)
    server = HTTPServer(("127.0.0.1", REDIRECT_PORT), _make_handler(result))
    server.timeout = 1
    deadline = time.monotonic() + CALLBACK_TIMEOUT_SECONDS
    try:
        while not result.done.is_set() and time.monotonic() < deadline:
            server.handle_request()
    finally:
        server.server_close()
    if result.error:
        raise RuntimeError(result.error)
    if not result.code:
        raise RuntimeError("timed out waiting for the authorization callback")
    return result.code


def _post_token(payload: dict[str, str]) -> dict[str, Any]:
    response = requests.post(TOKEN_URL, data=payload, timeout=REQUEST_TIMEOUT_SECONDS)
    if response.status_code != 200:
        # Print only the OAuth error code, never the request payload.
        try:
            detail = response.json().get("error", "unknown")
        except ValueError:
            detail = "unparseable response"
        raise RuntimeError(f"token endpoint returned {response.status_code}: {detail}")
    return response.json()


def exchange_code(
    client_id: str, client_secret: str, code: str, verifier: str
) -> dict[str, Any]:
    """Exchange the authorization code for tokens."""
    return _post_token(
        {
            "client_id": client_id,
            "client_secret": client_secret,
            "code": code,
            "code_verifier": verifier,
            "grant_type": "authorization_code",
            "redirect_uri": REDIRECT_URI,
        }
    )


def refresh_access_token(
    client_id: str, client_secret: str, refresh_token: str
) -> dict[str, Any]:
    """Get a fresh access token from a saved refresh token."""
    return _post_token(
        {
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        }
    )


def _save_token_file(tokens: dict[str, Any]) -> None:
    CAPTURE_DIR.mkdir(parents=True, exist_ok=True)
    TOKEN_FILE.write_text(json.dumps(tokens), encoding="utf-8")
    TOKEN_FILE.chmod(stat.S_IRUSR | stat.S_IWUSR)


def obtain_tokens(
    client_id: str, client_secret: str, *, reuse: bool, save: bool
) -> dict[str, Any]:
    """Return a token response, via a saved refresh token or a browser login."""
    if reuse and TOKEN_FILE.exists():
        saved = json.loads(TOKEN_FILE.read_text(encoding="utf-8"))
        refreshed = refresh_access_token(
            client_id, client_secret, saved["refresh_token"]
        )
        refreshed.setdefault("refresh_token", saved["refresh_token"])
        refreshed.setdefault("scope", saved.get("scope", ""))
        return refreshed

    state = secrets.token_urlsafe(24)
    verifier, challenge = _pkce_pair()
    url = build_authorize_url(client_id, state, challenge)
    print("\nOpen this URL in your browser and approve access:\n")
    print(url)
    print(f"\nWaiting up to {CALLBACK_TIMEOUT_SECONDS}s on {REDIRECT_URI} ...")
    code = wait_for_authorization_code(state)
    tokens = exchange_code(client_id, client_secret, code, verifier)
    if save:
        _save_token_file(tokens)
    return tokens


# --------------------------------------------------------------------------
# Raw capture
# --------------------------------------------------------------------------


def _kept_headers(headers: Any) -> dict[str, str]:
    kept = {}
    for key, value in headers.items():
        lowered = key.lower()
        if lowered in _KEPT_HEADERS or lowered.startswith(_KEPT_HEADER_PREFIXES):
            kept[lowered] = value
    return kept


class Recorder:
    """Calls the API and stores each raw response as one JSON envelope."""

    def __init__(self, access_token: str, out_dir: Path) -> None:
        self._session = requests.Session()
        self._session.headers["Authorization"] = f"Bearer {access_token}"
        self._out_dir = out_dir
        self._counter = 0
        out_dir.mkdir(parents=True, exist_ok=True)
        # A new run replaces the previous capture instead of mixing with it.
        for stale in out_dir.glob("*.json"):
            stale.unlink()

    def call(
        self,
        label: str,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> requests.Response:
        """Perform one request and write ``NN_label.json`` (raw, unredacted)."""
        url = f"{API_BASE}/{path}"
        response = self._session.request(
            method,
            url,
            params=params,
            json=json_body,
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        self._counter += 1
        envelope: dict[str, Any] = {
            "label": label,
            "request": {
                "method": method,
                "url": response.request.url,
                "body": json_body,
            },
            "status": response.status_code,
            "headers": _kept_headers(response.headers),
        }
        content_type = response.headers.get("content-type", "")
        if "json" in content_type:
            try:
                envelope["body"] = response.json()
            except ValueError:
                envelope["body_text"] = response.text
        else:
            envelope["body_text"] = response.text
        target = self._out_dir / f"{self._counter:02d}_{label}.json"
        target.write_text(json.dumps(envelope, indent=2), encoding="utf-8")
        print(f"  [{response.status_code}] {label}")
        time.sleep(REQUEST_PAUSE_SECONDS)
        return response


def _civil(day: date) -> dict[str, Any]:
    return {"date": {"year": day.year, "month": day.month, "day": day.day}}


def list_filter(field: str, start: date, end: date) -> str:
    """Build an AIP-160 civil-time range filter (``>=`` start, ``<`` end)."""
    return f'{field} >= "{start.isoformat()}" AND {field} < "{end.isoformat()}"'


def rollup_body(start: date, end: date) -> dict[str, Any]:
    """Build a ``dailyRollUp`` body: one-day windows over ``[start, end)``."""
    return {
        "range": {"start": _civil(start), "end": _civil(end)},
        "windowSizeDays": 1,
    }


def _data_point_id(point: dict[str, Any]) -> str | None:
    name = point.get("name")
    return name.rsplit("/", 1)[-1] if isinstance(name, str) and name else None


def capture_paged_list(
    rec: Recorder,
    label: str,
    data_type: str,
    filter_expr: str,
    page_size: int,
    max_pages: int,
) -> list[dict[str, Any]]:
    """Capture up to ``max_pages`` pages of a list call; return the data points."""
    points: list[dict[str, Any]] = []
    token = ""
    for page in range(1, max_pages + 1):
        params = {"pageSize": str(page_size), "filter": filter_expr}
        if token:
            params["pageToken"] = token
        response = rec.call(
            f"{label}_page{page}",
            "GET",
            f"dataTypes/{data_type}/dataPoints",
            params=params,
        )
        if response.status_code != 200:
            break
        body = response.json()
        points.extend(body.get("dataPoints", []))
        token = body.get("nextPageToken", "")
        if not token:
            break
    return points


def _tcx_candidates(exercises: list[dict[str, Any]]) -> list[str]:
    """Order exercise ids by how likely they are to carry a GPS track.

    Auto-detected phone walks rarely have one, so workouts recorded on a watch
    and non-walking types come first; the API order (newest first) breaks ties.
    """

    def priority(point: dict[str, Any]) -> int:
        exercise = point.get("exercise", {})
        device = point.get("dataSource", {}).get("device", {})
        score = 0
        if exercise.get("exerciseType") != "WALKING":
            score -= 2
        if device.get("formFactor") == "WATCH":
            score -= 1
        return score

    ranked = sorted(exercises, key=priority)
    return [i for i in (_data_point_id(p) for p in ranked) if i]


def capture_tcx(
    rec: Recorder, exercises: list[dict[str, Any]], exercise_id: str | None
) -> None:
    """Try exercises until a TCX with GPS trackpoints is found.

    The default export skips workouts without GPS; if none of the attempted
    exercises has a track, one extra call with ``partialData=true`` records
    what the endpoint returns for a workout without GPS.
    """
    ids = [exercise_id] if exercise_id else _tcx_candidates(exercises)
    for attempt, candidate in enumerate(ids[:TCX_MAX_ATTEMPTS], start=1):
        response = rec.call(
            f"exercise_tcx_attempt{attempt}",
            "GET",
            f"dataTypes/exercise/dataPoints/{candidate}:exportExerciseTcx",
            params={"alt": "media"},
        )
        if response.status_code == 200 and "<Trackpoint" in response.text:
            return
    if ids:
        rec.call(
            "exercise_tcx_partial",
            "GET",
            f"dataTypes/exercise/dataPoints/{ids[0]}:exportExerciseTcx",
            params={"alt": "media", "partialData": "true"},
        )


def capture_daily_resting_hr(rec: Recorder, start: date, end: date) -> None:
    """List ``daily-resting-heart-rate`` (no roll-up support).

    The reference documents the daily filter as ``{type}.date`` and its example
    uses camelCase, so snake_case is tried first and camelCase on a 400.
    """
    for field in ("daily_resting_heart_rate.date", "dailyRestingHeartRate.date"):
        response = rec.call(
            f"daily_resting_hr_list_{'snake' if '_' in field else 'camel'}",
            "GET",
            "dataTypes/daily-resting-heart-rate/dataPoints",
            params={"pageSize": "25", "filter": list_filter(field, start, end)},
        )
        if response.status_code == 200:
            return


def capture_all(rec: Recorder, args: argparse.Namespace) -> None:
    """Run every capture call, in order."""
    today = date.today()

    print("Identity")
    rec.call("identity", "GET", "identity")

    print("Exercise")
    start = today - timedelta(days=args.exercise_days)
    exercises = capture_paged_list(
        rec,
        "exercise_list",
        "exercise",
        list_filter(
            "exercise.interval.civil_start_time", start, today + timedelta(days=1)
        ),
        EXERCISE_PAGE_SIZE,
        args.max_pages,
    )
    print(f"  {len(exercises)} exercises found")
    capture_tcx(rec, exercises, args.exercise_id)

    print("Sleep")
    start = today - timedelta(days=args.sleep_days)
    capture_paged_list(
        rec,
        "sleep_list",
        "sleep",
        list_filter("sleep.interval.civil_end_time", start, today + timedelta(days=1)),
        SLEEP_PAGE_SIZE,
        args.max_pages,
    )

    print("Daily roll-ups")
    start = today - timedelta(days=args.rollup_days)
    for data_type in ROLLUP_TYPES:
        rec.call(
            f"rollup_{data_type}",
            "POST",
            f"dataTypes/{data_type}/dataPoints:dailyRollUp",
            json_body=rollup_body(start, today),
        )

    print("Daily resting heart rate (list)")
    capture_daily_resting_hr(rec, start, today)

    print("Activity level (list, last 2 days; no roll-up support)")
    rec.call(
        "activity_level_list",
        "GET",
        "dataTypes/activity-level/dataPoints",
        params={
            "pageSize": "50",
            "filter": list_filter(
                "activity_level.interval.civil_start_time",
                today - timedelta(days=2),
                today,
            ),
        },
    )

    if args.no_history_probe:
        return
    print("History depth probes (steps, 7-day window per probe)")
    for days in HISTORY_PROBE_DAYS:
        probe_start = today - timedelta(days=days)
        rec.call(
            f"history_probe_{days}d",
            "POST",
            "dataTypes/steps/dataPoints:dailyRollUp",
            json_body=rollup_body(probe_start, probe_start + timedelta(days=7)),
        )


def write_token_meta(tokens: dict[str, Any], out_dir: Path) -> None:
    """Record granted scopes and token lifetime, never the tokens themselves."""
    out_dir.mkdir(parents=True, exist_ok=True)
    granted = str(tokens.get("scope", "")).split()
    meta = {
        "requested_scopes": SCOPES,
        "granted_scopes": granted,
        "missing_scopes": [s for s in SCOPES if s not in granted],
        "token_type": tokens.get("token_type"),
        "expires_in": tokens.get("expires_in"),
        "has_refresh_token": "refresh_token" in tokens,
        "captured_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    (out_dir / "00_token_meta.json").write_text(
        json.dumps(meta, indent=2), encoding="utf-8"
    )


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--exercise-days", type=int, default=30)
    parser.add_argument("--sleep-days", type=int, default=14)
    parser.add_argument("--rollup-days", type=int, default=7)
    parser.add_argument("--max-pages", type=int, default=2)
    parser.add_argument(
        "--save-token",
        action="store_true",
        help="store the tokens in backend/.health-capture/token.json (git-ignored)",
    )
    parser.add_argument(
        "--reuse-token",
        action="store_true",
        help="skip the browser login and refresh the token saved by --save-token",
    )
    parser.add_argument("--no-history-probe", action="store_true")
    parser.add_argument(
        "--exercise-id",
        help="export the TCX of this exercise data-point id instead of auto-picking",
    )
    parser.add_argument("--out-dir", type=Path, default=RAW_DIR)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    load_dotenv(BACKEND_DIR / ".env")
    client_id = os.getenv("GOOGLE_HEALTH_CLIENT_ID")
    client_secret = os.getenv("GOOGLE_HEALTH_CLIENT_SECRET")
    if not client_id or not client_secret:
        print(
            "Set GOOGLE_HEALTH_CLIENT_ID and GOOGLE_HEALTH_CLIENT_SECRET "
            "(environment or backend/.env).",
            file=sys.stderr,
        )
        return 2

    try:
        tokens = obtain_tokens(
            client_id,
            client_secret,
            reuse=args.reuse_token,
            save=args.save_token,
        )
    except RuntimeError as exc:
        print(f"Authorization failed: {exc}", file=sys.stderr)
        return 1

    write_token_meta(tokens, args.out_dir)
    missing = [s for s in SCOPES if s not in str(tokens.get("scope", "")).split()]
    if missing:
        print(f"WARNING: scopes not granted: {', '.join(missing)}")

    print("\nCapturing responses ...")
    rec = Recorder(tokens["access_token"], args.out_dir)
    capture_all(rec, args)
    print(f"\nDone. Raw responses are in {args.out_dir} (git-ignored, personal data).")
    print("Next: python scripts/health_anonymize.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
