"""Check Horizon's native Aeronautics flight: assemble, fall, climb and turn a stock aircraft.

Mirrors tools/horizon-aero-fixture/horizon_aeronautics_flight.py (fixture line numbers below).
The server must run with HORIZON_NATIVE_FLIGHT=1. Every number is read from the server's own
`sable info`; the dedicated guest's `sable_plots` is only a cross-check of what the client sees.
"""

import json
import math
import re
import time


MOTOR_RPM = 256  # fixture line 19
TRIAL_TICKS = 12  # fixture line 20
MIN_CLIMB = 1.0  # fixture line 21
MIN_ROTATION_SPEED = MOTOR_RPM * 0.3 * 0.8  # fixture line 22
MOUNTS = ((0, 0, 'east'), (4, 0, 'west'), (0, 4, 'east'), (4, 4, 'west'))  # fixture line 23
PROPELLER = 'aeronautics:andesite_propeller[facing=up,reversed=true]'  # fixture line 24
FALL_RANGE = (0.5, 7.0)  # fixture line 158
MIN_VERTICAL_SPEED = 0.2  # fixture lines 158 and 198
FIXTURE_BLOCKS = 38  # 21 wool, froglight, 4 motors, 4 clutches, 4 propellers, 4 levers
START_RISE = 4  # fixture: assembled at y 187, teleported to y 191 (lines 125 and 16)
START_TOLERANCE = 0.1  # fixture line 142
NETWORK_TOLERANCE = 0.24  # fixture line 91
ROTATION_TOLERANCE = 0.035  # fixture line 82
SECOND_SHIP_OFFSET = 20
NUMBER = r'[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?'
UUID = r'[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}'
COMMAND_TIMEOUT = 90
STEP_TIMEOUT = 30


def server_runner(ctl, console):
    """Return run(*commands) -> the server's reply text, on either side of the connection."""
    def run(*commands):
        if console is not None:
            return console.reply(*commands)
        lines = []
        for command in commands:
            lines.extend(ctl('command', command, timeout=COMMAND_TIMEOUT).get('chat') or [])
        return '\n'.join(lines)

    return run


def join(*values):
    return ' '.join(str(value) for value in values)


def build_commands(origin, powered):
    """Fixture lines 109-122, relative to the box's minimum corner (fixture: 81 187 81)."""
    x0, y0, z0 = origin
    commands = [
        f'fill {x0} {y0} {z0} {x0 + 4} {y0} {z0 + 4} minecraft:white_wool',
        f'fill {x0} {y0} {z0 + 2} {x0 + 4} {y0} {z0 + 2} minecraft:cyan_wool',
        f'fill {x0 + 2} {y0} {z0} {x0 + 2} {y0} {z0 + 4} minecraft:cyan_wool',
        f'setblock {x0 + 2} {y0 + 1} {z0 + 2} minecraft:ochre_froglight',
    ]
    for dx, dz, _ in MOUNTS:
        x, z = x0 + dx, z0 + dz
        commands += [f'setblock {x} {y0} {z} create:creative_motor[facing=up]{{ScrollValue:{MOTOR_RPM}}}',
                     f'setblock {x} {y0 + 1} {z} create:clutch[axis=y]',
                     f'setblock {x} {y0 + 2} {z} {PROPELLER}']
    for dx, dz, direction in MOUNTS:  # fixture lines 60-67
        lever = x0 + dx + (1 if direction == 'east' else -1)
        commands.append(f'setblock {lever} {y0 + 1} {z0 + dz} '
                        f'minecraft:lever[face=wall,facing={direction},powered={str(powered).lower()}]')
    return commands


def parse_numbers(raw, label, count):
    pattern = rf'(?<![A-Za-z]){label}:\s*' + r'[,\s]*'.join(f'({NUMBER})' for _ in range(count))
    match = re.search(pattern, raw)
    if match is None:
        raise RuntimeError(f'No "{label}" in the sable info reply: {raw[-600:]}')
    return [float(value) for value in match.groups()]


def sample(run, ship):
    raw = run(f'sable info {ship}')
    return {'id': ship,
            'position': parse_numbers(raw, 'Position', 3),
            'velocity': parse_numbers(raw, 'Linear Velocity', 3),
            'angular_velocity': parse_numbers(raw, 'Angular Velocity', 3),
            'orientation': parse_numbers(raw, 'Orientation', 4),
            'propeller_rpm': parse_numbers(raw, 'Propeller RPM', 1)[0]}


def same_rotation(first, second):  # fixture line 82
    return min(math.dist(first, second), math.dist(first, [-value for value in second])) < ROTATION_TOLERANCE


def game_time(run):
    times = re.findall(r'The (?:game )?time is (\d+)', run('time query gametime'))
    if not times:
        raise RuntimeError('No game time in the server reply')
    return int(times[-1])


