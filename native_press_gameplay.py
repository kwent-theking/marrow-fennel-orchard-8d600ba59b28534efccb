"""Play a Creative Motor, shaft, cog, press, and Depot on Horizon's own server."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from native_depot_gameplay import click_depot, expect_depot, prepare_world


MOTOR = (-3, 183, 0)
SHAFT = (-2, 183, 0)
COG = (-1, 183, 0)
PRESS = (0, 183, 0)
IRON = 'minecraft:iron_ingot'
SHEET = 'create:iron_sheet'
PICKAXE = 'minecraft:iron_pickaxe'
SHAFT_ITEM = 'create:shaft'
DEPOT_WAIT_TICKS = 140
MOTOR_RPM = 16


def expect_inventory(ctl, wait, label, expected):
    return wait(label, lambda: ctl('inventory'),
                lambda value: all(value['counts'].get(item, 0) == count
                                  for item, count in expected.items()))['counts']


def expect_drive(ctl, wait, label, pos, speed, *, running=None):
    def matches(block):
        return block.get('kinetic_rpm') == speed and (
            running is None or block.get('press_running') is running
        )

    return wait(label, lambda: ctl('block', *pos), matches, interval=0.12)


def move_player(ctl, wait, label, position):
    ctl('command', 'tp @s ' + ' '.join(map(str, position)))
    wait(label, lambda: ctl('status'),
         lambda value: value['player']['position'] == list(position))


def setup(ctl, wait):
    prepare_world(ctl, wait)
    parts = (
        (MOTOR, 'create:creative_motor[facing=east]'),
        (COG, 'create:cogwheel[axis=x]'),
        (PRESS, 'create:mechanical_press[facing=east]'),
    )
    for pos, state in parts:
        ctl('command', 'setblock ' + ' '.join(map(str, pos)) + ' ' + state)
        wait('structure-' + state.split('[', 1)[0].split(':')[1],
             lambda: ctl('block', *pos), lambda value: value['state'] == state)
    for item, count in ((IRON, 1), (PICKAXE, 1), (SHAFT_ITEM, 1)):
        ctl('command', f'give @s {item} {count}')
    expect_inventory(ctl, wait, 'starting-inventory',
                     {IRON: 1, SHEET: 0, PICKAXE: 1, SHAFT_ITEM: 1})
    ctl('command', 'gamemode survival')
    wait('survival', lambda: ctl('status'), lambda value: not value['creative'])


def press_scenario(ctl, wait, evidence):
    setup(ctl, wait)
    motor = expect_drive(ctl, wait, 'motor-rpm', MOTOR, MOTOR_RPM)
    expect_drive(ctl, wait, 'cog-detached', COG, 0)
    expect_drive(ctl, wait, 'press-detached', PRESS, 0, running=False)

    ctl('select', IRON)
    click_depot(ctl)
    expect_depot(ctl, wait, 'iron-deposited', IRON, 1)
    expect_inventory(ctl, wait, 'input-left-hand', {IRON: 0, SHEET: 0})
    ctl('wait', DEPOT_WAIT_TICKS, timeout=50)
    idle = expect_drive(ctl, wait, 'press-still-idle', PRESS, 0, running=False)
    idle_input = expect_depot(ctl, wait, 'iron-still-unpressed', IRON, 1)

    # Both ends of the open slot are X-facing supports, so normal placement
    # must orient the shaft on X. There is no other adjacent support.
    move_player(ctl, wait, 'shaft-placement-position', (-1.5, 181.0, -1.75))
    placed = ctl('place', *SHAFT, '--item', SHAFT_ITEM)
    shaft = wait('shaft-axis', lambda: ctl('block', *SHAFT),
                 lambda value: value['state'] == 'create:shaft[axis=x]')
    expect_inventory(ctl, wait, 'shaft-used', {SHAFT_ITEM: 0})
    running = expect_drive(ctl, wait, 'press-running', PRESS, MOTOR_RPM, running=True)
    expect_drive(ctl, wait, 'shaft-powered', SHAFT, MOTOR_RPM)
    cog = expect_drive(ctl, wait, 'cog-powered', COG, MOTOR_RPM)
    output = expect_depot(ctl, wait, 'recipe-output', SHEET, 1)

    move_player(ctl, wait, 'collection-position', (0.5, 181.0, -2.5))
    ctl('look-at', 'block', 0, 181, 0, 'up')
    ctl('screenshot', evidence / '01-native-create-pressed.png', timeout=45)
    hotbar = ctl('inventory')['hotbar']
    empty_slot = next(slot['slot'] + 1 for slot in hotbar if slot['item'] is None)
    ctl('select', empty_slot)
    click_depot(ctl)
    expect_depot(ctl, wait, 'depot-collected', None)
    collected = expect_inventory(ctl, wait, 'sheet-collected', {IRON: 0, SHEET: 1})

    move_player(ctl, wait, 'disconnection-position', (-1.5, 181.0, -1.75))
    ctl('select', PICKAXE)
    broken = ctl('break', *SHAFT, timeout=40)
    if not broken.get('ok') or broken['block'] != 'minecraft:air':
        raise RuntimeError(f'The shaft stayed in place: {broken}')
    stopped = expect_drive(ctl, wait, 'press-disconnected', PRESS, 0, running=False)
    expect_drive(ctl, wait, 'cog-disconnected', COG, 0)
    expect_drive(ctl, wait, 'motor-still-powered', MOTOR, MOTOR_RPM)

    return {
        'simulation': 'horizon-integrated-server',
        'commit': os.environ['GITHUB_SHA'],
        'motor': motor,
        'disconnected_before': idle,
        'unpressed_while_disconnected': idle_input,
        'shaft_placement': placed,
        'shaft_state': shaft,
        'powered_cog': cog,
        'running_press': running,
        'depot_output': output,
        'collected_inventory': collected,
        'shaft_break': broken,
        'disconnected_after': stopped,
    }


def exercise(horizon, asset_input, evidence, stand128, fixture):
    arena = asset_input.parent / 'native-press'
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
    command = [bins / 'horizon-client', '--control', '--world', 'NativeCreatePressProof',
               '--creative', '--test-terrain', '--offscreen', '--resources', resources,
               '--render-distance', '4', '--width', '1280', '--height', '720']
    ctl = fixture.ctl_client(bins, env, arena)
    with (evidence / 'native-press-game.log').open('wb') as log:
        client = subprocess.Popen(command, cwd=arena, env=env, stdout=log, stderr=subprocess.STDOUT)

        def wait(label, read, predicate, timeout=35, *, interval=0.5):
            return fixture.wait_control(client, evidence, f'native-press-{label}',
                                        read, predicate, timeout, interval=interval)

        try:
            wait('world', lambda: ctl('status', timeout=5),
                 lambda value: value.get('screen') == 'playing'
                 and (value.get('server') or {}).get('loaded'), timeout=360)
            proof = press_scenario(ctl, wait, evidence)
            ctl('quit')
            if client.wait(timeout=35) != 0:
                raise RuntimeError('Horizon exited uncleanly after the native press trial')
        finally:
            fixture.stop_process(client)
    (evidence / 'native-press-gameplay-proof.json').write_text(
        json.dumps(proof, indent=2, allow_nan=False) + '\n', encoding='utf-8')
    print('Verified native Create Drive and Press gameplay.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('horizon', 'asset_input', 'evidence'):
        parser.add_argument(name, type=lambda path: Path(path).resolve())
    args = parser.parse_args()
    sys.path.insert(0, str(args.horizon / 'tools' / 'horizon-aero-fixture'))
    import horizon_fixture
    import stand128

    stand128.require_runner(args.asset_input, args.evidence)
    args.evidence.mkdir(parents=True, exist_ok=True)
    exercise(args.horizon, args.asset_input, args.evidence, stand128, horizon_fixture)


if __name__ == '__main__':
    main()
