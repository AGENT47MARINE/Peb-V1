# PEBBLIN POC v2 ("Trailers first, then together")

Spec and plan: `docs/superpowers/`.

## Setup (Windows)

1. Install [uv](https://docs.astral.sh/uv/) and Docker Desktop.
2. `uv sync`
3. `Copy-Item .env.example .env`
4. `docker compose -f docker/compose.yml up -d --build db`

Code lives in `C:\dev\pebblin`, runtime data in `C:\dev\pebblin-data`. Neither belongs in OneDrive.

## Tests

`uv run pytest -m "not models" -v`

Database tests are skipped while nothing listens on `127.0.0.1:5433`.

## Phone app (`apps/mobile`)

Expo SDK 58, run in Expo Go.

1. `npm ci --prefix apps/mobile`
2. Create `apps/mobile/.env` with the laptop's address on your Wi-Fi (`ipconfig` shows it):

   ```
   EXPO_PUBLIC_API_URL=http://<laptop-LAN-IP>:8000
   EXPO_PUBLIC_OWNER_NAME=<name shown in the tester notice; optional>
   ```

3. Start the API so phones can reach it: `uv run python -m pebblin_api.main --host 0.0.0.0`
4. `npm start --prefix apps/mobile`, then scan the QR code with Expo Go.

Windows Firewall must allow ports 8000 (the API) and 8081 (Metro, which serves the app to Expo Go) on Private networks. This is a system security setting, so the owner runs it in an admin PowerShell:
`New-NetFirewallRule -DisplayName "PEBBLIN" -Direction Inbound -Protocol TCP -LocalPort 8000,8081 -Profile Private -Action Allow`

- Tests: `npm test --prefix apps/mobile`. Type check: `npm run typecheck --prefix apps/mobile`.
- API types: after changing a route or its models, `npm run gen:api --prefix apps/mobile`. It needs no running API.
- Developer menu (development builds only): long-press the header.
