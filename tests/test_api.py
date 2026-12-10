"""Router, ASGI adapter and container behaviour, without a network server."""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from marketpulse.api.asgi import ASGIApp
from marketpulse.api.container import build_container
from marketpulse.api.router import Request
from marketpulse.config import Settings
from marketpulse.db.database import SCHEMA_VERSION


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.settings = Settings(data_dir=Path(self.tmp.name), db_filename="api.db")
        self.container = build_container(self.settings)
        self.router = self.container.router

    def tearDown(self):
        self.tmp.cleanup()

    def call(self, method, path, body=b"", query=None, headers=None):
        request = Request(
            method=method,
            path=path,
            body=body,
            query=query or {},
            headers=headers or {},
        )
        return self.router.dispatch(request)

    def payload(self, response):
        return json.loads(response.body.decode("utf-8"))

    def test_health_and_index(self):
        health = self.call("GET", "/api/health")
        self.assertEqual(health.status, 200)
        body = self.payload(health)
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["database"]["schema_version"], SCHEMA_VERSION)
        self.assertEqual(body["database"]["counts"]["assets"], 0)
        index = self.payload(self.call("GET", "/"))
        self.assertEqual(index["name"], "MarketPulse")
        self.assertTrue(index["endpoints"])

    def test_provider_reporting_explains_missing_keys(self):
        body = self.payload(self.call("GET", "/api/providers"))
        by_slug = {p["slug"]: p for p in body["providers"]}
        self.assertFalse(by_slug["alphavantage"]["available"])
        self.assertIn("ALPHA_VANTAGE_API_KEY", by_slug["alphavantage"]["unavailable_reason"])
        self.assertIn("SEC_USER_AGENT", by_slug["sec"]["unavailable_reason"])
        self.assertIn("REDDIT_CLIENT_ID", by_slug["reddit"]["unavailable_reason"])
        self.assertTrue(by_slug["coingecko"]["available"])
        self.assertEqual(by_slug["alphavantage"]["quota"]["daily_budget"], 25)

    def test_empty_universe(self):
        body = self.payload(self.call("GET", "/api/assets"))
        self.assertEqual(body["count"], 0)
        body = self.payload(self.call("GET", "/api/news"))
        self.assertEqual(body["count"], 0)

    def test_errors(self):
        missing = self.call("GET", "/api/assets/does-not-exist")
        self.assertEqual(missing.status, 404)
        self.assertEqual(self.payload(missing)["error"]["code"], "not_found")
        method = self.call("POST", "/api/assets", body=b"{}")
        self.assertEqual(method.status, 405)
        self.assertIn("Allow", method.headers)
        bad_json = self.call("POST", "/api/assets/BTC/analyze", body=b"{not json")
        self.assertEqual(bad_json.status, 400)
        bad_kind = self.call("GET", "/api/assets", query={"kind": ["nonsense"]})
        self.assertEqual(bad_kind.status, 400)
        unknown = self.call("GET", "/api/nope")
        self.assertEqual(unknown.status, 404)

    def test_automation_configuration_and_empty_history(self):
        body = self.payload(self.call("GET", "/api/automation"))
        self.assertFalse(body["enabled"])
        self.assertEqual(body["interval_minutes"], 1440)
        self.assertIsNone(body["latest_briefing"])
        self.assertFalse(body["scheduler_running"])

        response = self.call(
            "POST",
            "/api/automation",
            body=json.dumps({"enabled": True, "interval_minutes": 2880}).encode(),
        )
        self.assertEqual(response.status, 200)
        configured = self.payload(response)
        self.assertTrue(configured["enabled"])
        self.assertEqual(configured["interval_minutes"], 2880)
        self.assertIsNotNone(configured["next_run_at"])

        for bad_interval in (0, 30):
            invalid = self.call(
                "POST",
                "/api/automation",
                body=json.dumps({"interval_minutes": bad_interval}).encode(),
            )
            self.assertEqual(invalid.status, 400)

    def test_scan_endpoint_on_empty_database(self):
        response = self.call("POST", "/api/scan", body=json.dumps({"kinds": ["crypto"]}).encode())
        self.assertEqual(response.status, 200)
        body = self.payload(response)
        self.assertEqual(body["assets_scanned"], 0)
        self.assertEqual(body["signals_found"], 0)
        runs = self.payload(self.call("GET", "/api/scans"))["runs"]
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]["status"], "ok")

    def test_root_serves_dashboard_to_browsers_and_json_to_clients(self):
        html = self.call("GET", "/", headers={"accept": "text/html,application/xhtml+xml"})
        self.assertEqual(html.status, 200)
        self.assertTrue(html.content_type.startswith("text/html"))
        body = html.body.decode("utf-8")
        self.assertIn("MarketPulse", body)
        self.assertIn("/static/app.js", body)
        self.assertIn("/static/styles.css", body)

        # A client that asks for anything is not handed a browser page.
        api_index = self.payload(self.call("GET", "/", headers={"accept": "*/*"}))
        self.assertEqual(api_index["name"], "MarketPulse")
        self.assertTrue(api_index["endpoints"])

        explicit = self.call("GET", "/dashboard", headers={"accept": "*/*"})
        self.assertTrue(explicit.content_type.startswith("text/html"))

    def test_static_assets_and_traversal(self):
        script = self.call("GET", "/static/app.js")
        self.assertEqual(script.status, 200)
        self.assertTrue(script.content_type.startswith("application/javascript"))
        self.assertIn(b"MarketPulse", script.body)

        styles = self.call("GET", "/static/styles.css")
        self.assertEqual(styles.status, 200)
        self.assertTrue(styles.content_type.startswith("text/css"))

        icon = self.call("GET", "/static/favicon.svg")
        self.assertEqual(icon.content_type, "image/svg+xml")

        missing = self.call("GET", "/static/nope.js")
        self.assertEqual(missing.status, 404)

        # `{name}` matches one segment, and the whitelist rejects decoded paths.
        traversal = self.call("GET", "/static/..%2F..%2Fmarketpulse%2Fconfig.py")
        self.assertEqual(traversal.status, 404)
        self.assertNotIn(b"ALPHA_VANTAGE", traversal.body)

    def test_cors_preflight(self):
        response = self.call(
            "OPTIONS", "/api/assets", headers={"origin": "http://localhost:5173"}
        )
        self.assertEqual(response.status, 204)
        self.assertEqual(response.headers["Access-Control-Allow-Origin"], "http://localhost:5173")
        other = self.call("OPTIONS", "/api/assets", headers={"origin": "https://evil.example"})
        self.assertNotIn("Access-Control-Allow-Origin", other.headers)

    def test_asgi_adapter_serves_health(self):
        app = ASGIApp(self.container)
        messages = []

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            messages.append(message)

        scope = {
            "type": "http",
            "method": "GET",
            "path": "/api/health",
            "query_string": b"",
            "headers": [(b"host", b"testserver")],
            "client": ("127.0.0.1", 12345),
            "scheme": "http",
        }
        asyncio.run(app(scope, receive, send))
        self.assertEqual(messages[0]["type"], "http.response.start")
        self.assertEqual(messages[0]["status"], 200)
        body = json.loads(messages[1]["body"].decode())
        self.assertEqual(body["status"], "ok")

    def test_asgi_lifespan(self):
        app = ASGIApp(self.container)
        messages = []
        incoming = [
            {"type": "lifespan.startup"},
            {"type": "lifespan.shutdown"},
        ]

        async def receive():
            return incoming.pop(0)

        async def send(message):
            messages.append(message)

        asyncio.run(app({"type": "lifespan"}, receive, send))
        self.assertEqual(
            [m["type"] for m in messages],
            ["lifespan.startup.complete", "lifespan.shutdown.complete"],
        )


if __name__ == "__main__":
    unittest.main()
