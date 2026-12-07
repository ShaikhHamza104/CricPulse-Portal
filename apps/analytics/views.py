import ipaddress
import logging
import re
import time
import urllib.parse

import httpx
from django.conf import settings
from django.core.cache import cache
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from .player_names import humanize_player_name, resolve_player_search_terms

logger = logging.getLogger(__name__)

# Rate limiter configuration for live query workbench proxy
_PROXY_RATE_LIMIT = 60
_PROXY_WINDOW = 60.0


def _get_client_ip(request) -> str:
    """
    Extract real client IP behind trusted reverse proxies (e.g. Render, Cloudflare).
    Render appends the genuine client IP to the end of the X-Forwarded-For chain.
    Reads NUM_PROXIES from settings (default 1), validates with ipaddress, and falls back to REMOTE_ADDR.
    """
    forwarded = request.headers.get("x-forwarded-for") or request.META.get("HTTP_X_FORWARDED_FOR")
    if forwarded:
        parts = [p.strip() for p in forwarded.split(",") if p.strip()]
        num_proxies = getattr(settings, "NUM_PROXIES", 1)
        if parts:
            candidate = parts[-num_proxies] if len(parts) >= num_proxies else parts[-1]
            try:
                ipaddress.ip_address(candidate)
                return candidate
            except ValueError:
                pass

    remote_addr = request.META.get("REMOTE_ADDR", "127.0.0.1")
    try:
        ipaddress.ip_address(remote_addr)
        return remote_addr
    except ValueError:
        return "127.0.0.1"


def _first_present(mapping: dict, *keys: str, default=None):
    """Return the first non-None value across candidate keys (preserving falsy 0 / 0.0)."""
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return default


# Strict Route Allowlist Patterns for live_query_proxy (SSRF defense)
ALLOWED_ROUTE_PATTERNS = [
    re.compile(r"^/health/?$"),
    re.compile(r"^/db-health/?$"),
    re.compile(r"^/api/v1/analytics/head-to-head/?$"),
    re.compile(r"^/api/v1/analytics/toss-impact/?$"),
    re.compile(r"^/api/v1/analytics/orange-cap/?$"),
    re.compile(r"^/api/v1/analytics/purple-cap/?$"),
    re.compile(r"^/api/v1/analytics/venue/?$"),
    re.compile(r"^/api/v1/players/?$"),
    re.compile(r"^/api/v1/players/[a-zA-Z0-9_\-]+/?$"),
    re.compile(r"^/api/v1/matches/?$"),
    re.compile(r"^/api/v1/matches/seasons/?$"),
    re.compile(r"^/api/v1/matches/[a-zA-Z0-9_\-]+/?$"),
]

# Standard IPL Franchise Aliases
IPL_TEAMS = [
    ("CSK", "Chennai Super Kings (CSK)"),
    ("MI", "Mumbai Indians (MI)"),
    ("RCB", "Royal Challengers Bengaluru (RCB)"),
    ("KKR", "Kolkata Knight Riders (KKR)"),
    ("SRH", "Sunrisers Hyderabad (SRH)"),
    ("DC", "Delhi Capitals (DC)"),
    ("RR", "Rajasthan Royals (RR)"),
    ("PBKS", "Punjab Kings (PBKS)"),
    ("GT", "Gujarat Titans (GT)"),
    ("LSG", "Lucknow Super Giants (LSG)"),
]

IPL_SEASONS = [str(y) for y in range(2026, 2007, -1)]


def _build_engine_auth_headers() -> dict[str, str]:
    """Build server-to-server authentication headers for Portal SSR showcase calls."""
    headers: dict[str, str] = {"Accept": "application/json"}
    engine_api_key = getattr(settings, "CRICPULSE_ENGINE_API_KEY", "")
    internal_secret = getattr(settings, "INTERNAL_SERVICE_SECRET", "")
    if engine_api_key:
        headers["X-API-Key"] = engine_api_key
    if internal_secret:
        headers["X-Internal-Secret"] = internal_secret
    return headers


def get_engine_client(timeout: float = 6.0, include_auth: bool = True) -> httpx.Client:
    engine_url = getattr(
        settings, "CRICPULSE_ENGINE_URL", "https://cricpulse-engine.onrender.com"
    )
    headers = _build_engine_auth_headers() if include_auth else {"Accept": "application/json"}
    return httpx.Client(base_url=engine_url, timeout=timeout, headers=headers)


def _normalize_rivalry_payload(payload: dict) -> dict:
    """Normalize HeadToHeadResponse fields cleanly while supporting legacy aliases."""
    normalized = dict(payload)
    normalized["win_percentage_team1"] = _first_present(
        payload, "win_percentage_team1", "team1_win_pct", default=0.0
    )
    normalized["win_percentage_team2"] = _first_present(
        payload, "win_percentage_team2", "team2_win_pct", default=0.0
    )
    normalized["ties_or_no_result"] = _first_present(
        payload, "ties_or_no_result", "no_result", default=0
    )
    return normalized


