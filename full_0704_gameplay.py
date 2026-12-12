"""Run reproducible 0704 beta checks in a disposable Horizon world."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import time
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tomllib

import native_aero_gameplay as native_aero
import native_generic_gameplay as generic_mobs
import native_model_dump_gameplay as model_dump
import native_mowzie_gameplay as mowzie
import native_press_gameplay as press
import native_void_blossom_gameplay as void_blossom
from network_mowzie_gameplay import Console, GUEST, loopback_port, scene as network_boss, server_settings


REQUIRED = {'create', 'aeronautics', 'bosses_of_mass_destruction', 'mowziesmobs'}
PROPELLER = 'aeronautics:propeller_bearing'
STOCK_BLADE = 'aeronautics:andesite_propeller'
WRENCH = 'create:wrench'
CREATIVE_TAB_PREFIX = 'creative-tab-mod:'
DISPLAY_SLOT = 900


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, allow_nan=False) + '\n', encoding='utf-8')


def read_profile(home):
    profile = read_json(home / 'full-0704-roster.json')
    rows = profile['required']
    states = {'carried', 'omitted'}
    if (profile['schema'] != 1 or profile['profile'] != '0704' or not rows
            or not all(row['state'] in states for row in rows)
            or len({row['id'] for row in rows}) != len(rows)):
        raise ValueError('Invalid 0704 roster')
    enabled = {row['id'] for row in rows if row['state'] == 'carried'}
    if not REQUIRED.issubset(enabled):
        raise ValueError(f'Missing gameplay targets from the carried roster: {sorted(REQUIRED - enabled)}')
    installed = {}
    for path in (home / 'horizon-mods').iterdir():
        manifest = path / 'horizon-mod.toml'
        if not manifest.is_file():
            raise ValueError(f'Unrecognised carried package: {path.name}')
        with manifest.open('rb') as stream:
            mod = tomllib.load(stream)
        mod_id = mod['id']
        if mod_id in installed:
            raise ValueError(f'Duplicate carried ID: {mod_id}')
        installed[mod_id] = mod['version']
    if installed.keys() != enabled:
        raise ValueError(f'Carried ID mismatch: absent={sorted(enabled - installed.keys())}; '
                         f'extra={sorted(installed.keys() - enabled)}')
    configured = set((home / 'horizon-mods.txt').read_text(encoding='utf-8').splitlines())
    if configured != {f'mod.{mod_id}:true' for mod_id in enabled}:
        raise ValueError('Explicit enabled configuration differs from the carried IDs')
    for row in rows:
        if row['state'] == 'carried' and installed[row['id']] != row['version']:
            raise ValueError(f'Carried version differs for {row["id"]}')
    return profile


def loaded_registry(home, profile):
    # These are written by the game when it has accepted and merged a profile.
    root = home / '.horizon-cache' / 'mod-content'
    namespaces = set(read_json(root / 'horizon-mod-content.json'))
    registries = read_json(root / 'registries.json')
    registered = {kind: set(registries[f'minecraft:{kind}']['entries'])
                  for kind in ('item', 'block', 'entity_type')}
    expected_creative = {name.partition(':')[0] for name in registered['item'] & registered['block']
                         if not name.startswith('minecraft:')}
    item_namespaces = {name.partition(':')[0] for name in registered['item']
                       if not name.startswith('minecraft:')}
    observed = {}
    problems = []
    for row in profile['required']:
        if row['state'] != 'carried':
            observed[row['id']] = {'state': 'omitted', 'reason': row['reason']}
            continue
        missing_namespaces = sorted(set(row['namespaces']) - namespaces)
        missing_items = sorted(set(row['items']) - registered['item'])
        missing_blocks = sorted(set(row['blocks']) - registered['block'])
        observed[row['id']] = {
            'state': 'registered' if not any((missing_namespaces, missing_items, missing_blocks))
            else 'registry_mismatch',
            'version': row['version'],
            'expected_namespaces': row['namespaces'],
            'observed_namespaces': sorted(set(row['namespaces']) & namespaces),
            'items_verified': sorted(set(row['items']) & registered['item']),
            'blocks_verified': sorted(set(row['blocks']) & registered['block']),
            'missing_namespaces': missing_namespaces,
            'missing_items': missing_items,
            'missing_blocks': missing_blocks,
        }
        if observed[row['id']]['state'] == 'registry_mismatch':
            problems.append(row['id'])
    warnings_path = root / 'horizon-mod-content-warnings.txt'
    value = {
        'namespaces': sorted(namespaces),
        'registered_nonvanilla': {kind: sum(not name.startswith('minecraft:') for name in entries)
                                 for kind, entries in registered.items()},
        'mod_rows': observed,
        'registry_mismatches': problems,
        'item_namespaces': sorted(item_namespaces),
        'expected_placeable_namespaces': sorted(expected_creative),
        'content_warnings': warnings_path.read_text(encoding='utf-8').splitlines()
        if warnings_path.exists() else [],
    }
    return value


def widgets(frame):
    return {widget['id']: widget for widget in frame['widgets']}


def creative_tabs(ctl, wait, evidence, registry, *, screenshot='full-0704-creative.png'):
    ctl('open-inventory')
    frame = wait('creative-inventory', lambda: ctl('ui'), lambda ui: any(
        node.startswith('creative-tab-') for node in widgets(ui)), timeout=25)
    observations = {}
    errors = {}
    prior_pages = set()

    def fingerprint(ui):
        return tuple(sorted(node for node in widgets(ui) if node.startswith('creative-tab-')))

    try:
        while True:
            key = fingerprint(frame)
            if key in prior_pages:
                raise ValueError(f'Repeated creative page: {key}')
            prior_pages.add(key)
            for tab in (node for node in key if node.startswith(CREATIVE_TAB_PREFIX)):
                namespace = tab.removeprefix(CREATIVE_TAB_PREFIX)
                try:
                    ctl('click', tab)
                    frame = wait(
                        f'creative-{namespace}', lambda: ctl('ui'),
                        lambda ui: widgets(ui).get(tab, {}).get('selected', False),
                        timeout=8, interval=0.12)
                    samples = []
                    for node in frame['widgets']:
                        item = (node.get('stack') or {}).get('item')
                        if (node['id'].startswith('slot-') and node['id'][5:].isdigit()
                                and int(node['id'][5:]) >= DISPLAY_SLOT and item):
                            samples.append(item)
                    if not samples or any(not item.startswith(namespace + ':') for item in samples):
                        errors[namespace] = 'Empty tab or it displayed items from another namespace'
                    elif namespace == 'aeronautics' and STOCK_BLADE not in samples:
                        errors[namespace] = 'The stock andesite propeller is missing from the Aeronautics tab'
                    observations[namespace] = {'label': widgets(frame)[tab].get('label'),
                                               'page': len(prior_pages), 'first_items': samples}
                except (RuntimeError, ValueError, KeyError) as err:
                    errors[namespace] = str(err)
            if len(prior_pages) == 2:
                ctl('screenshot', evidence / screenshot, timeout=45)
            if 'creative-page-next' not in widgets(frame):
                break
            ctl('click', 'creative-page-next')
            frame = wait('next-creative-page', lambda: ctl('ui'),
                         lambda ui: fingerprint(ui) != key, timeout=10, interval=0.12)
    finally:
        ctl('key', 'esc', 'tap')
    return {
        'pages': len(prior_pages), 'namespace_tabs': observations,
        'unseen_placeable_namespaces': sorted(set(registry['expected_placeable_namespaces'])
                                             - observations.keys()),
        'item_only_namespaces_without_creative_tab': sorted(set(registry['item_namespaces'])
                                                            - observations.keys()),
        'tab_errors': errors,
    }


def converted_recipe(ctl, wait, home, evidence, *, console=None):
    """Craft the Create: Food samples the prepare pass made loadable: one
    with tag ingredients and one with item ingredients. With a console the
    dedicated server runs the commands and decides the result slot."""
    samples = read_json(home / 'full-0704-recipe-sample.json')
    target = GUEST if console is not None else '@s'

    def command(value):
        if console is not None:
            console.reply(value)
        else:
            ctl('command', value)

    report = {}
    for kind in ('tagged', 'plain'):
        sample = samples.get(kind)
        if sample is None:
            continue
        name = kind if console is None else f'dedicated-{kind}'
        try:
            report[kind] = craft_sample(ctl, wait, sample, evidence, name, command, target)
        except Exception as error:
            report[kind] = {'sample': sample, 'error': f'{type(error).__name__}: {error}'}
        finally:
            clear_after_craft(ctl, wait, command, target, name)
    failed = [kind for kind, row in report.items() if 'error' in row]
    if failed or not report:
        raise RuntimeError(f'Converted recipes did not craft: {json.dumps(report)[:1500]}')
    return report


def clear_after_craft(ctl, wait, command, target, name):
    # Closing the screen hands the crafting grid back to the inventory. On a
    # dedicated server that close packet can land after a console `clear`, so
    # wait for the screen to go, let the server catch up, and clear until empty.
    try:
        ctl('close')
    except ValueError:
        pass
    wait(f'recipe-{name}-closed', lambda: ctl('status'), lambda s: s['screen'] == 'playing')
    time.sleep(1.0)
    for attempt in range(3):
        command(f'clear {target}')
        try:
            wait(f'recipe-{name}-cleared-{attempt}', lambda: ctl('inventory'),
                 lambda x: not any(x['counts'].values()), timeout=5)
        except RuntimeError:
            continue
        time.sleep(1.0)
        if not any(ctl('inventory')['counts'].values()):
            break
    else:
        raise RuntimeError(f'Recipe leftovers stayed after clear: {ctl("inventory")["counts"]}')
    command(f'gamemode creative {target}')


def craft_sample(ctl, wait, sample, evidence, kind, command, target):
    for value in (f'gamemode survival {target}', f'clear {target}',
                  f'effect give {target} minecraft:instant_health 1 10'):
        command(value)
    for item in sample['inputs']:
        command(f'give {target} {item} 1')
    wait(f'recipe-{kind}-inputs', lambda: ctl('inventory'),
         lambda x: all(x['counts'].get(item, 0) >= 1 for item in sample['inputs']))
    ctl('open-inventory')
    menu = wait(f'recipe-{kind}-inventory', lambda: ctl('menu'),
                lambda m: m['screen'] == 'inventory'
                and {s['stack']['item'] for s in m['slots'] if s['slot'] < 36} >= set(sample['inputs']))
    held = {s['stack']['item']: s['slot'] for s in menu['slots'] if s['slot'] < 36}
    for cell, item in enumerate(sample['inputs']):
        ctl('click-slot', held[item])
        ctl('click-slot', 100 + cell)
    try:
        crafted = wait(f'recipe-{kind}-result', lambda: ctl('menu'),
                       lambda m: any(s['slot'] == 200 and s['stack']['item'] == sample['result']
                                     for s in m['slots']), timeout=10)
    except RuntimeError:
        write_json(evidence / f'full-0704-recipe-{kind}-menu.json', ctl('menu'))
        ctl('screenshot', evidence / f'full-0704-recipe-{kind}.png', timeout=45)
        raise
    ctl('click-slot', 200, 'shift')
    taken = wait(f'recipe-{kind}-taken', lambda: ctl('inventory'),
                 lambda x: x['counts'].get(sample['result'], 0) >= 1, timeout=10)
    return {'sample': sample, 'result_slot': next(s for s in crafted['slots'] if s['slot'] == 200),
            'inventory_count': taken['counts'][sample['result']]}

def aeronautics_parts(ctl, wait):
    # Preserve the independent bearing placement check.
    pos = (2, 181, 1)
    for command in ('gamemode creative', 'clear @s', 'tp @s 0.5 181 -2.5',
                    f'give @s {PROPELLER} 1'):
        ctl('command', command)
    wait('aeronautics-stock-item', lambda: ctl('inventory'),
         lambda x: x['counts'].get(PROPELLER) == 1)
    result = ctl('select', PROPELLER)
    if result['held']['item'] != PROPELLER:
        raise ValueError(f'Mismatched propeller item: {result}')
    placement = ctl('command', f'setblock {" ".join(map(str, pos))} {PROPELLER}[facing=up]')
    observed = wait('aeronautics-stock-block', lambda: ctl('block', *pos),
                    lambda x: x['block'] == PROPELLER)
    ctl('command', f'setblock {" ".join(map(str, pos))} minecraft:air')
    wait('aeronautics-stock-block-removal', lambda: ctl('block', *pos),
         lambda x: x['block'] == 'minecraft:air')
    ctl('command', 'clear @s')
    return {'held': result['held'], 'setblock': placement, 'observed_block': observed}


def server_probe(console, evidence, label, *commands, note=None):
    # Diagnostic only: record what the dedicated server itself sees. A probe never changes a verdict.
    if console is None:
        return
    try:
        reply = console.reply(*commands)
    except Exception as error:  # noqa: BLE001
        reply = f'probe failed: {error!r}'
    row = {'label': label, 'at': time.time(), 'commands': commands, 'reply': reply, 'note': note}
    with (evidence / 'full-0704-dedicated-server-probes.jsonl').open('a', encoding='utf-8') as stream:
        stream.write(json.dumps(row, default=str) + '\n')


def runner_facts(evidence, mode):
    # Diagnostic only: which machine ran this leg.
    facts = {'cpu_count': os.cpu_count(), 'load_average': os.getloadavg()}
    try:
        cpuinfo = Path('/proc/cpuinfo').read_text(encoding='utf-8')
        facts['cpu_models'] = sorted(set(re.findall(r'^model name\s*:\s*(.+)$', cpuinfo, re.MULTILINE)))
        meminfo = Path('/proc/meminfo').read_text(encoding='utf-8')
        facts['mem_total'] = re.search(r'^MemTotal:\s*(.+)$', meminfo, re.MULTILINE)[1]
    except (OSError, TypeError):
        pass
    write_json(evidence / f'full-0704-{mode}-runner.json', facts)


def aeronautics_blade(ctl, wait, pos, *, console=None, probe=None):
    probe = probe or (lambda *_args, **_kwargs: None)
    block_at = f'data get block {pos[0]} {pos[1]} {pos[2]}'
    held_by_guest = (f'data get entity {GUEST} SelectedItem', f'data get entity {GUEST} SelectedItemSlot',
                     f'data get entity {GUEST} Pos')
    inventory_of_guest = f'data get entity {GUEST} Inventory'
    abilities_of_guest = f'data get entity {GUEST} abilities'
    x, y, z = pos
    motor = (x - 2, y, z)
    shaft = (x - 1, y, z)
    player = (x + 3.5, y - 1.0, z + 0.5)
    target = GUEST if console is not None else '@s'

    def coordinates(location):
        return ' '.join(map(str, location))

    def command(*commands):
        if console is not None:
            console.reply(*commands)
        else:
            for value in commands:
                ctl('command', value)

    forward = f'{STOCK_BLADE}[facing=east,reversed=false]'
    reverse = f'{STOCK_BLADE}[facing=east,reversed=true]'
    command(
        f'gamemode creative {target}',
        f'clear {target}',
        f'fill {x - 3} {y - 2} {z - 2} {x + 4} {y - 2} {z + 2} minecraft:smooth_stone',
        f'tp {target} {coordinates(player)}',
        f'give {target} {STOCK_BLADE} 1',
        f'give {target} {WRENCH} 1',
    )
    wait('aeronautics-blade-player', lambda: ctl('status'),
         lambda value: value['player']['position'] == list(player))
    press.expect_inventory(ctl, wait, 'aeronautics-blade-inventory', {STOCK_BLADE: 1, WRENCH: 1})
    probe('blade-inventory', inventory_of_guest, abilities_of_guest, note=ctl('inventory'))
    held = ctl('select', STOCK_BLADE)['held']
    probe('blade-select-stock', *held_by_guest, note=held)
    if held['item'] != STOCK_BLADE:
        raise RuntimeError(f'Expected to hold the stock blade, observed {held}')
    command(
        f'setblock {coordinates(motor)} create:creative_motor[facing=east]',
        f'setblock {coordinates(shaft)} minecraft:smooth_stone',
        f'setblock {coordinates(pos)} minecraft:air',
    )

    def expect_blade(label, state, rpm):
        return wait(label, lambda: ctl('block', *pos),
                    lambda block: block['state'] == state and block.get('kinetic_rpm') == rpm)

    wait('aeronautics-blade-support', lambda: ctl('block', *shaft),
         lambda block: block['block'] == 'minecraft:smooth_stone')
    placement = ctl('interact', *shaft, 'east')
    probe('blade-placement-click', block_at, *held_by_guest, note=placement)
    idle = expect_blade('aeronautics-blade-detached', forward, 0)
    press.expect_drive(ctl, wait, 'aeronautics-blade-motor', motor, press.MOTOR_RPM)
    command(f'setblock {coordinates(shaft)} create:shaft[axis=x]')
    powered = expect_blade('aeronautics-blade-powered', forward, press.MOTOR_RPM)

    # The stock wrench action is gated on the forward half of the blade.
    # An explicit East-face hit works with the drive attached to the West.
    wrench = ctl('select', WRENCH)
    probe('blade-select-wrench', *held_by_guest, note=wrench)
    click = ctl('interact', *pos, 'east')
    probe('blade-wrench-click', block_at, *held_by_guest, inventory_of_guest, note=click)
    try:
        reversed_powered = expect_blade('aeronautics-blade-reversed', reverse, press.MOTOR_RPM)
    except RuntimeError:
        try:
            seen = {'client_block': ctl('block', *pos), 'client_status': ctl('status')}
        except Exception as error:  # noqa: BLE001
            seen = repr(error)
        probe('blade-reverse-missed', block_at, *held_by_guest, inventory_of_guest, note=seen)
        raise
    server_confirmed = None
    if console is not None:
        marker = 'CI_0704_BLADE_REVERSED'
        reply = console.reply(f'execute if block {coordinates(pos)} {reverse} run say {marker}')
        server_confirmed = re.search(rf'\b{marker}\s*$', reply, re.MULTILINE) is not None
        if not server_confirmed:
            raise RuntimeError('The dedicated server did not observe the reversed blade state')

    command(f'setblock {coordinates(shaft)} minecraft:air')
    stopped = expect_blade('aeronautics-blade-stopped', reverse, 0)
    press.expect_drive(ctl, wait, 'aeronautics-blade-motor-running', motor, press.MOTOR_RPM)
    command(f'setblock {coordinates(pos)} minecraft:air',
            f'setblock {coordinates(motor)} minecraft:air',
            f'clear {target}')
    return {
        'held': held, 'placement': placement, 'idle': idle, 'powered': powered, 'wrench_click': click,
        'reversed_powered': reversed_powered, 'server_confirmed': server_confirmed,
        'disconnected_after_reverse': stopped, 'airborne_physics': 'not exercised',
    }


def memory_snapshot(ctl, evidence, name):
    """Informational: the game's `memory` report as private evidence; never fails a scenario."""
    try:
        write_json(evidence / f'memory-{name}.json', ctl('memory', timeout=60))
    except (ValueError, RuntimeError, OSError, subprocess.TimeoutExpired) as error:
        write_json(evidence / f'memory-{name}-error.json', {'error': str(error)[:2000]})


