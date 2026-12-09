"""Verify 0704 boss combat and GeckoLib rendering over a native Horizon connection."""

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import time
from zipfile import ZipFile

import geckolib_gameplay as gecko
from native_mowzie_gameplay import (
    ENCOUNTERS, MOD, ORIGINAL_MODELS, Y, read_trace, sha256, verify_combat_trace, write_json,
)


PREFIX = 'mowzie-network'
GUEST = 'MowzieGuest'
SURVIVAL = 0
CREATIVE = 1
ARS = 'ars_nouveau'
ARS_JAR = 'ars_nouveau-1.21.1-5.13.3.jar'


def prepare_ars(horizon, assets, evidence, download):
    stand = Path(__file__).resolve().parent
    lock = json.loads((stand / 'pack.lock.json').read_text(encoding='utf-8'))
    entry, = [item for item in lock['files'] if item['file'] == ARS_JAR]
    sources = json.loads((stand / 'modrinth.sources.json').read_text(encoding='utf-8'))
    source = sources[ARS_JAR]
    if entry['jar_version'] != source['version'] or entry['jar_version'] != '5.13.3':
        raise RuntimeError('The Ars Nouveau stand input is not the pinned 0704 version')
    home = assets / 'ars-input'
    folder = home / 'mods'
    folder.mkdir(parents=True)
    jar = folder / ARS_JAR
    download(source['url'], jar, entry['sha256'], entry['bytes'])
    with jar.open('rb') as stream:
        if hashlib.file_digest(stream, 'sha512').hexdigest() != entry['sha512']:
            raise RuntimeError('The Ars Nouveau SHA-512 differs from the 0704 pack lock')
    porter = horizon / 'target' / 'fast' / 'horizon-port-pack'
    work = assets / 'ars-port'
    resources = horizon / '.local' / 'horizon-client' / '26.3'
    with (evidence / f'{PREFIX}-ars-prepare.log').open('wb') as output:
        for command in (
            ('import', home, work),
            ('inventory', work, '--offline'),
            ('carry', work, '--resources', resources, ARS),
        ):
            subprocess.run([porter, *command], cwd=horizon, stdout=output, stderr=subprocess.STDOUT,
                           check=True, timeout=180)
    carried = work / 'mods' / ARS / 'carry'
    required = ('geo/scribes_table.geo.json', 'geo/imbuement_chamber.geo.json',
                'animations/scribes_table_animations.json', 'animations/imbuement_chamber_animations.json',
                'textures/block/scribes_table.png', 'textures/block/imbuement_chamber.png',
                'geo/enchanters_gauntlet.geo.json', 'textures/item/enchanters_gauntlet.png')
    hashes = {}
    with ZipFile(jar) as original:
        for path in required:
            asset = f'assets/{ARS}/{path}'
            hashes[path] = hashlib.sha256(original.read(asset)).hexdigest()
            if not (carried / asset).is_file() or sha256(carried / asset) != hashes[path]:
                raise RuntimeError(f'The 0704 Ars Nouveau carry differs from the original asset: {path}')
    write_json(evidence / f'{PREFIX}-ars-inputs.json', {'jar_sha256': sha256(jar), 'assets': hashes})
    shutil.move(carried, assets / 'horizon-game' / 'horizon-mods' / ARS)


def loopback_port():
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        return listener.getsockname()[1]


class Console:
    def __init__(self, server, log):
        self.server = server
        self.log = log
        self.serial = 0

    def tell(self, *commands):
        self.server.stdin.write(('\n'.join(commands) + '\n').encode())
        self.server.stdin.flush()

    def wait_log(self, pattern, *, timeout=30, offset=0):
        regex = re.compile(pattern, re.MULTILINE)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self.log.open('rb') as log:
                log.seek(offset)
                text = log.read().decode('utf-8', 'replace')
            if regex.search(text):
                return text
            if self.server.poll() is not None:
                raise RuntimeError(f'Dedicated server stopped with exit {self.server.returncode}')
            time.sleep(0.05)
        raise RuntimeError(f'Dedicated server log did not show {pattern}')

    def reply(self, *commands):
        self.serial += 1
        marker = f'CI_MOWZIE_CONSOLE_{self.serial}_END'
        start = self.log.stat().st_size
        self.tell(*commands, f'say {marker}')
        return self.wait_log(re.escape(marker) + r'\s*$', offset=start)

    def health_and_time(self):
        reply = self.reply(f'data get entity {GUEST} Health', 'time query gametime')
        health = re.search(
            rf'{GUEST} has the following entity data: ([-+\d.eE]+)[fF]?\s*$', reply, re.MULTILINE,
        )
        clock = re.search(r'The (?:game )?time is (\d+)(?: tick\(s\)| ticks?)?\s*$', reply, re.MULTILINE)
        if health is None or clock is None:
            raise RuntimeError(f'No guest Health or game clock in dedicated console reply: {reply}')
        return float(health[1]), int(clock[1])


