# Image Download Service

A small, security-conscious HTTP API that fetches a public image from a URL you provide and returns the image bytes as a file download. It is designed to run locally with Flask or as a single serverless function on Vercel, and it needs no API keys, database, or storage.

## Features

- **One endpoint, three input styles**: `GET /api/download?url=...`, form-encoded `POST`, or JSON `POST`.
- **Returns the image itself**: the response body is the raw image (`JPEG`, `PNG`, `GIF`, `WebP`, `BMP`, `TIFF`, `AVIF`, or `ICO`) with `Content-Type`, `Content-Disposition: attachment`, `Content-Length`, `Cache-Control: no-store`, and `X-Content-Type-Options: nosniff`.
- **SSRF protection**: only `http` and `https` URLs are accepted; URLs with embedded credentials are rejected; every resolved IP address must be publicly routable (loopback, private, link-local, CGNAT, multicast, reserved, and IPv4-mapped IPv6 forms are blocked); each redirect hop is re-validated and limited.
- **Safe filenames**: caller-supplied and URL-derived names pass through `werkzeug.utils.secure_filename`, with a length cap and a content-type based fallback (`image.png`), preventing path traversal and header injection.
- **Bounded downloads**: connect/read timeouts, an overall read deadline, a maximum redirect count, and a maximum image size (enforced on both `Content-Length` and streamed bytes).
- **Image-only responses**: upstream `Content-Type` must be a supported raster image type; HTML, JSON, and SVG are rejected.
- **JSON errors**: consistent `{"status": "error", "error": "..."}` bodies with meaningful HTTP status codes.
- **Serverless-friendly**: no filesystem writes, no required secrets, and no CORS wildcard.

## API reference

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/` | Service metadata: name, version, status, and endpoint hints. |
| `GET` | `/api/health` | Liveness probe. Returns `{"status": "ok"}`. |
| `GET` | `/api/download` | Download an image. Query parameters: `url` (required), `filename` (optional). |
| `POST` | `/api/download` | Same as above. Send `url` and optional `filename` as form fields, or as a JSON object with `Content-Type: application/json`. |

### Success response

- Status: `200 OK`
- Body: raw image bytes
- Headers: `Content-Type: image/<type>`, `Content-Disposition: attachment; filename="<safe-name>"`, `Content-Length`, `X-Content-Type-Options: nosniff`, `Cache-Control: no-store`

### Error responses

Error bodies are JSON: `{"status": "error", "error": "<message>"}`.

| Status | When it happens |
| --- | --- |
| `400` | Missing, empty, malformed, or overlong `url`; unsupported scheme; embedded credentials; unresolvable host; target resolves to a private/reserved address. |
| `404` | Unknown route. |
| `405` | Unsupported HTTP method for a known route. |
| `413` | Image exceeds `MAX_DOWNLOAD_BYTES` (declared or streamed). |
| `415` | Upstream did not return a supported raster image content type. |
| `500` | Unexpected server error. |
| `502` | Upstream unreachable, returned a non-200 status, returned redirect without a location, sent an empty body, interrupted the stream, or exceeded `MAX_REDIRECTS`. |
| `504` | Upstream timed out or exceeded the overall read deadline. |

### Example requests

```bash
# Service info and health
curl -sS http://localhost:8085/
curl -sS http://localhost:8085/api/health

# GET: save the downloaded image and print the response headers
curl -sS -D - -o image.png \
  "http://localhost:8085/api/download?url=https://httpbin.org/image&filename=image.png"

# POST with a JSON body
curl -sS -o image.png -X POST http://localhost:8085/api/download \
  -H "Content-Type: application/json" \
  -d '{"url":"https://httpbin.org/image","filename":"image.png"}'

# POST with form fields
curl -sS -o image.png -X POST http://localhost:8085/api/download \
  --data-urlencode "url=https://httpbin.org/image" \
  --data-urlencode "filename=image.png"

# Blocked target: returns 400 and a JSON error, never fetches
curl -sS "http://localhost:8085/api/download?url=http://127.0.0.1/secret.png"
```

On Windows PowerShell 5.1, use `curl.exe` instead of `curl` (the `curl` alias maps to `Invoke-WebRequest`), and keep the quotes around URLs that contain `&`.

### Example / demo data

No API keys or bundled fixtures are required. The test suite uses an in-memory 1x1 PNG. For live demos, any public image URL works:

| Request | Result |
| --- | --- |
| `GET /api/download?url=https://httpbin.org/image` | `200`, PNG bytes, saved as `image.png`. |
| `GET /api/download?url=https://httpbin.org/image&filename=logo.png` | `200`, PNG bytes, saved as `logo.png`. |
| `GET /api/download?url=http://127.0.0.1/secret.png` | `400`, blocked private address. |
| `GET /api/download?url=https://httpbin.org/html` | `415`, upstream returned `text/html`. |
| `GET /api/download` | `400`, `The 'url' parameter is required.` |

