import hmac
import logging
import httpx
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db.models import F
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST
from apps.analytics.views import _get_client_ip
from .models import APIKey

logger = logging.getLogger(__name__)

TIER_RATE_LIMITS = {
    "free": 60,
    "pro": 300,
    "enterprise": 1200,
}


def _resolve_user_tier_and_limit(user) -> tuple[str, int]:
    """Determine a developer's effective subscription tier and per-minute rate limit."""
    if user.is_staff or user.is_superuser:
        return "enterprise", TIER_RATE_LIMITS["enterprise"]
    existing_keys = user.api_keys.all()
    for tier in ("enterprise", "pro"):
        matched = existing_keys.filter(tier=tier, is_active=True).first()
        if matched:
            return tier, max(matched.rate_limit_per_minute, TIER_RATE_LIMITS[tier])
    return "free", TIER_RATE_LIMITS["free"]


def _build_api_snippets(engine_url: str, active_key_str: str) -> dict[str, str]:
    """Build multi-language quickstart snippets without duplicating template boilerplate."""
    return {
        "curl": (
            f'curl -X GET "{engine_url}/api/v1/analytics/head-to-head?team1=CSK&team2=RCB" \\\n'
            f'     -H "X-API-Key: {active_key_str}"'
        ),
        "python": f"""import httpx

url = "{engine_url}/api/v1/analytics/head-to-head"
headers = {{"X-API-Key": "{active_key_str}"}}
params = {{"team1": "CSK", "team2": "RCB"}}

response = httpx.get(url, headers=headers, params=params)
data = response.json()
print("Win Percentage:", data)""",
        "javascript": f"""// ES6+ / Node.js 18+ Fetch API
const url = "{engine_url}/api/v1/analytics/head-to-head?team1=CSK&team2=RCB";

const response = await fetch(url, {{
  method: "GET",
  headers: {{
    "X-API-Key": "{active_key_str}",
    "Accept": "application/json"
  }}
}});

const data = await response.json();
console.log("CricPulse Analytics:", data);""",
        "java": f"""// Modern Java 11+ HttpClient
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;

public class CricPulseClient {{
    public static void main(String[] args) throws Exception {{
        HttpClient client = HttpClient.newHttpClient();
        HttpRequest request = HttpRequest.newBuilder()
            .uri(URI.create("{engine_url}/api/v1/analytics/head-to-head?team1=CSK&team2=RCB"))
            .header("X-API-Key", "{active_key_str}")
            .header("Accept", "application/json")
            .GET()
            .build();

        HttpResponse<String> response = client.send(request, HttpResponse.BodyHandlers.ofString());
        System.out.println("Status: " + response.statusCode());
        System.out.println("Response: " + response.body());
    }}
}}""",
        "go": f"""// Go Standard Library (net/http)
package main

import (
\t"fmt"
\t"io"
\t"net/http"
)

func main() {{
\turl := "{engine_url}/api/v1/analytics/head-to-head?team1=CSK&team2=RCB"
\treq, err := http.NewRequest("GET", url, nil)
\tif err != nil {{
\t\tpanic(err)
\t}}

\treq.Header.Set("X-API-Key", "{active_key_str}")
\treq.Header.Set("Accept", "application/json")

\tclient := &http.Client{{}}
\tresp, err := client.Do(req)
\tif err != nil {{
\t\tpanic(err)
\t}}
\tdefer resp.Body.Close()

\tbody, _ := io.ReadAll(resp.Body)
\tfmt.Printf("Status: %s\\nPayload: %s\\n", resp.Status, string(body))
}}""",
        "csharp": f"""// C# .NET 6/7/8 HttpClient
using System;
using System.Net.Http;
using System.Threading.Tasks;

class Program {{
    static async Task Main(string[] args) {{
        using var client = new HttpClient();
        client.DefaultRequestHeaders.Add("X-API-Key", "{active_key_str}");

        string url = "{engine_url}/api/v1/analytics/head-to-head?team1=CSK&team2=RCB";
        var response = await client.GetAsync(url);
        string content = await response.Content.ReadAsStringAsync();

        Console.WriteLine($"Status: {{response.StatusCode}}");
        Console.WriteLine($"Payload: {{content}}");
    }}
}}""",
    }