def environment(home, extra=None):
    env = dict(os.environ, HORIZON_HOME=str(home), HORIZON_NO_AUDIO='1',
               HORIZON_NO_DISCORD='1', HORIZON_LAUNCHER_NO_SELF_UPDATE='1',
               HORIZON_TELEMETRY_URL='off', HORIZON_GECKO_TRACE='1',
               HORIZON_BOSS_ANIMATIONS_TRACE='1', RUST_LOG='info', HORIZON_NATIVE_FLIGHT='1',
               **(extra or {}))
    for name in ('HORIZON_LAUNCHER_HOME', 'XDG_DATA_HOME', 'XDG_CONFIG_HOME', 'XDG_RUNTIME_DIR'):
        scratch = home / name.lower()
        scratch.mkdir(mode=0o700)
        env[name] = str(scratch)
    for name in ('HORIZON_SERVER_STATES', 'HORIZON_GECKO_CONTROLLERS_CONFIG',
                 'HORIZON_GECKO_EFFECTS_CONFIG', 'HORIZON_BOSS_ANIMATIONS_CONFIG', 'HORIZON_NET_REPORT'):
        env.pop(name, None)
    return env


class Results:
    def __init__(self, evidence, mode, profile, binary):
        self.mode = mode
        self.path = evidence / f'full-0704-{mode}-report.json'
        with binary.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        self.data = {
            'schema': 1, 'started_utc': timestamp(), 'mode': mode, 'profile': profile['profile'],
            'commit': os.environ['GITHUB_SHA'], 'binary_sha256': digest,
            'required_mods': len(profile['required']),
            'carried_mods': sum(row['state'] == 'carried' for row in profile['required']),
            'omissions': [row for row in profile['required'] if row['state'] == 'omitted'],
            'checks': {},
        }

    def check(self, label, action, *, passed=lambda _: True):
        start = timestamp()
        try:
            data = action()
            result = {'result': 'passed' if passed(data) else 'failed', 'evidence': data}
        except Exception as error:
            result = {'result': 'error', 'exception': type(error).__name__, 'message': str(error)}
        self.data['checks'][label] = {'started_utc': start, 'finished_utc': timestamp(), **result}
        write_json(self.path, self.data)
        return result.get('evidence')

    def finish(self, log):
        flags = re.compile(r'\b(?:WARN|ERROR|panicked)\b|content mods not loaded', re.IGNORECASE)
        with log.open(encoding='utf-8', errors='replace') as stream:
            self.data['diagnostic_lines'] = [line.rstrip()[:1500] for line in stream if flags.search(line)][:500]
        self.data['finished_utc'] = timestamp()
        write_json(self.path, self.data)
        failed = [label for label, row in self.data['checks'].items() if row['result'] != 'passed']
        if failed:
            raise RuntimeError(f'0704 {self.mode} checks failed: {", ".join(failed)}')