## Tech stack

- Python 3.12
- Flask 3.1.3 (with Werkzeug)
- Requests 2.34.2
- Standard library `unittest` and `unittest.mock` for tests
- Vercel Python runtime with the Flask framework preset (WSGI)

## Project structure

```text
image-download-service/
├── app.py                          # WSGI entrypoint (`app`) and local dev server
├── image_download_service/
│   ├── __init__.py                 # Application factory, config, index route, JSON error handlers
│   ├── api.py                      # /api blueprint: /download and /health
│   └── downloader.py               # URL validation, SSRF guard, bounded fetch, filename sanitizing
├── tests/
│   └── test_api.py                 # Unit and API tests (no network access required)
├── .env.example                    # Environment variable reference with example values
├── .gitignore
├── .python-version                 # Pins Python 3.12 for Vercel
├── LICENSE
├── README.md
├── requirements.txt
└── vercel.json                     # Vercel function settings
```

## Prerequisites

- Python 3.12 or newer (tested on 3.12.10)
- `pip` (bundled with Python)
- Optional: Vercel CLI and a Vercel account for deployment
- Outbound HTTPS access from the machine or function that runs the service

## Local setup

```bash
python -m venv .venv

# Windows (PowerShell)
.venv\Scripts\Activate.ps1
# macOS / Linux
source .venv/bin/activate

python -m pip install -r requirements.txt
```

### Environment variables

All variables are optional. The app reads them from the process environment; it does not auto-load `.env` files. Use `.env.example` as a reference and export values in your shell or set them in the Vercel dashboard.

| Variable | Required | Default | Example value | Purpose |
| --- | --- | --- | --- | --- |
| `PORT` | No | `8085` | `8085` | Port for the local development server (`python app.py`). Ignored on Vercel. |
| `MAX_DOWNLOAD_BYTES` | No | `4194304` (4 MiB) | `2097152` | Maximum accepted image size in bytes. Larger images return `413`. |
| `REQUEST_TIMEOUT_SECONDS` | No | `10` | `15` | Connect timeout and per-read timeout in seconds. Total read time is capped at 3x this value. |
| `MAX_REDIRECTS` | No | `5` | `3` | Maximum redirects followed while fetching an image. |
| `ALLOW_PRIVATE_HOSTS` | No | `false` | `false` | When `true`, skips private/loopback address checks so the service can fetch from localhost during development. Never enable this on a public deployment. |

Invalid or non-positive numeric values fall back to the defaults. No variable holds a secret.

Example (PowerShell): `$env:PORT="9000"; python app.py`

### Run locally

```bash
python app.py
```

The server listens on `http://localhost:8085` (or `PORT`) with debug mode disabled. The root `app.py` exports the WSGI callable as `app`, so it can also be served by any WSGI server.

### Tests

```bash
python -m unittest discover -s tests -v
```

The tests patch DNS resolution and `requests.get`, so they run offline and do not depend on external services.

### Optional lint / syntax check

```bash
python -m compileall -q app.py image_download_service tests
```

## Vercel deployment guide

The repository is ready to deploy as a single Vercel Function using the Flask framework preset. Nothing is deployed by this repository itself.

