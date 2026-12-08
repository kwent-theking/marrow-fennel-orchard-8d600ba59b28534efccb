"""Verify the four 0704 Mowzie bosses against the native integrated server."""

import argparse
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
from zipfile import ZipFile

from native_gecko_gameplay import Y, sha256, visible_motion


MOD = 'mowziesmobs'
MOWZIE_FILE = 'mowziesmobs-1.21.1-1.8.2.jar'
MOWZIE_URL = f'https://cdn.modrinth.com/data/BFbX9xcm/versions/xgAXTl17/{MOWZIE_FILE}'
MOWZIE_BYTES = 36042925
MOWZIE_SHA256 = 'b8e7e39fb6430326de7fbb193db56588ee8bd04d0054527924fe588f37131e4f'
MOWZIE_SHA512 = ('ab10d2f759df613d5094bac26c5a8bbe144786699018f7e4ae027fc4a86632aa7f9'
                 '6206f2c8be9970338eadef42539614a19b41d0d70b6216c3ed1c4c4421f0a')


@dataclass(frozen=True)
class Encounter:
    distance: float
    idle: str
    action: int
    windup: str
    strike: str
    recovery: str
    damage_type: str
    waking: bool = False
    provoke: bool = False


ENCOUNTERS = {
    'frostmaw': Encounter(7.5, 'sleep', 2, 'ice_breath', 'ice_breath', 'ice_breath',
                          'minecraft:mob_attack', waking=True),
    'ferrous_wroughtnaut': Encounter(3.5, 'dormant', 4, 'axe_slam', 'axe_slam', 'axe_slam',
                                   'minecraft:mob_attack', waking=True),
    'umvuthi': Encounter(7.0, 'idle', 6, 'sun_strike', 'sun_strike', 'sun_strike',
                         'minecraft:magic'),
    'sculptor': Encounter(7.0, 'idle', 9, 'attack_start', 'attack_right', 'attack_right_end',
                          'minecraft:mob_attack', provoke=True),
}
ORIGINAL_MODELS = ('umvuthi', 'sculptor')
TEXTURE_NAMES = {
    'frostmaw': 'frostmaw',
    'ferrous_wroughtnaut': 'wroughtnaut',
    'umvuthi': 'umvuthi',
    'sculptor': 'sculptor',
}


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, allow_nan=False) + '\n', encoding='utf-8')


def verify_assets(jar, carried):
    names = [f'assets/{MOD}/textures/entity/{name}.png' for name in TEXTURE_NAMES.values()]
    names.extend(f'assets/{MOD}/{path}' for boss in ORIGINAL_MODELS for path in (
        f'geo/{boss}.geo.json', f'animations/{boss}.animation.json',
    ))
    originals = {}
    with ZipFile(jar) as source:
        tag = json.loads(source.read('data/c/tags/entity_type/bosses.json'))['values']
        if set(tag) != {f'{MOD}:{boss}' for boss in ENCOUNTERS}:
            raise RuntimeError(f'Pinned mod boss list differs from the game scenarios: {tag}')
        for name in names:
            archive_hash = hashlib.sha256(source.read(name)).hexdigest()
            if not (carried / name).is_file() or sha256(carried / name) != archive_hash:
                raise RuntimeError(f'The actual mod asset was changed or lost during carry: {name}')
            originals[name] = archive_hash
    for boss in ORIGINAL_MODELS:
        details = ENCOUNTERS[boss]
        animations = json.loads(
            (carried / f'assets/{MOD}/animations/{boss}.animation.json').read_bytes()
        )['animations']
        expected = {details.idle, details.windup, details.strike, details.recovery}
        if not expected.issubset(animations):
            raise RuntimeError(f'Expected original {boss} clips are absent: {expected - animations.keys()}')
    return {'jar_sha256': sha256(jar), 'bosses': tag, 'assets': originals}


def prepare(horizon, home, evidence):
    from stand128 import download, require_runner

    require_runner(home, evidence)
    mods = home / 'mods'
    mods.mkdir(parents=True, exist_ok=True)
    jar = mods / MOWZIE_FILE
    download(MOWZIE_URL, jar, MOWZIE_SHA256, MOWZIE_BYTES)
    with jar.open('rb') as stream:
        if hashlib.file_digest(stream, 'sha512').hexdigest() != MOWZIE_SHA512:
            raise RuntimeError('Mowzie SHA-512 does not match the pinned 0704 source')
    porter = horizon / 'target' / 'fast' / 'horizon-port-pack'
    resources = horizon / '.local' / 'horizon-client' / '26.3'
    work = home.parent / 'mowzie-port'
    with (evidence / 'mowzie-prepare.log').open('wb') as log:
        for args in (
            ('import', home, work),
            ('inventory', work, '--offline'),
            ('carry', work, '--resources', resources, MOD),
        ):
            subprocess.run([porter, *args], cwd=horizon, stdout=log, stderr=subprocess.STDOUT,
                           check=True, timeout=300)
    carried = work / 'mods' / MOD / 'carry'
    if not (carried / 'horizon-mod.toml').is_file():
        raise RuntimeError('Pinned Mowzie assets did not produce a carry directory')
    write_json(evidence / 'mowzie-inputs.json', verify_assets(jar, carried))
    target = home.parent / 'horizon-game' / 'horizon-mods'
    target.mkdir(parents=True, exist_ok=True)
    shutil.move(carried, target / MOD)