def showcase_view(request):
    """
    Interactive Cricket Analytics Hub.
    Fetches real aggregate data from CricPulse-Engine backend with graceful fallback.
    """
    tab = request.GET.get("tab", "rivalry").strip().lower()
    if tab not in ("rivalry", "caps", "player"):
        tab = "rivalry"
    engine_url = getattr(
        settings, "CRICPULSE_ENGINE_URL", "https://cricpulse-engine.onrender.com"
    )

    rivalry_data = None
    caps_data = {"orange": None, "purple": None}
    player_data = None
    error_message = None

    team1 = request.GET.get("team1", "CSK").strip().upper()[:40]
    team2 = request.GET.get("team2", "MI").strip().upper()[:40]
    season = request.GET.get("season", "2026").strip()[:4]
    if season not in IPL_SEASONS:
        season = "2026"
    player_query = (
        request.GET.get("player", "")
        .replace("\r", " ")
        .replace("\n", " ")
        .replace("\x00", "")
        .strip()[:80]
    )

    try:
        with get_engine_client() as client:
            if tab == "rivalry":
                if team1 and team2 and team1 != team2:
                    resp = client.get(
                        "/api/v1/analytics/head-to-head",
                        params={"team1": team1, "team2": team2},
                    )
                    if resp.status_code == 200:
                        rivalry_data = _normalize_rivalry_payload(resp.json())
                    elif resp.status_code == 404:
                        error_message = f"No historical matches found between {team1} and {team2}."
                    else:
                        error_message = f"Engine returned status code {resp.status_code}."
                elif team1 == team2:
                    error_message = "Please select two different franchises for comparison."

            elif tab == "caps":
                orange_resp = client.get(
                    "/api/v1/analytics/orange-cap", params={"season": season}
                )
                if orange_resp.status_code == 200:
                    raw_orange = orange_resp.json()
                    orange_list = (
                        raw_orange if isinstance(raw_orange, list) else raw_orange.get("items", [])
                    )
                    for p in orange_list:
                        if isinstance(p, dict):
                            raw_pname = _first_present(
                                p, "player_name", "name", "batsman", default="Unknown"
                            )
                            p["display_name"] = humanize_player_name(raw_pname)
                            p["display_runs"] = _first_present(p, "total_runs", "runs", default=0)
                            p["display_balls"] = _first_present(p, "balls_faced", "balls", default=0)
                            p["display_sr"] = _first_present(p, "strike_rate", "sr", default=0.0)
                    caps_data["orange"] = orange_list
                elif orange_resp.status_code >= 400:
                    error_message = f"Engine returned status code {orange_resp.status_code}."

                purple_resp = client.get(
                    "/api/v1/analytics/purple-cap", params={"season": season}
                )
                if purple_resp.status_code == 200:
                    raw_purple = purple_resp.json()
                    purple_list = (
                        raw_purple if isinstance(raw_purple, list) else raw_purple.get("items", [])
                    )
                    for b in purple_list:
                        if isinstance(b, dict):
                            raw_bname = _first_present(
                                b, "player_name", "name", "bowler", default="Unknown"
                            )
                            b["display_name"] = humanize_player_name(raw_bname)
                            b["display_wickets"] = _first_present(
                                b, "wickets", "total_wickets", default=0
                            )
                            b["display_overs"] = _first_present(
                                b, "overs_bowled", "overs", default=0.0
                            )
                            b["display_econ"] = _first_present(
                                b, "economy_rate", "economy", "econ", default=0.0
                            )
                    caps_data["purple"] = purple_list
                elif purple_resp.status_code >= 400 and not error_message:
                    error_message = f"Engine returned status code {purple_resp.status_code}."

            elif tab == "player" and player_query:
                candidate_terms = resolve_player_search_terms(player_query)
                found_player = None

                for term in candidate_terms:
                    try:
                        search_resp = client.get(
                            "/api/v1/players", params={"search": term, "limit": 10}
                        )
                        if search_resp.status_code == 200:
                            results = search_resp.json()
                            items = (
                                results.get("items", results)
                                if isinstance(results, dict)
                                else results
                            )
                            if items and len(items) > 0:
                                for item in items:
                                    pname = (
                                        item.get("player_name") or item.get("name") or ""
                                    ).lower()
                                    if pname == term.lower():
                                        found_player = item
                                        break
                                if not found_player:
                                    found_player = items[0]
                                break
                        elif search_resp.status_code in (401, 403, 503):
                            error_message = f"Engine returned status code {search_resp.status_code}."
                            break
                    except Exception:
                        continue

                if found_player:
                    player_id = found_player.get("id") or found_player.get("player_id")
                    if player_id:
                        profile_resp = client.get(f"/api/v1/players/{player_id}")
                        if profile_resp.status_code == 200:
                            player_data = profile_resp.json()
                        else:
                            player_data = found_player
                    else:
                        player_data = found_player

                    if isinstance(player_data, dict):
                        raw_name = _first_present(
                            player_data, "name", "player_name", default=player_query
                        )
                        batting = player_data.get("batting") or {}
                        bowling = player_data.get("bowling") or {}

                        player_data["display_name"] = humanize_player_name(raw_name)
                        player_data["display_id"] = _first_present(
                            player_data, "id", "player_id", default="N/A"
                        )
                        player_data["display_runs"] = _first_present(
                            batting, "total_runs",
                            default=_first_present(player_data, "total_runs", "runs", default=0),
                        )
                        player_data["display_sr"] = _first_present(
                            batting, "strike_rate",
                            default=_first_present(player_data, "strike_rate", "sr", default="N/A"),
                        )
                        player_data["display_wickets"] = _first_present(
                            bowling, "wickets", "total_wickets",
                            default=_first_present(player_data, "wickets", "total_wickets", default=0),
                        )
                        player_data["display_econ"] = _first_present(
                            bowling, "economy_rate", "economy", "econ",
                            default=_first_present(
                                player_data, "economy_rate", "economy", "econ", default="N/A"
                            ),
                        )
                        player_data["display_matches"] = _first_present(
                            batting, "matches_played",
                            default=_first_present(player_data, "matches_played", default=0),
                        )
                        player_data["display_average"] = _first_present(
                            batting, "batting_average",
                            default=_first_present(player_data, "batting_average", default="N/A"),
                        )
                        player_data["display_fours"] = _first_present(batting, "fours", default=0)
                        player_data["display_sixes"] = _first_present(batting, "sixes", default=0)
                        player_data["display_overs"] = _first_present(
                            bowling, "overs_bowled", default=0
                        )
                elif not error_message:
                    error_message = f"No cricketer found matching '{player_query}'."

    except httpx.ConnectError:
        error_message = (
            "Cannot connect to the CricPulse Engine. The backend cloud instance might be starting up (takes ~30s on initial cold start)."
        )
    except httpx.TimeoutException:
        error_message = (
            "Request to CricPulse Engine timed out. The free backend server is waking up—please refresh in a few seconds."
        )
    except Exception as exc:
        logger.error(f"Error communicating with CricPulse engine: {exc}")
        error_message = f"Analytics service notice: {str(exc)}"

    context = {
        "tab": tab,
        "ipl_teams": IPL_TEAMS,
        "ipl_seasons": IPL_SEASONS,
        "team1": team1,
        "team2": team2,
        "season": season,
        "player_query": player_query,
        "rivalry_data": rivalry_data,
        "caps_data": caps_data,
        "player_data": player_data,
        "error_message": error_message,
        "engine_url": engine_url,
    }
    return render(request, "analytics/showcase.html", context)


