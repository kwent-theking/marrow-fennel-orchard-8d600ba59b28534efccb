"""Verify native Gecko animation and combat with a real Horizon client."""

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time


MOD = 'bosses_of_mass_destruction'
BOMD_FILE = 'BOMD-NeoForge-1.21-1.3.3.jar'
BOMD_URL = f'https://cdn.modrinth.com/data/hFUzfDsn/versions/snhDYBxP/{BOMD_FILE}'
BOMD_BYTES = 1952017
BOMD_SHA256 = '93da8753a00229e41c5ed399e6cf849737e7bd9b4109d5d8e4ad3a20136deb82'
BOMD_SHA512 = ('29a35ed7ce6d0832614b526295f33c3b92a136c1c235ccea3ce0312543e05ee7353'
               'd22e4814cbad884824e4381d32a7835e73d72d06c0fed53a9f5fc6b275951')
Y = 181
SLOWNESS_TICKS = 100
SLOWNESS_AMPLIFIER = 2


def sha256(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def prepare_boss_assets(horizon, home, evidence):
    from client128 import game_files
    from stand128 import download, require_runner

    require_runner(home, evidence)
    mods = home / 'mods'
    mods.mkdir(parents=True, exist_ok=True)
    jar = mods / BOMD_FILE
    download(BOMD_URL, jar, BOMD_SHA256, BOMD_BYTES)
    with jar.open('rb') as stream:
        if hashlib.file_digest(stream, 'sha512').hexdigest() != BOMD_SHA512:
            raise RuntimeError('BOMD SHA-512 does not match the pinned source')

    game, server_jar = game_files(horizon)
    binaries = horizon / 'target' / 'fast'
    resources = horizon / '.local' / 'horizon-client' / '26.3'
    work = home.parent / 'boss-client-port'
    client_mods = home.parent / 'horizon-game' / 'horizon-mods'
    client_mods.mkdir(parents=True, exist_ok=True)
    with (evidence / 'gecko-prepare.log').open('wb') as log:
        def step(*cmd):
            subprocess.run(cmd, cwd=horizon, stdout=log, stderr=subprocess.STDOUT,
                           check=True, timeout=600)

        step(binaries / 'horizon-prepare', '--prepare', '--root', horizon,
             '--minecraft-dir', game, '--server-jar', server_jar)
        porter = binaries / 'horizon-port-pack'
        step(porter, 'import', home, work)
        step(porter, 'inventory', work, '--offline')
        step(porter, 'carry', work, '--resources', resources, MOD)

    carried = work / 'mods' / MOD / 'carry'
    if not (carried / 'horizon-mod.toml').is_file():
        raise RuntimeError('The pinned BOMD mod did not produce a carry directory')
    assets = carried / 'assets' / MOD
    required = [assets / suffix for boss in ('gauntlet', 'lich') for suffix in (
        f'geo/{boss}.geo.json', f'animations/{boss}.animation.json',
        f'textures/entity/{boss}.png',
    )]
    if missing := [p.name for p in required if not p.is_file()]:
        raise RuntimeError(f'Missing original Gecko assets: {missing}')
    (evidence / 'gecko-inputs.json').write_text(json.dumps({
        'jar_sha256': BOMD_SHA256,
        'assets': {p.relative_to(assets).as_posix(): sha256(p) for p in required},
    }, indent=2) + '\n', encoding='utf-8')
    shutil.move(carried, client_mods / MOD)


def animation_trace(log_path, boss_id, boss_type):
    entries = []
    for line in log_path.read_text(encoding='utf-8', errors='replace').splitlines():
        if 'boss_animation {' not in line:
            continue
        try:
            sample = json.loads(line.split('boss_animation ', 1)[1])
        except json.JSONDecodeError:
            # The client may be writing the last line while the fixture reads.
            continue
        if sample.get('id') == boss_id and sample.get('boss') == boss_type:
            entries.append(sample)
    return entries


def visible_motion(samples):
    first = {}
    for index, sample in enumerate(samples):
        bone = sample.get('bone')
        transform = sample.get('transform')
        seconds = sample.get('seconds')
        if (not isinstance(bone, str) or not bone or bone.casefold() == 'root'
                or not isinstance(transform, list) or len(transform) != 9
                or not all(isinstance(n, (int, float)) and math.isfinite(n) for n in transform)
                or not isinstance(seconds, (int, float)) or not math.isfinite(seconds)):
            continue
        # A repeat of the same keyframe, a different bone, or a changed clip
        # alone does not establish motion of a model bone within one clip.
        key = (sample['clip'], bone)
        previous = first.setdefault(key, index)
        earlier = samples[previous]
        if (sample['tick'] > earlier['tick'] and seconds > earlier['seconds']
                and any(abs(a - b) > 1e-4 for a, b in zip(transform, earlier['transform']))):
            return earlier, sample
    return None


def verify_trace(entries, expected_idle, expected_windup, expected_strike, hit_window,
                 projectile_seen_tick=None):
    def includes(entry, phases, clips):
        return entry.get('phase') in phases and entry.get('clip') in clips

    idle = [i for i, row in enumerate(entries) if includes(row, {'idle'}, {expected_idle})]
    if not idle:
        return None
    for i in range(idle[0] + 1, len(entries)):
        if not includes(entries[i], {'windup'}, expected_windup):
            continue
        for j in range(i + 1, len(entries)):
            if entries[j].get('phase') in {'idle', 'recovery', 'death'}:
                break
            if not includes(entries[j], {'strike'}, expected_strike):
                continue
            strike_tick = entries[j]['server_phase_tick']
            if projectile_seen_tick is None:
                timed = hit_window[0] <= strike_tick <= hit_window[1]
            else:
                # Polling may miss the projectile that dealt the first damage.
                # In that case this release is for the next observed missile.
                timed = (0 <= projectile_seen_tick - strike_tick <= 18
                         and (projectile_seen_tick > hit_window[1]
                              or 0 <= hit_window[1] - strike_tick <= 40))
            if (entries[j]['tick'] <= entries[i]['tick']
                    or strike_tick <= entries[i]['server_phase_tick'] or not timed):
                continue
            for k in range(j + 1, len(entries)):
                recovery = entries[k]
                if recovery.get('phase') in {'windup', 'death'}:
                    break
                if not includes(recovery, {'idle', 'recovery'}, {expected_idle}):
                    continue
                if recovery['tick'] <= entries[j]['tick']:
                    continue
                motion = visible_motion(entries[i:k])
                if motion:
                    return {
                        'idle': entries[idle[0]], 'windup': entries[i],
                        'strike': entries[j], 'recovery': recovery, 'visible_motion': motion,
                        'hit_world_tick_window': hit_window, 'projectile_seen_tick': projectile_seen_tick,
                    }
                break
            break
    return None


def active_slowness(player):
    return next((effect for effect in player['effects']
                 if effect['id'] in ('slowness', 'minecraft:slowness')), None)


def lich_survival(ctl, wait, snapshot, before, evidence, prefix):
    if active_slowness(before['player']) is not None:
        raise RuntimeError('The player already had Slowness before the Lich attack')
    samples = []
    hover_since = None
    first_health_loss_tick = None
    first_blue_fireball_tick = None
    first_slowness = None

    def sample():
        state = snapshot()
        state['simulation'] = ctl('simulation', timeout=5)
        return state

    def ranged_hit(state):
        nonlocal hover_since, first_health_loss_tick, first_blue_fireball_tick, first_slowness
        if state['creative']:
            return False
        boss, player = state['boss'], state['player']
        if boss is None or boss['id'] != before['boss']['id']:
            raise RuntimeError('The Lich disappeared or was replaced during the encounter')
        height = boss['pos'][1] - Y
        distance = math.dist(boss['pos'][::2], player['position'][::2])
        simulation = state['simulation']
        tick = simulation['game_time']
        blue_fireballs = [p for p in simulation['projectiles']
                          if p['kind'] == 'BlueFireball' and not p['player_owned']]
        slowness = active_slowness(player)
        samples.append({
            'tick': tick, 'height_above_floor': height, 'horizontal_distance': distance,
            'on_ground': boss['on_ground'], 'target': boss['target'], 'health': player['health'],
            'blue_fireballs': blue_fireballs, 'slowness': slowness,
        })
        if blue_fireballs and first_blue_fireball_tick is None:
            first_blue_fireball_tick = tick
        if player['health'] < before['player']['health'] and first_health_loss_tick is None:
            first_health_loss_tick = tick
        if slowness is not None:
            if (first_health_loss_tick is None or slowness['amplifier'] != SLOWNESS_AMPLIFIER
                    or not 0 < slowness['duration_ticks'] <= SLOWNESS_TICKS):
                raise RuntimeError(f'Unexpected Slowness during the Lich encounter: {slowness}')
            if first_slowness is None:
                first_slowness = {'tick': tick, **slowness}
        if not -0.25 <= height <= 6.5 or not distance > 8:
            raise RuntimeError('The Lich left its height bounds or came within melee range')
        if player['health'] <= 0:
            raise RuntimeError('The player died during the Lich encounter')
        # Allow the next volley when polling missed the projectile that caused the first damage.
        if (first_health_loss_tick is not None and first_blue_fireball_tick is None
                and tick - first_health_loss_tick >= 100):
            raise RuntimeError('The Lich trial reached 100 server ticks after the first player damage')
        if 3.5 <= height <= 6.5 and not boss['on_ground'] and boss['target'] == 'Player':
            if hover_since is None:
                hover_since = tick
        else:
            hover_since = None
        return (hover_since is not None and tick - hover_since >= 10
                and first_health_loss_tick is not None and first_blue_fireball_tick is not None
                and first_slowness is not None)

    try:
        after = wait('ranged-hit', ranged_hit, 50, reader=sample, interval=0.2)
    except RuntimeError as error:
        if first_blue_fireball_tick is None:
            raise RuntimeError(f'No authoritative BlueFireball observed during the Lich trial: {error}') from error
        raise
    finally:
        (evidence / f'{prefix}-flight.json').write_text(
            json.dumps(samples, indent=2, allow_nan=False) + '\n', encoding='utf-8',
        )
    damage = ctl('hurtlog')
    (evidence / f'{prefix}-damage.json').write_text(json.dumps(damage), encoding='utf-8')
    players = damage['players']
    hits = [hit for entry in players for hit in entry['hurts'] if hit['taken'] > 0]
    if (len(players) != 1 or not hits or not hits[0]['hurt']
            or hits[0]['source'] != 'minecraft:mob_projectile'):
        raise RuntimeError('First Lich damage must be an authoritative mob projectile hit')
    return after, damage, {
        'first_hurt': hits[0],
        'first_health_loss_world_tick': first_health_loss_tick,
        'first_health_loss_sample_tick': first_health_loss_tick,
        'first_blue_fireball_seen_tick': first_blue_fireball_tick,
        'first_slowness': first_slowness,
        'hover_ticks_observed': samples[-1]['tick'] - hover_since,
        'maximum_height_above_floor': max(sample['height_above_floor'] for sample in samples),
        'minimum_horizontal_distance': min(sample['horizontal_distance'] for sample in samples),
    }


def melee_hit(ctl, wait):
    previous = ctl('simulation')['game_time']

    def sample():
        nonlocal previous
        lower = previous
        previous = ctl('simulation')['game_time']
        damage = ctl('hurtlog')
        hits = [hit for entry in damage['players'] for hit in entry['hurts']
                if hit['source'] == 'minecraft:mob_attack' and hit['taken'] > 0]
        if not hits:
            return None
        upper = ctl('simulation')['game_time']
        if upper - lower > 20:
            raise RuntimeError(f'The melee hit observation spanned too many world ticks: {lower} to {upper}')
        return {'damage': damage, 'window': [lower, upper]}

    # HurtRecord.t is the player's damage clock. Bracket the same drain with
    # world-clock samples, which share an origin with the server animation cue.
    return wait('authoritative-melee-hit', lambda match: match is not None, 35,
                reader=sample, interval=0.05)


def encounter(ctl, wait, evidence, boss_name, prefix, log_path, binary_digest, override):
    ready = wait('integrated-world', lambda state: state.get('screen') == 'playing'
                 and (state.get('server') or {}).get('loaded'), 360)
    x, _, z = map(math.floor, ready['player']['position'])
    player = (x + 0.5, Y, z + 0.5)
    boss_type = f'{MOD}:{boss_name}'
    is_lich = boss_name == 'lich'
    spawn = (player[0] + (14 if is_lich else 7), Y, player[2])

    commands = [
        'difficulty normal',
        'gamerule spawn_mobs false',
        'gamerule natural_health_regeneration false',
        f'fill {x - 8} {Y - 1} {z - 8} {x + 15} {Y - 1} {z + 8} minecraft:smooth_stone',
        f'tp @s {player[0]} {Y} {player[2]}',
    ]
    for command in commands:
        ctl('command', command)
    wait('arena', lambda state: math.dist(state['player']['position'], player) < 0.3, 30)

    def current_boss():
        matches = [mob for mob in ctl('mobs', 24)['near'] if mob['kind'] == boss_type]
        if len(matches) > 1:
            raise RuntimeError('Multiple bosses spawned in the encounter')
        return matches[0] if matches else None

    summon = ctl('command', f'summon {boss_type} {spawn[0]} {Y} {spawn[2]}')
    (evidence / f'{prefix}-summon.json').write_text(json.dumps(summon), encoding='utf-8')

    def snapshot():
        state = ctl('status')
        if is_lich:
            # Agent state reads health and effects together. Control status
            # supplies the integrated server and creative-mode diagnostics.
            state['player'] = ctl('state')['player']
        state['boss'] = current_boss()
        return state

    initial = wait('boss-spawned', lambda state: state['boss'] is not None
                   and (state['server'].get('entities') or {}).get(boss_type, 0) == 1,
                   30, reader=snapshot)
    boss_id = initial['boss']['id']
    def trace():
        return animation_trace(log_path, boss_id, boss_type)

    expected_idle = 'float' if is_lich else 'idle'
    expected_windup = {'summon_missiles'} if is_lich else {'punch_start', 'punch_loop'}
    expected_strike = {'summon_missiles'} if is_lich else {'punch_stop'}
    bx, by, bz = initial['boss']['pos']
    ctl('look-at', bx, by + 1.2, bz)
    wait('visible-idle', lambda entries: any(row.get('phase') == 'idle'
         and row.get('clip') == expected_idle for row in entries), 15, reader=trace, interval=0.1)
    ctl('screenshot', evidence / f'{prefix}-idle.png', timeout=45)
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        sample = snapshot()
        if sample['player']['health'] != initial['player']['health'] or not sample['boss']:
            raise RuntimeError('Creative player lost health or the boss disappeared')
        if is_lich and (sample['boss']['target'] is not None
                        or math.dist(sample['boss']['pos'], spawn) > 1):
            raise RuntimeError('The idle Lich moved away from its spawn or targeted a creative player')
        time.sleep(0.25)
    before = snapshot()
    initial_distance = math.dist(before['boss']['pos'], before['player']['position'])
    if initial_distance < 5:
        raise RuntimeError('Boss approached the creative player before the survival trial')

    ctl('hurtlog')
    ctl('command', 'gamemode survival')
    flight = {}
    if is_lich:
        after, damage, flight = lich_survival(ctl, wait, snapshot, before, evidence, prefix)
        observed = flight['first_health_loss_world_tick']
        hit_window = [observed, observed]
    else:
        melee = melee_hit(ctl, wait)
        damage = melee['damage']
        hit_window = melee['window']
        after = wait('survival-hit', lambda state: state['boss'] is not None
                     and 0 < state['player']['health'] < before['player']['health'],
                     50, reader=snapshot)
        distance = math.dist(after['boss']['pos'], after['player']['position'])
        if after['boss']['id'] != before['boss']['id'] or initial_distance - distance < 1:
            (evidence / f'{prefix}-damage.json').write_text(json.dumps(damage), encoding='utf-8')
            raise RuntimeError('The same boss must approach and deal authoritative mob damage')

    (evidence / f'{prefix}-damage.json').write_text(
        json.dumps({'hit_world_tick_window': hit_window, **damage}, indent=2), encoding='utf-8')
    ctl('screenshot', evidence / f'{prefix}-attack.png', timeout=45)
    proof = wait('visible-recovery', lambda match: match is not None, 15,
                 reader=lambda: verify_trace(trace(), expected_idle, expected_windup, expected_strike,
                                             hit_window, flight.get('first_blue_fireball_seen_tick')),
                 interval=0.1)
    if is_lich:
        first_strike_seconds = proof['strike']['seconds']
        if override and not 1.0 <= first_strike_seconds < 1.39:
            raise RuntimeError(f'The Lich did not load the new clip timing: {first_strike_seconds}')
        if not override and first_strike_seconds < 1.4 - 1e-4:
            raise RuntimeError(f'The default Lich release started before the configured clip impact: {first_strike_seconds}')
    ctl('command', 'gamemode creative')
    ctl('screenshot', evidence / f'{prefix}-recovery.png', timeout=45)
    if not is_lich:
        ctl('command', f'kill @e[type={boss_type},limit=1]')
        death = wait('visible-death', lambda rows: any(row.get('phase') == 'death'
                     and row.get('clip') == 'death' for row in rows), 15, reader=trace, interval=0.1)
        proof['death'] = next(row for row in death if row.get('phase') == 'death'
                              and row.get('clip') == 'death')
    (evidence / f'{prefix}-animations.json').write_text(
        json.dumps(trace(), indent=2, allow_nan=False) + '\n', encoding='utf-8')
    distance_key = 'distance_after_observation' if is_lich else 'distance_after_first_hit'
    report = {
        'boss': boss_type, 'simulation': 'horizon-integrated-server',
        'creative_control_seconds': 3, 'boss_id': before['boss']['id'],
        'initial_distance': initial_distance,
        distance_key: math.dist(after['boss']['pos'], after['player']['position']),
        'player_health_before': before['player']['health'], 'player_health_after': after['player']['health'],
        'damage': damage, 'actions_commit': os.environ['GITHUB_SHA'],
        'binary_sha256': binary_digest, 'config_override': override,
        'rendered_animation': proof, **flight,
    }
    (evidence / f'{prefix}-gameplay-proof.json').write_text(
        json.dumps(report, indent=2, allow_nan=False) + '\n', encoding='utf-8',
    )
    print(f'Verified native animation and authoritative damage for {boss_type}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('horizon', 'server_home', 'evidence'):
        parser.add_argument(name, type=lambda value: Path(value).resolve())
    parser.add_argument('--boss', choices=['gauntlet', 'lich'], default='gauntlet')
    parser.add_argument('--prepare', action='store_true')
    parser.add_argument('--replay-config', action='store_true')
    args = parser.parse_args()
    sys.path.insert(0, str(args.horizon / 'tools' / 'horizon-aero-fixture'))
    from horizon_fixture import ctl_client, stop_process, wait_control
    from stand128 import require_runner

    if args.prepare:
        args.evidence.mkdir(parents=True, exist_ok=True)
        prepare_boss_assets(args.horizon, args.server_home, args.evidence)
        return
    if args.replay_config and args.boss != 'lich':
        parser.error('--replay-config exercises the Lich impact override')

    prefix = f'gecko-{args.boss}' + ('-replay' if args.replay_config else '')
    arena_home = args.server_home.parent / prefix
    require_runner(arena_home, args.evidence)
    args.evidence.mkdir(parents=True, exist_ok=True)
    prepared = args.server_home.parent / 'horizon-game' / 'horizon-mods' / MOD
    mods = arena_home / 'horizon-mods'
    shutil.copytree(prepared, mods / prepared.name)
    (arena_home / 'horizon-mods.txt').write_text(f'mod.{prepared.name}:true\n', encoding='utf-8')
    scratch = {}
    for name in ('HORIZON_LAUNCHER_HOME', 'XDG_DATA_HOME', 'XDG_CONFIG_HOME', 'XDG_RUNTIME_DIR'):
        folder = arena_home / name.lower()
        folder.mkdir(mode=0o700)
        scratch[name] = str(folder)
    scratch['HORIZON_LAUNCHER_TRASH'] = str(arena_home / 'trash')
    scratch['HORIZON_LAUNCHER_CLIPBOARD'] = str(arena_home / 'clipboard')
    scratch['HORIZON_LAUNCHER_DESKTOP'] = str(arena_home / 'desktop')
    env = dict(os.environ, **scratch, HORIZON_HOME=str(arena_home), HORIZON_NO_AUDIO='1',
               HORIZON_NO_DISCORD='1', HORIZON_LAUNCHER_NO_SELF_UPDATE='1',
               HORIZON_BOSS_ANIMATIONS_TRACE='1', RUST_LOG='info')
    env.pop('HORIZON_SERVER_STATES', None)
    env.pop('HORIZON_BOSS_ANIMATIONS_CONFIG', None)
    if args.replay_config:
        config = arena_home / 'proof-animations.json'
        config.write_text('{"lich":{"impact_seconds":1.0}}\n', encoding='utf-8')
        env['HORIZON_BOSS_ANIMATIONS_CONFIG'] = str(config)

    executables = args.horizon / 'target' / 'fast'
    resources = args.horizon / '.local' / 'horizon-client' / '26.3'
    command = [executables / 'horizon-client', '--control', '--world', 'NativeBossProof',
               '--creative', '--test-terrain', '--offscreen', '--resources', resources,
               '--render-distance', '4', '--width', '1280', '--height', '720']
    log_path = args.evidence / f'{prefix}-client.log'
    with log_path.open('wb') as log:
        client = subprocess.Popen(command, cwd=arena_home, env=env, stdout=log, stderr=subprocess.STDOUT)
        ctl = ctl_client(executables, env, arena_home)

        def wait(label, predicate, timeout, *, reader=lambda: ctl('status', timeout=5), interval=0.5):
            label = f'{prefix}-{label}'
            return wait_control(client, args.evidence, label, reader, predicate, timeout, interval=interval)

        try:
            encounter(ctl, wait, args.evidence, args.boss, prefix, log_path,
                      sha256(command[0]), args.replay_config)
        finally:
            stop_process(client)


if __name__ == '__main__':
    main()