def step_physics(run, ticks):  # fixture lines 43-57
    # The server paces `tick step` at its tick rate, so the clock is still moving when the command
    # replies (CI 48673235262: 8-9 of 12 read back). Poll until it stops at the requested count.
    start = game_time(run)
    run(f'tick step {ticks}')
    deadline = time.monotonic() + STEP_TIMEOUT
    elapsed = 0
    while time.monotonic() < deadline:
        elapsed = game_time(run) - start
        if elapsed >= ticks:
            break
    if elapsed != ticks:
        raise RuntimeError(f'Expected {ticks} frozen-server steps, observed {elapsed}')
    settled = game_time(run) - start
    if settled != ticks:
        raise RuntimeError(f'Expected {ticks} frozen-server steps, observed {settled} after settling')


def fly(run, ticks):
    """Release every ship for `ticks` frozen-server ticks, then pause them again."""
    run('tick freeze', 'sable paused false')
    try:
        step_physics(run, ticks)
    finally:
        run('sable paused true', 'tick unfreeze')


def assemble(run, origin, powered):
    x0, y0, z0 = origin
    reply = run(*build_commands(origin, powered),
                f'sable assemble area {x0} {y0} {z0} {x0 + 4} {y0 + 2} {z0 + 4}')  # fixture line 123
    for refusal in ('does not accept', 'Unknown block type'):
        if refusal in reply:
            line = next(l for l in reply.splitlines() if refusal in l)
            raise RuntimeError(f'The server rejected a block of the aircraft ({refusal}): {line.strip()[:300]}')
    if 'new sub-level' not in reply:  # fixture line 128
        raise RuntimeError(f'The server did not assemble the aircraft: {reply[-800:]}')
    ids = re.findall(rf'new sub-level ({UUID})', reply)
    if not ids:
        raise RuntimeError(f'The assemble reply named no sub-level UUID: {reply[-800:]}')
    count = re.search(r'Assembled (\d+) blocks', reply[reply.rfind('Assembled'):])
    if not count or int(count[1]) != FIXTURE_BLOCKS:  # fixture lines 109-122: the full craft
        raise RuntimeError(f'Expected {FIXTURE_BLOCKS} assembled blocks, got '
                           f'{count[1] if count else "none"}: {reply[-800:]}')
    ship = ids[-1].lower()
    mass = re.search(rf'mass ({NUMBER})', reply[reply.rfind('new sub-level'):])
    start = (x0 + 2.5, y0 + START_RISE, z0 + 2.5)
    run(f'sable forceload add {ship}', f'sable teleport {ship} {join(*start)} 0 0')  # fixture lines 124-125
    return ship, start, float(mass[1]) if mass else None


def client_plot(ctl, wait, ship_sample, label):
    """The dedicated guest's view of the sub-level, once it matches the paused server pose."""
    matched = None

    def at_server_pose(status):
        nonlocal matched
        for plot in status.get('sable_plots') or []:
            if plot['id'] == ship_sample['id'].replace('-', '') and all(
                    math.dist(plot[field], ship_sample['position']) < NETWORK_TOLERANCE
                    for field in ('position', 'network_position')):
                matched = plot
                return True
        return False

    wait(f'native-flight-client-{label}', lambda: ctl('status', timeout=8), at_server_pose, 35)
    return matched


def blocks_are_air(ctl, wait, run, console, positions):
    if console is None:
        return [wait(f'native-flight-air-{index}', lambda pos=pos: ctl('block', *pos),
                     lambda block: block['block'] == 'minecraft:air')['block'] == 'minecraft:air'
                for index, pos in enumerate(positions)]
    markers = [f'CI_AERO_AIR_{index}' for index in range(len(positions))]
    reply = run(*(f'execute if block {join(*pos)} minecraft:air run say {marker}'
                  for pos, marker in zip(positions, markers)))
    return [re.search(rf'\b{marker}\s*$', reply, re.MULTILINE) is not None for marker in markers]


