"""Exercise the carried Create Depot on Horizon's integrated Rust server."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys


DEPOT = (0, 181, 0)
DEPOT_ID = 'create:depot'
IRON = 'minecraft:iron_ingot'
GOLD = 'minecraft:gold_ingot'


def prepare_create(horizon, asset_input, evidence, stand128, client128):
    mods = asset_input / 'mods'
    mods.mkdir(parents=True)
    _, filename, _, size, digest = next(mod for mod in stand128.BASE if mod[0] == 'create')
    _, downloads = stand128.read_inputs()
    jar = mods / filename
    stand128.download(downloads[filename]['url'], jar, digest, size)
    client128.prepare(horizon, asset_input, evidence, include={'create'})


def prepare_world(ctl, wait):
    for command in (
        'difficulty normal',
        'gamerule spawn_mobs false',
        'fill -5 180 -6 5 180 5 minecraft:smooth_stone',
        'tp @s 0.5 181 -2.5',
        f'give @s {DEPOT_ID}',
    ):
        ctl('command', command)
    wait('operator', lambda: ctl('status'),
         lambda value: value['player']['position'] == [0.5, 181.0, -2.5])
    wait('depot-item', lambda: ctl('inventory'),
         lambda value: value['counts'].get(DEPOT_ID) == 1)
    ctl('place', *DEPOT, '--item', DEPOT_ID)
    wait('depot-block', lambda: ctl('block', *DEPOT), lambda value: value['block'] == DEPOT_ID)


def expect_inventory(ctl, wait, label, iron, gold):
    return wait(label, lambda: ctl('inventory'),
                lambda value: value['counts'].get(IRON, 0) == iron
                and value['counts'].get(GOLD, 0) == gold)['counts']


def expect_depot(ctl, wait, label, item, count=0):
    def matches(block):
        if block['block'] != DEPOT_ID or 'depot_held' not in block:
            return False
        held = block['depot_held']
        if item is None:
            return held is None
        return held is not None and held['item'] == item and held['count'] == count

    return wait(label, lambda: ctl('block', *DEPOT), matches)['depot_held']


def click_depot(ctl, face='up'):
    ctl('look-at', 'block', *DEPOT, face)
    target = ctl('looking-at')
    if target['kind'] != 'block' or target['block']['pos'] != list(DEPOT):
        raise RuntimeError(f'The cursor did not target the Depot: {target}')
    ctl('mouse', 'right', 'click')


def place_and_swap(ctl, wait):
    prepare_world(ctl, wait)
    ctl('command', f'give @s {IRON} 2')
    expect_inventory(ctl, wait, 'iron-in-hand', 2, 0)
    ctl('select', IRON)
    click_depot(ctl, 'north')
    ctl('wait', '8')
    if ctl('inventory')['counts'].get(IRON) != 2 or ctl('block', *DEPOT).get('depot_held') is not None:
        raise RuntimeError('A Depot side click moved the stack from the hand')
    click_depot(ctl)
    inserted = expect_depot(ctl, wait, 'iron-on-depot', IRON, 2)
    expect_inventory(ctl, wait, 'iron-left-inventory', 0, 0)

    ctl('command', f'give @s {GOLD} 3')
    expect_inventory(ctl, wait, 'gold-in-hand', 0, 3)
    ctl('select', GOLD)
    click_depot(ctl)
    swapped = expect_depot(ctl, wait, 'gold-on-depot', GOLD, 3)
    returned = expect_inventory(ctl, wait, 'iron-returned', 2, 0)
    ctl('save')
    return {'placed': inserted, 'swapped': swapped, 'inventory_after_swap': returned}


def rejoin_collect_and_break(ctl, wait, evidence):
    rejoined = expect_depot(ctl, wait, 'depot-rejoined', GOLD, 3)
    expect_inventory(ctl, wait, 'inventory-rejoined', 2, 0)
    ctl('look-at', 'block', *DEPOT, 'up')
    ctl('screenshot', evidence / '01-native-depot-rejoined.png', timeout=45)
    hotbar = ctl('inventory')['hotbar']
    empty_slot = next(slot['slot'] + 1 for slot in hotbar if slot['item'] is None)
    ctl('select', empty_slot)
    click_depot(ctl)
    expect_depot(ctl, wait, 'empty-after-collection', None)
    collected = expect_inventory(ctl, wait, 'collected-gold', 2, 3)

    ctl('command', 'gamemode survival')
    wait('survival', lambda: ctl('status'), lambda value: not value['creative'])
    ctl('select', GOLD)
    click_depot(ctl)
    expect_depot(ctl, wait, 'gold-before-break', GOLD, 3)
    expect_inventory(ctl, wait, 'gold-stored-before-break', 2, 0)
    ctl('command', 'give @s minecraft:iron_pickaxe')
    wait('pickaxe', lambda: ctl('inventory'),
         lambda value: value['counts'].get('minecraft:iron_pickaxe') == 1)
    ctl('select', 'minecraft:iron_pickaxe')
    broken = ctl('break', *DEPOT, timeout=40)
    if not broken.get('ok') or broken['block'] != 'minecraft:air' or broken['drops'].get(GOLD) != 3:
        raise RuntimeError(f'Breaking the Depot did not release its stored stack: {broken}')
    return {'rejoined': rejoined, 'collected': collected, 'broken': broken}


def exercise(horizon, asset_input, evidence, stand128, fixture):
    arena = asset_input.parent / 'native-depot'
    stand128.require_runner(arena, evidence)
    create_content = asset_input.parent / 'horizon-game' / 'horizon-mods' / 'create'
    shutil.copytree(create_content, arena / 'horizon-mods' / 'create')
    (arena / 'horizon-mods.txt').write_text('mod.create:true\n', encoding='utf-8')
    env = dict(os.environ, HORIZON_HOME=str(arena), HORIZON_NO_AUDIO='1',
               HORIZON_NO_DISCORD='1', HORIZON_LAUNCHER_NO_SELF_UPDATE='1')
    for key in ('HORIZON_LAUNCHER_HOME', 'XDG_DATA_HOME', 'XDG_CONFIG_HOME', 'XDG_RUNTIME_DIR'):
        scratch = arena / key.lower()
        scratch.mkdir(mode=0o700)
        env[key] = str(scratch)
    env.pop('HORIZON_SERVER_STATES', None)
    bins = horizon / 'target' / 'fast'
    resources = horizon / '.local' / 'horizon-client' / '26.3'
    command = [bins / 'horizon-client', '--control', '--world', 'NativeDepotProof',
               '--creative', '--test-terrain', '--offscreen', '--resources', resources,
               '--render-distance', '4', '--width', '1280', '--height', '720']
    ctl = fixture.ctl_client(bins, env, arena)
    proof = {'simulation': 'horizon-integrated-server', 'commit': os.environ['GITHUB_SHA']}

    for label, action in (
        ('place', place_and_swap),
        ('rejoin', lambda ctl, wait: rejoin_collect_and_break(ctl, wait, evidence)),
    ):
        with (evidence / f'native-depot-{label}.log').open('wb') as log:
            client = subprocess.Popen(command, cwd=arena, env=env, stdout=log, stderr=subprocess.STDOUT)

            def wait(name, read, predicate, timeout=35):
                return fixture.wait_control(client, evidence, f'native-depot-{label}-{name}',
                                            read, predicate, timeout)

            try:
                wait('world', lambda: ctl('status', timeout=5),
                     lambda value: value.get('screen') == 'playing'
                     and (value.get('server') or {}).get('loaded'), timeout=360)
                proof.update(action(ctl, wait))
                ctl('quit')
                if client.wait(timeout=35) != 0:
                    raise RuntimeError(f'Horizon exited uncleanly after the Depot {label} trial')
            finally:
                fixture.stop_process(client)

    proof_path = evidence / 'native-depot-gameplay-proof.json'
    proof_path.write_text(json.dumps(proof, indent=2, allow_nan=False) + '\n', encoding='utf-8')
    print('Horizon Depot placement, side click, stack swap, rejoin, retrieval, and drops confirmed.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('horizon', 'asset_input', 'evidence'):
        parser.add_argument(name, type=lambda path: Path(path).resolve())
    parser.add_argument('--prepare', action='store_true')
    args = parser.parse_args()
    sys.path.insert(0, str(args.horizon / 'tools' / 'horizon-aero-fixture'))
    import client128
    import horizon_fixture
    import stand128

    stand128.require_runner(args.asset_input, args.evidence)
    args.evidence.mkdir(parents=True, exist_ok=True)
    if args.prepare:
        prepare_create(args.horizon, args.asset_input, args.evidence, stand128, client128)
    else:
        exercise(args.horizon, args.asset_input, args.evidence, stand128, horizon_fixture)


if __name__ == '__main__':
    main()
