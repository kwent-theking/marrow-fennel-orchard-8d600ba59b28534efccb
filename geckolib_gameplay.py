"""Exercise generic GeckoLib layers and events with a real Horizon client."""

import argparse
from collections import defaultdict
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys

from native_gecko_gameplay import MOD, Y, sha256


PREFIX = 'geckolib-controllers'
ENTITY = f'{MOD}:lich'
CAST = 'summon_missiles'
SOUND = 'minecraft:entity.experience_orb.pickup'
PARTICLE = 'minecraft:note'
LOCATED_PARTICLE = 'minecraft:end_rod'
UNLOCATED_PARTICLE = 'minecraft:smoke'
TIMELINE_SOUND = 'minecraft:entity.player.levelup'
TIMELINE = 'ci_cast_timeline;'
LOCATOR = 'ci_cast_locator'
EXPECTED = {
    ('sound', SOUND): 0.2,
    ('particle', UNLOCATED_PARTICLE): 0.4,
    ('particle', LOCATED_PARTICLE): 0.4,
    ('particle', PARTICLE): 0.4,
    ('instruction', TIMELINE): 0.6,
    ('sound', TIMELINE_SOUND): 0.6,
}


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2, allow_nan=False) + '\n', encoding='utf-8')


def idle_rule(clip):
    return {'when': 'idle', 'sequence': [{'clip': clip, 'mode': 'loop'}]}


def add_key(clip, track, seconds, payload):
    keys = clip.setdefault(track, {})
    for timestamp, original in keys.items():
        if math.isclose(float(timestamp), float(seconds), abs_tol=1e-6):
            keys[timestamp] = (original if isinstance(original, list) else [original]) + [payload]
            return
    keys[seconds] = payload


def configure(prepared, arena):
    carried = arena / 'horizon-mods' / MOD
    shutil.copytree(prepared, carried)
    (arena / 'horizon-mods.txt').write_text(f'mod.{MOD}:true\n', encoding='utf-8')
    assets = carried / 'assets' / MOD
    animation_path = assets / 'animations/lich.animation.json'
    model_path = assets / 'geo/lich.geo.json'
    source = {'animation': sha256(animation_path), 'geometry': sha256(model_path)}

    model = json.loads(model_path.read_text(encoding='utf-8'))
    root = next(bone for bone in model['minecraft:geometry'][0]['bones'] if bone['name'] == 'root')
    root.setdefault('locators', {})[LOCATOR] = [5, 20, 1]
    write_json(model_path, model)

    animation = json.loads(animation_path.read_text(encoding='utf-8'))
    cast = animation['animations'][CAST]
    add_key(cast, 'sound_effects', '0.2', {'effect': 'ci_sound'})
    add_key(cast, 'particle_effects', '0.4', {'effect': UNLOCATED_PARTICLE})
    add_key(cast, 'particle_effects', '0.4', {'effect': LOCATED_PARTICLE, 'locator': LOCATOR})
    add_key(cast, 'particle_effects', '0.4', {
        'effect': 'ci_particle', 'locator': LOCATOR,
        'pre_effect_script': 'v.offset_y = query.anim_time; v.velocity_x = 0.1;',
    })
    add_key(cast, 'timeline', '0.6', TIMELINE)
    write_json(animation_path, animation)

    controllers = arena / 'fixture-controllers.json'
    write_json(controllers, {'entities': {ENTITY: [
        {'name': 'hover', 'transition_ticks': 0, 'rules': [idle_rule('float')], 'bones': ['root']},
        {'name': 'upper', 'transition_ticks': 0, 'rules': [idle_rule('idle')],
         'triggers': {'cast': [{'clip': CAST, 'mode': 'once', 'speed': 2}]}},
    ]}})
    routes = arena / 'fixture-effects.json'
    write_json(routes, {
        'sounds': {'ci_sound': SOUND, 'ci_timeline_sound': TIMELINE_SOUND},
        'particles': {'ci_particle': PARTICLE},
        'instructions': {TIMELINE: {'type': 'sound', 'effect': 'ci_timeline_sound'}},
    })
    digests = {'original': source, 'with_fixture_keys': {
        'animation': sha256(animation_path), 'geometry': sha256(model_path),
    }}
    return controllers, routes, digests