def integrated(ctl, wait, home, evidence, log, profile, results):
    def start_world():
        value = wait('loaded-world', lambda: ctl('status', timeout=10),
                     lambda status: status.get('screen') == 'playing'
                     and (status.get('server') or {}).get('loaded')
                     and (status.get('renderer') or {}).get('drawn_sections', 0) > 0,
                     timeout=540)
        ctl('screenshot', evidence / 'full-0704-world.png', timeout=45)
        return value

    if results.check('world_load', start_world) is None:
        return
    memory_snapshot(ctl, evidence, 'integrated')
    registry = results.check('live_resource_registry', lambda: loaded_registry(home, profile),
                             passed=lambda x: not x['registry_mismatches'])
    if registry is not None:
        results.check('creative_ui', lambda: creative_tabs(ctl, wait, evidence, registry),
                      passed=lambda x: not x['unseen_placeable_namespaces'] and not x['tab_errors'])
    results.check('converted_mod_recipe', lambda: converted_recipe(ctl, wait, home, evidence))
    results.check('aeronautics_stock_parts', lambda: aeronautics_parts(ctl, wait))
    results.check('aeronautics_stock_blade', lambda: aeronautics_blade(ctl, wait, (8, 183, 0)))

    def drive_and_press():
        ctl('command', 'gamemode creative')
        ctl('command', 'clear @s')
        return press.press_scenario(ctl, wait, evidence)

    results.check('create_drive_and_press', drive_and_press)

    def boss():
        for command in ('gamemode creative', 'clear @s', 'effect give @s minecraft:instant_health 1 10',
                        'tp @s 40.5 181 0.5'):
            ctl('command', command)
        wait('boss-arena-player', lambda: ctl('status'),
             lambda value: value['player']['position'][0] == 40.5)

        def boss_wait(label, predicate, timeout=35, *, reader=None, interval=0.12):
            return wait(label, reader or (lambda: ctl('status')), predicate,
                        timeout=timeout, interval=interval)

        mowzie.play(ctl, boss_wait, 'umvuthi', evidence, log, results.data['binary_sha256'])
        return read_json(evidence / 'mowzie-umvuthi-gameplay-proof.json')

    results.check('mowzie_umvuthi_combat', boss)
    results.check('void_blossom_hit_and_dodge', lambda: void_blossom.scene(
        ctl, wait, (70.5, mowzie.Y, 0.5), evidence, log))
    results.check('native_generic_mobs', lambda: generic_mobs.scene(
        ctl, wait, evidence, (100, mowzie.Y, 0)))
    results.check('dumped_mob_model', lambda: model_dump.scene(
        ctl, wait, evidence, (130, mowzie.Y, 0)))
    results.check('real_dumped_mob_models', lambda: model_dump.real_scene(
        ctl, wait, evidence, (190, mowzie.Y, 0)))
    native_aero.scene(ctl, wait, (160, 187, 0), evidence, check=results.check)
    memory_snapshot(ctl, evidence, 'integrated-end')