def read_trace(path, entity_id, entity_type):
    records = []
    with path.open(encoding='utf-8', errors='replace') as file:
        for line in file:
            _, marker, payload = line.partition('mowzie_animation ')
            if not marker or not payload.endswith('\n'):
                continue
            row = json.loads(payload)
            if row['id'] == entity_id and row['boss'] == entity_type:
                records.append(row)
    return records


def verify_combat_trace(rows, details, hit_window):
    def cue(row, name, clip, action):
        return row['phase'] == name and row['clip'] == clip and row['action'] == action

    idle = next((row for row in rows if row['phase'] == 'idle' and row['clip'] == details.idle), None)
    if idle is None:
        return None
    wake = next((row for row in rows if cue(row, 'waking', 'wake', 12)
                 and row['tick'] > idle['tick']), None)
    if details.waking and wake is None:
        return None
    for index, strike in enumerate(rows):
        if not cue(strike, 'strike', details.strike, details.action):
            continue
        begin = strike['server_phase_tick']
        end = begin + max(1, strike.get('phase_ticks') or 1)
        if hit_window[1] < begin - 1 or hit_window[0] > end + 1:
            continue
        windup = next((row for row in reversed(rows[:index])
                       if row['server_phase_tick'] < begin and row['tick'] < strike['tick']
                       and cue(row, 'windup', details.windup, details.action)), None)
        if windup is None or (wake is not None and wake['tick'] >= windup['tick']):
            continue
        for recover_index in range(index + 1, len(rows)):
            recovery = rows[recover_index]
            if recovery['phase'] in {'death', 'windup', 'idle'}:
                break
            if not cue(recovery, 'recovery', details.recovery, details.action):
                continue
            if recovery['server_phase_tick'] <= begin or recovery['tick'] <= strike['tick']:
                continue
            attack_span = [row for row in rows[:recover_index]
                           if row['server_phase_tick'] >= windup['server_phase_tick']]
            motion = visible_motion(attack_span)
            strike_motion = visible_motion(rows[index:recover_index])
            if motion and strike_motion:
                return {'idle': idle, 'wake': wake, 'windup': windup, 'strike': strike,
                        'recovery': recovery, 'visible_motion': strike_motion}
    return None


def combat_damage(ctl, wait, expected_source, initial_tick):
    lower = initial_tick

    def drain():
        nonlocal lower
        before = lower
        after = ctl('simulation')['game_time']
        report = ctl('hurtlog')
        lower = after
        hits = [hit for entry in report['players'] if entry['name'] == 'host'
                for hit in entry['hurts'] if hit['taken'] > 0]
        if any(hit['source'] != expected_source for hit in hits):
            raise RuntimeError(f'Unrelated or incorrect damage during the survival encounter: {hits}')
        if not hits:
            return None
        upper = ctl('simulation')['game_time']
        if upper - before > 20 or upper < before:
            raise RuntimeError(f'Damage observation did not have a bounded world clock: {before} to {upper}')
        return {'window': [before, upper], 'hits': hits}

    return wait('survival-boss-damage', lambda value: value is not None, 30, reader=drain, interval=0.06)


def wroughtnaut_armor(ctl, mob, selector, recovery, front):
    """Hit the same boss once from each side during its exposed recovery."""
    before = mob()
    origin = before['pos']
    # The axe locks its facing through recovery. Reflect the pre-attack player
    # position around the actual mob position so the second hit comes from behind.
    rear = (2 * origin[0] - front[0], front[1], 2 * origin[2] - front[2])
    start = recovery['server_phase_tick']
    duration = recovery['phase_ticks']
    first_tick = ctl('simulation')['game_time']
    if not start - 1 <= first_tick < start + duration:
        raise RuntimeError('The Wroughtnaut exposure could not be tested during recovery')
    attack = f'damage {selector} 1 minecraft:player_attack by @s'
    ctl('command', attack)
    front_health = mob()['health']
    if front_health != before['health']:
        raise RuntimeError('Wroughtnaut armor accepted a front hit during recovery')
    ctl('command', f'tp @s {rear[0]} {rear[1]} {rear[2]}')
    ctl('command', attack)
    after = mob()
    final_tick = ctl('simulation')['game_time']
    if after['id'] != before['id'] or after['health'] >= front_health:
        raise RuntimeError('An exposed rear hit did not damage the same Wroughtnaut')
    if final_tick > start + duration + 1:
        raise RuntimeError('Wroughtnaut armor proof did not complete in the exposed phase')
    return {'before': before['health'], 'front': front_health, 'rear': after['health'],
            'server_ticks': [first_tick, final_tick], 'recovery': [start, start + duration]}