@never_cache
@require_GET
def live_query_proxy(request):
    """
    Unbounded JSON proxy workbench for the interactive API playground.
    Forwards developer requests to CricPulse-Engine with custom parameters,
    captures response headers, execution latency, status codes, and payload.
    Defends against SSRF, directory traversal, and rate exhaustion.
    """
    client_ip = _get_client_ip(request)
    now = time.time()

    # Cache-backed sliding-window rate limit check
    cache_key = f"rate_limit:proxy:{client_ip}"
    timestamps = cache.get(cache_key) or []
    timestamps = [t for t in timestamps if now - t < _PROXY_WINDOW]

    if len(timestamps) >= _PROXY_RATE_LIMIT:
        retry_after = int(_PROXY_WINDOW - (now - timestamps[0]))
        return JsonResponse(
            {
                "status_code": 429,
                "status_text": "Too Many Requests",
                "error": f"Workbench rate limit exceeded ({_PROXY_RATE_LIMIT} req/min). Try again in {max(1, retry_after)} seconds.",
            },
            status=429,
            headers={"Retry-After": str(max(1, retry_after))},
        )

    timestamps.append(now)
    cache.set(cache_key, timestamps, timeout=int(_PROXY_WINDOW) + 5)

    endpoint = request.GET.get("endpoint", "/health").strip()

    # Re-append extra query parameters if '&' was not percent-encoded by the client
    extra_params = {k: v for k, v in request.GET.items() if k != "endpoint"}
    if extra_params:
        separator = "&" if "?" in endpoint else "?"
        endpoint = f"{endpoint}{separator}{urllib.parse.urlencode(extra_params)}"

    # SSRF, Header-Injection & Path Traversal Defensive Validation
    lower_endpoint = endpoint.lower()
    if (
        len(endpoint) > 512
        or "\x00" in endpoint
        or "\r" in endpoint
        or "\n" in endpoint
        or "\\" in endpoint
        or "#" in endpoint
        or "%2e" in lower_endpoint
        or ".." in endpoint
        or ".." in urllib.parse.unquote(endpoint)
        or "://" in endpoint
        or endpoint.startswith("//")
        or "@" in endpoint
    ):
        return JsonResponse(
            {
                "status_code": 400,
                "status_text": "Bad Request",
                "error": "Invalid endpoint target. Encoded dot-segments (%2e), control characters, protocols, backslashes, and path traversals are strictly prohibited.",
            },
            status=400,
        )

    parsed = urllib.parse.urlsplit(endpoint)
    if parsed.scheme or parsed.netloc:
        return JsonResponse(
            {
                "status_code": 400,
                "status_text": "Bad Request",
                "error": "Invalid endpoint target. External schemes and authority targets are strictly prohibited.",
            },
            status=400,
        )

    path = parsed.path
    if not path.startswith("/"):
        path = f"/{path}"

    if not any(pattern.match(path) for pattern in ALLOWED_ROUTE_PATTERNS):
        return JsonResponse(
            {
                "status_code": 403,
                "status_text": "Forbidden",
                "error": f"Access denied. Route '{path}' is not in the permitted CricPulse Engine endpoint allowlist.",
            },
            status=403,
        )

    # Validate 'season' query parameter if present (must be a 4-digit integer between 2008 and 2026)
    query_params = urllib.parse.parse_qs(parsed.query)
    if "season" in query_params:
        season_val = query_params["season"][0].strip()
        if not (season_val.isdigit() and len(season_val) == 4 and 2008 <= int(season_val) <= 2026):
            return JsonResponse(
                {
                    "status_code": 400,
                    "status_text": "Bad Request",
                    "error": f"Invalid season parameter '{season_val}'. Must be a 4-digit year between 2008 and 2026.",
                },
                status=400,
            )

    engine_url = getattr(
        settings, "CRICPULSE_ENGINE_URL", "https://cricpulse-engine.onrender.com"
    )

    api_key = (request.headers.get("X-API-Key") or "").strip()
    if api_key and (len(api_key) > 128 or "\r" in api_key or "\n" in api_key or "\x00" in api_key):
        return JsonResponse(
            {
                "status_code": 400,
                "status_text": "Bad Request",
                "error": "Invalid X-API-Key header format.",
            },
            status=400,
        )

    headers = {
        "User-Agent": "CricPulse-Portal-Workbench/1.0",
        "Accept": "application/json",
    }
    if api_key:
        headers["X-API-Key"] = api_key

    target_url = f"{engine_url}{endpoint}"

    try:
        with httpx.Client(timeout=10.0) as client:
            resp = client.get(target_url, headers=headers)
            process_time = resp.headers.get("X-Process-Time", "N/A")
            request_id = resp.headers.get("X-Request-ID", "N/A")

            try:
                data = resp.json()
            except Exception:
                data = {"raw_text": resp.text}

            captured_headers = {
                "x-process-time": process_time,
                "x-request-id": request_id,
                "content-type": resp.headers.get("Content-Type", "application/json"),
                "content-length": str(len(resp.content)),
            }
            for header_name in (
                "X-Frame-Options",
                "X-Content-Type-Options",
                "X-RateLimit-Limit",
                "X-RateLimit-Remaining",
                "X-RateLimit-Reset",
                "Retry-After",
                "Cache-Control",
            ):
                val = resp.headers.get(header_name)
                if val is not None:
                    captured_headers[header_name.lower()] = val

            return JsonResponse(
                {
                    "status_code": resp.status_code,
                    "status_text": "OK" if resp.status_code == 200 else f"HTTP {resp.status_code}",
                    "process_time": process_time,
                    "request_id": request_id,
                    "target_url": target_url,
                    "size_bytes": len(resp.content),
                    "headers": captured_headers,
                    "data": data,
                },
                status=resp.status_code,
            )
    except httpx.ConnectError:
        return JsonResponse(
            {
                "status_code": 503,
                "status_text": "Connection Failed",
                "process_time": "Error",
                "target_url": target_url,
                "error": "Could not connect to CricPulse Engine. Backend cloud container is waking up.",
            },
            status=503,
        )
    except httpx.TimeoutException:
        return JsonResponse(
            {
                "status_code": 504,
                "status_text": "Gateway Timeout",
                "process_time": "> 10s",
                "target_url": target_url,
                "error": "Engine request timed out (>10s). Container is spinning up from cold sleep.",
            },
            status=504,
        )
    except Exception as exc:
        return JsonResponse(
            {
                "status_code": 500,
                "status_text": "Workbench Error",
                "process_time": "Error",
                "target_url": target_url,
                "error": f"Failed to execute query: {str(exc)}",
            },
            status=500,
        )