def read_trace(log, mob_id):
    layers = defaultdict(dict)
    effects = []
    with log.open(encoding='utf-8', errors='replace') as stream:
        for line in stream:
            for marker in ('gecko_controller ', 'gecko_effect '):
                _, separator, payload = line.partition(marker)
                if not separator or not payload.endswith('\n'):
                    continue
                sample = json.loads(payload)
                if sample.get('id') != mob_id:
                    break
                if marker == 'gecko_controller ' and sample.get('entity') == ENTITY:
                    layers[sample['tick']][sample['controller']] = sample
                elif (marker == 'gecko_effect ' and sample.get('clip') == CAST
                      and (sample['kind'], sample['name']) in EXPECTED):
                    effects.append(sample)
                break
    return {'layers': dict(layers), 'effects': effects}


def rendered_pair(trace, upper_clip, *, after=-1):
    for tick, frame in trace['layers'].items():
        hover, upper = frame.get('hover', {}), frame.get('upper', {})
        if tick <= after or hover.get('clip') != 'float' or upper.get('clip') != upper_clip:
            continue
        root = hover['root']
        if len(root) == 9 and all(math.isfinite(value) for value in root) and root == upper['root']:
            return frame
    return None


def verify_cues(events, cast_number):
    actual = [(row['kind'], row['name']) for row in events]
    if actual != list(EXPECTED):
        raise RuntimeError(f'Cast {cast_number} must emit each cue once in order, observed {actual}')
    for row in events:
        seconds = EXPECTED[row['kind'], row['name']]
        if row['handled'] is not True or not math.isclose(row['seconds'], seconds, abs_tol=1e-5):
            raise RuntimeError(f'Cast {cast_number} did not dispatch its cue at the authored time: {row}')
    positions = {row['name']: row['position'] for row in events if row['kind'] == 'particle'}
    base, locator, moved = (positions[name] for name in (UNLOCATED_PARTICLE, LOCATED_PARTICLE, PARTICLE))
    if not all(all(math.isfinite(axis) for axis in point) and len(point) == 3
               for point in (base, locator, moved)):
        raise RuntimeError(f'Cast {cast_number} emitted non-finite particle positions: {positions}')
    expected = [locator[0], locator[1] + 0.4, locator[2]]
    if math.dist(base, locator) < 0.1 or math.dist(moved, expected) > 1e-5:
        raise RuntimeError(f'Cast {cast_number} lost its locator or MoLang offset: {positions}')


