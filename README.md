# Free WR3D room relay on Render

This repository contains only the relay written for the multiplayer test. It
does not contain Wrestling Revolution 3D, its APK/assets, or any signing keys.
The relay transports control and native state packets; each phone renders its
own game. It requires the matching v0.4 Android test build for WebSockets.

## Zero-cost deployment

Use a free Render workspace with **no payment method**. Create one Web Service
from this repository and select **Free** compute. Do not add a database, disk,
paid workspace or other paid resource. `render.yaml` records the intended free
configuration and Singapore region.

- Runtime: Python 3.12.11
- Build command: `pip install -r requirements.txt`
- Start command: `python websocket_relay.py --host 0.0.0.0 --behind-render-proxy`
- Health-check path: `/health`
- No secrets or environment variables are required beyond the recorded Python
  version. Render supplies `PORT` and `RENDER=true`.

After deployment, verify `https://YOUR-SERVICE.onrender.com/health` returns
success. Enter `wss://YOUR-SERVICE.onrender.com/play` in the game's Server field
on both phones. The host creates a room, the guest joins its eight-character
code, then each chooses a different wrestler before the host starts.

Render supplies the public TLS certificate. Do not configure the game to bypass
TLS verification or use unencrypted WebSockets on the internet.

## Limits

Free service can sleep after 15 idle minutes. The first connection can take
about a minute to wake; the client permits up to 90 seconds before timing out.
During a match the normal ten-second disconnect check still applies.

Free instance hours and monthly bandwidth/build allowances are limited. With no
payment method, Render suspends service/builds at their limits instead of billing
extra usage. Never add a payment method to this deployment without a new budget
decision. Render can restart free instances; a restart ends in-memory rooms.

This configuration allows four rooms, 24 total connections, six members per room
and 12 connections per observed source IP. Managed proxies may share a source
address; those connections can share the per-IP limit. Binary frames, input
ownership, readiness, exclusive selection, rate limits and bounded state queues
are enforced by the original relay.

No automatic keep-awake service is included. This is a hobby/test deployment,
not a promise of unlimited free play time, continuous availability, production
rollback or latency equal to commercial sports games.

## Local test

```sh
python -m pip install -r requirements.txt
python websocket_relay.py --host 127.0.0.1 --port 31761
```

Android emulators on the same Mac can use `ws://10.0.2.2:31761/play`. This local
address does not work for a friend on another network. Production diagnostics
are off; do not add `--diagnostics` to the Render start command.

Sources (checked 14 September 2026):
- https://render.com/docs/free
- https://render.com/docs/websocket
