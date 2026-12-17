# Saint Reflex: fast reactions on top of Saint Sense

Saint Reflex is the action side of Saint. It reads what Saint Sense sees and works the controller through Saint Link, many times a second, without waiting for Claude. Claude still decides what Saint is trying to do (follow the route, fight or not, drive or walk). The reflexes do the moment-to-moment work: steering, braking, ducking, aiming, answering prompts and letting go when the game isn't playable.

## How it fits together

```
 Xbox ──WebRTC──▶ Saint Link :8790 ──frames/audio──▶ Saint Sense agents ──▶ World (state + events)
   ▲                    ▲                                                        │
   │                    │ POST /saint/input (only what changed, one call)        │ event arrives → step now
   │                    │                                                        ▼          (else every 1/30 s)
   └── controller ──────┴──────────── pad ◀── arbiter ◀── 10 reflexes, each claims pad channels with a priority
                                                 ▲
                                                 │ /reflex/goal, /reflex/do, /reflex/arm   (127.0.0.1:8793)
                                              Claude (slow brain: goals, plans, overrides)
```

| From | To | What travels | How often |
|---|---|---|---|
| Saint Sense World | reflex engine | new events and the state summary | the moment an event lands, else 30 times a second |
| each reflex | arbiter | claims: "left stick to (0.6, 0), priority 20, steer +21° to gps" | every step |
| arbiter | pad | the whole pad as it should be now; each input goes to its highest claim | every step |
| pad | Saint Link | only the inputs that changed, in one `POST /saint/input` on a kept-alive connection | when something changes |
| Claude | engine | goals, direct holds and presses, arm and pause | whenever Claude decides |

A decision takes about 0.1 ms. Nothing queues: if Saint Link is slow, newer pad states overwrite older ones.

## The reflexes

Higher priority wins each pad input. A "hands off" claim (`*`) blanks everything below it.

| Priority | Reflex | Fires on | Does |
|---|---|---|---|
| 100 | stream_guard | frozen stream, no frames for 0.5 s, link not streaming, Saint Sense silent | lets go of the whole pad. After 8 s, asks Saint Link to reconnect (only when armed, at most every 45 s) |
| 100 | scene_guard | cutscene, loading, black screen, death screen | lets go of the whole pad. After a death, waits 1 s of play before moving again, and marks Saint as on foot |
| 90 | override | Claude's `/reflex/do` | holds or presses exactly what Claude asked, through the same arbiter |
| 80 | flinch | `damage`, `hurt_flash` | on foot: tap cover and step away from the nearest enemy for 0.6 s. Driving: floor it for 1.5 s |
| 80 | collision_brake | `looming` while driving | off the gas and brake for 0.35 s |
| 60 | low_health | low health | on foot: stop fighting, sprint away from enemies. Driving: keep moving |
| 60 | wanted_evade | wanted level | driving: flat out, swerve from police nearly dead ahead (the route keeps the wheel otherwise). On foot: sprint away from police |
| 50 | combat | enemy blips or people on screen, gunfire | on foot: aim, turn the camera to the nearest target, fire in short bursts when on target and allowed |
| 40 | prompt | `prompt` / `help` text | presses the button for prompts on the allow list in `controls/gta6.json` (enter vehicle, pick up, talk, open, retry). Never under fire, never Home, Menu or View |
| 20 | navigate | always | follows the GPS route on the minimap (the compass waypoint when the minimap has none). Driving: steering and throttle. On foot: walk toward it and keep the camera on it |

## What Claude controls

`POST /reflex/goal` with any of:

| Goal | Default | Meaning |
|---|---|---|
| `follow_route` | true | navigate steers along the route |
| `combat` | `defend` | `never`, `defend` (fire only within 4 s of being hit) or `auto` (fire on sight) |
| `evade` | true | run from the police when wanted |
| `auto_prompts` | true | answer allow-listed prompts |
| `allow_exit` | false | may press "exit vehicle" prompts |
| `allow_reconnect` | true | stream_guard may ask Saint Link to reconnect |
| `speed` | 1.0 | throttle or walking scale, 0 to 1 |
| `paused` | false | hands off everything except `/reflex/do` |
| `vehicle` | false | tell the reflexes Saint is driving (also set when a "enter the vehicle" prompt is answered, and cleared on death) |

Other calls:

| Call | Returns |
|---|---|
| `GET /reflex/state` | armed or dry run, goal, which reflex owns each pad input and why, reaction times per event type, decision time |
| `GET /reflex/log?since=N` | every change of who owns an input, goal changes, reconnects |
| `POST /reflex/arm {"on": true}` | start sending to the console. `false` lets go of everything and goes back to dry run |
| `POST /reflex/pause {"on": true}` | hands off |
| `POST /reflex/do {"press": "A"}` | tap a button |
| `POST /reflex/do {"hold": {"move": [0, -1], "throttle": 1}, "secs": 1.5}` | hold channels for a while. Channels: `move`, `look`, the names in `controls/gta6.json` (`throttle`, `brake`, `aim`, `fire`, `sprint`, `cover`, ...), or Saint Link input names |
| `POST /reflex/do {"release": true}` | drop Claude's holds |

## Running it on MARK-1

Fastest (reflexes inside Saint Sense, no HTTP hop). Saint Link is on port 8791 on MARK-1:

```
cd xbox-remote\sense
python -m saint_sense run --source saintlink:http://127.0.0.1:8791 --reflex
```

That is a dry run: every decision is made and shown at `/reflex/state` and with `python -m saint_reflex watch`, but nothing is sent. Add `--arm` (or `POST /reflex/arm`) to send to the console.

As a separate process next to an already running Saint Sense:

```
python -m saint_reflex run --sense http://127.0.0.1:8792 --link http://127.0.0.1:8791
```

The closed-loop simulator (no console, no Saint Link):

```
python -m saint_reflex sim
```

## Measured (fake console and simulated frames only)

| Check | Result |
|---|---|
| Decision time per step | 0.05 to 0.15 ms median |
| Frame showing a hit (red flash) to cover input arriving at Saint Link, live threads, in process | about 95 ms |
| Same, with the reflexes as a separate process over HTTP | about 100 ms |
| Death screen frame to the whole pad let go | about 60 ms |
| Through Saint Link and the stand-in console over WebRTC: health bar drops on the console to RB arriving back at it | about 1.1 s. Most of it is Saint Sense's health-bar smoothing; the reflex itself acted 90 ms after the frame that showed the damage |
| Simulator: mean distance from the route while driving a road that bends up to 45°/s | 13° (without reflexes the car drifts to 53° and stops) |
| Simulator: turns to face an enemy at 67° | 11° off within 1.4 s |

## Not yet proven

- **Nothing here has touched the real console.** All of it ran against the fake console and synthetic frames. The real Saint Link is also still showing a black screen, so the senses can't see the real game through it yet.
- **Button bindings are pre-release guesses.** `controls/gta6.json` uses the published GTA VI Xbox layout (LT aim, RT fire or accelerate, LT brake, RB handbrake, Y vehicle, click left stick to sprint). The cover button (RB) is a guess. Check each one in the game and move it from `unverified` to `verified`.
- **Driving or on foot** is known only from goals, answered prompts and deaths. Saint Sense does not detect it yet.
- **Police and enemy blips** are both read as `enemy`, because the real blip colours are unmeasured.
- **Steering gains** are tuned on the simulator's toy car, not GTA VI's handling.
