"""Saint's reflexes: small rules that turn what Saint senses into what the pad does, many times a second.

Every reflex looks at the same picture (the Saint Sense summary plus the events that
just arrived) and says what it wants on each pad channel, with a priority. The engine
gives each channel to the highest priority claim. So a reflex never has to know about
the others: "brake, something is ahead" simply outranks "follow the route" on the
brake channel, and the route keeps the steering.

Layers, highest first:

  100 safety    stream guard, scene guard (cutscene, loading, death): hands off the pad
   90 override  Claude's direct commands (/reflex/do)
   80 reflex    flinch (cover / floor it when hit), collision brake
   60 survive   low health retreat, wanted level evasion
   50 combat    aim at the nearest threat, fire when allowed
   40 prompt    answer on-screen button prompts from an allow list
   20 navigate  follow the GPS route or compass waypoint
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any

SAFETY, OVERRIDE, REFLEX, SURVIVE, COMBAT, PROMPT, NAVIGATE = 100, 90, 80, 60, 50, 40, 20


@dataclass
class Claim:
    channel: str        # 'move' / 'look' (x, y), a semantic control ('throttle', 'aim'...), a pad input name, or '*'
    value: Any
    prio: int
    by: str
    why: str = ''


@dataclass
class Ctx:
    now: float
    s: dict                         # the Saint Sense summary
    goal: dict
    mem: dict                       # facts the reflexes share: vehicle, dead, last hit...
    controls: dict
    armed: bool = False
    requests: list = field(default_factory=list)   # things only the engine can do (reconnect)

    @property
    def driving(self) -> bool:
        return bool(self.mem.get('vehicle'))

    def recent(self, types: set, secs: float) -> bool:
        return any(e['type'] in types and self.now - e.get('_rt', self.now) <= secs for e in self.mem.get('_events', []))


def clamp(v: float, lo: float = -1.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, v))


def wrap180(d: float) -> float:
    return ((d + 180) % 360) - 180


def stick_toward(bearing: float, forward_y: int = -1, mag: float = 1.0) -> tuple:
    """Left stick vector that moves toward a screen bearing (0 = ahead, +90 = right)."""
    r = math.radians(bearing)
    return (round(mag * math.sin(r), 3), round(forward_y * mag * math.cos(r), 3))


def nearest_enemy(s: dict) -> dict | None:
    blips = [b for b in (s.get('blips') or []) if b.get('kind') == 'enemy']
    return min(blips, key=lambda b: b.get('dist', 9)) if blips else None


def trusted_low(s: dict) -> bool:
    """Low health only from a real reading: HUD up, a health value, and not an implausible 0 while playing."""
    h = s.get('health')
    return bool(s.get('low_health')) and s.get('hud') is not False and h is not None and h > 0.02 and s.get('mode', 'gameplay') == 'gameplay'


class Reflex:
    name = 'reflex'
    prio = NAVIGATE

    def __init__(self):
        self.timed: list[tuple[float, Claim]] = []   # (until, claim)
        self.fired = 0

    def hold(self, ctx: Ctx, channel: str, value, secs: float, why: str = '', prio: int | None = None):
        self.timed.append((ctx.now + secs, Claim(channel, value, self.prio if prio is None else prio, self.name, why)))

    def tap(self, ctx: Ctx, channel: str, why: str = '', secs: float = 0.1):
        self.fired += 1
        self.hold(ctx, channel, 1.0, secs, why)

    def claim(self, channel: str, value, why: str = '', prio: int | None = None) -> Claim:
        return Claim(channel, value, self.prio if prio is None else prio, self.name, why)

    def on_event(self, e: dict, ctx: Ctx):
        pass

    def continuous(self, ctx: Ctx) -> list[Claim]:
        return []

    def decide(self, ctx: Ctx) -> list[Claim]:
        self.timed = [(u, c) for u, c in self.timed if u > ctx.now]
        return [c for _, c in self.timed] + self.continuous(ctx)

    def cancel(self):
        self.timed = []


# ---- 100 safety -----------------------------------------------------------------------

class StreamGuard(Reflex):
    """No picture, no input: a frozen or dropped stream means the pad lets go, and a long outage asks for a reconnect."""
    name, prio = 'stream_guard', SAFETY

    def __init__(self, frozen_after_s: float = 0.5, reconnect_after_s: float = 8.0, reconnect_every_s: float = 45.0):
        super().__init__()
        self.frozen_after_s, self.reconnect_after_s, self.reconnect_every_s = frozen_after_s, reconnect_after_s, reconnect_every_s
        self.bad_since: float | None = None
        self.last_reconnect = -1e9

    def continuous(self, ctx):
        st = ctx.s.get('stream') or {}
        why = None
        if ctx.mem.get('senses_stale'):
            why = 'senses stale'
        elif st.get('frozen'):
            why = 'stream frozen'
        elif (st.get('frame_age_ms') or 0) > self.frozen_after_s * 1000:
            why = 'no frames for %.1f s' % (st['frame_age_ms'] / 1000)
        elif st.get('link_state') and st['link_state'] != 'streaming':
            why = 'link ' + st['link_state']
        if not why:
            self.bad_since = None
            return []
        self.bad_since = self.bad_since if self.bad_since is not None else ctx.now
        if (ctx.now - self.bad_since >= self.reconnect_after_s and ctx.goal.get('allow_reconnect', True)
                and ctx.now - self.last_reconnect >= self.reconnect_every_s and why != 'senses stale'):
            self.last_reconnect = ctx.now
            ctx.requests.append(('reconnect', why))
        return [self.claim('*', None, why)]


class SceneGuard(Reflex):
    """Cutscenes, loading, the death screen: hands off. After a death, wait for play to settle before moving again."""
    name, prio = 'scene_guard', SAFETY
    HANDS_OFF = {'black', 'cutscene', 'greyscale'}

    def __init__(self, settle_s: float = 1.0):
        super().__init__()
        self.settle_s = settle_s
        self.play_since: float | None = None

    def on_event(self, e, ctx):
        if e['type'] in ('death', 'busted'):
            ctx.mem['dead'] = True
            ctx.mem['deaths'] = ctx.mem.get('deaths', 0) + (e['type'] == 'death')
            ctx.mem['vehicle'] = False          # you respawn on foot
            self.fired += 1
        elif e['type'] in ('mission_failed',):
            self.fired += 1

    def continuous(self, ctx):
        mode = ctx.s.get('mode')
        if ctx.s.get('loading') or mode in self.HANDS_OFF:
            self.play_since = None
            return [self.claim('*', None, 'loading' if ctx.s.get('loading') else mode)]
        if mode == 'gameplay':
            if self.play_since is None:
                self.play_since = ctx.now
            if ctx.mem.get('dead'):
                if ctx.now - self.play_since < self.settle_s:
                    return [self.claim('*', None, 'respawning')]
                ctx.mem['dead'] = False
        return []


# ---- 80 reflex ------------------------------------------------------------------------

class Flinch(Reflex):
    """Hit: on foot, duck into cover and step away from the shooter; in a car, floor it out of the line of fire."""
    name, prio = 'flinch', REFLEX

    def __init__(self, cooldown_s: float = 1.5):
        super().__init__()
        self.cooldown_s = cooldown_s
        self.last = -1e9

    def on_event(self, e, ctx):
        if e['type'] not in ('damage', 'hurt_flash') or ctx.mem.get('dead'):
            return
        if e['type'] == 'damage' and ctx.s.get('hud') is False:
            return          # bar readings with the HUD hidden are scenery, not hits (the red flash still counts)
        ctx.mem['last_hit'] = ctx.now
        if ctx.now - self.last < self.cooldown_s:
            return
        self.last = ctx.now
        if ctx.driving:
            self.hold(ctx, 'throttle', 1.0, 1.5, 'hit while driving: floor it')
            self.hold(ctx, 'brake', 0.0, 1.5, 'hit while driving: floor it')
        else:
            if ctx.controls.get('on_foot', {}).get('cover'):
                self.tap(ctx, 'cover', 'hit: take cover')
            en = nearest_enemy(ctx.s)
            away = wrap180(en['bearing'] + 180) if en else 180.0
            self.hold(ctx, 'move', stick_toward(away, ctx.controls.get('forward_y', -1)), 0.6, 'hit: step away from %s' % ('enemy' if en else 'the hit'))
        self.fired += 1


class CollisionBrake(Reflex):
    """Driving and something is rushing at the windscreen: brake hard for a moment."""
    name, prio = 'collision_brake', REFLEX

    def on_event(self, e, ctx):
        if e['type'] == 'looming' and ctx.driving and not ctx.mem.get('dead'):
            self.hold(ctx, 'throttle', 0.0, 0.35, 'looming: off the gas')
            self.hold(ctx, 'brake', 1.0, 0.35, 'looming: brake')
            self.fired += 1


# ---- 60 survive -----------------------------------------------------------------------

class LowHealth(Reflex):
    """Low health on foot: stop fighting, sprint away from the threat until health comes back."""
    name, prio = 'low_health', SURVIVE

    def __init__(self):
        super().__init__()
        self.sprint_tap = -1e9

    def continuous(self, ctx):
        if not trusted_low(ctx.s) or ctx.mem.get('dead'):
            return []
        if ctx.driving:
            return [self.claim('throttle', 1.0, 'low health: keep moving')]
        en = nearest_enemy(ctx.s)
        away = wrap180(en['bearing'] + 180) if en else 180.0
        out = [self.claim('move', stick_toward(away, ctx.controls.get('forward_y', -1)), 'low health: retreat'),
               self.claim('aim', 0.0, 'low health: no fighting'), self.claim('fire', 0.0, 'low health: no fighting')]
        out += sprint(self, ctx, 'low health: sprint')
        return out


class WantedEvade(Reflex):
    """Wanted: drive flat out and swerve away from police ahead; on foot, sprint away from them."""
    name, prio = 'wanted_evade', SURVIVE

    def __init__(self):
        super().__init__()
        self.sprint_tap = -1e9

    def continuous(self, ctx):
        if not ctx.s.get('wanted') or not ctx.goal.get('evade', True) or ctx.mem.get('dead'):
            return []
        police = [b for b in (ctx.s.get('blips') or []) if b.get('kind') == 'enemy']
        if ctx.driving:
            out = [self.claim('throttle', 1.0, 'wanted %d: flat out' % ctx.s['wanted']), self.claim('brake', 0.0, 'wanted: no braking')]
            # Police nearly dead ahead and close: push the wheel away from them, harder the more head-on.
            # Anything else is left to the route follower, so evading never means losing the route.
            ahead = [b for b in police if abs(b['bearing']) < 25 and b.get('dist', 9) < 0.5]
            if ahead:
                b = min(ahead, key=lambda b: b['dist'])
                push = round((1.0 - abs(b['bearing']) / 25) * 0.8 + 0.2, 2)
                out.append(self.claim('move', (-push if b['bearing'] >= 0 else push, 0.0), 'police ahead at %d°: swerve' % b['bearing']))
            return out
        if ctx.goal.get('combat') == 'auto':
            return []           # Claude asked to fight it out
        if police:
            cx = sum(math.sin(math.radians(b['bearing'])) for b in police)
            cy = sum(math.cos(math.radians(b['bearing'])) for b in police)
            away = wrap180(math.degrees(math.atan2(cx, cy)) + 180)
            out = [self.claim('move', stick_toward(away, ctx.controls.get('forward_y', -1)), 'wanted: run from police')]
        else:
            out = []
        return out + sprint(self, ctx, 'wanted: sprint')


def sprint(r: Reflex, ctx: Ctx, why: str) -> list[Claim]:
    """Sprint is a click of the left stick in GTA VI (unverified): click again every 2 s while it matters."""
    c = ctx.controls.get('on_foot', {})
    if not c.get('sprint'):
        return []
    if c.get('sprint_mode') == 'hold':
        return [r.claim('sprint', 1.0, why)]
    if ctx.now - getattr(r, 'sprint_tap', -1e9) >= 2.0:
        r.sprint_tap = ctx.now
        r.tap(ctx, 'sprint', why, 0.08)
    return []


# ---- 50 combat ------------------------------------------------------------------------

class Combat(Reflex):
    """On foot with enemies about: aim, turn the camera toward the nearest one, and fire when allowed.

    goal.combat: 'never' (hands off), 'defend' (fire only after being hit), 'auto' (fire on sight).
    """
    name, prio = 'combat', COMBAT

    def __init__(self, on_cone_deg: float = 12.0, look_gain: float = 1 / 60):
        super().__init__()
        self.on_cone_deg, self.look_gain = on_cone_deg, look_gain

    def target(self, ctx) -> tuple[float, str] | None:
        ob = (ctx.s.get('objects') or {}).get('people') or []
        if ob:
            p = min(ob, key=lambda p: abs(p.get('bearing', 0)))
            return p['bearing'], 'person on screen'
        en = nearest_enemy(ctx.s)
        if en:
            return en['bearing'], 'enemy blip'
        return None

    def continuous(self, ctx):
        mode = ctx.goal.get('combat', 'defend')
        if mode == 'never' or ctx.driving or ctx.mem.get('dead'):
            return []
        tgt = self.target(ctx)
        shooting = ctx.recent({'gunfire'}, 3.0)
        if tgt is None and not shooting:
            return []
        out = [self.claim('aim', 1.0, 'threat: aim')]
        if tgt is None:
            return out
        b, what = tgt
        if abs(b) > 6:
            out.append(self.claim('look', (round(clamp(b * self.look_gain), 3), 0.0), 'turn to %s at %d°' % (what, b)))
        hit_lately = ctx.now - ctx.mem.get('last_hit', -1e9) < 4.0
        if abs(b) <= self.on_cone_deg and (mode == 'auto' or (mode == 'defend' and hit_lately)):
            if int(ctx.now * 4) % 2 == 0:          # short bursts, 0.25 s on / 0.25 s off
                out.append(self.claim('fire', 1.0, 'on target: fire'))
        return out


# ---- 40 prompt ------------------------------------------------------------------------

class PromptAnswer(Reflex):
    """A help box says 'Press Y to enter the vehicle': press it, if that kind of prompt is on the allow list."""
    name, prio = 'prompt', PROMPT

    def __init__(self, cooldown_s: float = 3.0):
        super().__init__()
        self.cooldown_s = cooldown_s
        self.answered: dict[str, float] = {}
        self.log: list[dict] = []

    def button_for(self, ctx, text: str, glyphs: list) -> tuple[str | None, dict | None]:
        controls = ctx.controls
        gl = controls.get('glyphs', {})
        for rule in controls.get('prompts', []):
            if not re.search(rule['match'], text, re.I):
                continue
            need = rule.get('only_if_goal')
            if need and not ctx.goal.get(need):
                return None, rule
            if rule['button'] == 'glyph':
                for g in glyphs or []:
                    if gl.get(str(g).upper()):
                        return gl[str(g).upper()], rule
                return None, rule
            return rule['button'], rule
        return None, None

    def on_event(self, e, ctx):
        if e['type'] not in ('prompt', 'help') or not e.get('text') or not ctx.goal.get('auto_prompts', True):
            return
        if ctx.mem.get('dead') or (ctx.s.get('threat') or {}).get('level', 0) >= 0.6:
            return
        text = e['text']
        key = text.lower()[:60]
        if ctx.now - self.answered.get(key, -1e9) < self.cooldown_s:
            return
        btn, rule = self.button_for(ctx, text, e.get('buttons') or [])
        if not btn or btn in ctx.controls.get('never', []):
            return
        self.answered[key] = ctx.now
        self.hold(ctx, btn, 1.0, 0.1, 'prompt: %s' % text[:60])
        self.fired += 1
        for k, v in (rule or {}).get('then', {}).items():
            ctx.mem[k] = v
        self.log.append({'t': round(ctx.now, 2), 'text': text, 'button': btn})
        del self.log[:-20]


# ---- 20 navigate ----------------------------------------------------------------------

class Navigate(Reflex):
    """Follow the GPS route on the minimap (or the waypoint on the compass when the minimap shows no route).

    Steering is a plain proportional controller on the route's bearing, with a little
    look-ahead from the bend the route takes further on. It runs every tick, so it is
    the steady "hands on the wheel" under all the other reflexes.
    """
    name, prio = 'navigate', NAVIGATE

    def __init__(self, steer_deg: float = 35.0, lookahead: float = 0.3):
        super().__init__()
        self.steer_deg, self.lookahead = steer_deg, lookahead

    def heading_error(self, ctx) -> tuple[float, str] | None:
        r = ctx.s.get('route') if ctx.s.get('hud') is not False else None
        if r and r.get('bearing') is not None:
            return r['bearing'] + self.lookahead * (r.get('turn') or 0.0), r.get('kind', 'route')
        cp = ctx.s.get('compass') or {}
        for name in ('waypoint', 'mission'):
            if (cp.get(name) or {}).get('offset') is not None:
                return cp[name]['offset'] * ctx.goal.get('compass_half_deg', 150.0), 'compass ' + name
        return None

    def continuous(self, ctx):
        if not ctx.goal.get('follow_route', True) or ctx.mem.get('dead'):
            return []
        he = self.heading_error(ctx)
        if he is None:
            return []
        b, src = he
        speed = float(ctx.goal.get('speed', 1.0))
        fy = ctx.controls.get('forward_y', -1)
        if ctx.driving:
            if abs(b) > 110:                               # route is behind: tight turn at low speed
                return [self.claim('move', (1.0 if b > 0 else -1.0, 0.0), 'route behind (%d°): turn round' % b),
                        self.claim('throttle', 0.5 * speed, 'turning round')]
            steer = clamp(b / self.steer_deg)
            return [self.claim('move', (round(steer, 3), 0.0), 'steer %+.0f° to %s' % (b, src)),
                    self.claim('throttle', round(speed * (1 - min(0.6, abs(b) / 120)), 3), 'follow %s' % src)]
        return [self.claim('move', stick_toward(b, fy, min(1.0, speed)), 'walk %+.0f° to %s' % (b, src)),
                self.claim('look', (round(clamp(b / 90) * 0.5, 3), 0.0), 'keep camera on %s' % src)]


class Override(Reflex):
    """Claude's direct commands (/reflex/do): a channel held to a value for a while, above every reflex but safety."""
    name, prio = 'override', OVERRIDE


def default_set() -> list[Reflex]:
    return [StreamGuard(), SceneGuard(), Override(), Flinch(), CollisionBrake(), LowHealth(), WantedEvade(),
            Combat(), PromptAnswer(), Navigate()]