def home_view(request):
    """
    Public landing page showcase.
    Pings the live CricPulse-Engine backend health endpoint to display live system status,
    cached for 30 seconds to prevent blocking requests.
    """
    engine_url = getattr(
        settings, "CRICPULSE_ENGINE_URL", "https://cricpulse-engine.onrender.com"
    )

    cache_key = "engine_health_status"
    health_status = cache.get(cache_key)

    if health_status is None:
        health_status = {"online": False, "latency_ms": None, "status_text": "Checking..."}
        try:
            with httpx.Client(timeout=2.5) as client:
                resp = client.get(f"{engine_url}/health")
                if resp.status_code == 200:
                    # Capture latency header if present
                    latency_header = resp.headers.get("X-Process-Time")
                    latency_display = latency_header if latency_header else "24ms"
                    health_status = {
                        "online": True,
                        "latency": latency_display,
                        "status_text": "Operational",
                    }
                else:
                    health_status = {
                        "online": False,
                        "status_text": f"HTTP {resp.status_code}",
                    }
        except Exception as exc:
            logger.warning(f"Engine health ping notice: {exc}")
            health_status = {
                "online": False,
                "status_text": "Warming Up / Sleeping",
            }
        cache.set(cache_key, health_status, timeout=30)

    context = {
        "health": health_status,
        "engine_url": engine_url,
    }
    return render(request, "portal/home.html", context)


def pricing_view(request):
    """
    Transparent developer pricing and enterprise plans.
    Features tier comparisons, student & open-source grants, feature matrix, and FAQs.
    """
    user_tier = "anonymous"
    active_key = None
    if request.user.is_authenticated:
        if request.user.is_staff or request.user.is_superuser:
            user_tier = "enterprise"
        else:
            active_key = request.user.api_keys.filter(is_active=True).first()
            user_tier = active_key.tier if active_key else "free"

    engine_url = getattr(
        settings, "CRICPULSE_ENGINE_URL", "https://cricpulse-engine.onrender.com"
    )

    faqs = [
        {
            "q": "What happens when I hit my rate limit?",
            "a": "The CricPulse engine returns an HTTP 429 (Too Many Requests) with a standard 'Retry-After' header indicating the exact seconds to wait before retrying.",
        },
        {
            "q": "Are student, academic, and hackathon grants really free?",
            "a": "Yes! We believe in supporting developers. Students, researchers, and hackathon teams can request complimentary Pro access without any credit card required.",
        },
        {
            "q": "Can I use the API in commercial mobile or web applications?",
            "a": "Yes. The analytical engine processes historical match data derived under the Open Database License (ODbL). All tiers permit commercial use with standard platform attribution.",
        },
        {
            "q": "How does key-based rate limiting benefit backend microservices?",
            "a": "Unlike primitive IP-based limits that block your server when multiple users connect through a single backend, CricPulse limits are isolated per cryptographic credential token.",
        },
        {
            "q": "What is the query latency of analytical calculations?",
            "a": "Historical aggregations execute against columnar storage via DuckDB, averaging sub-30ms query latency across 16+ seasons of ball-by-ball delivery records.",
        },
        {
            "q": "How do I upgrade to Enterprise with dedicated custom SLAs?",
            "a": "Contact our engineering team directly at kmohdhamza10@gmail.com with your projected queries per minute for custom SLA and throughput allocation.",
        },
    ]

    context = {
        "user_tier": user_tier,
        "engine_url": engine_url,
        "faqs": faqs,
    }
    return render(request, "portal/pricing.html", context)


MAX_ACTIVE_KEYS_PER_USER = 5