def configure_home(home, mods, *, guest):
    if guest:
        controllers, effects, provenance = gecko.configure(mods[gecko.MOD], home)
    for mod_id, prepared in mods.items():
        if not guest or mod_id != gecko.MOD:
            shutil.copytree(prepared, home / 'horizon-mods' / mod_id)
    (home / 'horizon-mods.txt').write_text(
        ''.join(f'mod.{mod_id}:true\n' for mod_id in mods), encoding='utf-8',
    )
    env = dict(os.environ, HORIZON_HOME=str(home), HORIZON_TELEMETRY_URL='off',
               HORIZON_NO_AUDIO='1', HORIZON_NO_DISCORD='1', HORIZON_LAUNCHER_NO_SELF_UPDATE='1',
               RUST_LOG='info')
    for variable in ('HORIZON_LAUNCHER_HOME', 'XDG_DATA_HOME', 'XDG_CONFIG_HOME', 'XDG_RUNTIME_DIR'):
        directory = home / variable.lower()
        directory.mkdir(mode=0o700)
        env[variable] = str(directory)
    for variable in ('HORIZON_SERVER_STATES', 'HORIZON_GECKO_CONTROLLERS_CONFIG',
                     'HORIZON_GECKO_EFFECTS_CONFIG', 'HORIZON_BOSS_ANIMATIONS_CONFIG', 'HORIZON_NET_REPORT'):
        env.pop(variable, None)
    if guest:
        env.update(HORIZON_GECKO_TRACE='1', HORIZON_BOSS_ANIMATIONS_TRACE='1',
                   HORIZON_GECKO_CONTROLLERS_CONFIG=str(controllers), HORIZON_GECKO_EFFECTS_CONFIG=str(effects))
        return env, provenance
    return env, None


def server_settings(home, port):
    properties = {
        'server-ip': '127.0.0.1',
        'server-port': str(port),
        'online-mode': 'false',
        'white-list': 'false',
        'level-type': r'minecraft\:flat',
        'generate-structures': 'false',
        'gamemode': 'creative',
        'difficulty': 'normal',
        'spawn-protection': '0',
        'view-distance': '4',
        'simulation-distance': '4',
        'pause-when-empty-seconds': '-1',
        'sync-chunk-writes': 'false',
    }
    (home / 'server.properties').write_text(
        ''.join(f'{key}={value}\n' for key, value in properties.items()), encoding='ascii',
    )
    (home / 'eula.txt').write_text('eula=true\n', encoding='ascii')


