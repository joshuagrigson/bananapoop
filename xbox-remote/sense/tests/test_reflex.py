"""Saint Reflex units: arbitration, the pad, each reflex on hand-made senses."""

from saint_reflex import reflexes as rx
from saint_reflex.engine import Engine, load_controls
from saint_reflex.pad import DryRunPad, diff, quantize

C = load_controls('gta6')


class Clock:
    def __init__(self, t=100.0):
        self.t = t

    def __call__(self):
        return self.t


def engine(vehicle=False, **goal):
    clk = Clock()
    e = Engine(senses=None, controls=C, clock=clk)
    e.set_goal(vehicle=vehicle, **goal)
    e.last_good = clk.t
    return e, clk


def ev(type_, priority=2, **kw):
    return {'type': type_, 'priority': priority, 'frame_t': 99.95, **kw}


GAME = {'mode': 'gameplay', 'hud': True, 'health': 0.8, 'wanted': 0, 'route': {'bearing': 30.0, 'turn': 0.0, 'kind': 'gps'}, 'blips': [], 'threat': {'level': 0}}


def test_quantize_and_diff():
    assert quantize('LeftThumbXAxis', -0.333) == -0.35
    assert quantize('RightTrigger', -1) == 0.0
    assert diff({'A': 1.0}, {'LeftThumbXAxis': 0.5}) == {'A': 0.0, 'LeftThumbXAxis': 0.5}
    assert diff({'LeftThumbXAxis': 0.5}, {'LeftThumbXAxis': 0.51}) == {}


def test_pad_sends_only_changes():
    p = DryRunPad()
    assert p.apply({'RightTrigger': 1}) == {'RightTrigger': 1.0}
    assert p.apply({'RightTrigger': 1}) == {}
    assert p.apply({}) == {'RightTrigger': 0.0}
    assert p.state == {}


def test_higher_priority_wins_each_input_and_star_blanks_lower():
    e, _ = engine()
    ctx = e._ctx()
    desired, owners = e.arbitrate([
        rx.Claim('move', (0.0, -1.0), 20, 'navigate'),
        rx.Claim('move', (1.0, 0.0), 80, 'flinch'),
        rx.Claim('aim', 1.0, 50, 'combat'),
    ], ctx)
    assert desired['LeftThumbXAxis'] == 1.0 and owners['LeftThumbXAxis']['by'] == 'flinch'
    assert desired['LeftTrigger'] == 1.0          # aim on foot = LT
    desired, owners = e.arbitrate([rx.Claim('*', None, 100, 'scene_guard'), rx.Claim('aim', 1.0, 50, 'combat'),
                                   rx.Claim('A', 1.0, 110, 'override')], ctx)
    assert desired == {'A': 1.0} and owners['*']['by'] == 'scene_guard'


def test_never_list_blocks_reflexes_but_not_claude():
    e, _ = engine()
    d, _ = e.arbitrate([rx.Claim('Nexus', 1.0, 40, 'prompt')], e._ctx())
    assert d == {}
    d, _ = e.arbitrate([rx.Claim('Nexus', 1.0, 90, 'override')], e._ctx())
    assert d == {'Nexus': 1.0}


def test_semantic_controls_follow_vehicle_state():
    e, _ = engine(vehicle=True)
    assert e.resolve('throttle', e._ctx()) == ['RightTrigger']
    assert e.resolve('brake', e._ctx()) == ['LeftTrigger']
    e.set_goal(vehicle=False)
    assert e.resolve('aim', e._ctx()) == ['LeftTrigger']


def test_navigate_steers_toward_route_when_driving():
    e, _ = engine(vehicle=True)
    e.step([], dict(GAME))
    assert e.pad.state['LeftThumbXAxis'] > 0.5          # route 30 deg right: steer right
    assert e.pad.state['RightTrigger'] > 0.5
    e.step([], dict(GAME, route={'bearing': -30.0, 'turn': 0.0}))
    assert e.pad.state['LeftThumbXAxis'] < -0.5


def test_navigate_walks_toward_route_on_foot():
    e, _ = engine()
    e.step([], dict(GAME, route={'bearing': 0.0, 'turn': 0.0}))
    assert e.pad.state['LeftThumbYAxis'] == -1.0      # forward is -1 on the Xbox stick
    assert 'LeftThumbXAxis' not in e.pad.state


