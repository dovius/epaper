# E-Paper Display Server

Python (FastAPI) server that renders scenes for the ESP32 e-paper display and
pushes them as 1-bit images, with a web dashboard to control it.

## Features

- 🎬 **Scenes** - Stocks, Bitcoin, Weather, OctoPrint, Notifications, System
- 🔄 **Auto rotation** - Cycles through enabled scenes on an interval
- 🌐 **Web dashboard** - Enable/configure scenes, rotation, notifications
- 👁️ **Live preview** - Shows exactly what is on the display right now
- 🔔 **Notifications** - Priority-ranked unread messages with bounded rendering and expiry cleanup
- 🖼️ **Images & text** - Send any image or a text message
- 🧱 **Layouts** - Compose a screen from blocks (header, text, list, ...) as JSON
- 🤖 **MCP** - Claude (claude.ai, the apps, Claude Code) controls the display
- 📰 **AI Digest** - News headlines Claude writes with web search, on a schedule

## Quick Start

### Linux/macOS
```bash
cd server
./run.sh
```

### Windows
```cmd
cd server
run.bat
```

Both scripts create a virtualenv in `server/.venv` on first run and install
`requirements.txt` into it.

### Docker (e.g. on the NAS)
```bash
cd server
cp .env.example .env   # set ESP32_IP
docker compose up -d --build
```

Full step-by-step guide with checks: [../DEPLOY.md](../DEPLOY.md).

Variables (in `.env` or the environment):

| Variable | Default | Description |
|----------|---------|-------------|
| `ESP32_IP` | `192.168.1.231` | Display address (can also be changed in the UI) |
| `TZ` | `Europe/Vilnius` | Timezone for the clock and timestamps |
| `DOCKER_NETWORK_MODE` | obsolete | Remove this old setting; use the explicit host override described in `DEPLOY.md` |
| `MCP_TOKEN` | (empty) | Bearer token for `/mcp/`; without it MCP is off unless explicitly public |
| `MCP_PUBLIC` | `false` | Only `true` enables unauthenticated MCP; ignores bearer authentication |
| `MCP_ALLOWED_HOSTS` | Localhost, loopback and Docker service names | Comma-separated Host allowlist; add the exact public hostname and any required port |
| `MCP_ALLOWED_ORIGINS` | Local HTTP origins on port 8000 | Comma-separated browser Origin allowlist; missing Origin is allowed, empty/duplicate Origin is rejected |
| `MCP_MIN_PUSH_SECONDS` | `10` | Minimum MCP refresh interval (cannot be set below 10); cleanup respects it too |
| `CLOUDFLARE_TUNNEL_TOKEN` | (empty) | For the optional `cloudflared` service (`--profile tunnel`) |

Settings are stored in `server/data/scene_config.json`. To keep an existing
local config, copy it there before the first start:
`mkdir -p data && cp scene_config.json data/`.

## Access

Open browser: **http://localhost:8000** (interactive API docs at `/docs`)

## Configuration

Scene settings (API keys, city, ...) are edited in the web dashboard and saved
to `scene_config.json`. That file contains secrets, so it is gitignored. Set
`SCENE_CONFIG=/path/to/file.json` to store it elsewhere. Native startup loads
`.env` next to `app.py` before reading settings; process environment values,
including empty ones, take precedence.

Compose forwards only supported variables, including MCP mode and both allowlists;
it does not copy the whole `.env` into containers. Default server/tunnel networking
is the common project network, where `epaper-server:8000` is reachable by service
name. See `DEPLOY.md` for migration from `DOCKER_NETWORK_MODE` and the separate
Linux host-network override. Keep runtime data in a private directory; use a
restrictive native service umask such as `0077` (not a change made by the app).

MCP fails closed by default. Keep a generated bearer token and explicit Host/Origin
allowlists; use reserved examples such as `epaper.example` when sharing config.
`MCP_PUBLIC=true` is an explicit risk: anyone who can reach `/mcp/` can use its
ordinary display and state-changing tools, even without a token. Public MCP
cannot run the paid digest or enable its paid schedule. Its push limits still
apply. The unauthenticated REST API and dashboard belong on a trusted LAN;
tunnel requests may only reach `/mcp/`, not the rest of the server.

