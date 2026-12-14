"""Manifest contract: every route is listed, non-200 is annotated, redirects note their location."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from visual_capture.main import write_manifest_markdown
from visual_capture.routes import load_routes_file

BASE = "http://127.0.0.1:8000"


def capture(**overrides: object) -> dict:
    entry = {
        "route": f"{BASE}/staff",
        "viewport": "desktop",
        "scheme": "light",
        "screenshot": "staff/desktop__light.png",
        "status": 200,
        "expected_status": 200,
        "status_ok": True,
        "final_url": f"{BASE}/staff",
        "redirected_to": None,
        "redirect_chain": [],
        "title": "Staff",
        "h1": "Staff",
        "error": None,
    }
    entry.update(overrides)
    return entry


def manifest(captures: list[dict], skipped: list[dict] | None = None) -> dict:
    return {
        "manifest_version": 2,
        "generated_at": "2026-12-14T10:00:00",
        "base_url": BASE,
        "viewports": ["desktop"],
        "color_schemes": ["light"],
        "sample_values": {},
        "routes_rendered": len(captures),
        "routes_skipped": skipped or [],
        "files_downloaded": sum(1 for c in captures if c["screenshot"]),
        "failures": sum(1 for c in captures if c["error"] or not c["screenshot"]),
        "status_mismatches": sum(1 for c in captures if c["status_ok"] is False),
        "captures": captures,
    }


def render(data: dict) -> str:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "manifest.md"
        write_manifest_markdown(path, data)
        return path.read_text(encoding="utf-8")


class ManifestMarkdownTest(unittest.TestCase):
    def test_lists_every_route_even_when_capture_failed(self) -> None:
        data = manifest(
            [
                capture(),
                capture(route=f"{BASE}/bookings", screenshot="", error="Navigation failed: timeout"),
            ]
        )
        text = render(data)
        self.assertIn(f"{BASE}/staff", text)
        self.assertIn(f"{BASE}/bookings", text)
        self.assertIn("Navigation failed: timeout", text)

    def test_non_200_status_is_annotated_not_dropped(self) -> None:
        data = manifest(
            [
                capture(route=f"{BASE}/staff", status=403, expected_status=403, status_ok=True),
                capture(route=f"{BASE}/boom", status=500, expected_status=200, status_ok=False),
            ]
        )
        text = render(data)
        self.assertIn("403 (expected)", text)
        self.assertIn("500 (unexpected, expected 200)", text)
        self.assertIn("## Non-200 responses", text)

    def test_redirect_location_is_recorded(self) -> None:
        data = manifest(
            [
                capture(
                    route=f"{BASE}/dashboard",
                    status=200,
                    final_url=f"{BASE}/login",
                    redirected_to=f"{BASE}/login",
                    redirect_chain=["302 /login"],
                )
            ]
        )
        text = render(data)
        self.assertIn(f"`{BASE}/login`", text)
        self.assertIn("## Redirects", text)
        self.assertIn("302 /login", text)

    def test_skipped_routes_are_listed(self) -> None:
        data = manifest(
            [capture()],
            skipped=[{"uri": "bookings/{booking}/cancel", "reason": "no sample value for booking"}],
        )
        text = render(data)
        self.assertIn("bookings/{booking}/cancel", text)
        self.assertIn("no sample value for booking", text)

    def test_marked_probe_is_flagged_in_row_and_section(self) -> None:
        data = manifest(
            [
                capture(
                    route=f"{BASE}/does-not-exist",
                    status=404,
                    expected_status=404,
                    status_ok=True,
                    mark="intentional 404",
                )
            ]
        )
        text = render(data)
        row = next(line for line in text.splitlines() if line.startswith(f"| `{BASE}/does-not-exist`"))
        self.assertIn("intentional 404", row)
        self.assertIn("## Intentional probes", text)
        self.assertIn("`intentional 404`", text)

    def test_multiline_error_stays_in_one_table_row(self) -> None:
        data = manifest(
            [
                capture(
                    route=f"{BASE}/x",
                    screenshot="",
                    status=None,
                    status_ok=None,
                    error="Navigation failed: timeout\nCall log:\n  - navigating | load",
                )
            ]
        )
        text = render(data)
        rows = [line for line in text.splitlines() if line.startswith(f"| `{BASE}/x`")]
        self.assertEqual(len(rows), 1)
        self.assertIn("Navigation failed: timeout", rows[0])
        self.assertEqual(rows[0].count(" | "), 6)


class RoutesFileTest(unittest.TestCase):
    def test_expect_status_is_read_from_routes_file(self) -> None:
        entries = [
            "/",
            {"uri": "/staff", "expect_status": 403},
            {"uri": "/dashboard", "name": "dash"},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "routes.json"
            path.write_text(json.dumps(entries), encoding="utf-8")
            routes = {route.uri: route for route in load_routes_file(path)}
        self.assertEqual(routes["/"].expect_status, 200)
        self.assertEqual(routes["staff"].expect_status, 403)
        self.assertEqual(routes["dashboard"].expect_status, 200)

    def test_mark_and_view_are_read_from_routes_file(self) -> None:
        entries = [
            {"uri": "/does-not-exist", "expect_status": 404, "mark": "intentional 404",
             "view": "probe-404"},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "routes.json"
            path.write_text(json.dumps(entries), encoding="utf-8")
            (route,) = load_routes_file(path)
        self.assertEqual(route.mark, "intentional 404")
        self.assertEqual(route.view, "probe-404")


if __name__ == "__main__":
    unittest.main()