def test_compass_waypoint_when_no_minimap_route():
    e, _ = engine(vehicle=True)
    e.step([], dict(GAME, route=None, compass={'waypoint': {'offset': -0.2}}))
    assert e.pad.state['LeftThumbXAxis'] < 0
    assert e.owners['LeftThumbXAxis']['why'].endswith('compass waypoint')


def test_flinch_on_damage_on_foot_takes_cover_and_steps_away():
    e, clk = engine()
    s = dict(GAME, blips=[{'kind': 'enemy', 'bearing': 90.0, 'dist': 0.4}])
    e.step([ev('damage', amount=0.2)], s)
    assert e.pad.state.get('RightShoulder') == 1.0             # cover (unverified binding)
    assert e.pad.state['LeftThumbXAxis'] < -0.9                # enemy on the right: step left
    assert e.owners['LeftThumbXAxis']['by'] == 'flinch'
    clk.t += 0.7
    e.step([], s)
    assert e.owners.get('LeftThumbXAxis', {}).get('by') != 'flinch'


def test_flinch_in_car_floors_it():
    e, _ = engine(vehicle=True)
    e.step([ev('damage')], dict(GAME, route={'bearing': 80.0, 'turn': 0}))
    assert e.pad.state['RightTrigger'] == 1.0 and e.owners['RightTrigger']['by'] == 'flinch'


def test_collision_brake_beats_route_throttle_then_lets_go():
    e, clk = engine(vehicle=True)
    e.step([ev('looming')], dict(GAME))
    assert e.pad.state.get('LeftTrigger') == 1.0 and 'RightTrigger' not in e.pad.state
    clk.t += 0.4
    e.step([], dict(GAME))
    assert 'LeftTrigger' not in e.pad.state and e.pad.state['RightTrigger'] > 0


def test_scene_guard_releases_everything_and_waits_after_death():
    e, clk = engine(vehicle=True)
    e.step([], dict(GAME))
    assert e.pad.state
    e.step([ev('death', 3)], dict(GAME, mode='greyscale'))
    assert e.pad.state == {} and e.mem['dead'] and e.mem['deaths'] == 1 and not e.mem['vehicle']
    clk.t += 3
    e.step([], dict(GAME, mode='gameplay'))
    assert e.pad.state == {}                                # respawn settle
    clk.t += 1.1
    e.step([], dict(GAME, mode='gameplay'))
    assert e.pad.state and not e.mem['dead']


def test_cutscene_and_loading_are_hands_off():
    for s in (dict(GAME, mode='cutscene'), dict(GAME, mode='black'), dict(GAME, loading=True)):
        e, _ = engine(vehicle=True)
        e.step([], s)
        assert e.pad.state == {}


def test_stream_guard_lets_go_and_asks_for_reconnect_only_when_armed():
    e, clk = engine(vehicle=True)
    s = dict(GAME, stream={'frozen': True})
    e.step([], s)
    assert e.pad.state == {} and e.owners['*']['by'] == 'stream_guard'
    clk.t += 9
    e.step([], s)
    rc = [n for n in e.log if n['kind'] == 'reconnect']
    assert rc and rc[-1]['sent'] is False                   # dry run: never touches Saint Link
    e2, _ = engine()
    e2.step([], dict(GAME, stream={'frame_age_ms': 900}))
    assert e2.pad.state == {}


def test_senses_going_quiet_lets_go():
    e, clk = engine(vehicle=True)
    e.step([], dict(GAME))
    clk.t += 1.0                                            # no good poll for a second
    e.step([], None)
    assert e.pad.state == {} and 'senses stale' in e.owners['*']['why']


def test_combat_aims_turns_and_fires_only_when_defending_after_a_hit():
    e, clk = engine(combat='defend')
    s = dict(GAME, route=None, blips=[{'kind': 'enemy', 'bearing': 40.0, 'dist': 0.5}])
    e.step([], s)
    assert e.pad.state['LeftTrigger'] == 1.0 and e.pad.state['RightThumbXAxis'] > 0.5
    assert 'RightTrigger' not in e.pad.state
    on = dict(s, blips=[{'kind': 'enemy', 'bearing': 3.0, 'dist': 0.5}])
    e.step([], on)
    assert 'RightTrigger' not in e.pad.state                # not hit yet: hold fire
    e.mem['last_hit'] = clk.t
    fired = False
    for _ in range(6):
        clk.t += 0.13
        e.step([], on)
        fired |= e.pad.state.get('RightTrigger') == 1.0
    assert fired
    e.set_goal(combat='never')
    e.step([], on)
    assert 'LeftTrigger' not in e.pad.state


