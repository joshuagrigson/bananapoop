"""The closed loop: synthetic game <- pad, frames -> real Saint Sense agents -> reflexes. See saint_reflex/sim.py."""

import pytest

from saint_reflex import sim


@pytest.fixture(scope='module')
def result():
    r = sim.run()
    return r, sim.report(r)


def test_each_reflex_fires_soon_after_its_stimulus(result):
    _, rep = result
    budget = {
        'collision brake after looming': 0.5,
        'wanted evade after wanted 2': 0.6,
        'aim at enemies on foot': 0.4,
        'flinch after being shot': 0.3,
        'retreat on low health': 0.8,
        'hands off at death': 0.6,
        'hands off on frozen stream': 2.0,      # pixels only in the sim; Saint Link's frame clock catches it in 0.5 s
    }
    late = {k: rep['reaction_s'][k] for k, b in budget.items() if rep['reaction_s'][k] is None or rep['reaction_s'][k] > b}
    assert not late, late


def test_stays_on_the_route(result):
    r, rep = result
    assert rep['route_error_deg']['driving 2-8 s'] < 20     # the road bends up to 45 deg/s
    assert rep['route_error_deg']['on foot 35-40 s'] < 10


def test_turns_to_face_the_enemy_and_fires_after_being_hit(result):
    _, rep = result
    assert rep['enemy_bearing_deg']['15.0 s'] > 50
    assert abs(rep['enemy_bearing_deg']['16.4 s']) < 20
    assert rep['fired_at_enemy']


def test_hands_off_when_it_should_be(result):
    _, rep = result
    assert not rep['input_while_dead_or_cutscene']
    assert rep['swerved_from_police']


def test_decisions_are_cheap(result):
    _, rep = result
    assert rep['step_ms']['p95'] < 5