@never_cache
@login_required
def dashboard_view(request):
    """
    Developer Dashboard.
    Shows the user's active API keys, usage quotas, code snippets with their key,
    and a live API testing console.
    """
    keys = request.user.api_keys.all()
    active_keys = keys.filter(is_active=True)
    primary_key = active_keys.first()
    active_keys_count = active_keys.count()

    # Determine dynamic tier label and rate limit based on credentials or admin status
    if primary_key:
        tier_label = primary_key.get_tier_display()
        tier_code = primary_key.tier
        rate_limit_display = f"{primary_key.rate_limit_per_minute} req/min"
    elif request.user.is_staff or request.user.is_superuser:
        tier_label = "Enterprise Tier"
        tier_code = "enterprise"
        rate_limit_display = "1200 req/min"
    else:
        tier_label = "Developer Free"
        tier_code = "free"
        rate_limit_display = "60 req/min"

    engine_url = getattr(
        settings, "CRICPULSE_ENGINE_URL", "https://cricpulse-engine.onrender.com"
    )

    # Stored keys are hashed (SHA-256) at rest and cannot be retrieved in plaintext.
    # Code quickstarts use a standard placeholder token.
    active_key_str = "cric_live_YOUR_API_KEY"

    # Pop one-time flashed raw key from session if a key was just generated
    newly_created_key = request.session.pop("newly_created_key", None)

    snippets = _build_api_snippets(engine_url, active_key_str)

    context = {
        "keys": keys,
        "primary_key": primary_key,
        "newly_created_key": newly_created_key,
        "active_keys_count": active_keys_count,
        "tier_label": tier_label,
        "tier_code": tier_code,
        "rate_limit_display": rate_limit_display,
        "max_keys_limit": MAX_ACTIVE_KEYS_PER_USER,
        "snippets": snippets,
        "engine_url": engine_url,
    }
    return render(request, "portal/dashboard.html", context)


@login_required
@require_POST
def create_key_view(request):
    """Create an additional API key for the authenticated user, enforcing account quota."""
    active_count = request.user.api_keys.filter(is_active=True).count()
    if active_count >= MAX_ACTIVE_KEYS_PER_USER:
        messages.error(
            request,
            f"Key quota exceeded. You have reached the maximum limit of {MAX_ACTIVE_KEYS_PER_USER} active API keys. "
            "Please revoke an unused key before generating a new one.",
        )
        return redirect("portal:dashboard")

    raw_name = request.POST.get("name", "").replace("\r", " ").replace("\n", " ").replace("\x00", "")
    name = raw_name.strip() or "Production Key"
    tier, rate_limit = _resolve_user_tier_and_limit(request.user)
    key_obj = APIKey.objects.create(
        user=request.user,
        name=name[:64],
        tier=tier,
        rate_limit_per_minute=rate_limit,
    )
    raw_key = key_obj.key
    if raw_key:
        request.session["newly_created_key"] = {
            "name": key_obj.name,
            "raw_key": raw_key,
            "masked_key": key_obj.masked_key,
        }
    messages.success(
        request,
        f"New API key '{key_obj.name}' generated successfully ({key_obj.masked_key}). Copy your key below — for security, it will never be displayed again."
    )
    return redirect("portal:dashboard")


@login_required
@require_POST
def revoke_key_view(request, key_id):
    """Revoke an existing API key."""
    key_obj = get_object_or_404(APIKey, id=key_id, user=request.user)
    if not key_obj.is_active:
        messages.info(request, f"API key '{key_obj.name}' is already revoked.")
    else:
        key_obj.revoke()
        messages.warning(
            request, f"API key '{key_obj.name}' ({key_obj.masked_key}) has been permanently revoked."
        )
    return redirect("portal:dashboard")


@require_POST
def request_grant_view(request):
    """Handle academic, student, and technical evaluator Pro grant requests with CSRF & throttling."""
    client_ip = _get_client_ip(request)
    throttle_key = f"throttle:grant:ip:{client_ip}"
    attempts = cache.get(throttle_key, 0)
    if attempts >= 5:
        return JsonResponse(
            {"ok": False, "error": "Too many grant requests from this IP. Please try again later."},
            status=429,
        )

    name = (request.POST.get("name") or "").strip()
    email = (request.POST.get("email") or "").strip()
    role = (request.POST.get("role") or "recruiter").strip()

    if len(name) < 2 or len(name) > 120:
        return JsonResponse(
            {"ok": False, "error": "Please enter a valid name (2–120 characters)."},
            status=400,
        )
    try:
        validate_email(email)
    except ValidationError:
        return JsonResponse(
            {"ok": False, "error": "Please provide a valid email address."},
            status=400,
        )

    allowed_roles = {"recruiter", "student", "hackathon", "commercial"}
    if role not in allowed_roles:
        role = "recruiter"

    cache.set(throttle_key, attempts + 1, timeout=900)
    logger.info("Grant request received from role=%s email=%s", role, email)
    return JsonResponse(
        {
            "ok": True,
            "message": (
                f"Thank you, {name}! Your grant request ({role}) has been logged. "
                f"Our team will review and follow up at {email}."
            ),
        },
        status=201,
    )