def play(ctl, wait, boss, evidence, log_path, binary_sha256):
    details = ENCOUNTERS[boss]
    entity = f'{MOD}:{boss}'
    selector = f'@e[type={entity},limit=1]'
    settled = wait('world', lambda state: state.get('screen') == 'playing'
                   and (state.get('server') or {}).get('loaded'), 360)
    x, _, z = map(math.floor, settled['player']['position'])
    player_at = (x + 0.5, Y, z + 0.5)
    boss_at = (player_at[0] + details.distance, Y, player_at[2])
    for command in (
        'difficulty normal',
        'gamerule spawn_mobs false',
        'gamerule natural_health_regeneration false',
        f'fill {x - 13} {Y - 1} {z - 12} {x + 18} {Y - 1} {z + 12} minecraft:smooth_stone',
        f'tp @s {player_at[0]} {Y} {player_at[2]}',
    ):
        ctl('command', command)
    wait('arena', lambda state: math.dist(state['player']['position'], player_at) < 0.3, 30)

    def mob():
        matches = [row for row in ctl('mobs', 24)['near'] if row['kind'] == entity]
        if len(matches) > 1:
            raise RuntimeError(f'Multiple copies of {entity} in its isolated arena')
        return matches[0] if matches else None

    summon = ctl('command', f'summon {entity} {boss_at[0]} {boss_at[1]} {boss_at[2]}')
    write_json(evidence / f'mowzie-{boss}-summon.json', summon)
    initial = wait('registered-boss', lambda state: state is not None and state['health'] > 20,
                   30, reader=mob)
    entity_id = initial['id']
    wait('integrated-server-boss', lambda state: (state['server'].get('entities') or {}).get(entity) == 1,
         15)
    bx, by, bz = initial['pos']
    ctl('look-at', bx, by + 1.3, bz)

    def trace():
        return read_trace(log_path, entity_id, entity)

    wait('rendered-idle', lambda rows: any(row['phase'] == 'idle' and row['clip'] == details.idle
                                          for row in rows),
         15, reader=trace, interval=0.08)
    ctl('screenshot', evidence / f'mowzie-{boss}-idle.png', timeout=45)
    start_health = ctl('status')['player']['health']
    creative_tick = ctl('simulation')['game_time']

    def creative_control():
        current = mob()
        if not current or current['id'] != entity_id or current['target'] is not None:
            raise RuntimeError('The boss targeted the creative control player or was replaced')
        if ctl('status')['player']['health'] != start_health or any(
            row['phase'] in {'waking', 'windup', 'strike'} for row in trace()
        ):
            raise RuntimeError('The creative control triggered the battle')
        return ctl('simulation')['game_time']

    wait('creative-control', lambda tick: tick >= creative_tick + 30, 8, reader=creative_control)
    ctl('hurtlog')
    if details.provoke:
        ctl('command', 'gamemode survival')
        quiet_start = ctl('simulation')['game_time']
        wait('sculptor-passive', lambda tick: tick >= quiet_start + 20, 8, reader=creative_control)
        ctl('command', f'damage {selector} 1 minecraft:player_attack by @s')
        wait('sculptor-provoked', lambda state: state is not None and state['health'] < initial['health'],
             10, reader=mob)
    clock = ctl('simulation')['game_time']
    if not details.provoke:
        ctl('command', 'gamemode survival')
    damage = combat_damage(ctl, wait, details.damage_type, clock)
    write_json(evidence / f'mowzie-{boss}-damage.json', damage)
    extras = {}
    if boss == 'frostmaw':
        def slowing():
            return next((effect for effect in ctl('state')['player']['effects']
                         if effect['id'] in {'minecraft:slowness', 'slowness'}
                         and effect['amplifier'] == 1 and 0 < effect['duration_ticks'] <= 75), None)

        extras['breath_effect'] = wait('frostmaw-slowing-breath', bool, 4, reader=slowing, interval=0.08)
    after = wait('same-surviving-player', lambda state: 0 < state['player']['health'] < start_health, 10)
    if (surviving_boss := mob()) is None or surviving_boss['id'] != entity_id:
        raise RuntimeError('The damage did not come from a battle with the same boss')
    playback = wait('timed-rendered-attack-and-recovery', lambda value: value is not None, 20,
                    reader=lambda: verify_combat_trace(trace(), details, damage['window']), interval=0.08)
    if boss == 'ferrous_wroughtnaut':
        extras['armor'] = wroughtnaut_armor(ctl, mob, selector, playback['recovery'], player_at)
        bx, by, bz = mob()['pos']
        ctl('look-at', bx, by + 1.3, bz)
    ctl('command', 'gamemode creative')
    ctl('screenshot', evidence / f'mowzie-{boss}-battle.png', timeout=45)
    ctl('command', f'kill {selector}')
    death_clip = 'death_start' if boss == 'sculptor' else 'death'
    death = wait('rendered-death', lambda rows: any(
        row['phase'] == 'death' and row['clip'] == death_clip for row in rows
    ), 10, reader=trace, interval=0.08)
    playback['death'] = next(row for row in death if row['phase'] == 'death' and row['clip'] == death_clip)
    write_json(evidence / f'mowzie-{boss}-animations.json', trace())
    source = 'pinned-geckolib-clips' if boss in ORIGINAL_MODELS else 'native-rig'
    write_json(evidence / f'mowzie-{boss}-gameplay-proof.json', {
        'boss': entity, 'boss_id': entity_id, 'simulation': 'horizon-integrated-server',
        'animation_source': source, 'initial_distance': math.dist(initial['pos'], player_at),
        'player_health_before': start_health, 'player_health_after': after['player']['health'],
        'damage': damage, 'rendered_animation': playback, 'binary_sha256': binary_sha256,
        'actions_commit': os.environ['GITHUB_SHA'], **extras,
    })
    print(f'Verified {entity} using {source}, server-produced player damage and a timed visible attack')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('horizon', 'home', 'evidence'):
        parser.add_argument(name, type=lambda value: Path(value).resolve())
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--prepare', action='store_true')
    mode.add_argument('--boss', choices=ENCOUNTERS)
    args = parser.parse_args()
    sys.path.insert(0, str(args.horizon / 'tools' / 'horizon-aero-fixture'))
    from horizon_fixture import ctl_client, stop_process, wait_control
    from stand128 import require_runner

    require_runner(args.home, args.evidence)
    args.evidence.mkdir(parents=True, exist_ok=True)
    if args.prepare:
        prepare(args.horizon, args.home, args.evidence)
        return
    arena = args.home.parent / f'mowzie-{args.boss}'
    require_runner(arena)
    prepared = args.home.parent / 'horizon-game' / 'horizon-mods' / MOD
    shutil.copytree(prepared, arena / 'horizon-mods' / MOD)
    (arena / 'horizon-mods.txt').write_text(f'mod.{MOD}:true\n', encoding='utf-8')
    env = dict(os.environ, HORIZON_HOME=str(arena), HORIZON_NO_AUDIO='1', HORIZON_NO_DISCORD='1',
               HORIZON_LAUNCHER_NO_SELF_UPDATE='1', HORIZON_BOSS_ANIMATIONS_TRACE='1',
               HORIZON_MOWZIE_TRACE='1', RUST_LOG='info')
    for name in ('HORIZON_LAUNCHER_HOME', 'XDG_DATA_HOME', 'XDG_CONFIG_HOME', 'XDG_RUNTIME_DIR'):
        subdir = arena / name.lower()
        subdir.mkdir(mode=0o700)
        env[name] = str(subdir)
    for name in ('HORIZON_SERVER_STATES', 'HORIZON_GECKO_CONTROLLERS_CONFIG',
                 'HORIZON_BOSS_ANIMATIONS_CONFIG'):
        env.pop(name, None)

    executables = args.horizon / 'target' / 'fast'
    resources = args.horizon / '.local' / 'horizon-client' / '26.3'
    command = [executables / 'horizon-client', '--control', '--world', 'NativeMowzieProof',
               '--creative', '--test-terrain', '--offscreen', '--resources', resources,
               '--render-distance', '4', '--width', '1280', '--height', '720']
    log_path = args.evidence / f'mowzie-{args.boss}-client.log'
    with log_path.open('wb') as log:
        client = subprocess.Popen(command, cwd=arena, env=env, stdout=log, stderr=subprocess.STDOUT)
        ctl = ctl_client(executables, env, arena)

        def wait(label, predicate, timeout, *, reader=lambda: ctl('status', timeout=5), interval=0.4):
            return wait_control(client, args.evidence, f'mowzie-{args.boss}-{label}',
                                reader, predicate, timeout, interval=interval)

        try:
            play(ctl, wait, args.boss, args.evidence, log_path, sha256(command[0]))
        finally:
            stop_process(client)


if __name__ == '__main__':
    main()