def game_process(args, fixture, home, profile):
    bins = args.horizon / 'target' / 'fast'
    binary = bins / 'horizon-client'
    resources = args.horizon / '.local' / 'horizon-client' / '26.3'
    evidence = args.evidence
    log = evidence / 'full-0704-integrated.log'
    env = environment(home, {'HORIZON_MODEL_DUMP': str(
        model_dump.install(bins / 'horizon-port-pack', home.parent / 'full-0704-model-dump', evidence))})
    cmd = [binary, '--control', '--world', 'FullPack0704', '--creative', '--test-terrain',
           '--offscreen', '--resources', resources, '--render-distance', '4',
           '--width', '1280', '--height', '720']
    results = Results(evidence, 'integrated', profile, binary)
    with log.open('wb') as stream:
        process = subprocess.Popen(cmd, cwd=home, env=env, stdout=stream, stderr=subprocess.STDOUT)
        ctl = fixture.ctl_client(bins, env, home)
        wait = waiter(fixture, process, evidence, 'integrated')
        try:
            integrated(ctl, wait, home, evidence, log, profile, results)
            if process.poll() is None and 'world_load' in results.data['checks']:
                def shutdown():
                    ctl('quit')
                    return {'exit_code': process.wait(timeout=40)}
                results.check('graceful_exit', shutdown, passed=lambda x: x['exit_code'] == 0)
        finally:
            fixture.stop_process(process)
    results.finish(log)


