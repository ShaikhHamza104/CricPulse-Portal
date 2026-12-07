import ast
import re
from pathlib import Path

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.urls import reverse

from apps.analytics.views import ALLOWED_ROUTE_PATTERNS, IPL_SEASONS
from apps.portal.models import APIKey

User = get_user_model()
ENGINE_SRC = Path(settings.BASE_DIR).parent / "IPL_API" / "src" / "ipl_analytics"


def _extract_model_fields(schema_path: Path) -> dict[str, set[str]]:
    """Parse Pydantic schema class field declarations via AST without importing Engine deps."""
    tree = ast.parse(schema_path.read_text(encoding="utf-8"))
    models: dict[str, set[str]] = {}
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            fields: set[str] = set()
            for base in node.bases:
                if isinstance(base, ast.Name) and base.id in models:
                    fields.update(models[base.id])
            for stmt in node.body:
                if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                    if stmt.target.id != "model_config":
                        fields.add(stmt.target.id)
            models[node.name] = fields
    return models


@pytest.mark.skipif(not ENGINE_SRC.exists(), reason="Sibling IPL_API repository not present")
def test_portal_schemas_and_allowlist_match_engine_contracts():
    """Verify Portal allowlist routes, seasons, and templates match Engine schemas."""
    analytics_models = _extract_model_fields(ENGINE_SRC / "schemas" / "analytics.py")
    player_models = _extract_model_fields(ENGINE_SRC / "schemas" / "player.py")

    # 1. HeadToHeadResponse fields used by showcase.html
    h2h_fields = analytics_models["HeadToHeadResponse"]
    showcase_html = (
        Path(settings.BASE_DIR) / "templates" / "analytics" / "showcase.html"
    ).read_text(encoding="utf-8")
    for expected_field in (
        "team1",
        "team2",
        "total_matches",
        "team1_wins",
        "team2_wins",
        "ties_or_no_result",
        "win_percentage_team1",
        "win_percentage_team2",
    ):
        assert expected_field in h2h_fields
        assert expected_field in showcase_html

    # 2. Cap & Player schemas
    assert {"player_id", "player_name", "total_runs", "balls_faced", "strike_rate"}.issubset(
        player_models["PlayerBattingStats"]
    )
    assert {"player_id", "player_name", "wickets", "overs_bowled", "economy_rate"}.issubset(
        player_models["PlayerBowlingStats"]
    )
    assert {"player_id", "player_name", "batting", "bowling"}.issubset(
        player_models["PlayerProfile"]
    )

    # 3. Every Engine v1 endpoint is permitted by Portal workbench allowlist
    engine_paths = [
        "/health",
        "/db-health",
        "/api/v1/matches/",
        "/api/v1/matches/seasons",
        "/api/v1/matches/1426312",
        "/api/v1/players",
        "/api/v1/players/ba607b88",
        "/api/v1/analytics/head-to-head",
        "/api/v1/analytics/toss-impact",
        "/api/v1/analytics/venue",
        "/api/v1/analytics/orange-cap",
        "/api/v1/analytics/purple-cap",
    ]
    for path in engine_paths:
        assert any(
            pattern.match(path) for pattern in ALLOWED_ROUTE_PATTERNS
        ), f"Route {path} is blocked by Portal ALLOWED_ROUTE_PATTERNS"

    # 4. IPL_SEASONS includes 2008 through 2026
    assert "2008" in IPL_SEASONS
    assert "2026" in IPL_SEASONS


@pytest.mark.django_db
def test_api_key_format_matches_engine_regex_and_verifies_end_to_end(client):
    """Ensure keys issued by Portal match IPL_API's regex and internal verification contract."""
    user = User.objects.create_user(
        username="contract_dev", email="contract@ipl.com", password="Password123!"
    )
    key_obj = APIKey.objects.create(
        user=user, name="Contract Key", tier="pro", rate_limit_per_minute=300
    )
    raw_key = key_obj.key
    assert raw_key is not None
    assert re.match(r"^cric_live_[0-9a-f]{32,64}$", raw_key)

    resp = client.get(
        reverse("portal:internal_verify_key"),
        {"key": raw_key},
        HTTP_X_INTERNAL_SECRET=settings.INTERNAL_SERVICE_SECRET,
    )
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["valid"] is True
    assert payload["is_active"] is True
    assert payload["tier"] == "pro"
    assert payload["rate_limit_per_minute"] == 300
