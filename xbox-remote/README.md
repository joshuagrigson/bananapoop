# Saint Link: open source Xbox Remote Play

Saint Link does for Xbox what chiaki-ng does for PlayStation. It is an open source Remote Play client that streams your own console to a Windows PC, so a person or an agent can play.

It was built so Saint (Claude playing GTA VI on MARK-1) can get onto the Xbox without the stock app's **"We found your console but can't connect"** error.

## Why the stock app fails, and what this does differently

The Windows Xbox app reaches the console through **Teredo**, an IPv6 tunnel. If Teredo is off on the PC, or the console can't get a Teredo address, the session is set up but the stream never connects.

During session setup, the console sends one network candidate, a Teredo IPv6 address. Saint Link turns it into plain IPv4 routes and tries them in this order:

1. **The console's LAN address** (for example `192.168.x.x:9002`, plus the port carried in the Teredo address). This needs no router, no NAT and no Teredo.
2. **The public IPv4 and port carried inside the Teredo address.** This is Greenlight's trick, and it covers playing away from home.
3. The console's own candidate, unchanged.

It also:

- **wakes the console** from standby through Xbox Live, so there's no walking to the TV;
- **sends controller input straight down the stream**: no virtual pad driver, no window focus, and it keeps working when the window is in the background;
- **reconnects by itself** when the stream drops (it notices within a second when the console closes the channel);
- serves a **local HTTP API** for an agent: status, stats, button presses, sticks and frame grabs.

The streaming protocol code comes from [unknownskl/xbox-xcloud-player](https://github.com/unknownskl/xbox-xcloud-player), the engine behind [Greenlight](https://github.com/unknownskl/greenlight) (MIT, © Jim Kroon). Our changes are listed under "Changes to the player" below.

## Setup on Windows (one time)

You need Node 20 or later and Microsoft Edge (already on Windows). Plain Chromium can't decode the Xbox's H.264 video.

On the Xbox, open **Settings > Devices & connections > Remote features** and turn on Remote features. For waking from standby, set **Settings > General > Power options** to **Sleep**.

Then on the PC:

```
cd xbox-remote
npm install
npm run build
npm run auth        # shows a code: open the link on any device and enter it
```

`npm run auth` lists the consoles on the account. Copy `saint.config.example.json` to `saint.config.json` and fill in:

- `consoleName`: as listed, for example "Living room Xbox"
- `lanAddress`: the console's IP, from Xbox **Settings > General > Network settings > Advanced settings**. A DHCP reservation on the router keeps it from changing.

## Run

```
start-saint-link.cmd          (or: npm start)
```

An Edge window opens and connects on its own, waking the console first if needed.

## Control API (127.0.0.1:8790)

| Call | What it does |
|---|---|
| `GET /saint/status` | state (`finding`, `waking`, `provisioning`, `connecting`, `streaming`, `reconnecting`, `failed`, `stopped`), last error, ICE diagnostics, video size |
| `GET /saint/stats` | fps, frames decoded or dropped, packet loss, jitter, codec, and the network route actually used |
| `POST /saint/connect` / `POST /saint/disconnect` | start or stop |
| `POST /saint/press {"button":"A","ms":80}` | tap a button |
| `POST /saint/set {"name":"RightTrigger","value":1}` | hold a button, trigger (0..1) or axis (-1..1) until set back to 0 |
| `POST /saint/stick {"side":"left","x":0,"y":-1}` | hold a stick |
| `POST /saint/release` | let go of everything |
| `GET /saint/frame` | JPEG of the current video frame |
| `GET /saint/grab?w=960&q=0.8` | fast JPEG of the current frame, scaled to `w` px wide (about 5 ms). Headers: `X-Frame-Time`, `X-Video-Time`, `X-Source-Size` |
| `GET /saint/audio?since=<seq>` | game audio meter: every 50 ms, rms, peak and 32 log bands (60 Hz to 12 kHz, dBFS). Used by Saint Sense to hear gunfire, explosions and sirens |

Inputs are `A B X Y DPadUp DPadDown DPadLeft DPadRight LeftShoulder RightShoulder LeftThumb RightThumb LeftTrigger RightTrigger Menu View Nexus LeftThumbXAxis LeftThumbYAxis RightThumbXAxis RightThumbYAxis`.

From Python (stdlib only): `clients/saint_link.py`. `python saint_link.py check` exits 0 when streaming, 1 when not, and 3 when Saint Link isn't running. `python saint_link.py go` connects and waits.

## Tests

```
npm test                              # unit tests, including the LAN/Teredo candidate builder
node tests/e2e/fake-console.js        # full flow against a stand-in console (needs a Chromium; set SAINT_BROWSER_PATH)
SAINT_SENSE=1 node tests/e2e/fake-console.js   # same, plus Saint Sense reading a drawn GTA-style HUD through the stream
```

Saint Sense, the perception agents that turn the stream into game state for Saint, lives in [`sense/`](sense/README.md).

The end-to-end test runs a second browser as the "Xbox". It answers the WebRTC offer, streams test video, acks the handshake and decodes controller packets. The stand-in API offers only an **unreachable** Teredo candidate, so the stream can only come up over Saint Link's LAN route. It checks:

- wake from standby
- connect with no clicks
- the LAN route actually being used
- video playing and frame grab
- A press and release, plus stick hold and release, as received by the console
- auto-reconnect after the console drops
- input working after the reconnect
- a clean disconnect

## Changes to the player (vs upstream xbox-xcloud-player)

- `lib/candidates.ts` and `lib/ice.ts`: LAN-first candidate list, with diagnostics of what was offered and what was applied.
- `channel/input/queue.ts`: controller frames went out only when a video frame was drawn, so a hidden or stalled window froze the pad, and a final release frame could sit in the queue. Pad input now flushes on its own clock.
- `player.ts`: wraps a bare video track when the answer carries no stream id, which otherwise left a black screen.
- `apiclient.ts`: network errors and HTTP 4xx/5xx now reject instead of hanging.
- `saint/senses.ts`: fast frame grab and a game audio meter for Saint Sense.
- `bin/saint.ts`: exits cleanly on SIGTERM/SIGINT (Playwright swallowed them, so a killed Saint Link kept its port) and says so when the port is taken instead of hanging.
- `saint/app.ts`: the pad is attached only after the console handshake. The handshake's authorization step unregisters pad 0, which silently dropped every input sent before it.

## Not yet proven

Everything above has been tested against the stand-in console only. The first run against the real Living room Xbox will show whether the console answers on its LAN address. `GET /saint/status` → `ice.offered` shows exactly what the console sent, and `GET /saint/stats` → `route` shows which path won.
