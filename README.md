# visual-capture

Capture and download full-page screenshots of any set of URLs at four viewports. Give it a list of URLs (or paths plus a base URL) and it renders each one in a real Chromium browser, saving one PNG per route and viewport. It has no dependency on Laravel or on any particular framework; route auto-discovery for Laravel is an optional convenience.

The tool captures and downloads images only. It does not score colors or judge design. It also has a second command, `visual-audit`, that asserts structural layout invariants (footer/header presence, a single `main` landmark, horizontal overflow, unexpected redirects, console/HTTP errors) so layout regressions fail a command instead of needing a human eye.

## Setup

```bash
uv sync
uv run playwright install chromium
```

## Usage in any project

List the pages you want in a JSON file. A route is either a path string or an object with `uri`, an optional `name`, and an optional `expect_status`:

```json
["/", "/pricing", {"uri": "/docs", "name": "docs"}, {"uri": "/staff", "expect_status": 403}]
```

`expect_status` defaults to `200` and only labels the result: a non-`200` response is recorded as `(expected)` or `(unexpected, expected N)` instead of failing the run. Two more optional keys help intentional probes: `mark` is a free-text label shown in the manifest's **Mark** column and repeated under **Intentional probes**, and `view` overrides the screenshot folder so a probe never overwrites a real capture.

```json
[
  "/",
  {"uri": "/staff", "expect_status": 403, "mark": "customer hits staff route", "view": "probe-staff-403"},
  {"uri": "/does-not-exist", "expect_status": 404, "mark": "intentional 404", "view": "probe-404"}
]
```

Then point the tool at it:

```bash
uv run visual-capture --routes-file ./pages.json --base-url https://example.com
```

Or use a plain text file with one absolute URL per line:

```bash
uv run visual-capture --urls-file ./urls.txt
```

By default the PNGs and the `manifest.md` / `manifest.json` go to `../visual-check-screenshots/`, a folder next to this tool (one level up, outside both repositories). Override with `--output <dir>` to put them anywhere. Everything lands under that **single root folder**, subdivided into one subfolder per view named after the route (for example `services/`, `dashboard/`, `staff__bookings/`); each view folder holds its captures named `<viewport>.png` (or `<viewport>__<scheme>.png` with `--color-scheme both`).

Every selected route appears in the manifest, one row per viewport (and per color scheme), even when its capture fails — the run never drops a route silently. Each row records the route, viewport, color scheme, HTTP status, redirect destination and file. Statuses other than `200` are informational unless declared otherwise with `expect_status`; a navigation or screenshot error sets a non-zero exit code, a status mismatch does not. When the browser lands somewhere other than the requested URL, the manifest keeps the final URL in `redirected_to` and the raw hops in `redirect_chain`, shows them in a **Redirects** section, and repeats any non-`200` responses in a **Non-200 responses** section. Routes that were not attempted (filtered or missing sample values) are listed with their reason under **Skipped routes**.

## Optional modes

- **Laravel auto-discovery** — omit both files and pass `--project /path/to/laravel`; the tool reads `php artisan route:list --json` and captures every GET page. Sample path parameters are resolved from a real link when possible; unresolved ones are listed as skipped.
- **Authenticated pages** — pass `--email` and `--password` together, plus `--login-url`, `--email-selector`, `--password-selector`, `--submit-selector` and `--success-url` if the site is not the Laravel starter kit.
- **Filtering / sizing** — `--only` and `--skip` take regexes; `--viewports mobile,tablet-portrait,tablet-landscape,desktop` selects a subset (375, 768, 1024 and 1440 px wide).
- **Custom readiness** — `--ready-js` takes a JS predicate that returns true when the page is ready; by default it waits for `document.readyState === 'complete'` (Laravel auto-discovery uses the Inertia mount predicate instead). Capture also waits for `load` and `document.fonts.ready`, then `--settle-ms` ms (default 800) before the screenshot.
- **Color scheme** — `--color-scheme light|dark|both` emulates `prefers-color-scheme` (default `light`). The Laravel starter kit's theme follows the OS preference, so light-mode captures never show the `dark:` palette. Use `dark` for the dark theme, or `both` to render every route twice into the same view folder as `<viewport>__<scheme>.png`.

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