## API Endpoints

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/` | GET | Web dashboard |
| `/api/device/status` | GET | Check ESP32 connection |
| `/api/device/config` | GET/POST | Get/set ESP32 target; real changes retire old frame/hold ownership |
| `/api/scenes` | GET | All scenes, rotation status (next scene, seconds to it) and what the display shows |
| `/api/scenes/{id}` | GET/PATCH | Get/update scene config (`enabled`, `in_rotation`, `settings`, ...) |
| `/api/scenes/{id}/show` | POST | Render and display a scene |
| `/api/scenes/{id}/preview` | GET | Scene preview as PNG, not sent to the display (`?cached=true` reuses the last data instead of calling the APIs) |
| `/api/rotation` | GET | Rotation status |
| `/api/rotation/start` `/stop` `/next` `/prev` | POST | Control rotation |
| `/api/rotation/interval?interval=60` | POST | Rotation interval in seconds |
| `/api/rotation/order` | PUT | Rotation order, JSON list of scene IDs |
| `/api/rotation/resume` | POST | End a hold and continue rotating |
| `/api/notifications` | GET/POST/DELETE | List/add/clear notifications (POST takes `expires_in_minutes` and `show_now`) |
| `/api/notifications/{id}/read` | POST | Mark notification as read |
| `/api/display/text` | POST | Send text message (form fields `title`, `text`) |
| `/api/display/image` | POST | Upload image (form field `file`) |
| `/api/display/clear` | POST | Clear display (`?white=false` for black) |
| `/api/display/refresh` | POST | Re-render and send the current scene |
| `/api/display/layout` | POST | Show a layout, JSON `{"blocks": [...], "hold_minutes": 10}` |
| `/api/layout/preview` | POST | Layout as PNG without sending it; warnings in the `X-Layout-Warnings` header |
| `/api/digest/run` | POST | Write a new AI Digest now (Claude API, costs a little) |
| `/api/last-image` | GET | Last image sent to the display, as PNG |
| `/mcp/` | MCP | MCP endpoint (Streamable HTTP), `Authorization: Bearer $MCP_TOKEN` |

Anything sent manually stays on the display for a full rotation interval, or
for `hold_minutes` where an endpoint takes it.

### Notification and rotation policy

- Display candidates are unread, unexpired notices, ranked **high → normal → low**,
  newest first within priority, then highest stable ID for ties. Ranking precedes
  the configured limit. API/MCP history keeps insertion order and includes read
  entries until expiry or clear; IDs keep increasing across clear/restart.
- The 250×122 frame has at most two complete rows, pixel-fitted titles/bodies,
  separate timestamps and an overflow count covering all eligible unread items.
  Cached previews re-read local notification state, so read/clear/add/expiry are
  reflected without a device refresh.
- Normal/low notices do not freeze other scenes. High notices preempt automatic
  selection only when Notifications is enabled **and included in the order**.
  All automatic notices, including high, wait behind manual image holds.
  Explicit `show_now` or show-scene requests remain manual overrides.
  A pinned Notifications scene is no exception: expiry/read/clear cleanup waits
  for its hold deadline or explicit resume, even with rotation stopped.
- Adding a notice with rotation stopped stores it only. A separate cancellable
  watcher cleans up a notification frame that was actually delivered when a
  visible notice expires, is read or is cleared—even with rotation stopped and
  without a foreground GET. It may show another eligible local notice or a
  neutral white frame, never fetch a different scene in the background. It does
  not own preview-only frames or a superseding manual image.
- Cleanup is coalesced behind the minimum refresh interval, cross-throttled with
  MCP attempts, and ownership/content eligibility is checked again inside the
  device send lock. A failed cleanup gets one best-effort attempt per owned
  frame, with no automatic retry storm; last-sent evidence remains unchanged.
  Offline or powered-down e-paper cannot be erased remotely. Cleanup ownership
  is in memory: a server restart does not claim an unknown pre-existing frame.
- Stop, manual sends and scene/order changes invalidate queued automatic work.
  A saved order is a deliberate subset (including `[]`); new/omitted scenes are
  not silently added after restart. An absent order key uses the default order.
  Enabling a scene alone does not insert it into an explicitly restricted order.
  Dashboard rows and settings expose **Enabled** and **Included** separately;
  reordering submits only included IDs. REST `in_rotation` edits membership
  explicitly without changing enabled state. MCP `set_scene_enabled` is an
  explicit combined action: true enables/includes only that scene; false
  disables/excludes it. Public MCP still cannot enable/include paid Digest.
- Changing the display IP/port waits for an in-flight transfer, retires old
  frame evidence/hold/cleanup ownership and invalidates queued old-target work.
  It does not erase the old panel or claim any frame on the new target. An
  unchanged target preserves its frame and hold; MCP refresh limits are not reset.

## Examples

### Send text via curl
```bash
curl -X POST http://localhost:8000/api/display/text \
  -F "title=Alert" \
  -F "text=Server CPU at 95%!"