def scene(ctl, wait, origin, evidence, *, console=None, check=None):
    """Run the flight milestones at `origin` (the aircraft's minimum corner, fixture 81 187 81).

    `check(label, action)` records each milestone (full_0704_gameplay's Results.check); without it
    a failed milestone raises RuntimeError.
    """
    online = console is not None
    run = server_runner(ctl, console)
    step = check or (lambda _label, action: action())
    x0, y0, z0 = origin
    second = (x0 + SECOND_SHIP_OFFSET, y0, z0)
    report = {'mode': 'dedicated' if online else 'integrated', 'origin': origin, 'tick_budget': TRIAL_TICKS}
    state = {}

    def assembly():
        run('forceload add ' + join(x0 - 8, z0 - 8, x0 + SECOND_SHIP_OFFSET + 12, z0 + 12),
            'sable paused true', 'time set 6000', 'gamerule doDaylightCycle false',
            'weather clear', 'gamerule doMobSpawning false')
        run(f'fill {x0 - 3} {y0 - 8} {z0 - 3} {x0 + SECOND_SHIP_OFFSET + 8} {y0 - 8} {z0 + 9} '
            'minecraft:smooth_stone')
        ship, start, mass = assemble(run, origin, powered=True)
        originals = [(x0 + 2, y0, z0 + 2), (x0, y0 + 2, z0), (x0 + 2, y0 + 1, z0 + 2)]
        gone = blocks_are_air(ctl, wait, run, console, originals)
        if not all(gone):
            raise RuntimeError(f'The original blocks {originals} were not removed: {gone}')
        before = sample(run, ship)
        if (math.dist(before['position'], start) > START_TOLERANCE
                or math.hypot(*before['velocity']) > 0.03):  # fixture lines 142-145
            raise RuntimeError(f'Unexpected starting pose: {before}')
        state.update(ship=ship, start=start, before=before)
        view = (client_plot(ctl, wait, before, 'start') if online
                else 'integrated client: sable_plots is only exposed for a remote server')
        report['assembly'] = {'ship': ship, 'mass': mass, 'originals_gone': gone, 'pose': before,
                              'client': view}
        return report['assembly']

    def fall():
        ship, before = state['ship'], state['before']
        if before['propeller_rpm'] > 0.025:  # fixture lines 148-150
            raise RuntimeError(f'The control craft has spinning propellers: {before}')
        fly(run, TRIAL_TICKS)
        idle = sample(run, ship)
        drop = before['position'][1] - idle['position'][1]
        if not FALL_RANGE[0] <= drop <= FALL_RANGE[1] or idle['velocity'][1] >= -MIN_VERTICAL_SPEED:
            raise RuntimeError(f'The unpowered craft did not fall 0.5-7 blocks over {TRIAL_TICKS} '
                               f'ticks: {before} -> {idle}')  # fixture line 158
        view = client_plot(ctl, wait, idle, 'fell') if online else 'not exposed (integrated)'
        report['fall'] = {'drop_blocks': drop, 'pose': idle, 'client': view}
        return report['fall']

    def climb():
        ship, start, mass = assemble(run, second, powered=False)
        state['second'] = ship
        control = sample(run, ship)
        if (math.dist(control['position'], start) > START_TOLERANCE
                or control['propeller_rpm'] < MIN_ROTATION_SPEED):  # fixture lines 167-177
            raise RuntimeError(f'The powered craft did not start at {start} spinning: {control}')
        trajectory = []
        run('tick freeze', 'sable paused false')
        try:
            for _ in range(TRIAL_TICKS // 4):  # fixture line 183
                step_physics(run, 4)
                trajectory.append(sample(run, ship))
        finally:
            run('sable paused true', 'tick unfreeze')
        after = sample(run, ship)
        climbed = after['position'][1] - control['position'][1]
        if (climbed < MIN_CLIMB or trajectory[-1]['velocity'][1] <= MIN_VERTICAL_SPEED
                or after['propeller_rpm'] < MIN_ROTATION_SPEED):  # fixture lines 193-198
            raise RuntimeError(f'The powered craft did not climb {MIN_CLIMB} block over {TRIAL_TICKS} '
                               f'ticks: {control} -> {after}')
        view = client_plot(ctl, wait, after, 'climbed') if online else 'not exposed (integrated)'
        report['climb'] = {'climb_blocks': climbed, 'mass': mass, 'start': control, 'pose': after,
                           'trajectory': trajectory, 'client': view}
        return report['climb']

    def yaw():
        ship, start = state['ship'], state['start']
        run(f'sable teleport {ship} {join(*start)} 90 0')  # fixture line 216
        yawed = sample(run, ship)
        quarter_turn = (0.0, -math.sqrt(0.5), 0.0, math.sqrt(0.5))  # fixture line 219
        if (math.dist(yawed['position'], start) > START_TOLERANCE
                or not same_rotation(yawed['orientation'], quarter_turn)):
            raise RuntimeError(f'The server did not yaw the aircraft by 90 degrees: {yawed}')
        view = client_plot(ctl, wait, yawed, 'yawed') if online else 'not exposed (integrated)'
        report['yaw'] = {'pose': yawed, 'client': view}
        return report['yaw']

    try:
        for label, milestone in (('native_flight_assembly', assembly), ('native_flight_fall', fall),
                                 ('native_flight_climb', climb), ('native_flight_yaw', yaw)):
            if step(label, milestone) is None:
                break
    finally:
        try:
            run('tick unfreeze', 'sable paused true',
                f'fill {x0 - 3} {y0 - 8} {z0 - 3} {x0 + SECOND_SHIP_OFFSET + 8} {y0 - 8} {z0 + 9} '
                'minecraft:air',
                f'fill {x0} {y0} {z0} {x0 + SECOND_SHIP_OFFSET + 4} {y0 + 2} {z0 + 4} minecraft:air')
        except Exception as error:  # noqa: BLE001
            report['teardown_error'] = repr(error)
        (evidence / f'native-aero-flight-{report["mode"]}.json').write_text(
            json.dumps(report, indent=2, default=str) + '\n', encoding='utf-8')
    return report
