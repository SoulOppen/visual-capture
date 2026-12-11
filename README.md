# visual-capture

Capture and download full-page screenshots of any set of URLs at four viewports. Give it a list of URLs (or paths plus a base URL) and it renders each one in a real Chromium browser, saving one PNG per route and viewport. It has no dependency on Laravel or on any particular framework; route auto-discovery for Laravel is an optional convenience.

The tool captures and downloads images only. It does not score colors or judge design. It also has a second command, `visual-audit`, that asserts structural layout invariants (footer/header presence, a single `main` landmark, horizontal overflow, unexpected redirects, console/HTTP errors) so layout regressions fail a command instead of needing a human eye.

## Setup

```bash
uv sync
uv run playwright install chromium
```

## Usage in any project

List the pages you want in a JSON file:

```json
["/", "/pricing", {"uri": "/docs", "name": "docs"}]
```

Then point the tool at it:

```bash
uv run visual-capture --routes-file ./pages.json --base-url https://example.com
```

Or use a plain text file with one absolute URL per line:

```bash
uv run visual-capture --urls-file ./urls.txt
```

By default the PNGs and the `manifest.md` / `manifest.json` go to `../visual-check-screenshots/`, a folder next to this tool (one level up, outside both repositories). Override with `--output <dir>` to put them anywhere. Screenshots are grouped into one folder per viewport (`mobile/`, `tablet-portrait/`, `tablet-landscape/`, `desktop/`) and named after the route (`desktop__pricing.png`), so a route and viewport are identifiable from the filename alone. The manifest lists every file downloaded, the HTTP status and any capture failure.

## Optional modes

- **Laravel auto-discovery** — omit both files and pass `--project /path/to/laravel`; the tool reads `php artisan route:list --json` and captures every GET page. Sample path parameters are resolved from a real link when possible; unresolved ones are listed as skipped.
- **Authenticated pages** — pass `--email` and `--password` together, plus `--login-url`, `--email-selector`, `--password-selector`, `--submit-selector` and `--success-url` if the site is not the Laravel starter kit.
- **Filtering / sizing** — `--only` and `--skip` take regexes; `--viewports mobile,tablet-portrait,tablet-landscape,desktop` selects a subset (375, 768, 1024 and 1440 px wide).
- **Custom readiness** — `--ready-js` takes a JS predicate that returns true when the page is ready; by default it waits for `document.readyState === 'complete'` (Laravel auto-discovery uses the Inertia mount predicate instead). Capture also waits for `load` and `document.fonts.ready`, then `--settle-ms` ms (default 800) before the screenshot.

## Structural audit (`visual-audit`)

Instead of pixels, assert the invariants a human would otherwise check by eye. Write a checks file with the selectors that identify your regions and one entry per route:

```json
{
  "selectors": { "footer": "footer", "header": "header", "main": "main" },
  "defaults": { "footer": true, "header": null, "auth": false },
  "routes": [
    { "uri": "/", "header": true },
    { "uri": "/login", "header": false },
    { "uri": "/dashboard", "header": true, "auth": true },
    { "uri": "/staff", "header": true, "role": "staff" },
    { "uri": "/staff", "role": "customer", "header": false, "footer": false, "expect_status": 403, "ready_js": "() => document.readyState === 'complete'" },
    { "uri": "/does-not-exist", "header": false, "footer": false, "expect_status": 404, "ready_js": "() => document.readyState === 'complete'" }
  ]
}
```

Then run:

```bash
uv run visual-audit --checks-file ./checks.json --email customer@example.com --password secret --staff-email staff@example.com --staff-password secret
```

Per-route fields:

- `role`: `guest` (default), `customer` (regular logged-in account) or `staff`. `auth: true` is a legacy alias for `role: customer`.
- `expect_status`: the HTTP status the document must return (default `200`). Use it to assert a deliberate error page, e.g. `403` or `404`; the document response no longer counts as a `resource_status` failure.
- `ready_js`: per-route readiness predicate. Blade/error pages that have no `#app` root need `"() => document.readyState === 'complete'"` instead of the Inertia mount predicate.
- `--email`/`--password` is the customer context; `--staff-email`/`--staff-password` is the staff context. Staff routes fall back to the customer login when no staff credentials are given (single-credential use).

For each route and viewport it reports: `footer_count`, `header_count`, `main_landmark` (exactly one), `horizontal_overflow`, `unexpected_redirect`, `console_error`, `resource_status`, `request_failed`, `http_status` and `ready_state`. Routes with `"auth": true` are visited in the customer context; `"role": "staff"` in the staff context; everything else as a guest so an authenticated session cannot redirect it away. If a route needs a context and its credentials are missing, it is reported as `auth_required` / `staff_required` instead of a false pass. Exit code is non-zero when any violation exists, so it can gate CI.

Reports land in `../visual-check-audit/` (`audit.md`, `audit.json`) by default.

Selectors matter: anchor them to the specific regions, not bare tags. Tag selectors like `header` also match section headings, so prefer a marker such as `[data-nav-header]` on your navigation header and `[data-main-footer]` on the shared footer.

## Why a separate repo

This is a developer tool, not application code. Its dependencies stay out of any target project and its artifact directory is gitignored, so it can be cloned next to any codebase.
