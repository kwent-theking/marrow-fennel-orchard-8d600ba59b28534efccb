"""Open block menus on the locked 128-mod stand in the real Horizon client and capture each one.

Live smoke for mod menus: every target block is placed by the server, faced, right-clicked and the
opened screen is captured. One failing menu is recorded and the run moves on. The summary keeps
booleans, ids and timings only.

Hint for future agents: this run is slow (pack, registry export, client start). Behaviour belongs in
the fast unit tests of the public menu CI; keep this run for the look of the screens and for
"opens live" counts. See docs/SUBAGENT-HINTS.md (D-M: invent faster checks when a loop is slow).
"""

import argparse
import json
import math
import os
from pathlib import Path
import subprocess
import time

from client128 import export_states, prepare
from horizon_fixture import ctl_client, server_console, stop_process, wait_control
from stand128 import PORT, running_server

NAME = 'HorizonQA'
ROW_Y = 181
ROW_Z = 82
FIRST_X = 40
STEP = 2
OPEN_SECONDS = 20

# (block placed by the server, menu type the server should open)
TARGETS = (
    ('farmersdelight:cooking_pot', 'farmersdelight:cooking_pot'),
    ('apotheosis:simple_reforging_table', 'apotheosis:reforging'),
    ('apotheosis:salvaging_table', 'apotheosis:salvage'),
    ('apotheosis:gem_cutting_table', 'apotheosis:gem_cutting'),
    ('apotheosis:augmenting_table', 'apotheosis:augmenting'),
    ('apothic_enchanting:library', 'apothic_enchanting:library'),
    ('irons_spellbooks:arcane_anvil', 'irons_spellbooks:arcane_anvil_menu'),
    ('irons_spellbooks:inscription_table', 'irons_spellbooks:inscription_table_menu'),
    ('irons_spellbooks:scroll_forge', 'irons_spellbooks:scroll_forge_menu'),
    ('ae2:inscriber', 'ae2:inscriber'),
    ('ae2:drive', 'ae2:drive'),
    ('ae2:molecular_assembler', 'ae2:molecular_assembler'),
    ('ae2:vibration_chamber', 'ae2:vibrationchamber'),
    ('ae2:io_port', 'ae2:ioport'),
    ('ae2:condenser', 'ae2:condenser'),
    ('ae2:sky_stone_chest', 'ae2:skychest'),
    ('ae2:interface', 'ae2:interface'),
    ('ae2:pattern_provider', 'ae2:pattern_provider'),
    ('ae2:cell_workbench', 'ae2:cellworkbench'),
    ('supplementaries:safe', 'supplementaries:safe'),
    ('supplementaries:pulley_block', 'supplementaries:pulley_block'),
    ('supplementaries:sack', 'supplementaries:sack'),
    ('supplementaries:notice_board', 'supplementaries:notice_board'),
    ('twilightforest:uncrafting_table', 'twilightforest:uncrafting'),
    ('chipped:botanist_workbench', 'chipped:workbench'),
    ('aether:freezer', 'aether:freezer'),
    ('aether:incubator', 'aether:incubator'),
    ('aether:altar', 'aether:altar'),
    ('occultism:storage_controller', 'occultism:storage_controller'),
    ('ars_nouveau:storage_lectern', 'ars_nouveau:storage_lectern'),
    ('create:schematic_table', 'create:schematic_table'),
    ('create:schematicannon', 'create:schematicannon'),
    ('computercraft:computer_normal', 'computercraft:computer'),
    ('computercraft:disk_drive', 'computercraft:disk_drive'),
    ('computercraft:printer', 'computercraft:printer'),
)


def xyz(position):
    return ' '.join(map(str, position))


def slug(menu_id):
    return menu_id.replace(':', '__')


def current_menu(state):
    return state.get('mod_menu') or {}


