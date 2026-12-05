"""Prepare and drive the full Horizon client on the 128-mod runner."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

from horizon_fixture import ctl_client, server_console, stop_process, wait_control
from stand128 import PORT, configure_server, running_server, server_args


NAME = 'HorizonQA'
PANEL = (0, 182, 2)
SHAFT = (0, 180, 0)


def game_files(horizon):
    sys.path.insert(0, str(horizon / 'tools'))
    from lab import download

    game = Path.home() / '.minecraft'
    lock = json.loads((horizon / 'research-lock.json').read_text(encoding='utf-8'))['minecraft']
    pinned = lock['manifest_sha1']
    version_dir = game / 'versions' / '26.3'
    manifest = version_dir / '26.3.json'
    download(f'https://piston-meta.mojang.com/v1/packages/{pinned}/26.3.json', manifest, pinned)
    version = json.loads(manifest.read_text(encoding='utf-8'))
    client = version['downloads']['client']
    download(client['url'], version_dir / '26.3.jar', client['sha1'])
    server = version['downloads']['server']
    server_jar = version_dir / 'server.jar'
    download(server['url'], server_jar, server['sha1'])
    info = version['assetIndex']
    index = game / 'assets' / 'indexes' / f"{info['id']}.json"
    download(info['url'], index, info['sha1'])
    jobs = []
    for item in json.loads(index.read_text(encoding='utf-8'))['objects'].values():
        digest = item['hash']
        relative = f'{digest[:2]}/{digest}'
        jobs.append((f'https://resources.download.minecraft.net/{relative}', game / 'assets' / 'objects' / relative, digest))
    for library in version['libraries']:
        artifact = library.get('downloads', {}).get('artifact')
        rules = library.get('rules', [])
        matching = [rule['action'] for rule in rules if 'features' not in rule
                    and rule.get('os', {}).get('name') in (None, 'linux')]
        if artifact and (not rules or matching[-1:] == ['allow']):
            jobs.append((artifact['url'], game / 'libraries' / artifact['path'], artifact['sha1']))

    def fetch(job):
        for attempt in range(3):
            try:
                download(*job)
                return
            except OSError:
                if attempt == 2:
                    raise
                time.sleep(2 ** attempt)

    with ThreadPoolExecutor(max_workers=12) as pool:
        list(pool.map(fetch, dict.fromkeys(jobs)))
    return game, server_jar


def prepare(horizon, home, evidence, *, omit=(), include=()):
    game, server_jar = game_files(horizon)
    binaries = horizon / 'target' / 'fast'
    resources = horizon / '.local' / 'horizon-client' / '26.3'
    work = home.parent / 'client-port'
    client_home = home.parent / 'horizon-game'
    client_mods = client_home / 'horizon-mods'
    client_mods.mkdir(parents=True)
    with (evidence / 'prepare.log').open('w', encoding='utf-8') as log:
        def step(*cmd):
            subprocess.run(cmd, cwd=horizon, stdout=log, stderr=subprocess.STDOUT, check=True, timeout=1800)

        step(binaries / 'horizon-prepare', '--prepare', '--root', horizon,
             '--minecraft-dir', game, '--server-jar', server_jar)
        porter = binaries / 'horizon-port-pack'
        step(porter, 'import', home, work)
        step(porter, 'inventory', work, '--offline')
        records = json.loads((work / 'inventory.json').read_text(encoding='utf-8'))
        required = {'create', *include}
        wanted = [item['key'] for item in records if item.get('jar') and item['key'] not in omit and
                  (item.get('class') == 'content' or item['key'] in required | {'createbigcannons'})]
        if 'create' not in wanted:
            raise SystemExit('The locked Create JAR was not found by the importer')
        step(porter, 'carry', work, '--resources', resources, *wanted)
        step(porter, 'report', work)
    carried = []
    for path in sorted((work / 'mods').glob('*/carry')):
        if (path / 'horizon-mod.toml').is_file():
            shutil.move(path, client_mods / path.parent.name)
            carried.append(path.parent.name)
    if missing := required.difference(carried):
        raise SystemExit(f'No loadable content was carried for {sorted(missing)}')
    (client_home / 'horizon-mods.txt').write_text(''.join(f'mod.{key}:true\n' for key in carried), encoding='utf-8')
    (evidence / 'carried-mods.json').write_text(json.dumps(carried, indent=2), encoding='utf-8')
    print(f'Prepared {len(carried)} compatible client content mods', flush=True)


def export_states(horizon, home, evidence):
    sys.path.insert(0, str(horizon / 'tools'))
    os.environ['HORIZON_NEOFORGE'] = '21.1.265'
    import neoforge_oracle as oracle

    exporter = oracle.build(home)
    export_home = home.parent / 'registry-export'
    mods = export_home / 'mods'
    mods.mkdir(parents=True)
    (export_home / 'libraries').symlink_to(home / 'libraries', target_is_directory=True)
    for jar in (home / 'mods').glob('*.jar'):
        (mods / jar.name).symlink_to(jar)
    (mods / exporter.name).symlink_to(exporter)
    configure_server(export_home, port=0)
    states = export_home / 'server-states.tsv'
    with (evidence / 'registry-export.log').open('wb') as log:
        subprocess.run(['java', '-Xmx4G', f'-Dhorizon.oracle.stateids={states}', server_args(export_home), 'nogui'],
                       cwd=export_home, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                       timeout=900, check=True)
    if not all(path.is_file() and path.stat().st_size > 0 for path in (states, states.with_suffix('.registries.tsv'))):
        raise SystemExit('Server did not export block-state and registry tables')
    print('Exported server registry and block-state tables from the locked pack', flush=True)
    return states


def colors(path):
    from PIL import Image

    with Image.open(path) as source:
        frame = source.convert('RGB')
        width, height = frame.size
        if (width, height) != (1280, 720):
            raise SystemExit(f'Unexpected capture size: {width}x{height}')
        roi = frame.crop((width * 3 // 8, height // 3, width * 5 // 8, height * 2 // 3))
        pixels = list(roi.getdata())
    cyan = sum(g - r >= 18 and b - r >= 18 for r, g, b in pixels)
    orange = sum(r - g >= 24 and g - b >= 16 for r, g, b in pixels)
    return {'cyan': cyan, 'orange': orange, 'sampled': len(pixels)}


def play(horizon, home, evidence, states):
    binaries = horizon / 'target' / 'fast'
    resources = horizon / '.local' / 'horizon-client' / '26.3'
    client_home = home.parent / 'horizon-game'
    env = dict(os.environ, HORIZON_SERVER_STATES=str(states), XDG_RUNTIME_DIR=str(home.parent / 'runtime'))
    Path(env['XDG_RUNTIME_DIR']).mkdir(mode=0o700)
    command = [binaries / 'horizon-client', '--resources', resources, '--control', '--offscreen',
               '--render-distance', '4', '--width', '1280', '--height', '720']
    with (evidence / 'client.log').open('wb') as log:
        client = subprocess.Popen(command, cwd=client_home, env=env, stdout=log, stderr=subprocess.STDOUT)

        request = ctl_client(binaries, env, client_home)

        def ctl(*args, timeout=25):
            return request(*args, timeout=timeout)

        def wait(label, operation, acceptable, timeout=180):
            return wait_control(client, evidence, label, operation, acceptable, timeout,
                                interval=3, timeout_filename='last-control.json')

        def capture(filename):
            path = evidence / filename
            ctl('screenshot', path, timeout=60)
            if not path.is_file() or path.stat().st_size < 8192:
                raise SystemExit(f'Missing render capture: {filename}')
            return colors(path)

        try:
            wait('title', lambda: ctl('status', timeout=8), lambda value: value.get('screen') == 'title', timeout=1800)
            with running_server(home, evidence) as server:
                tell = server_console(server, evidence / 'server.log').tell
                tell('forceload add -16 -16 16 16', 'time set 6000', 'gamerule doDaylightCycle false', 'weather clear')
                time.sleep(30)
                ctl('connect', f'127.0.0.1:{PORT}', NAME, timeout=70)
                def playing(value):
                    remote = value.get('server') or {}
                    renderer = value.get('renderer') or {}
                    return (value.get('screen') == 'playing' and remote.get('joined') and remote.get('loaded')
                            and remote.get('chunks', 0) > 0
                            and renderer.get('drawn_sections', 0) > 0 and renderer.get('backend') == 'Vulkan')
                joined = wait('rendered multiplayer terrain', lambda: ctl('status'), playing, timeout=420)
                capture('01-joined.png')
                tell('fill -8 179 -9 8 179 4 minecraft:smooth_stone', 'fill -3 180 2 3 184 2 minecraft:cyan_concrete',
                     'setblock 0 180 0 create:shaft[axis=y]', f'gamemode creative {NAME}',
                     f'tp {NAME} 0.5 180 -6.5 0 0')
                def block_at(position, block):
                    return wait(block, lambda: ctl('block', *position), lambda value: value.get('block') == block)
                block_at(PANEL, 'minecraft:cyan_concrete')
                shaft = block_at(SHAFT, 'create:shaft')
                ctl('look-at', '0.5', '182', '2.5')
                time.sleep(4)
                before = capture('02-panel-cyan.png')
                tell('fill -3 180 2 3 184 2 minecraft:orange_concrete')
                block_at(PANEL, 'minecraft:orange_concrete')
                time.sleep(4)
                after = capture('03-panel-orange.png')
                proof = {'joined': joined, 'create_shaft': shaft, 'before': before, 'after': after}
                (evidence / 'render-summary.json').write_text(json.dumps(proof, indent=2), encoding='utf-8')
                if before['cyan'] - after['cyan'] < 1500 or after['orange'] - before['orange'] < 1500:
                    raise SystemExit('The rendered panel did not show the server-driven colour change')
                print(f"Horizon joined and drew {joined['renderer']['drawn_sections']} terrain sections", flush=True)
                print(f"Display verified by server-driven cyan/orange panel and Create shaft state: {before}, {after}", flush=True)
        finally:
            stop_process(client, timeout=15)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['prepare', 'play'])
    parser.add_argument('horizon', type=lambda path: Path(path).resolve())
    parser.add_argument('home', type=lambda path: Path(path).resolve())
    parser.add_argument('evidence', type=lambda path: Path(path).resolve())
    args = parser.parse_args()
    if args.action == 'prepare':
        prepare(args.horizon, args.home, args.evidence)
    else:
        play(args.horizon, args.home, args.evidence, export_states(args.horizon, args.home, args.evidence))


if __name__ == '__main__':
    main()
