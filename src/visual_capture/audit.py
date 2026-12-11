"""Structural page audit: assert layout invariants at every viewport.

The capture command only downloads pixels. This command renders the same routes
in a real browser and asserts the invariants a human would otherwise check by
eye: one shared footer, the expected header, one main landmark, no horizontal
overflow, and a clean console/network. It never judges taste or color.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, asdict
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page, sync_playwright

from .capture import MOUNT_JS, VIEWPORTS, login

TOOL_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUTPUT = TOOL_ROOT.parent / "visual-check-audit"

MEASURE_JS = """(selectors) => {
    const visible = (el) => !!(el && (el.offsetWidth || el.offsetHeight || el.getClientRects().length));
    const count = (selector) => [...document.querySelectorAll(selector)].filter(visible).length;
    const doc = document.documentElement;
    return {
        footer: count(selectors.footer),
        header: count(selectors.header),
        main: count(selectors.main),
        scroll_width: doc.scrollWidth,
        client_width: doc.clientWidth,
        ready_state: document.readyState,
    };
}"""

DEFAULT_SELECTORS = {"footer": "footer", "header": "header", "main": "main"}


@dataclass(frozen=True)
class RouteSpec:
    uri: str
    name: str
    footer: bool
    header: bool | None
    auth: bool = False
    role: str = "guest"
    expect_status: int = 200
    ready_js: str | None = None


@dataclass(frozen=True)
class Checks:
    selectors: dict[str, str]
    routes: list[RouteSpec]


@dataclass
class Violation:
    route: str
    viewport: str
    check: str
    detail: str


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Assert layout invariants (footer, header, main landmark, overflow, console) on a set of routes."
    )
    parser.add_argument("--base-url", default="http://127.0.0.1:8000", help="Site origin used for relative routes")
    parser.add_argument("--checks-file", type=Path, required=True, help="JSON file with selectors and per-route expectations")
    parser.add_argument("--output", type=Path, help="Report directory (default: ../visual-check-audit, next to this tool)")
    parser.add_argument("--email", help="Login email for the regular (customer) context")
    parser.add_argument("--password", help="Login password for the regular (customer) context")
    parser.add_argument("--staff-email", help="Login email for the staff context (routes marked role=staff)")
    parser.add_argument("--staff-password", help="Login password for the staff context")
    parser.add_argument("--login-url", default="/login", help="Login path (relative to --base-url)")
    parser.add_argument("--email-selector", default="#email", help="CSS selector for the email field")
    parser.add_argument("--password-selector", default="#password", help="CSS selector for the password field")
    parser.add_argument("--submit-selector", default="button[type=submit]", help="CSS selector for the submit button")
    parser.add_argument("--success-url", default="**/dashboard", help="Glob waited for after login")
    parser.add_argument(
        "--ready-js",
        help="JS predicate that resolves true when the page is ready "
        "(default: Inertia mount predicate, same as capture)",
    )
    parser.add_argument(
        "--viewports",
        default=",".join(VIEWPORTS),
        help="Comma-separated subset of: " + ", ".join(VIEWPORTS),
    )
    parser.add_argument("--only", help="Regex: audit only matching route paths")
    parser.add_argument("--skip", help="Regex: exclude matching route paths")
    parser.add_argument("--timeout", type=int, default=90_000, help="Per-navigation timeout in ms")
    parser.add_argument("--settle-ms", type=int, default=800, help="Wait after load/fonts before measuring")
    return parser.parse_args(argv)


def load_checks(path: Path) -> Checks:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or "routes" not in raw:
        raise RuntimeError('checks file must be an object with a "routes" list')

    selectors = {**DEFAULT_SELECTORS, **(raw.get("selectors") or {})}
    defaults = {"footer": True, "header": None, "auth": False, **(raw.get("defaults") or {})}

    routes: list[RouteSpec] = []
    for index, item in enumerate(raw["routes"]):
        if not isinstance(item, dict) or "uri" not in item:
            raise RuntimeError(f'route #{index} must be an object with a "uri"')
        uri = str(item["uri"])
        name = str(item.get("name") or uri.strip("/").replace("/", "__").replace("{", "").replace("}", "") or "root")
        header = item.get("header", defaults["header"])
        auth = bool(item.get("auth", defaults["auth"]))
        role = item.get("role")
        if role is None:
            role = "staff" if item.get("staff") else ("customer" if auth else "guest")
        role = str(role)
        if role in ("auth", "logged-in", "user"):
            role = "customer"
        expect_status = int(item.get("expect_status", defaults.get("expect_status", 200)))
        ready_js = item.get("ready_js") or None
        routes.append(
            RouteSpec(
                uri=uri,
                name=name,
                footer=bool(item.get("footer", defaults["footer"])),
                header=None if header is None else bool(header),
                auth=auth,
                role=role,
                expect_status=expect_status,
                ready_js=str(ready_js) if ready_js else None,
            )
        )
    return Checks(selectors=selectors, routes=routes)


def select(routes: list[RouteSpec], only: str | None, skip: str | None) -> list[RouteSpec]:
    selected = routes
    if only:
        pattern = re.compile(only)
        selected = [r for r in selected if pattern.search(r.uri)]
    if skip:
        pattern = re.compile(skip)
        selected = [r for r in selected if not pattern.search(r.uri)]
    return selected


def audit_route(
    page: Page,
    target: str,
    viewport_name: str,
    spec: RouteSpec,
    checks: Checks,
    timeout: int,
    ready_js: str,
    settle_ms: int,
) -> list[Violation]:
    width, height = VIEWPORTS[viewport_name]

    def violation(check: str, detail: str) -> Violation:
        return Violation(route=spec.uri, viewport=viewport_name, check=check, detail=detail)

    page.set_viewport_size({"width": width, "height": height})

    console_errors: list[str] = []
    http_errors: list[str] = []
    failed_requests: list[str] = []

    def on_console(message) -> None:
        if message.type == "error":
            text = message.text
            # Chromium reports the document's own non-2xx response as a console
            # error; an expected status (e.g. 403/404 error page) is not a defect.
            if spec.expect_status >= 400 and f"status of {spec.expect_status}" in text:
                return
            console_errors.append(text)

    def on_page_error(error) -> None:
        console_errors.append(str(error))

    def on_response(response) -> None:
        # The document response itself is judged by expect_status; only failing
        # subresources belong under resource_status.
        if (
            response.status >= 400
            and response.url.startswith("http")
            and response.request.resource_type != "document"
        ):
            http_errors.append(f"{response.status} {response.url}")

    def on_request_failed(request) -> None:
        failure = request.failure or ""
        if "ERR_ABORTED" not in failure:
            failed_requests.append(f"{request.url} ({failure})")

    page.on("console", on_console)
    page.on("pageerror", on_page_error)
    page.on("response", on_response)
    page.on("requestfailed", on_request_failed)

    violations: list[Violation] = []
    try:
        response = None
        for attempt in range(2):
            try:
                response = page.goto(target, wait_until="load", timeout=timeout)
                break
            except PlaywrightError as exc:
                if attempt:
                    return [violation("navigation", str(exc))]
                page.wait_for_timeout(1000)

        status = response.status if response else None
        if status != spec.expect_status:
            violations.append(
                violation("http_status", f"expected {spec.expect_status}, got {status}")
            )

        final_path = urlparse(page.url).path.rstrip("/") or "/"
        expected_path = spec.uri.split("?")[0].rstrip("/") or "/"
        if final_path != expected_path:
            violations.append(
                violation("unexpected_redirect", f"expected {expected_path}, landed on {final_path}")
            )

        try:
            page.wait_for_function(spec.ready_js or ready_js, timeout=timeout)
            page.evaluate("() => document.fonts?.ready")
        except PlaywrightError as exc:
            violations.append(violation("ready_state", str(exc)))

        page.wait_for_timeout(settle_ms)
        metrics = page.evaluate(MEASURE_JS, checks.selectors)

        if metrics["ready_state"] != "complete":
            violations.append(violation("ready_state", metrics["ready_state"]))

        overflow = metrics["scroll_width"] - metrics["client_width"]
        if overflow > 1:
            violations.append(
                violation("horizontal_overflow", f"scrollWidth {metrics['scroll_width']} > clientWidth {metrics['client_width']}")
            )

        expected_footer = 1 if spec.footer else 0
        if metrics["footer"] != expected_footer:
            violations.append(violation("footer_count", f"expected {expected_footer}, found {metrics['footer']}"))

        if spec.header is not None:
            expected_header = 1 if spec.header else 0
            if metrics["header"] != expected_header:
                violations.append(violation("header_count", f"expected {expected_header}, found {metrics['header']}"))

        if metrics["main"] != 1:
            violations.append(violation("main_landmark", f"expected 1, found {metrics['main']}"))

        if console_errors:
            violations.append(violation("console_error", console_errors[0][:200]))
        if http_errors:
            violations.append(violation("resource_status", http_errors[0][:200]))
        if failed_requests:
            violations.append(violation("request_failed", failed_requests[0][:200]))
    finally:
        page.remove_listener("console", on_console)
        page.remove_listener("pageerror", on_page_error)
        page.remove_listener("response", on_response)
        page.remove_listener("requestfailed", on_request_failed)

    return violations


def write_report(path: Path, report: dict) -> None:
    lines = [
        "# Layout audit report",
        "",
        f"Generated: {report['generated_at']} · Base: {report['base_url']}",
        f"Combinations: {report['combinations']} · Violations: {report['violation_count']}",
        "",
        "| Route | Viewport | Result | Detail |",
        "| --- | --- | --- | --- |",
    ]
    for row in report["results"]:
        detail = "; ".join(f"{v['check']}: {v['detail']}" for v in row["violations"]) or "—"
        result = "FAIL" if row["violations"] else "ok"
        label = f"`{row['route']}`"
        if row.get("name"):
            label += f" ({row['name']})"
        lines.append(f"| {label} | {row['viewport']} | {result} | {detail} |")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        checks = load_checks(args.checks_file)
    except (RuntimeError, OSError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    viewports = [v.strip() for v in args.viewports.split(",") if v.strip()]
    unknown = [v for v in viewports if v not in VIEWPORTS]
    if unknown:
        print(f"ERROR: unknown viewports: {', '.join(unknown)}", file=sys.stderr)
        return 2

    if bool(args.email) != bool(args.password):
        print("ERROR: pass both --email and --password, or neither", file=sys.stderr)
        return 2
    if bool(args.staff_email) != bool(args.staff_password):
        print("ERROR: pass both --staff-email and --staff-password, or neither", file=sys.stderr)
        return 2

    routes = select(checks.routes, args.only, args.skip)
    if not routes:
        print("ERROR: no routes selected", file=sys.stderr)
        return 2

    ready_js = args.ready_js or MOUNT_JS
    output = (args.output or DEFAULT_OUTPUT).resolve()
    output.mkdir(parents=True, exist_ok=True)

    results: list[dict] = []
    violations: list[Violation] = []

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()

        def make_page() -> Page:
            new_page = browser.new_page(viewport={"width": VIEWPORTS[viewports[0]][0], "height": VIEWPORTS[viewports[0]][1]})
            new_page.set_default_navigation_timeout(args.timeout)
            return new_page

        def logged_in_page(email: str, password: str) -> Page:
            page = make_page()
            login(
                page,
                base_url=args.base_url,
                login_url=args.login_url,
                email=email,
                password=password,
                email_selector=args.email_selector,
                password_selector=args.password_selector,
                submit_selector=args.submit_selector,
                success_url=args.success_url,
                timeout=args.timeout,
            )
            return page

        # Guest context: public pages and auth pages, where an authenticated
        # session would redirect away (e.g. /login -> /dashboard).
        guest_page = make_page()
        # Customer context: routes marked auth/customer (a regular account).
        customer_page: Page | None = logged_in_page(args.email, args.password) if args.email else None
        # Staff context: routes marked role=staff. A dedicated staff login is
        # preferred; a legacy single --email login is reused when provided.
        staff_page: Page | None = logged_in_page(args.staff_email, args.staff_password) if args.staff_email else None
        staff_context = staff_page or customer_page
        try:
            for spec in routes:
                target = args.base_url + spec.uri
                if spec.role == "staff":
                    page = staff_context
                    missing = (None, None) if page is not None else (
                        "staff_required",
                        "route needs a staff login but no --staff-email/--staff-password (or --email/--password) was given",
                    )
                elif spec.role == "customer":
                    page = customer_page
                    missing = (None, None) if page is not None else (
                        "auth_required",
                        "route needs login but no --email/--password was given",
                    )
                else:
                    page = guest_page
                    missing = (None, None)

                if missing[0]:
                    check, detail = missing
                    for viewport in viewports:
                        violation = Violation(route=spec.uri, viewport=viewport, check=check, detail=detail)
                        violations.append(violation)
                        results.append({"route": spec.uri, "name": spec.name, "viewport": viewport, "violations": [asdict(violation)]})
                        print(f"{viewport:<16} {target:<48} FAIL {check}")
                    continue

                for viewport in viewports:
                    found = audit_route(
                        page, target, viewport, spec, checks, args.timeout, ready_js, args.settle_ms
                    )
                    violations.extend(found)
                    results.append({"route": spec.uri, "name": spec.name, "viewport": viewport, "violations": [asdict(v) for v in found]})
                    state = "FAIL " + ", ".join(v.check for v in found) if found else "ok"
                    print(f"{viewport:<16} {target:<48} {state}")
        finally:
            browser.close()

    report = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "base_url": args.base_url,
        "viewports": viewports,
        "combinations": len(results),
        "violation_count": len(violations),
        "results": results,
    }
    (output / "audit.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    write_report(output / "audit.md", report)

    print(f"\nReport: {output / 'audit.md'}")
    print(f"Combinations: {len(results)} · Violations: {len(violations)}")
    return 1 if violations else 0


if __name__ == "__main__":
    raise SystemExit(main())
