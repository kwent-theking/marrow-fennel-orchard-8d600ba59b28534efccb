"""Fast regression checks for the integrated Void Blossom fixture's clocks."""

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import native_void_blossom_gameplay as fixture


class IntegratedControl:
    def __init__(self, strike_tick):
        self.strike_tick = strike_tick
        self.tick = 121
        self.health = 20
        self.position = (0, 80, 0)
        self.mode = 1
        self.entities = []
        self.boss = None
        self.boss_id = 0
        self.pending_hit = False
        self.samples = []

    def animate(self, phase, clip, world_tick, seconds=0):
        self.samples.append({
            'id': self.boss_id, 'boss': fixture.BLOSSOM,
            'phase': phase, 'clip': clip, 'bone': 'leaf',
            'server_phase_tick': world_tick, 'tick': len(self.samples),
            'phase_ticks': 24 if phase == 'windup' else None,
            'seconds': seconds, 'transform': [seconds, 0, 0, 0, 0, 0, 1, 1, 1],
        })

    def strike_and_recover(self):
        self.animate('strike', 'spike', self.strike_tick, 1)
        self.animate('strike', 'spike', self.strike_tick, 1.25)
        self.animate('recovery', 'idle', self.strike_tick + 10)

    def read_text(self, **_kwargs):
        return '\n'.join(f'boss_animation {json.dumps(row)}' for row in self.samples)

    def command(self, line):
        verb, *args = line.split()
        if verb == 'gamemode':
            self.mode = int(args[0] == 'creative')
            if self.mode == 0 and self.boss_id == 1:
                self.pending_hit = True
                self.tick = 125
                self.animate('windup', 'spike', 100)
        elif verb == 'effect' and args[0] == 'give':
            self.health = 20
        elif verb == 'tp':
            self.position = tuple(map(float, args[1:]))
        elif verb == 'summon':
            self.boss_id += 1
            self.boss = {'id': self.boss_id, 'kind': args[0], 'health': 260,
                         'pos': tuple(map(float, args[1:]))}
            self.tick = 121 if self.boss_id == 1 else 99
            self.animate('idle', 'idle', 99)
        elif verb == 'tick' and args[0] == 'step':
            self.tick = 108
            self.animate('windup', 'spike', 100)
        elif verb == 'tick' and args[0] == 'unfreeze':
            self.strike_and_recover()
        elif verb == 'kill':
            if self.boss_id == 1:
                self.entities = [{'item': {'item': item, 'count': 1}, 'pos': self.boss['pos']}
                                 for item in fixture.LOOT]
            self.animate('death', 'death', self.strike_tick + 20)
            self.boss = None

    def ctl(self, verb, *args, **_kwargs):
        if verb == 'command':
            return self.command(args[0])
        if verb == 'status':
            return {'server': {'game_mode': self.mode},
                    'player': {'health': self.health, 'position': self.position}}
        if verb == 'mobs':
            return {'near': [self.boss] if self.boss else []}
        if verb == 'entities':
            return {'entities': self.entities}
        if verb == 'simulation':
            return {'game_time': self.tick}
        if verb == 'hurtlog':
            hits = []
            if self.pending_hit:
                self.pending_hit = False
                self.health = 12
                self.strike_and_recover()
                hits.append({'t': 73, 'source': 'minecraft:mob_attack', 'taken': 8, 'health': 12})
            return {'players': [{'hurts': hits}]}
        if verb not in ('look-at', 'screenshot'):
            raise AssertionError(f'Unexpected fixture control: {verb}')


def run_integrated_scene(strike_tick):
    control = IntegratedControl(strike_tick)

    def wait(label, reader, predicate, _timeout, **_kwargs):
        observed = reader()
        if not predicate(observed):
            raise AssertionError(f'{label} did not recognize the simulated event')
        return observed

    return fixture.scene(control.ctl, wait, control.position, Path('.'), control)


class VoidFixtureTest(unittest.TestCase):
    def test_integrated_hit_and_dodge_use_the_world_clock(self):
        proof = run_integrated_scene(strike_tick=124)
        hit, dodge = proof['hit'], proof['dodge']
        self.assertEqual((hit['health_before'], hit['health_after']), (20, 12))
        self.assertEqual(hit['damage']['window'], [121, 125])
        self.assertEqual(hit['damage']['hits'][0]['t'], 73)
        self.assertEqual({entry['item']['item'] for entry in hit['loot']}, fixture.LOOT)
        self.assertEqual((dodge['health_before'], dodge['health_after'], dodge['dodge_tick']), (20, 20, 108))

    def test_integrated_hit_rejects_a_strike_outside_the_world_window(self):
        with self.assertRaisesRegex(RuntimeError, 'Damage did not coincide'):
            run_integrated_scene(strike_tick=126)


if __name__ == '__main__':
    unittest.main()