def test_low_health_retreats_and_stops_fighting():
    e, _ = engine(combat='auto')
    e.step([], dict(GAME, route=None, low_health=True, blips=[{'kind': 'enemy', 'bearing': 0.0, 'dist': 0.3}]))
    assert e.pad.state['LeftThumbYAxis'] == 1.0             # enemy ahead: back away
    assert 'LeftTrigger' not in e.pad.state and 'RightTrigger' not in e.pad.state


def test_wanted_evade_in_car_floors_it_and_swerves_from_police_ahead():
    e, _ = engine(vehicle=True)
    e.step([], dict(GAME, wanted=2, route={'bearing': 0.0, 'turn': 0}, blips=[{'kind': 'enemy', 'bearing': 5.0, 'dist': 0.3}]))
    assert e.pad.state['RightTrigger'] == 1.0 and e.pad.state['LeftThumbXAxis'] < -0.5


def test_prompt_allow_list():
    e, clk = engine()
    e.step([ev('prompt', text='Press Y to enter the vehicle', buttons=['Y'])], dict(GAME))
    assert e.pad.state.get('Y') == 1.0 and e.mem['vehicle'] is True
    clk.t += 0.2
    e.step([], dict(GAME))
    assert 'Y' not in e.pad.state
    # exit needs goal.allow_exit
    clk.t += 5
    e.step([ev('prompt', text='Press Y to exit the vehicle', buttons=['Y'])], dict(GAME))
    assert 'Y' not in e.pad.state and e.mem['vehicle'] is True
    # glyph rules use the button the prompt names; anything off the list is ignored
    clk.t += 5
    e.step([ev('prompt', text='Press X to pick up the bag', buttons=['X'])], dict(GAME))
    assert e.pad.state.get('X') == 1.0
    clk.t += 5
    e.step([ev('prompt', text='Hold RB to steal the car', buttons=['RB'])], dict(GAME))
    assert 'RightShoulder' not in e.pad.state
    # never answers while under fire
    clk.t += 5
    e.step([ev('prompt', text='Press A to talk', buttons=['A'])], dict(GAME, threat={'level': 0.8}))
    assert 'A' not in e.pad.state


def test_override_and_pause():
    e, clk = engine(vehicle=True)
    e.override(hold={'move': [-1, 0], 'throttle': 0.3}, secs=1.0)
    e.step([], dict(GAME))
    assert e.pad.state['LeftThumbXAxis'] == -1.0 and e.pad.state['RightTrigger'] == 0.3
    e.set_goal(paused=True)
    e.step([], dict(GAME))
    assert e.pad.state == {'LeftThumbXAxis': -1.0, 'RightTrigger': 0.3}   # only Claude's own hold
    clk.t += 1.1
    e.step([], dict(GAME))
    assert e.pad.state == {}


def test_disarmed_engine_has_no_live_pad_and_cannot_arm_without_one():
    e, _ = engine()
    assert not e.armed and e.pad.kind == 'dry-run'
    try:
        e.arm(True)
        raise AssertionError('armed without a pad')
    except RuntimeError:
        pass


def test_summary_is_json_ready():
    import json
    e, _ = engine(vehicle=True)
    e.step([ev('looming')], dict(GAME))
    s = json.loads(json.dumps(e.summary()))
    assert s['channels']['LeftTrigger']['by'] == 'collision_brake'
    assert s['reaction_ms']['looming']['n'] == 1


def test_no_low_health_retreat_from_a_bad_reading():
    # Live on MARK-1: HUD hidden, vitals read health 0.0 -> low_health fired all session. Must not act on that.
    for s in (dict(GAME, route=None, low_health=True, health=0.0), dict(GAME, route=None, low_health=True, health=0.15, hud=False),
              dict(GAME, route=None, low_health=True, health=None)):
        e, _ = engine(combat='auto')
        e.step([], s)
        assert not any(o['by'] == 'low_health' for o in e.owners.values()), s


def test_damage_with_hud_hidden_is_ignored_but_red_flash_is_not():
    e, _ = engine()
    e.step([ev('damage', amount=0.3)], dict(GAME, hud=False, route=None))
    assert 'RightShoulder' not in e.pad.state
    e.step([ev('hurt_flash')], dict(GAME, hud=False, route=None))
    assert e.pad.state.get('RightShoulder') == 1.0
