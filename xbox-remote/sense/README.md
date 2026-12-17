# Saint Sense: realtime perception for Saint

Saint Sense watches the game video and audio and turns them into game state that Saint can read in one call: health, wanted level, where the route goes, enemy blips, on-screen prompts, deaths, loading screens, gunfire, sirens and stream health. Small agents each watch one thing at their own rate. They write to a shared board (the World). Saint reads the board over HTTP on `127.0.0.1:8792`, or waits on it for the events it cares about.

It reads frames from Saint Link (`/saint/grab`, `/saint/audio`), from the screen (the stock Xbox app), from files, or from a built-in synthetic game.

## How it fits together

```
 Xbox ──WebRTC──▶ Saint Link :8790 ──/saint/grab (JPEG, ~5 ms)──▶ frame thread (newest frame only)
                         │                                              │
                         └──/saint/audio (meter, 50 ms)──┐              ▼
                                                         │   ┌──────────────────────────────┐
                                                         │   │ agents, one thread each:     │
                                                         └──▶│ stream 4 Hz   scene 10 Hz    │
                                                             │ vitals 10 Hz  wanted 6 Hz    │
                                                             │ minimap 8 Hz  compass 8 Hz   │
                                                             │ motion 10 Hz  text 4 Hz      │
                                                             │ audio 5 Hz    objects (opt.) │
                                                             └──────────────┬───────────────┘
                                                                readings + events
                                                                            ▼
                                                             ┌──────────────────────────────┐
                                                             │ World: latest readings,      │
                                                             │ event log (priority 0-3),    │
                                                             │ fusion rules, threat score   │
                                                             └──────────────┬───────────────┘
                                                            HTTP :8792 (state / wait / events)
                                                                            ▼
                                                                   Saint (decides, presses)
```

| From | To | What travels | How often |
|---|---|---|---|
| Xbox | Saint Link | game video and audio over WebRTC | live |
| Saint Link | frame thread | JPEG of the newest frame, 960 px wide | up to 15 fps |
| Saint Link | audio agent | loudness and 32 frequency bands | every 50 ms |
| frame thread | each agent | the newest frame; an agent that falls behind skips frames, never queues them | each agent's own rate |
| agents | World | a reading (what it sees now) and events (what just changed) | each agent's rate |
| World | Saint | `/sense/state` summary, `/sense/wait` for events, `/sense/events` log | when Saint asks |

Every agent runs on its own thread. A crash in one is caught and reported in `/sense/agents`. It never stops the others.

## The agents

| Agent | Watches | Tells Saint |
|---|---|---|
| stream | Saint Link stats, frame age, identical frames | `stream_frozen`, `no_frames`, link state, fps, round trip |
| scene | brightness, letterbox bars, colour | mode: gameplay, black, cutscene, greyscale (death), flash. `loading` after 1.5 s of black |
| vitals | health bar, armour bar, red edges of the screen | health 0..1, `damage`, `healed`, `low_health`, `hurt_flash` |
| wanted | star row | wanted level, police searching (flashing stars), `wanted_up/down/cleared` |
| minimap | minimap | HUD up or hidden, route bearing and clock direction, upcoming turn, distance off the route, blips with bearing and distance, `enemies_near` |
| compass | top-centre heading strip (GTA VI) | waypoint and mission blip offset from dead ahead (-1..1), so Saint can steer until the offset is about 0 |
| motion | optical flow | turning left or right, activity, camera shake, `looming` (something rushing at the camera) |
| text | help box, subtitles, centre titles, money | `prompt` (with buttons), `subtitle`, `death`, `busted`, `mission_passed`, `mission_failed` |
| audio | game audio meter | `gunfire`, `explosion`, `siren` |
| objects | optional YOLOv8 ONNX model | people and vehicles with bearing, `person_close` |

The World also fuses agents. For example, greyscale plus a centre title means death, and the health bar reappearing during a cutscene is not damage. It keeps a 0..1 threat score with reasons.

Event priorities: 0 info, 1 notable, 2 act, 3 critical.

## API (127.0.0.1:8792)

| Call | Returns |
|---|---|
| `GET /sense/state` | the compact summary Saint reads every decision: mode, hud, health, wanted, route, compass, enemies, text, motion, audio, stream, threat, the last 8 events and how old each reading is |
| `GET /sense/full` | every agent's full latest reading |
| `GET /sense/events?since=<seq>&min=<0-3>&types=a,b` | events after `seq` |
| `GET /sense/wait?since=-1&min=2&types=damage,death&timeout=5` | blocks until a matching event arrives (`since=-1` means from now) |
| `GET /sense/agents` | each agent's rate, cost in ms and age |
| `GET /sense/frame` | the frame the agents last saw |
| `GET /sense/health` | ok |

## Setup on MARK-1

