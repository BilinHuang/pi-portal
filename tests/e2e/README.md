# Desktop & Mobile Browser E2E Tests

Independent Playwright (Python + `unittest`) end-to-end tests for Pi Stealth Portal.

## Covered Viewports

- **Mobile**: `393x852` (`is_mobile=True`, `has_touch=True`)
- **Tablet**: `820x1180` (`has_touch=True`)
- **Laptop**: `1512x982`
- **Desktop**: `1920x1080`

## Covered Journey & Assertions

Each viewport runs inside a fresh, isolated browser context (no shared cookies, no persisted `storage_state`):

1. Anonymous home `/` renders public services while hiding restricted `18+` services; direct navigation to `/apps/novel-reader` returns Stealth `404`.
2. Synthetic user signs in via the top-right identity capsule modal.
3. Synthetic user redeems a synthetic activation code (`18+`) via the activation modal and sees the unlocked app card.
4. Opens the unlocked `/apps/novel-reader` app and exercises its inline HTML script (3-tier tree loading, chapter reading, font control).
5. Reloads `/apps/novel-reader` to verify session persistence and resume-reading banner; also opens `/apps/pi-status-note` to verify inline notes script rendering.
6. Signs out via the identity capsule menu, confirming UI reset, cookie removal, and hiding of restricted cards.
7. Revisits `/apps/novel-reader` after logout and verifies Stealth `404` blocks access.

At every step, tests assert:
- No uncaught JS exceptions (`pageerror`)
- No unexpected horizontal overflow (`scrollWidth <= clientWidth + 1`)
- No outbound browser requests outside the ephemeral loopback Portal origin

`BrowserAssertionGuardTests` also includes negative self-checks proving the overflow, `pageerror`, browser route guard, and server outbound socket guard all catch real failures.

## Isolation Guarantees

- `tests/e2e/server_harness.py` launches a dedicated Portal subprocess bound strictly to `127.0.0.1` on an ephemeral random port.
- Before importing `backend.app.main`, it disables `dotenv.load_dotenv`, redirects `DATA_DIR`, `DB_PATH`, `KEYS_DIR`, `NOVELS_DIR`, and `FRONTEND_DIR` to a temporary directory, disables `portal_scheduler` and `task_scheduler`, and blocks all non-loopback outbound socket connections.
- Only synthetic accounts, codes, notes, and chapters are seeded into the temporary SQLite WAL database.
- On failure, screenshots of the synthetic page are written strictly to a temporary directory (or `PORTAL_E2E_FAILURE_DIR` if set). Cookies and login state are never persisted.

## Local & CI Commands

Using an isolated Python 3.12 virtual environment at repository root:

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r backend/requirements.txt
.venv/bin/python -m pip install -r tests/e2e/requirements.txt
.venv/bin/python -m playwright install chromium
.venv/bin/python -m unittest discover -s tests/e2e -v
```

In GitHub Actions (`ubuntu-latest`, Python 3.12):

```bash
python -m pip install -r backend/requirements.txt
python -m pip install -r tests/e2e/requirements.txt
python -m playwright install --with-deps chromium
PORTAL_E2E_FAILURE_DIR="$RUNNER_TEMP/e2e-failures" python -m unittest discover -s tests/e2e -v
```