| Setting | Value |
| --- | --- |
| Framework preset | **Flask** (auto-detected from `requirements.txt`; select it manually if prompted) |
| Root directory | `./` (repository root) |
| Entrypoint | `app.py`, exporting the top-level Flask instance `app` (auto-detected; no `tool.vercel.entrypoint` needed) |
| Build command | None (Vercel installs `requirements.txt` automatically) |
| Output directory | None (leave empty; do not set `public`) |
| Install command | Default (`pip`/`uv` install of `requirements.txt`) |
| Python version | `3.12` (from `.python-version`; Vercel's default is also 3.12) |
| Routing | All paths are served by the Flask app. No rewrites are needed. |
| Function config | `vercel.json` sets `maxDuration: 30` for `app.py` and excludes `tests/`, `.venv/`, and `venv/` from the bundle. |

### Environment variables on Vercel

All are optional; set them under **Project Settings → Environment Variables** (or `vercel env add <NAME>`):

| Name | Suggested production value |
| --- | --- |
| `MAX_DOWNLOAD_BYTES` | `4194304` (default; stay at or below Vercel's response body limit) |
| `REQUEST_TIMEOUT_SECONDS` | `10` |
| `MAX_REDIRECTS` | `5` |
| `ALLOW_PRIVATE_HOSTS` | `false` |

`PORT` is not needed on Vercel.

### Deploy steps

1. Push this repository to GitHub (for example as `image-download-service`).
2. In the Vercel dashboard, choose **Add New → Project** and import the repository.
3. Confirm Framework Preset **Flask**, Root Directory `./`, and empty Build/Output settings. Optionally add the environment variables above; the defaults (10 second connect/read timeout, 30 second function duration in `vercel.json`) fit comfortably within Hobby limits.
4. Select **Deploy**. No secrets or integrations are required.
5. Verify the deployment:

```bash
curl -sS "https://<your-deployment>.vercel.app/"
curl -sS "https://<your-deployment>.vercel.app/api/health"
curl -sS -D - -o image.png \
  "https://<your-deployment>.vercel.app/api/download?url=https://httpbin.org/image&filename=image.png"
```

CLI alternative (run by you, from the repository root):

```bash
npm install -g vercel   # if not already installed
vercel link
vercel env add MAX_DOWNLOAD_BYTES   # optional, repeat for other variables
vercel deploy                        # preview deployment
vercel deploy --prod                 # production deployment
```

`vercel dev` also works for local testing against the Vercel toolchain; the app is served at the port the CLI prints.

### How downloads behave on serverless

- The function never writes images to disk. It fetches the upstream image into memory (bounded by `MAX_DOWNLOAD_BYTES`), then returns the bytes in the HTTP response with download headers. Callers save the file; nothing persists on the server.
- The default 4 MiB cap keeps successful responses under Vercel's roughly 4.5 MB response body limit. Raising `MAX_DOWNLOAD_BYTES` above that means larger images may be rejected by the platform even though the app fetched them.
- If the function's `maxDuration` is reached, or the upstream is slower than `REQUEST_TIMEOUT_SECONDS`, the request fails with `504` before the platform kills the function.
- Cold starts add a short delay to the first request after idle periods.

## Limitations and security notes

- **No persistence or history**: each request fetches one image and returns it. There is no gallery, queue, batch mode, or stored copy.
- **Raster images only**: SVG is intentionally rejected because it can carry scripts; content is also served as an attachment with `nosniff`.
- **SSRF coverage and residual risk**: schemes, credentials, resolved addresses, and redirect hops are validated before every request. Because the HTTP client resolves the hostname again when connecting, a DNS-rebinding attacker controlling an authoritative DNS server could theoretically return a public address during validation and a private one during the fetch. For high-assurance environments, combine this service with outbound egress filtering or a forward proxy that enforces the same policy.
- **`ALLOW_PRIVATE_HOSTS=true` disables host checks**: use it only for local development and tests.
- **No built-in authentication or rate limiting**: the endpoint is open to anyone who can reach it. Add Vercel Authentication, WAF rate limiting, or a gateway if you expose it publicly.
- **No CORS headers**: browsers can only call the API from the same origin unless you add a controlled CORS policy. A wildcard CORS header is deliberately not set.
- **Upstream dependencies**: some hosts block non-browser user agents, require cookies, or are unreachable from your network; those cases surface as `502` or `504` errors.
- **Memory use**: each in-flight request buffers up to `MAX_DOWNLOAD_BYTES` in memory before responding.

## License and attribution

Released under the [MIT License](LICENSE).

This project is a clean, generic release of an earlier internal Flask prototype. Compared with that prototype, version 2.0 replaces the legacy `/api/convert` route (which wrote files to a caller-supplied server directory and returned a JSON file path) with `/api/download`, which returns the image bytes directly, validates every download target, and no longer touches the server filesystem. All application code in this repository was rewritten for this release; no third-party source code is vendored.

Runtime dependencies and their licenses:

- Flask and Werkzeug: BSD-3-Clause
- Requests: Apache-2.0
- Transitive dependencies (Jinja2, MarkupSafe, itsdangerous, click, blinker, urllib3, certifi, idna, charset-normalizer): see each package's own license.