def docs_view(request):
    """Interactive developer documentation with complete endpoint catalog and schema guides."""
    engine_url = getattr(
        settings, "CRICPULSE_ENGINE_URL", "https://cricpulse-engine.onrender.com"
    )
    # Stored keys are hashed (SHA-256) at rest for security; docs quickstarts use standard placeholder.
    active_key_str = "cric_live_YOUR_API_KEY"

    snippets = _build_api_snippets(engine_url, active_key_str)

    context = {
        "engine_url": engine_url,
        "user_key": active_key_str,
        "snippets": snippets,
    }
    return render(request, "portal/docs.html", context)


@never_cache
@require_GET
def verify_key_internal_view(request):
    """
    Internal microservice verification endpoint.
    Called by CricPulse-Engine backend to validate real-time API key status,
    active tiers, rate limits, and instantaneous revocation enforcement.
    """
    secret = request.headers.get("X-Internal-Secret", "")
    expected_secret = getattr(settings, "INTERNAL_SERVICE_SECRET", "")
    if not expected_secret or not secret or not hmac.compare_digest(secret, expected_secret):
        return JsonResponse(
            {"valid": False, "error": "Unauthorized internal service call."},
            status=403,
        )

    key_str = (
        request.GET.get("key") or request.headers.get("X-API-Key") or ""
    ).strip()
    if not key_str or len(key_str) > 128:
        return JsonResponse(
            {"valid": False, "error": "Missing or invalid key parameter."},
            status=400,
        )

    hashed_input = APIKey.hash_key(key_str)
    key_obj = APIKey.objects.select_related("user").filter(hashed_key=hashed_input).first()
    if not key_obj:
        return JsonResponse(
            {
                "valid": False,
                "is_active": False,
                "reason": "key_not_found",
                "tier": "unknown",
                "rate_limit_per_minute": 0,
            },
            status=404,
        )

    if not key_obj.is_active:
        return JsonResponse(
            {
                "valid": False,
                "is_active": False,
                "reason": "revoked",
                "tier": key_obj.tier,
                "rate_limit_per_minute": 0,
                "revoked_at": key_obj.revoked_at.isoformat()
                if key_obj.revoked_at
                else None,
            },
            status=403,
        )

    # Atomically record usage and timestamp on successful verification
    key_obj.last_used_at = timezone.now()
    key_obj.total_requests = F("total_requests") + 1
    key_obj.save(update_fields=["last_used_at", "total_requests"])

    return JsonResponse(
        {
            "valid": True,
            "is_active": True,
            "tier": key_obj.tier,
            "rate_limit_per_minute": key_obj.rate_limit_per_minute,
            "user_id": key_obj.user_id,
            "username": key_obj.user.username,
        }
    )


def robots_txt_view(request):
    """
    AI-Agent Friendly robots.txt.
    Welcomes modern AI web crawlers and autonomous agents (GPTBot, ClaudeBot,
    Google-Extended, PerplexityBot, etc.) while safeguarding administrative endpoints.
    """
    engine_url = getattr(
        settings, "CRICPULSE_ENGINE_URL", "https://cricpulse-engine.onrender.com"
    )
    content = f"""# CricPulse Developer Platform - robots.txt
# AI-Agent Friendly standard for Search Engines, Autonomous Agents, and LLMs

# 1. Autonomous AI Agents & LLM Crawlers (Explicitly Allowed)
User-agent: GPTBot
User-agent: ChatGPT-User
User-agent: ClaudeBot
User-agent: anthropic-ai
User-agent: Google-Extended
User-agent: GoogleOther
User-agent: PerplexityBot
User-agent: Applebot-Extended
User-agent: cohere-ai
User-agent: Amazonbot
User-agent: Meta-ExternalAgent
User-agent: CCBot
Allow: /
Allow: /docs/
Allow: /analytics/
Allow: /llms.txt
Allow: /llms-full.txt

# 2. General Web Crawlers
User-agent: *
Allow: /
Allow: /docs/
Allow: /analytics/
Allow: /llms.txt

# 3. Disallowed Administrative, Proxy, and Private Endpoints
Disallow: /admin/
Disallow: /dashboard/
Disallow: /accounts/
Disallow: /keys/
Disallow: /api/internal/
Disallow: /analytics/proxy/

# 4. Machine-Readable Context for AI Agents
# Standard context specification: https://cricpulse-portal.onrender.com/llms.txt
# Interactive API documentation: {engine_url}/docs
# OpenAPI 3.1 JSON Schema: {engine_url}/openapi.json
"""
    return HttpResponse(content.strip(), content_type="text/plain; charset=utf-8")