def scene(ctl, wait, console, boss, player_at, evidence, log):
    details = ENCOUNTERS[boss]
    entity = f'{MOD}:{boss}'
    selector = f'@e[type={entity},limit=1]'
    boss_at = (player_at[0] + details.distance, player_at[1], player_at[2])

    def status():
        return ctl('status', timeout=5)

    def game_tick():
        return ctl('simulation', timeout=5)['game_time']

    def mob():
        near = [row for row in ctl('mobs', 24)['near'] if row['kind'] == entity]
        if len(near) > 1:
            raise RuntimeError(f'Guest sees extra copies of {entity}')
        return near[0] if near else None

    console.reply(f'gamemode creative {GUEST}', f'effect clear {GUEST}',
                  f'effect give {GUEST} minecraft:instant_health 1 3 true',
                  f'tp {GUEST} {player_at[0]} {player_at[1]} {player_at[2]}',
                  f'summon {entity} {boss_at[0]} {boss_at[1]} {boss_at[2]}')
    ready = wait(f'{boss}-arena', status, lambda value: (
        value['server']['game_mode'] == CREATIVE and value['player']['health'] == 20
        and math.dist(value['player']['position'], player_at) < 0.4
        and value['server']['entities'].get(entity) == 1
    ), 35)
    observed = wait(f'{boss}-registered', mob, lambda row: row and row['health'] > 20, 25)
    entity_id = observed['id']
    bx, by, bz = observed['pos']
    ctl('look-at', bx, by + 1.3, bz)

    def trace():
        return read_trace(log, entity_id, entity)

    wait(f'{boss}-idle', trace, lambda rows: any(
        row['phase'] == 'idle' and row['clip'] == details.idle for row in rows
    ), 20)
    creative_tick = game_tick()

    def passive():
        if status()['player']['health'] != ready['player']['health'] or any(
            row['phase'] in {'waking', 'windup', 'strike'} for row in trace()
        ):
            raise RuntimeError(f'{entity} attacked prematurely')
        return game_tick()

    wait(f'{boss}-creative-control', passive, lambda tick: tick >= creative_tick + 22, 12)
    console.reply(f'gamemode survival {GUEST}')
    wait(f'{boss}-survival-mode', status, lambda value: value['server']['game_mode'] == SURVIVAL, 12)
    if details.provoke:
        pacifist_tick = game_tick()
        wait(f'{boss}-neutral-before-hit', passive, lambda tick: tick >= pacifist_tick + 22, 12)
        console.reply(f'damage {selector} 1 minecraft:player_attack by {GUEST}')
        wait(f'{boss}-provoked', mob, lambda row: row and row['health'] < observed['health'], 12)

    lower = game_tick()

    def damage():
        nonlocal lower
        health = status()['player']['health']
        now = game_tick()
        if 0 < health < ready['player']['health']:
            if not 0 <= now - lower <= 20:
                raise RuntimeError(f'Guest damage observation exceeded one second: {lower} to {now}')
            return (health, [lower, now])
        lower = now
        return None

    health, hit_window = wait(f'{boss}-guest-damage', damage, bool, 30, interval=0.06)
    server_health, server_time = console.health_and_time()
    if not 0 < server_health <= health < ready['player']['health']:
        raise RuntimeError(f'Guest and server disagree about damage from {entity}: {health}, {server_health}')
    if not hit_window[0] - 6 <= server_time <= hit_window[1] + 20:
        raise RuntimeError(f'Server clock does not agree with the guest for {entity}: {server_time}, {hit_window}')
    playback = wait(f'{boss}-network-combat-and-recovery',
                    lambda: verify_combat_trace(trace(), details, hit_window), bool, 25, interval=0.08)
    if (same := mob()) is None or same['id'] != entity_id:
        raise RuntimeError(f'Guest damage was not paired with the original tracked {entity}')
    console.reply(f'gamemode creative {GUEST}')
    ctl('screenshot', evidence / f'{PREFIX}-{boss}.png', timeout=45)
    console.reply(f'kill {selector}')
    death_clip = 'death_start' if boss == 'sculptor' else 'death'
    death = wait(f'{boss}-death-animation',
                 lambda: next((row for row in trace()
                              if row['phase'] == 'death' and row['clip'] == death_clip), None),
                 bool, 18, interval=0.06)
    playback['death'] = death
    wait(f'{boss}-removed', status, lambda value: value['server']['entities'].get(entity, 0) == 0, 25)
    return {'boss': entity, 'entity_id': entity_id,
            'animation_source': 'pinned-geckolib-clips' if boss in ORIGINAL_MODELS else 'native-rig',
            'guest_health_before': ready['player']['health'], 'guest_health_after': health,
            'dedicated_health_after': server_health, 'dedicated_sample_tick': server_time,
            'guest_hit_window': hit_window, 'rendered_animation': playback}


def held_geometry(ctl, wait, console, evidence, log, items):
    models = {}
    for namespace, item, posed in items:
        offset = log.stat().st_size
        item_id = f'{namespace}:{item}'
        console.reply(f'clear {GUEST}', f'give {GUEST} {item_id} 1')
        wait(f'{item}-received-and-selected', lambda: ctl('select', item_id), bool, 15)

        def trace():
            with log.open('rb') as stream:
                stream.seek(offset)
                for line in stream:
                    _, marker, payload = line.partition(b'gecko_held_item ')
                    if not marker or not payload.endswith(b'\n'):
                        continue
                    sample = json.loads(payload)
                    if (sample['texture'] == f'{namespace}:item/{item}'
                            and sample['display'] == 'firstperson_righthand'
                            and sample['quads'] > 0 and (not posed or sample['posed_bones'] > 0)):
                        return sample
            return None

        models[item] = wait(f'{item}-rendered-held-geometry', trace, bool, 15)
        ctl('screenshot', evidence / f'{PREFIX}-{item}.png', timeout=45)
    console.reply(f'clear {GUEST}')
    return models