```
cd xbox-remote\sense
pip install -r requirements.txt
pip install winsdk                      # Windows built-in OCR for prompts and subtitles (optional)
python -m saint_sense run --source saintlink
```

With the stock Xbox app instead of Saint Link, read the screen (left, top, width, height of the game picture):

```
pip install mss
python -m saint_sense run --source screen:0,0,1920,1080
```

Useful flags: `--alerts alerts\` saves a JPEG for every act-now or critical event, `--crops crops\` saves text crops, `--yolo yolov8n.onnx` adds the objects agent, `--only vitals,minimap` runs some agents only.

Other commands:

- `python -m saint_sense overlay frame.jpg`: draws the HUD boxes and the readings on a frame. Use it to calibrate.
- `python -m saint_sense bench`: shows the cost per agent.
- `python -m saint_sense demo`: plays a 30 s synthetic game with all the events.
- `python -m saint_sense replay <video or folder>`: runs the agents over a recording and prints events.

## HUD profiles

- `profiles/gta6.json` is the real GTA VI HUD and the default for real video. It was measured on a real frame from MARK-1 (alerts/154527.jpg). Its `measured` and `unmeasured` lists say which parts are known.
- `profiles/synthetic.json` is the layout the synthetic renderer and tests draw. The demo, bench, render and `synth` source use it automatically.

What has been measured on the real HUD so far:

- minimap box, and the player arrow at (0.5, 0.78) inside it
- teal GPS route (OpenCV hue 75 to 100)
- pink health bar at the top left, beside the heart: track x 0.033 to 0.116, in segments. The lit part is pink and the lost part dim pink; it hides while health is steady.
- subtitles at the bottom centre ("Name: line"), read correctly by OCR on live frames
- context prompts at the bottom right, one action per line with a round button glyph ("ENABLE AUTO DRIVE (B)"). They come out as `prompt` events with `actions: [{action, button}]`; the round glyph often reads as `?`
- compass strip at the top centre, with teal waypoint and pink mission blips
- Saint Link's grabs on MARK-1 arrive pillarboxed (1264x676 with black side bars). Frames are trimmed back to the 16:9 picture before any agent looks at them.

Switched off until measured (`off` in gta6.json): wanted, center, money, weapon. On live frames the guessed wanted box read bright sky as stars. Money shows on the pause map, not in the gameplay HUD. The red "low health" bar colour is removed, because it read dark scenery as an empty bar. That was the cause of the false `low_health` seen live. These regions are still drawn by `overlay`, so they can be placed; take a name out of `off` once its box is right.

## First real run: calibration

1. Start Saint Link, then run `python -m saint_sense run --source saintlink --alerts alerts`.
2. Grab frames in different situations: driving with a route, a wanted level, being shot, a help prompt, a cutscene and a death. Use `curl 127.0.0.1:8790/saint/grab -o f.jpg`.
3. Run `python -m saint_sense overlay f.jpg` on each one. Move any box that misses its HUD element in `profiles/gta6.json`, then move it from `unmeasured` to `measured`.
4. Check a real frame stays right: `set SAINT_REAL_FRAME=f.jpg`, then `python -m pytest tests`.

## Not yet proven

These have only been tested on synthetic frames, or through the fake console:

- **Real HUD, unmeasured parts:** wanted stars, armour (no armour bar seen yet), weapon, centre titles (no WASTED screen captured yet), mission-route and blip colours, the empty-health look, and the compass scale (`compass_deg_per_strip`, degrees across the strip, is a guess).
- **Windows OCR:** it has never run on Windows. Tesseract works in tests. Xbox button glyphs inside prompts may read as letters.
- **Audio thresholds:** gunfire, explosion and siren are tuned on synthetic sound, not real GTA VI audio.
- **Objects:** no YOLO model is shipped. The decoder is tested, the model is not.
- **Error screen:** the Xbox app's "can't connect" screen reads as black/loading, not as a stream error, when you use the screen source.

## Acting on it: Saint Reflex

`saint_reflex/` is the action side: reflexes that read this World and work the controller through Saint Link, without waiting for Claude. Run them in the same process with `python -m saint_sense run --source saintlink --reflex` (dry run until `--arm`). See [saint_reflex/README.md](saint_reflex/README.md).

## Tests

```
python -m pytest tests                        # agents, a 30 s scripted scenario, the live server, the real profile, the reflexes
SAINT_SENSE=1 node ../tests/e2e/fake-console.js   # through Saint Link and a fake console over WebRTC
SAINT_SENSE=1 SAINT_REFLEX=1 node ../tests/e2e/fake-console.js   # plus the reflexes driving the fake console's controller
```

The scenario test checks how fast each event arrives against a budget, for example a wanted change in under 0.5 s and death in under 0.6 s. It also checks that nothing is reported that did not happen.