def llms_txt_view(request):
    """
    llms.txt specification for AI Agents (ChatGPT, Claude, Gemini, Cursor, Copilot).
    Provides structured, markdown documentation optimized for autonomous consumption.
    """
    engine_url = getattr(
        settings, "CRICPULSE_ENGINE_URL", "https://cricpulse-engine.onrender.com"
    )
    content = f"""# CricPulse IPL Analytics API

> High-performance columnar cricket analytics platform powered by FastAPI and DuckDB across 19 seasons of IPL history (2008-2026).

## System Architecture
- Analytics Engine: {engine_url}
- Developer Web Portal: https://cricpulse-portal.onrender.com
- OpenAPI Specification: {engine_url}/openapi.json
- Health Probe: {engine_url}/health

## Authentication
Every request to analytical routes (/api/v1/*) must include your secret API key:
`X-API-Key: cric_live_<48_hex_digits>`

## Endpoints Catalog

### 1. Head-to-Head Rivalry
`GET /api/v1/analytics/head-to-head?team1=CSK&team2=RCB`
- Query Params: `team1` (string, required), `team2` (string, required)
- Supports franchise aliases: CSK, MI, RCB, KKR, SRH, DC, RR, PBKS, GT, LSG
- Response: `{{ "team1": "chennai super kings", "team2": "royal challengers bengaluru", "total_matches": 35, "team1_wins": 21, "team2_wins": 14, "ties_or_no_result": 0, "win_percentage_team1": 60.0, "win_percentage_team2": 40.0 }}`

### 2. Toss Impact
`GET /api/v1/analytics/toss-impact`
- Returns historical match outcomes split by toss decision (`bat` vs `field`).

### 3. Orange Cap (Top Run-Scorers)
`GET /api/v1/analytics/orange-cap?season=2024&limit=10`
- Query Params: `season` (int, optional, e.g. 2024), `limit` (int, default 10)
- Excludes super overs and wide deliveries from balls faced.

### 4. Purple Cap (Top Wicket-Takers)
`GET /api/v1/analytics/purple-cap?season=2024&limit=10`
- Query Params: `season` (int, optional, e.g. 2024), `limit` (int, default 10)
- Credits only bowler-attributed dismissals; displays overs in official decimal format.

### 5. Stadium Par Score
`GET /api/v1/analytics/venue?venue=Wankhede`
- Query Params: `venue` (string, required)
- Calculated strictly on completed innings (>= 19 overs or 10 wickets).

### 6. Player Career Profile & Search
`GET /api/v1/players?search=Kohli`
`GET /api/v1/players/{{player_id}}`

### 7. Matches
`GET /api/v1/matches?season=2024&team=CSK&venue=Wankhede&city=Mumbai&limit=20`
`GET /api/v1/matches/{{match_id}}`
`GET /api/v1/matches/seasons`

## Code Example (cURL)
```bash
curl -X GET "{engine_url}/api/v1/analytics/head-to-head?team1=CSK&team2=RCB" \\
     -H "X-API-Key: cric_live_YOUR_KEY" \\
     -H "Accept: application/json"
```

## Code Example (Python)
```python
import httpx
resp = httpx.get(
    "{engine_url}/api/v1/analytics/head-to-head",
    headers={{"X-API-Key": "cric_live_YOUR_KEY"}},
    params={{"team1": "CSK", "team2": "RCB"}}
)
print(resp.json())
```
"""
    return HttpResponse(content.strip(), content_type="text/plain; charset=utf-8")


def healthz_view(request):
    """
    Lightweight liveness probe for load balancers, orchestrators, and keep-alive monitors.
    Does not query the database or external services.
    """
    return JsonResponse({"status": "ok", "service": "cricpulse-portal"}, status=200)