def ars_blocks(ctl, wait, console, player, evidence, log):
    x, y, z = map(math.floor, player)
    positions = {'scribes_table': [x + 2, y, z - 1], 'imbuement_chamber': [x + 2, y, z + 1]}
    offset = log.stat().st_size
    ctl('look-at', x + 2.5, y + 0.55, z + 0.5)
    console.reply(*(f'setblock {bx} {by} {bz} {ARS}:{block}'
                    for block, (bx, by, bz) in positions.items()))

    def traces():
        seen = {block: [] for block in positions}
        with log.open('rb') as stream:
            stream.seek(offset)
            for line in stream:
                _, marker, payload = line.partition(b'gecko_block ')
                if not marker or not payload.endswith(b'\n'):
                    continue
                sample = json.loads(payload)
                block = sample['id'].removeprefix(f'{ARS}:')
                if block in positions and sample['position'] == positions[block] and sample['vertices'] > 0:
                    seen[block].append(sample)
        return seen

    def visible(samples):
        still = any(row['clip'] == 'rest' for row in samples['scribes_table'])
        times = [row['seconds'] for row in samples['imbuement_chamber'] if row['clip'] == 'float']
        return still and len(times) >= 2 and max(times) - min(times) > 1e-4

    blocks = wait('ars-gecko-block-geometry-and-float', traces, visible, 20)
    ctl('screenshot', evidence / f'{PREFIX}-ars-blocks.png', timeout=45)
    return blocks


def worn_mask(ctl, wait, console, player, evidence, log):
    x, y, z = map(math.floor, player)
    item = f'{MOD}:umvuthana_mask_bliss'
    # Use a separate stand to exercise equipment sync and the rendering
    # layers while the guest's first-person camera observes the result.
    at = (x - 2.5, y, z + 0.5)
    offset = log.stat().st_size
    console.reply(f'summon minecraft:armor_stand {at[0]} {at[1]} {at[2]}',
                  f'item replace entity @e[type=minecraft:armor_stand,limit=1] armor.head with {item}')
    ctl('look-at', at[0], at[1] + 1.55, at[2])

    def trace():
        with log.open('rb') as stream:
            stream.seek(offset)
            for line in stream:
                _, marker, payload = line.partition(b'gecko_armor ')
                if not marker or not payload.endswith(b'\n'):
                    continue
                sample = json.loads(payload)
                if sample['item'] == item and sample['slot'] == 'head' and 'head' in sample['joints']:
                    return sample
        return None

    mask = wait('mowzie-gecko-worn-mask', trace, bool, 20)
    ctl('screenshot', evidence / f'{PREFIX}-worn-mask.png', timeout=45)
    return mask