class Shots:
    def __init__(self, client, ctl, console, evidence):
        self.client = client
        self.ctl = ctl
        self.console = console
        self.evidence = evidence
        self.shots = evidence / 'menus'
        self.shots.mkdir(parents=True, exist_ok=True)

    def status(self, label, predicate, timeout=35):
        return wait_control(self.client, self.evidence, label,
                            lambda: self.ctl('status', timeout=8), predicate, timeout,
                            interval=0.2)

    def setup(self):
        last_x = FIRST_X + STEP * (len(TARGETS) - 1)
        self.console.reply(
            'gamerule doDaylightCycle false', 'gamerule doWeatherCycle false',
            'gamerule doMobSpawning false', 'time set 6000', 'weather clear',
            'difficulty peaceful', f'forceload add {FIRST_X - 16} {ROW_Z - 16} {last_x + 16} {ROW_Z + 16}',
            label='SHOTS_PRELOAD', timeout=120,
        )
        corners = ((FIRST_X - 2, ROW_Z - 2), (last_x + 2, ROW_Z + 6))
        self.wait_server('SHOTS_LOADED', [f'if loaded {x} {ROW_Y} {z}' for x, z in corners], 180)
        self.console.reply(
            f'fill {FIRST_X - 2} {ROW_Y - 1} {ROW_Z - 2} {last_x + 2} {ROW_Y - 1} {ROW_Z + 6} minecraft:smooth_stone',
            f'fill {FIRST_X - 2} {ROW_Y} {ROW_Z - 2} {last_x + 2} {ROW_Y + 4} {ROW_Z + 6} minecraft:air',
            label='SHOTS_FLOOR', timeout=120,
        )
        self.wait_server('SHOTS_FLOOR_READY', [f'if block {x} {ROW_Y - 1} {z} minecraft:smooth_stone'
                                               for x, z in corners], 30)
        placed = {}
        for index, (block, _) in enumerate(TARGETS):
            position = (FIRST_X + STEP * index, ROW_Y, ROW_Z)
            mark = f'HORIZON_SHOT_PLACED_{index}'
            reply = self.console.reply(
                f'setblock {xyz(position)} {block}',
                f'execute if block {xyz(position)} {block} run say {mark}',
                label=f'SHOTS_PLACE_{index}', timeout=30,
            )
            placed[block] = mark in reply
        return placed

    def wait_server(self, label, tests, timeout):
        marks = [f'HORIZON_{label}_{index}' for index in range(len(tests))]
        deadline = time.monotonic() + timeout
        while True:
            reply = self.console.reply(
                *(f'execute {test} run say {mark}' for test, mark in zip(tests, marks)),
                label=label, timeout=30,
            )
            if all(mark in reply for mark in marks):
                return
            if time.monotonic() > deadline:
                raise SystemExit(f'NeoForge never satisfied {label}: {tests}')
            time.sleep(2)

    def join(self):
        self.ctl('connect', f'127.0.0.1:{PORT}', NAME, timeout=60)

        def ready(state):
            server = state.get('server') or {}
            return (state.get('screen') == 'playing' and not current_menu(state)
                    and server.get('loaded')
                    and (state.get('renderer') or {}).get('drawn_sections', 0) > 0)

        self.status('shots-world', ready, 420)
        self.console.reply(f'gamemode survival {NAME}', f'clear {NAME}', label='SHOTS_PLAYER')

    def face(self, position, block):
        x, y, z = position
        stand = (x + 0.5, ROW_Y, z + 3.5)
        pitch = math.degrees(math.atan2(stand[1] + 1.62 - (y + 0.5), 3.0))
        self.console.reply(f'tp {NAME} {xyz(stand)} 180 {pitch:.4f}', label='SHOTS_FACE')
        self.status('shots-position', lambda state: len(
            (pos := (state.get('player') or {}).get('position') or [])
        ) == 3 and math.dist(pos, stand) < 0.12)
        self.ctl('look', 180, f'{pitch:.4f}')
        self.status('shots-hit', lambda state: (state.get('target') or {}).get('pos') == [x, y, z], 30)
        return ((self.ctl('status', timeout=8).get('target') or {}).get('block'))

    def close(self):
        for _ in range(3):
            state = self.ctl('status', timeout=8)
            if state.get('screen') == 'playing' and not current_menu(state):
                return
            self.ctl('key', 'escape', 'tap')
            time.sleep(0.4)
        self.status('shots-close', lambda value: value.get('screen') == 'playing'
                    and not current_menu(value), 20)

    def capture(self, index, block, menu_id, placed):
        position = (FIRST_X + STEP * index, ROW_Y, ROW_Z)
        row = {'block': block, 'expected': menu_id, 'placed': placed, 'faced': False,
               'opened': None, 'screen': None, 'ok': False, 'shot': None}
        started = time.monotonic()
        try:
            if not placed:
                raise RuntimeError('the server did not place the block')
            row['target_block'] = self.face(position, block)
            row['faced'] = True
            self.ctl('mouse', 'right', 'click')
            try:
                state = self.status(f'shots-open-{index}', lambda value: value.get('screen') != 'playing'
                                    or bool(current_menu(value)), OPEN_SECONDS)
            except RuntimeError:
                state = self.ctl('status', timeout=8)
            time.sleep(1.0)
            state = self.ctl('status', timeout=8)
            row['screen'] = state.get('screen')
            row['opened'] = current_menu(state).get('id')
            row['ok'] = row['opened'] == menu_id
            name = slug(menu_id) + ('' if row['ok'] else '-unexpected')
            path = self.shots / f'{name}.png'
            self.ctl('screenshot', path, timeout=45)
            row['shot'] = f'menus/{path.name}'
            try:
                ui = self.ctl('ui', timeout=8)
                (self.shots / f'{name}.ui.json').write_text(json.dumps(ui, indent=1), encoding='utf-8')
                row['widgets'] = len(ui.get('widgets', []))
            except (ValueError, subprocess.TimeoutExpired) as error:
                row['ui_error'] = str(error)[:200]
            self.close()
        except (RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
            row['error'] = str(error)[:300]
            try:
                self.close()
            except (RuntimeError, ValueError, subprocess.TimeoutExpired):
                pass
        row['seconds'] = round(time.monotonic() - started, 1)
        return row


def run(shots):
    placed = shots.setup()
    shots.join()
    rows = []
    summary_path = shots.evidence / 'summary.json'
    for index, (block, menu_id) in enumerate(TARGETS):
        if shots.client.poll() is not None:
            rows.append({'block': block, 'expected': menu_id, 'ok': False, 'error': 'client stopped'})
            continue
        rows.append(shots.capture(index, block, menu_id, placed.get(block, False)))
        opened = sum(1 for row in rows if row.get('ok'))
        summary_path.write_text(json.dumps({'opened': opened, 'total': len(TARGETS), 'menus': rows},
                                           indent=2) + '\n', encoding='utf-8')
        print(f'HORIZON_MENU_SHOT {index + 1}/{len(TARGETS)} ok={rows[-1].get("ok")}', flush=True)
    opened = sum(1 for row in rows if row.get('ok'))
    print(f'HORIZON_MENU_SHOTS opened={opened}/{len(TARGETS)}', flush=True)
    return opened


def prepare_content(horizon, home, evidence):
    # horizon-prepare runs the 26.3 data generator: call this phase with Java 25.
    evidence.mkdir(parents=True, exist_ok=True)
    prepare(horizon, home, evidence, include={'ae2', 'farmersdelight', 'apotheosis'})


def play(horizon, home, evidence):
    # NeoForge 1.21.1 exports the registries and serves the world: call this phase with Java 21.
    evidence.mkdir(parents=True, exist_ok=True)
    states = export_states(horizon, home, evidence)
    runtime = home.parent / 'runtime'
    runtime.mkdir(mode=0o700, exist_ok=True)
    game = home.parent / 'horizon-game'
    (game / 'options.txt').write_text(
        'chatVisibility:2\nguiScale:3\nlang:en_us\ntutorialStep:none\n', encoding='utf-8',
    )
    bins = horizon / 'target' / 'fast'
    resources = horizon / '.local' / 'horizon-client' / '26.3'
    env = dict(os.environ, XDG_RUNTIME_DIR=str(runtime), HORIZON_SERVER_STATES=str(states))
    with (evidence / 'shots-client.log').open('wb') as log:
        client = subprocess.Popen(
            [bins / 'horizon-client', '--resources', resources, '--control', '--offscreen',
             '--render-distance', '4', '--width', '1280', '--height', '720'],
            cwd=game, env=env, stdout=log, stderr=subprocess.STDOUT,
        )
        try:
            ctl = ctl_client(bins, env, game)
            wait_control(client, evidence, 'shots-title', lambda: ctl('status', timeout=8),
                         lambda value: value.get('screen') == 'title', 1200)
            with running_server(home, evidence) as server:
                opened = run(Shots(client, ctl, server_console(server, evidence / 'server.log'), evidence))
        finally:
            stop_process(client, timeout=15)
    if not opened:
        raise SystemExit('No menu opened: the stand or the client is broken')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('phase', choices=('prepare', 'play'))
    for name in ('horizon', 'home', 'evidence'):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    phase = prepare_content if args.phase == 'prepare' else play
    phase(args.horizon.resolve(), args.home.resolve(), args.evidence.resolve())