def waiter(fixture, process, evidence, name):
    errors = evidence / f'full-0704-{name}-poll-errors.jsonl'

    def wait(label, read, predicate, timeout=35, *, interval=0.25):
        # wait_control drops poll errors once it has a value; keep every one for diagnosis.
        def logged_read():
            try:
                return read()
            except Exception as error:
                with errors.open('a', encoding='utf-8') as stream:
                    stream.write(json.dumps({'label': label, 'at': time.time(), 'error': repr(error)}) + '\n')
                raise

        return fixture.wait_control(process, evidence, f'full-0704-{name}-{label}', logged_read,
                                    predicate, timeout, interval=interval)
    return wait


def dedicated(args, fixture, require_runner, profile):
    arena = args.home.parent / 'full-0704-dedicated'
    require_runner(arena)
    arena.mkdir()
    server_home, guest_home = arena / 'server', arena / 'guest'
    for home in (server_home, guest_home):
        home.mkdir()
        # The fixture treats input folders as read-only. Sharing the file
        # payload saves disk while keeping each process's caches and saves apart.
        shutil.copytree(args.home / 'horizon-mods', home / 'horizon-mods', copy_function=os.link)
        shutil.copy2(args.home / 'horizon-mods.txt', home / 'horizon-mods.txt')
    port = loopback_port()
    server_settings(server_home, port)
    # The state digest is informational: the server's detail dump and the guest's own lines, compared
    # after the run by tools/state_digest_mp_diff.py (a build without the feature ignores both).
    server_digest = args.evidence / 'state-digest-server.txt'
    client_digest = args.evidence / 'state-digest-client.txt'
    model_dump_root = model_dump.install(args.horizon / 'target' / 'fast' / 'horizon-port-pack',
                                         arena / 'model-dump', args.evidence)
    guest_env = environment(guest_home, {'HORIZON_STATE_DIGEST_CLIENT': str(client_digest),
                                         'HORIZON_MODEL_DUMP': str(model_dump_root)})
    # The dedicated server's control endpoint (--control-socket); horizon-ctl finds it by HORIZON_CONTROL.
    server_control = server_home / 'control.sock'
    server_env = environment(server_home, {'HORIZON_STATE_DIGEST': str(server_digest),
                                           'HORIZON_STATE_DIGEST_DETAIL': '1',
                                           'HORIZON_CONTROL': str(server_control)})
    bins = args.horizon / 'target' / 'fast'
    binary = bins / 'horizon-client'
    resources = args.horizon / '.local' / 'horizon-client' / '26.3'
    common = [binary, '--resources', resources]
    server_log = args.evidence / 'full-0704-dedicated-server.log'
    guest_log = args.evidence / 'full-0704-dedicated.log'
    address = f'127.0.0.1:{port}'
    results = Results(args.evidence, 'dedicated', profile, binary)
    guest_log.touch()

    def startup(console):
        console.wait_log(r'Done \(', timeout=540)
        return {'ready': True}

    with server_log.open('wb') as stream:
        process = subprocess.Popen([*common, '--control-socket', server_control, '--dedicated', '--nogui'],
                                   cwd=server_home,
                                   env=server_env, stdin=subprocess.PIPE,
                                   stdout=stream, stderr=subprocess.STDOUT)
        console = Console(process, server_log)
        try:
            if results.check('server_start', lambda: startup(console)) is not None:
                with guest_log.open('wb') as guest_stream:
                    guest = subprocess.Popen(
                        [*common, '--server', address, '--name', GUEST, '--control', '--offscreen',
                         '--render-distance', '4', '--width', '1280', '--height', '720'],
                        cwd=guest_home, env=guest_env, stdout=guest_stream, stderr=subprocess.STDOUT,
                    )
                    ctl = fixture.ctl_client(bins, guest_env, guest_home)
                    wait = waiter(fixture, guest, args.evidence, 'dedicated')
                    try:
                        def joined():
                            return wait('joined', lambda: ctl('status', timeout=8), lambda value: (
                                value['screen'] == 'playing' and value.get('player')
                                and (server := value.get('server')) and server['address'] == address
                                and server['name'] == GUEST and server['joined'] and server['loaded']
                            ), timeout=540)

                        start = results.check('guest_joins_full_profile', joined)
                        server_ctl = fixture.ctl_client(bins, server_env, server_home)
                        if start is not None:
                            memory_snapshot(ctl, args.evidence, 'joined')
                            memory_snapshot(server_ctl, args.evidence, 'dedicated')
                            registry = None
                            for role, home in (('server', server_home), ('guest', guest_home)):
                                registry = results.check(
                                    f'{role}_resource_registry', lambda: loaded_registry(home, profile),
                                    passed=lambda x: not x['registry_mismatches'],
                                )
                            if registry is not None:
                                results.check('guest_creative_ui', lambda: creative_tabs(
                                    ctl, wait, args.evidence, registry, screenshot='full-0704-dedicated-creative.png'),
                                    passed=lambda x: not x['unseen_placeable_namespaces'] and not x['tab_errors'])

                            x, _, z = (int(v // 1) for v in start['player']['position'])

                            def nearby(label):
                                # Diagnostic only: what stands around the guest before a scene.
                                try:
                                    write_json(args.evidence / f'full-0704-dedicated-near-{label}.json',
                                               ctl('mobs', 48))
                                except (ValueError, RuntimeError):
                                    pass

                            def probe(label, *commands, note=None):
                                server_probe(console, args.evidence, label, *commands, note=note)

                            nearby('blade')
                            results.check('server_authoritative_converted_mod_recipe', lambda: converted_recipe(
                                ctl, wait, args.home, args.evidence, console=console))
                            def blade_scene():
                                blade = (x + 8, 183, z)
                                try:
                                    return aeronautics_blade(ctl, wait, blade, console=console, probe=probe)
                                finally:
                                    # A failed blade scene must not leave its motor, shaft or blade
                                    # standing between the next scene's boss and the guest.
                                    bx, by, bz = blade
                                    console.reply(*(f'setblock {bx + dx} {by} {bz} minecraft:air' for dx in (-2, -1, 0)),
                                                  f'clear {GUEST}')

                            results.check('guest_authoritative_aeronautics_stock_blade', blade_scene)

                            def encounter():
                                nearby('frostmaw')
                                player_at = (x + 0.5, mowzie.Y, z + 0.5)
                                console.reply(
                                    'gamerule spawn_mobs false',
                                    'gamerule natural_health_regeneration false',
                                    f'fill {x - 14} {mowzie.Y - 1} {z - 12} {x + 18} {mowzie.Y - 1} {z + 12} minecraft:smooth_stone',
                                )
                                try:
                                    return network_boss(ctl, wait, console, 'frostmaw', player_at,
                                                        args.evidence, guest_log)
                                except RuntimeError:
                                    probe('frostmaw-failed', f'data get entity {GUEST} Health',
                                          f'data get entity {GUEST} Pos', f'data get entity {GUEST} playerGameType',
                                          f'data get entity {GUEST} abilities', f'data get entity {GUEST} Invulnerable',
                                          f'data get entity {GUEST} HurtTime', f'data get entity {GUEST} Inventory',
                                          f'execute at {GUEST} as @e[type=!minecraft:player,distance=..40,'
                                          'sort=nearest,limit=4] run data get entity @s Pos')
                                    raise

                            results.check('server_authoritative_mowzie_frostmaw', encounter)
                            results.check('server_authoritative_void_blossom', lambda: void_blossom.scene(
                                ctl, wait, (x + 24.5, mowzie.Y, z + 0.5), args.evidence, guest_log,
                                console=console))
                            results.check('server_authoritative_native_generic_mobs', lambda: generic_mobs.scene(
                                ctl, wait, args.evidence, (x + 60, mowzie.Y, z), console=console))
                            results.check('server_authoritative_dumped_mob_model', lambda: model_dump.scene(
                                ctl, wait, args.evidence, (x + 90, mowzie.Y, z), console=console))
                            results.check('server_authoritative_real_dumped_mob_models', lambda: model_dump.real_scene(
                                ctl, wait, args.evidence, (x + 90, mowzie.Y, z + 30), console=console))
                            native_aero.scene(ctl, wait, (x + 120, 187, z), args.evidence,
                                              console=console, check=results.check)
                            memory_snapshot(ctl, args.evidence, 'joined-end')
                            memory_snapshot(server_ctl, args.evidence, 'dedicated-end')
                    finally:
                        fixture.stop_process(guest)
        finally:
            if process.poll() is None:
                try:
                    console.tell('stop')
                    process.wait(timeout=25)
                except (BrokenPipeError, subprocess.TimeoutExpired):
                    fixture.stop_process(process)
    results.finish(guest_log)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('horizon', 'home', 'evidence'):
        parser.add_argument(name, type=lambda value: Path(value).resolve())
    parser.add_argument('--mode', choices=('integrated', 'dedicated'), default='integrated')
    args = parser.parse_args()
    sys.path.insert(0, str(args.horizon / 'tools' / 'horizon-aero-fixture'))
    from stand128 import require_runner

    require_runner(args.home, args.evidence)
    args.evidence.mkdir(parents=True, exist_ok=True)
    profile = read_profile(args.home)
    runner_facts(args.evidence, args.mode)
    import horizon_fixture as fixture
    if args.mode == 'dedicated':
        dedicated(args, fixture, require_runner, profile)
    else:
        game_process(args, fixture, args.home, profile)


if __name__ == '__main__':
    main()