def play(ctl, wait, console, address, evidence, log, *, with_ars, with_armor):
    ready = wait('joined', lambda: ctl('status', timeout=5), lambda value: (
        value['screen'] == 'playing' and value['player'] is not None
        and (state := value.get('server')) and state['address'] == address
        and state['name'] == GUEST and state['joined'] and state['loaded']
    ), 165)
    x, _, z = map(math.floor, ready['player']['position'])
    player = (x + 0.5, Y, z + 0.5)
    console.reply('gamerule spawn_mobs false', 'gamerule natural_health_regeneration false',
                  f'fill {x - 14} {Y - 1} {z - 12} {x + 18} {Y - 1} {z + 12} minecraft:smooth_stone')
    bosses = {}
    for boss in ENCOUNTERS:
        bosses[boss] = scene(ctl, wait, console, boss, player, evidence, log)
        write_json(evidence / f'{PREFIX}-{boss}-proof.json', bosses[boss])
    if len({proof['entity_id'] for proof in bosses.values()}) != len(ENCOUNTERS):
        raise RuntimeError('Dedicated encounters did not track distinct server entity IDs')
    models = held_geometry(ctl, wait, console, evidence, log, (
        (MOD, 'earthrend_gauntlet', True), (MOD, 'sculptor_staff', False),
    ))

    def remote_ctl(*args, timeout=15):
        if args[0] == 'command':
            reply = console.reply(f'execute as {GUEST} at @s run {args[1]}')
            lines = [line for line in reply.splitlines() if 'CI_MOWZIE_CONSOLE_' not in line]
            return {'command': args[1], 'response': lines}
        return ctl(*args, timeout=timeout)

    generic = gecko.run_scene(remote_ctl, wait, log, evidence / 'network-controllers')
    blocks = {}
    if with_ars:
        local_player = ctl('status', timeout=5)['player']['position']
        blocks = ars_blocks(ctl, wait, console, local_player, evidence, log)
        models.update(held_geometry(ctl, wait, console, evidence, log, ((ARS, 'enchanters_gauntlet', False),)))
    mask = None
    if with_armor:
        local_player = ctl('status', timeout=5)['player']['position']
        mask = worn_mask(ctl, wait, console, local_player, evidence, log)
    return bosses, models, generic, blocks, mask


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('horizon', 'asset_home', 'evidence'):
        parser.add_argument(name, type=lambda value: Path(value).resolve())
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--prepare-ars', action='store_true')
    mode.add_argument('--with-ars', action='store_true')
    parser.add_argument('--with-armor', action='store_true')
    args = parser.parse_args()
    sys.path.insert(0, str(args.horizon / 'tools' / 'horizon-aero-fixture'))
    from horizon_fixture import ctl_client, stop_process, wait_control
    from stand128 import download, require_runner

    assets = args.asset_home.parent
    arena = assets / PREFIX
    require_runner(arena, args.evidence)
    args.evidence.mkdir(exist_ok=True)
    if args.prepare_ars:
        prepare_ars(args.horizon, assets, args.evidence, download)
        return
    (args.evidence / 'network-controllers').mkdir()
    mods = {
        MOD: assets / 'horizon-game' / 'horizon-mods' / MOD,
        gecko.MOD: assets.parent / 'bosses' / 'horizon-game' / 'horizon-mods' / gecko.MOD,
    }
    if args.with_ars:
        mods[ARS] = assets / 'horizon-game' / 'horizon-mods' / ARS
    dedicated, guest = arena / 'dedicated', arena / 'guest'
    server_env, _ = configure_home(dedicated, mods, guest=False)
    guest_env, provenance = configure_home(guest, mods, guest=True)
    port = loopback_port()
    address = f'127.0.0.1:{port}'
    server_settings(dedicated, port)
    executables = args.horizon / 'target' / 'fast'
    client_binary = executables / 'horizon-client'
    resources = args.horizon / '.local' / 'horizon-client' / '26.3'
    common = [client_binary, '--resources', resources]
    server_log = args.evidence / f'{PREFIX}-server.log'
    guest_log = args.evidence / f'{PREFIX}-guest.log'
    with server_log.open('wb') as output:
        server = subprocess.Popen([*common, '--dedicated', '--nogui'], cwd=dedicated, env=server_env,
                                  stdin=subprocess.PIPE, stdout=output, stderr=subprocess.STDOUT)
        console = Console(server, server_log)
        try:
            console.wait_log(r'Done \(', timeout=165)
            with guest_log.open('wb') as output:
                client = subprocess.Popen([
                    *common, '--server', address, '--name', GUEST, '--control', '--offscreen',
                    '--render-distance', '4', '--width', '1280', '--height', '720',
                ], cwd=guest, env=guest_env, stdout=output, stderr=subprocess.STDOUT)
                ctl = ctl_client(executables, guest_env, guest)

                def wait(label, read, predicate, timeout, *, interval=0.1):
                    return wait_control(client, args.evidence, f'{PREFIX}-{label}', read,
                                        predicate, timeout, interval=interval)

                try:
                    bosses, models, generic, blocks, mask = play(
                        ctl, wait, console, address, args.evidence, guest_log, with_ars=args.with_ars,
                        with_armor=args.with_armor,
                    )
                finally:
                    stop_process(client)
        finally:
            if server.poll() is None:
                try:
                    console.tell('stop')
                    server.wait(timeout=15)
                except (BrokenPipeError, subprocess.TimeoutExpired):
                    stop_process(server)
    write_json(args.evidence / f'{PREFIX}-proof.json', {
        'simulation': 'horizon-dedicated-loopback', 'guest': GUEST, 'bosses': bosses,
        'guest_held_models': models, 'guest_geckolib_controllers': generic, 'controller_assets': provenance,
        'guest_ars_block_models': blocks, 'guest_worn_mask': mask,
        'binary_sha256': sha256(client_binary), 'actions_commit': os.environ['GITHUB_SHA'],
    })


if __name__ == '__main__':
    main()