```

### Push a notification
```bash
curl -X POST http://localhost:8000/api/notifications \
  -H "Content-Type: application/json" \
  -d '{"title": "Backup", "message": "TrueNAS backup finished", "priority": "high"}'
```

### Show a scene
```bash
curl -X POST http://localhost:8000/api/scenes/weather/show
```

### Show a layout for 10 minutes
```bash
curl -X POST http://localhost:8000/api/display/layout \
  -H "Content-Type: application/json" \
  -d '{"hold_minutes": 10, "blocks": [
        {"type": "header", "text": "Backup", "right": "03:12"},
        {"type": "big_number", "value": "1.2 TB", "label": "copied to the offsite box"},
        {"type": "progress", "value": 1, "label": "Done"}]}'
```

Block types: `header` (`text`, `right`), `text` (`text`, `size` s/m/l, `bold`,
`align`), `big_number` (`value`, `label`), `list` (`items`), `kv` (`rows` of
`key`/`value`), `progress` (`value` 0-1, `label`), `divider`, `spacer`
(`height`). The response lists anything that didn't fit in `warnings`.

### Python example
```python
import httpx

# Configure ESP32 IP
httpx.post("http://localhost:8000/api/device/config",
           json={"ip": "192.168.1.100"})

# Send text
httpx.post("http://localhost:8000/api/display/text",
           data={"title": "Hello", "text": "World!"})
```

## MCP (Claude)

With `MCP_TOKEN` set, `/mcp/` is an MCP server (`mcp_server.py`). Tools:

| Tool | What it does |
|------|--------------|
| `get_status`, `get_display_image` | Device, rotation, unread notifications; a picture of the current frame |
| `list_scenes`, `preview_scene`, `show_scene` | Scenes (API keys hidden), previews, show one |
| `show_message`, `preview_layout`, `show_layout`, `show_image` | Notes, custom layouts, pictures from public https URLs |
| `notify`, `list_notifications`, `mark_notification_read`, `clear_notifications` | Notifications |
| `control_rotation`, `set_scene_enabled` | Start/stop/next/prev/resume, interval, scenes in the rotation |
| `set_agent_scene`, `clear_agent_scene`, `refresh_digest` | Agent Board and AI Digest scenes |

Tools that change the display return a picture of the result and warnings
about cut-off text. Display updates over MCP are limited to one per
`MCP_MIN_PUSH_SECONDS`.

Connecting Claude Code and claude.ai (through a Cloudflare Tunnel) is
described in [../DEPLOY.md](../DEPLOY.md), section 4.

## Tests

With dependencies from `requirements.txt` already available, run from `server/`:

```bash
python -B -m unittest discover -s tests -v
```

Run tests in a clean source copy with no `.env`, runtime JSON or API keys, and
`ESP32_IP=127.0.0.1`. Fixtures use disposable local state, controlled clocks,
transport barriers and isolated loopback servers—not a real display or paid
providers. The suite covers MCP authentication/public limits, native environment
loading, dashboard/SDK smoke, frame round trips and notification/rotation races.

With Compose already installed, its independent config-only check is
`PYTHONPATH=. python -B tests/check_compose.py -v`. It uses a cleared environment,
`--env-file /dev/null`, reserved examples and `config --format json`; it never
starts/builds containers. Core Python test discovery does not require Docker.
The shipped dashboard's membership behavior can be checked with installed Node
using `node --test tests/test_dashboard.js` from `server/`; this executes its
actual functions with a small DOM/API fixture and needs no package installs.

## Adding a Scene

Subclass `Scene` in `scenes/` and implement `fetch_data()` (async, get the
data) and `render()` (draw a 250x122 image with the `generator` helpers), then
add it to `scenes/__init__.py` and `SceneManager._init_scenes()`. For
text-heavy scenes, `layout.render_layout()` does the wrapping and fitting.

## Architecture

```
┌─────────────────┐     HTTP      ┌──────────────┐
│  Python Server  │ ───────────── │    ESP32     │
│  (FastAPI)      │               │  (E-Paper)   │
└────────┬────────┘               └──────────────┘
         │
         │ Port 8000
         │
┌────────┴────────┐
│    Browser      │
│  (Web Dashboard)│
└─────────────────┘
```

Fonts: IBM Plex Sans/Mono, bundled in `fonts/` (SIL Open Font License,
`fonts/IBMPlex-OFL.txt`).