def run_scene(ctl, wait, log_path, evidence):
    status = lambda: ctl('status', timeout=5)
    ready = wait('world', status, lambda state: state.get('screen') == 'playing'
                 and (state.get('server') or {}).get('loaded'), 360)
    x, _, z = map(math.floor, ready['player']['position'])
    player = (x + 0.5, Y, z + 0.5)
    spawn = (player[0] + 8, player[1], player[2])
    for command in (
        'difficulty normal', 'gamerule spawn_mobs false',
        f'fill {x - 8} {Y - 1} {z - 8} {x + 15} {Y - 1} {z + 8} minecraft:smooth_stone',
        f'tp @s {player[0]} {Y} {player[2]}',
    ):
        ctl('command', command)
    wait('arena', status, lambda state: math.dist(state['player']['position'], player) < 0.3, 30)
    summon = ctl('command', f'summon {ENTITY} {spawn[0]} {spawn[1]} {spawn[2]}')
    write_json(evidence / f'{PREFIX}-summon.json', summon)

    def liches():
        return [mob for mob in ctl('mobs', 24)['near'] if mob['kind'] == ENTITY]

    mob, = wait('lich', liches, lambda mobs: len(mobs) == 1, 30)
    mob_id = mob['id']
    bx, by, bz = mob['pos']
    ctl('look-at', bx, by + 1.2, bz)

    def trace():
        return read_trace(log_path, mob_id)

    def pair(label, clip, after=-1):
        return wait(label, lambda: rendered_pair(trace(), clip, after=after), bool, 20)

    idle = pair('concurrent-idle', 'idle')
    if trace()['effects']:
        raise RuntimeError('The cast emitted fixture cues before its trigger')
    ctl('screenshot', evidence / f'{PREFIX}-idle.png', timeout=45)

    casts = []
    after = idle['upper']['tick']
    for number in (1, 2):
        start = ctl('gecko-trigger', mob_id, 'upper', 'cast')
        active = pair(f'cast-{number}-active', CAST, after)
        cast_tick = active['upper']['tick']
        offset = (number - 1) * len(EXPECTED)
        events = wait(f'cast-{number}-cues', lambda: trace()['effects'][offset:],
                      lambda rows: len(rows) >= len(EXPECTED), 20)
        verify_cues(events, number)
        if number == 1:
            ctl('screenshot', evidence / f'{PREFIX}-cast.png', timeout=45)
        recovered = pair(f'cast-{number}-completed', 'idle', cast_tick)
        after = recovered['upper']['tick']
        casts.append({'acknowledgement': start, 'active': active, 'effects': events,
                      'recovered': recovered})

    collected = trace()
    if len(collected['effects']) != 2 * len(EXPECTED):
        raise RuntimeError('The casts emitted duplicate cues after completion')
    ctl('screenshot', evidence / f'{PREFIX}-recovery.png', timeout=45)
    write_json(evidence / f'{PREFIX}-trace.json', collected)
    return {'entity': ENTITY, 'entity_id': mob_id, 'idle': idle, 'casts': casts}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('horizon', 'server_home', 'evidence'):
        parser.add_argument(name, type=lambda value: Path(value).resolve())
    args = parser.parse_args()
    sys.path.insert(0, str(args.horizon / 'tools' / 'horizon-aero-fixture'))
    from horizon_fixture import ctl_client, stop_process, wait_control
    from stand128 import require_runner

    arena = args.server_home.parent / PREFIX
    require_runner(arena, args.evidence)
    args.evidence.mkdir(parents=True, exist_ok=True)
    prepared = args.server_home.parent / 'horizon-game' / 'horizon-mods' / MOD
    controllers, effects, digests = configure(prepared, arena)
    env = dict(os.environ, HORIZON_HOME=str(arena), HORIZON_NO_AUDIO='1', HORIZON_NO_DISCORD='1',
               HORIZON_LAUNCHER_NO_SELF_UPDATE='1', HORIZON_GECKO_TRACE='1', RUST_LOG='info',
               HORIZON_GECKO_CONTROLLERS_CONFIG=str(controllers), HORIZON_GECKO_EFFECTS_CONFIG=str(effects))
    for name in ('HORIZON_LAUNCHER_HOME', 'XDG_DATA_HOME', 'XDG_CONFIG_HOME', 'XDG_RUNTIME_DIR'):
        folder = arena / name.lower()
        folder.mkdir(mode=0o700)
        env[name] = str(folder)
    for name in ('TRASH', 'CLIPBOARD', 'DESKTOP'):
        env[f'HORIZON_LAUNCHER_{name}'] = str(arena / name.lower())
    env.pop('HORIZON_SERVER_STATES', None)
    env.pop('HORIZON_BOSS_ANIMATIONS_CONFIG', None)

    bins = args.horizon / 'target' / 'fast'
    resources = args.horizon / '.local' / 'horizon-client' / '26.3'
    command = [bins / 'horizon-client', '--control', '--world', 'GeckoLibProof', '--creative',
               '--test-terrain', '--offscreen', '--resources', resources, '--render-distance', '4',
               '--width', '1280', '--height', '720']
    log_path = args.evidence / f'{PREFIX}-client.log'
    with log_path.open('wb') as log:
        client = subprocess.Popen(command, cwd=arena, env=env, stdout=log, stderr=subprocess.STDOUT)
        ctl = ctl_client(bins, env, arena)

        def wait(label, read, predicate, timeout):
            return wait_control(client, args.evidence, f'{PREFIX}-{label}', read, predicate,
                                timeout, interval=0.1)

        try:
            report = run_scene(ctl, wait, log_path, args.evidence)
        finally:
            stop_process(client)
    report.update(simulation='horizon-integrated-server', actions_commit=os.environ['GITHUB_SHA'],
                  binary_sha256=sha256(command[0]), asset_digests=digests)
    write_json(args.evidence / f'{PREFIX}-proof.json', report)
    print('Verified concurrent GeckoLib controllers, repeatable triggers and live keyframe dispatch')


if __name__ == '__main__':
    main()
