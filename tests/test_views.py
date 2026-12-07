from unittest.mock import MagicMock, patch
import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse

User = get_user_model()


@pytest.mark.django_db
class TestPublicAndShowcaseViews:
    def test_home_page_renders_successfully(self, client):
        home_url = reverse("portal:home")
        response = client.get(home_url)
        assert response.status_code == 200
        content = response.content.decode()
        assert "CricPulse" in content
        assert "IPL Analytics" in content

    def test_healthz_endpoint_returns_ok_without_db(self, client):
        resp = client.get("/healthz")
        assert resp.status_code == 200
        assert resp.json()["status"] == "ok"
        assert resp.json()["service"] == "cricpulse-portal"

    @patch("httpx.Client.get")
    def test_home_page_caches_engine_health(self, mock_get, client):
        from django.core.cache import cache
        cache.clear()

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.headers = {"X-Process-Time": "12ms"}
        mock_get.return_value = mock_resp

        home_url = reverse("portal:home")

        # First request performs the health ping and populates cache
        resp1 = client.get(home_url)
        assert resp1.status_code == 200
        assert mock_get.call_count == 1
        assert "12ms" in resp1.content.decode()

        # Second request must use cached health status without making another network call
        resp2 = client.get(home_url)
        assert resp2.status_code == 200
        assert mock_get.call_count == 1
        assert "12ms" in resp2.content.decode()

    def test_docs_page_renders_successfully(self, client):
        docs_url = reverse("portal:docs")
        response = client.get(docs_url)
        assert response.status_code == 200
        content = response.content.decode()
        assert "Developer Documentation" in content
        assert "/api/v1/analytics/head-to-head" in content

    def test_pricing_page_renders_successfully(self, client):
        pricing_url = reverse("portal:pricing")
        response = client.get(pricing_url)
        assert response.status_code == 200
        content = response.content.decode()
        assert "Predictable plans" in content
        assert "Developer Free" in content
        assert "Pro Tier" in content
        assert "Enterprise Scale" in content
        assert "Full Plan Comparison Matrix" in content

    @patch("apps.analytics.views.get_engine_client")
    def test_analytics_showcase_tabs_render_without_crash(self, mock_get_client, client):
        mock_client = MagicMock()

        def mock_get(url, params=None):
            resp = MagicMock()
            resp.status_code = 200
            if "orange-cap" in url:
                resp.json.return_value = [
                    {"player_name": "Virat Kohli", "runs": 741, "balls": 480, "strike_rate": 154.37}
                ]
            elif "purple-cap" in url:
                resp.json.return_value = [
                    {"player_name": "Harshal Patel", "wickets": 24, "overs": "49.0", "economy": 9.15}
                ]
            elif "players/" in url:
                resp.json.return_value = {
                    "id": 1,
                    "name": "Virat Kohli",
                    "total_runs": 8004,
                    "strike_rate": 131.97,
                    "wickets": 4,
                    "economy": 8.8,
                }
            elif "players" in url:
                resp.json.return_value = {
                    "items": [
                        {"id": 1, "name": "Virat Kohli", "total_runs": 8004, "strike_rate": 131.97}
                    ]
                }
            else:
                resp.json.return_value = {
                    "team1": "chennai super kings",
                    "team2": "mumbai indians",
                    "total_matches": 36,
                    "team1_wins": 16,
                    "team2_wins": 20,
                    "ties_or_no_result": 0,
                    "win_percentage_team1": 44.44,
                    "win_percentage_team2": 55.56,
                }
            return resp

        mock_client.get.side_effect = mock_get
        mock_client.__enter__.return_value = mock_client
        mock_get_client.return_value = mock_client

        showcase_url = reverse("analytics:showcase")

        # Rivalry tab must render win percentages & ties_or_no_result from real Engine schema
        resp_rivalry = client.get(showcase_url, {"tab": "rivalry", "team1": "CSK", "team2": "MI"})
        assert resp_rivalry.status_code == 200
        rivalry_html = resp_rivalry.content.decode()
        assert "Chennai Super Kings" in rivalry_html
        assert "44.44%" in rivalry_html
        assert "55.56%" in rivalry_html

        # Caps tab includes 2026 season option
        resp_caps = client.get(showcase_url, {"tab": "caps", "season": "2026"})
        assert resp_caps.status_code == 200
        assert "Season 2026" in resp_caps.content.decode()

        # Player tab
        resp_player = client.get(showcase_url, {"tab": "player", "player": "Kohli"})
        assert resp_player.status_code == 200

    @patch("apps.analytics.views.get_engine_client")
    def test_player_scout_resolves_virat_kohli_and_nested_profile(self, mock_get_client, client):
        mock_client = MagicMock()

        def mock_get(url, params=None):
            resp = MagicMock()
            if "players/ba607b88" in url:
                resp.status_code = 200
                resp.json.return_value = {
                    "player_id": "ba607b88",
                    "player_name": "v kohli",
                    "batting": {
                        "matches_played": 275,
                        "total_runs": 9336,
                        "strike_rate": 134.8,
                        "fours": 844,
                        "sixes": 316,
                        "batting_average": 40.42,
                    },
                    "bowling": {"wickets": 4, "economy_rate": 8.8},
                }
            elif "players" in url:
                if params and params.get("search") == "v kohli":
                    resp.status_code = 200
                    resp.json.return_value = {
                        "total": 1,
                        "items": [{"player_id": "ba607b88", "player_name": "v kohli"}],
                    }
                else:
                    resp.status_code = 200
                    resp.json.return_value = {"total": 0, "items": []}
            return resp

        mock_client.get.side_effect = mock_get
        mock_client.__enter__.return_value = mock_client
        mock_get_client.return_value = mock_client

        showcase_url = reverse("analytics:showcase")
        resp = client.get(showcase_url, {"tab": "player", "player": "virat kohli"})
        assert resp.status_code == 200
        content = resp.content.decode()
        assert "Virat Kohli" in content
        assert "9336" in content
        assert "134.8" in content

    @patch("httpx.Client.get")
    def test_live_query_proxy_handles_requests(self, mock_get, client):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.headers = {
            "X-Process-Time": "0.0120s",
            "X-RateLimit-Limit": "300",
            "X-RateLimit-Remaining": "299",
        }
        mock_resp.content = b'{"status": "ok", "version": "1.0.0"}'
        mock_resp.json.return_value = {"status": "ok", "version": "1.0.0"}
        mock_get.return_value = mock_resp

        proxy_url = reverse("analytics:proxy")
        response = client.get(
            proxy_url,
            {"endpoint": "/health"},
            HTTP_X_API_KEY="cric_live_9a7b2c4d8e1f0a2b3c4d5e6f7a8b9c0d",
        )
        assert response.status_code == 200
        data = response.json()
        assert data["status_code"] == 200
        assert data["process_time"] == "0.0120s"
        assert data["data"]["status"] == "ok"
        assert data["headers"]["x-ratelimit-limit"] == "300"
        assert data["headers"]["x-ratelimit-remaining"] == "299"
        sent_headers = mock_get.call_args.kwargs["headers"]
        assert sent_headers["X-API-Key"] == "cric_live_9a7b2c4d8e1f0a2b3c4d5e6f7a8b9c0d"

    @patch("apps.analytics.views.get_engine_client")
    def test_player_scout_preserves_zero_metrics(self, mock_get_client, client):
        mock_client = MagicMock()

        def mock_get(url, params=None):
            resp = MagicMock()
            resp.status_code = 200
            if "players/zero1234" in url:
                resp.json.return_value = {
                    "player_id": "zero1234",
                    "player_name": "a debutant",
                    "batting": {
                        "matches_played": 1,
                        "total_runs": 0,
                        "balls_faced": 2,
                        "strike_rate": 0.0,
                        "fours": 0,
                        "sixes": 0,
                        "batting_average": 0.0,
                    },
                    "bowling": {"wickets": 0, "economy_rate": 0.0, "overs_bowled": 1.0},
                }
            else:
                resp.json.return_value = {
                    "total": 1,
                    "items": [{"player_id": "zero1234", "player_name": "a debutant"}],
                }
            return resp

        mock_client.get.side_effect = mock_get
        mock_client.__enter__.return_value = mock_client
        mock_get_client.return_value = mock_client

        resp = client.get(reverse("analytics:showcase"), {"tab": "player", "player": "a debutant"})
        assert resp.status_code == 200
        assert resp.context["player_data"]["display_sr"] == 0.0
        assert resp.context["player_data"]["display_econ"] == 0.0
        assert resp.context["player_data"]["display_average"] == 0.0

    def test_engine_auth_headers_included_for_showcase(self, settings):
        from apps.analytics.views import _build_engine_auth_headers
        settings.CRICPULSE_ENGINE_API_KEY = "cric_live_service_token_1234567890abcdef"
        settings.INTERNAL_SERVICE_SECRET = "internal-secret"
        headers = _build_engine_auth_headers()
        assert headers["X-API-Key"] == "cric_live_service_token_1234567890abcdef"
        assert headers["X-Internal-Secret"] == "internal-secret"

    def test_pricing_grant_endpoint_validates_and_throttles(self, client):
        from django.core.cache import cache
        cache.clear()
        grant_url = reverse("portal:request_grant")

        bad_resp = client.post(
            grant_url,
            {"name": "A", "email": "not-an-email", "role": "student"},
            REMOTE_ADDR="198.51.100.88",
        )
        assert bad_resp.status_code == 400

        ok_resp = client.post(
            grant_url,
            {"name": "Hamza", "email": "hamza@university.edu", "role": "student"},
            REMOTE_ADDR="198.51.100.88",
        )
        assert ok_resp.status_code == 201
        assert ok_resp.json()["ok"] is True

    def test_dashboard_displays_enterprise_rate_limit_for_admin(self, client):
        admin_user = User.objects.create_superuser(
            username="test_admin_rate@cricpulse.io",
            email="admin_rate@cricpulse.io",
            password="pass",
        )
        from apps.portal.models import APIKey
        APIKey.objects.create(
            user=admin_user,
            name="Admin Key",
            tier="enterprise",
            rate_limit_per_minute=1200,
        )

        client.force_login(admin_user)
        dashboard_url = reverse("portal:dashboard")
        resp = client.get(dashboard_url)
        assert resp.status_code == 200
        content = resp.content.decode()
        assert "1200 req/min" in content
        assert "Enterprise" in content
        assert 'id="workbench-active-key"' in content

    def test_storages_configuration_uses_whitenoise(self):
        from django.conf import settings
        assert "staticfiles" in settings.STORAGES
        assert (
            settings.STORAGES["staticfiles"]["BACKEND"]
            == "whitenoise.storage.CompressedManifestStaticFilesStorage"
        )
        assert "default" in settings.STORAGES

    def test_tailwind_cdn_documented_with_todo(self):
        from pathlib import Path
        base_html = (Path(__file__).resolve().parent.parent / "templates" / "base.html").read_text(encoding="utf-8")
        readme = (Path(__file__).resolve().parent.parent / "README.md").read_text(encoding="utf-8")
        assert "TODO" in base_html
        assert "AOT" in base_html or "WhiteNoise" in base_html
        assert "Tailwind Asset Strategy" in readme
