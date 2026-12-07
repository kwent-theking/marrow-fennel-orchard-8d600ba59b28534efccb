"""Compare real Rust container interaction with the private Java JEI reference."""
from collections import Counter
from itertools import chain
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import shutil
import socket
import subprocess
import sys
import time
from zipfile import ZipFile

from stand128 import configure_server, running_server, server_args

# Stand regression ceiling and the original small-catalog target, in bytes.
CATALOG_LIMIT = 192 * 1024 * 1024
CATALOG_TARGET = 128 * 1024 * 1024


def read(path):
    return json.loads(path.read_bytes())


def write(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False) + '\n', encoding='utf-8')


SERVER_STATE_FILES = (
    'server-states.tsv',
    'server-states.registries.tsv',
    'server-states.codecs.tsv',
    'server-states.blocks.tsv',
    'server-states.items.tsv',
    'server-states.entities.tsv',
    'server-states.block_entities.tsv',
    'server-states.menus.tsv',
)


def _valid_server_states(directory):
    return all((directory / name).is_file() and (directory / name).stat().st_size > 0
               for name in SERVER_STATE_FILES)


def _copy_server_states(source, target):
    target.mkdir(parents=True, exist_ok=True)
    for name in SERVER_STATE_FILES:
        pending = target / f'{name}.tmp'
        try:
            shutil.copyfile(source / name, pending)
            pending.replace(target / name)
        finally:
            pending.unlink(missing_ok=True)


def _terminate_process(process, grace=2.0):
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=10)


def export_server_states(horizon, server, output):
    os.environ['HORIZON_NEOFORGE'] = '21.1.265'
    tools_dir = str(horizon / 'tools')
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    import neoforge_oracle as oracle

    oracle.LOCAL = server.parent / 'registry-oracle'
    states = output / 'server-states.tsv'
    sync = server / 'mods' / 'horizon-sync.jar'
    cache_dir = os.environ.get('HORIZON_SERVER_STATES_CACHE_DIR')
    if cache_dir:
        cache_path = Path(cache_dir)
        if _valid_server_states(cache_path):
            _copy_server_states(cache_path, output)
            assert _valid_server_states(output), 'cached server states incomplete'
            if not sync.exists():
                shutil.copyfile(oracle.build_sync(server), sync)
            return states, True

    configure_server(server)
    world_dir = server / 'world'
    had_world = (world_dir / 'level.dat').is_file()
    oracle_world = server / 'state-oracle-world'
    if had_world:
        shutil.rmtree(oracle_world, ignore_errors=True)
        shutil.copytree(world_dir, oracle_world, ignore=shutil.ignore_patterns('session.lock'))
        props = server / 'server.properties'
        props.write_text(props.read_text(encoding='utf-8') + 'level-name=state-oracle-world\n', encoding='utf-8')

    destination = server / 'mods' / 'horizon-oracle.jar'
    assert not destination.exists()
    for name in SERVER_STATE_FILES:
        (output / name).unlink(missing_ok=True)
    shutil.copyfile(oracle.build(server), destination)
    oracle_log = output / 'state-oracle.log'
    cmd = ['java', '-Xmx3000M', f'-Dhorizon.oracle.stateids={states}', server_args(server), 'nogui']
    try:
        with oracle_log.open('wb') as log:
            proc = subprocess.Popen(cmd, cwd=server, stdin=subprocess.DEVNULL,
                                    stdout=log, stderr=subprocess.STDOUT)
            try:
                deadline = time.monotonic() + 600
                saved_deadline = None
                stopped_cleanly = False
                last_size = -1
                while proc.poll() is None and time.monotonic() < deadline:
                    if oracle_log.is_file():
                        size = oracle_log.stat().st_size
                        if size != last_size:
                            last_size = size
                            text = oracle_log.read_text(encoding='utf-8', errors='replace')
                            if (had_world and 'horizon-oracle: wrote codec trees to ' in text
                                    and _valid_server_states(output)):
                                stopped_cleanly = True
                                break
                            if saved_deadline is None and 'All dimensions are saved' in text:
                                saved_deadline = min(deadline, time.monotonic() + 2.0)
                    if saved_deadline is not None and time.monotonic() >= saved_deadline:
                        stopped_cleanly = True
                        break
                    time.sleep(0.1)
                if proc.poll() is None:
                    if not stopped_cleanly:
                        _terminate_process(proc)
                        raise subprocess.TimeoutExpired(cmd, 600)
                    _terminate_process(proc)
                elif proc.returncode != 0:
                    raise subprocess.CalledProcessError(proc.returncode, cmd)
            finally:
                _terminate_process(proc)
    finally:
        destination.unlink(missing_ok=True)
        if had_world:
            shutil.rmtree(oracle_world, ignore_errors=True)
            configure_server(server)
    assert _valid_server_states(output), 'missing server state export files'
    save_dir = os.environ.get('HORIZON_SAVE_SERVER_STATES_DIR')
    if save_dir:
        _copy_server_states(output, Path(save_dir))
    if not sync.exists():
        shutil.copyfile(oracle.build_sync(server), sync)
    return states, False


def transfer_handlers(sidebar):
    """Only export runnable paths with a unique registration for the menu and category."""
    registered = {}
    for row in read(sidebar / 'recipe-transfer-handlers.json'):
        if row.get('menu') and row['category'] != '*':
            registered.setdefault((row['menu'], row['category']), []).append(row)
    fixtures = read(sidebar / 'recipe-transfer-fixtures.json')
    mappings = {(case['menu'], case['category']): case for case in fixtures.values()}
    for key, fixture in mappings.items():
        if key not in registered:
            registered[key] = [fixture['registration']]
    handlers = []
    for key, rows in registered.items():
        if len(rows) != 1:
            continue
        row, = rows
        base = {'menu': row['menu'], 'category': row['category']}
        # Cooking handlers (CookingRecipeTransferInfo) are not fixed, but a live fixture packet proves their lists.
        if row['path'] == 'jei_basic' and (row.get('fixed_slots') or key in mappings):
            # Extra menu data can be required by mod factories. The actual Java packet
            # provides the lists for the live fixtures in that case.
            fields = ('recipe_slots', 'inventory_slots', 'require_complete_sets')
            mapping = mappings.get(key, row)
            if all(field in mapping for field in fields):
                handlers.append({**base, 'path': 'jei', **{field: mapping[field] for field in fields}})
        elif row['path'] == 'create_blueprint' and row['channel'] == 'create:blueprint_complete_recipe':
            handlers.append({**base, 'path': 'create_blueprint'})
    assert {(row['menu'], row['category']) for row in handlers} >= mappings.keys(), \
        'the runnable catalog is missing a JEI transfer fixture'
    return handlers


def catalog(java, mods):
    craft = read(java / 'craft.json')
    assembly = read(java / 'assembly.json')
    laser = [read(java / name) for name in ('laser.json', 'laser-after.json')]
    assert laser[0]['rarity_count'] == len(laser), 'Capture all laser rarity pages'
    namespace, key = assembly['source_ids'][0].split(':', 1)
    create = next(mods.glob('create-1.21.1-*.jar'))
    with ZipFile(create) as archive:
        definition = json.loads(archive.read(f'data/{namespace}/recipe/{key}.json'))
    machines = {'create:deploying': 'create:deployer', 'create:pressing': 'create:mechanical_press',
                'create:filling': 'create:spout', 'create:cutting': 'create:mechanical_saw'}
    steps = [machines[step['type']] for step in definition['sequence']]
    recipes = [
        {'title': 'Crafting', 'pages': [craft]},
        {'title': 'Recipe Sequence', 'pages': [assembly],
         'sequence': {'loops': definition['loops'], 'steps': steps,
                      'has_secondary_output': len(definition['results']) > 1}},
        {'title': 'Laser Drill Items', 'pages': laser},
    ]
    sidebar = java / 'sidebar'
    summary = read(sidebar / 'recipe-catalog-summary.json')
    with (sidebar / 'recipe-data.jsonl').open(encoding='utf-8') as source:
        runtime_recipes = [json.loads(line) for line in source]
    assert len(runtime_recipes) == summary['recipes'] > 3
    draw_table = read(sidebar / 'recipe-draw-table.json')
    check_draw_table(runtime_recipes, draw_table, summary)
    with (sidebar / 'recipe-alternatives.jsonl').open(encoding='utf-8') as source:
        ingredient_sets = [json.loads(line) for line in source]
    assert len(ingredient_sets) == summary['alternative_sets']

    def source_key(recipe):
        page = recipe['pages'][0]
        return page['category'], tuple(page['source_ids'])

    def slot_signature(recipe):
        return [(slot['role'], [(item['id'], item['amount']) for item in slot_ingredients(slot, ingredient_sets)])
                for slot in recipe['pages'][0]['slots']]

    # Keep the interactive captures for the same recipe when the live export agrees.
    captures = {source_key(recipe): index for index, recipe in enumerate(recipes)}
    indices = []
    for recipe in runtime_recipes:
        key = source_key(recipe)
        matched = captures.get(key)
        if matched is not None and slot_signature(recipe) == slot_signature(recipes[matched]):
            index = captures.pop(key)
        else:
            index = len(recipes)
            recipes.append(recipe)
        indices.append(index)

    def remap(row):
        return {mode: [indices[index] for index in row[mode]] for mode in ('recipes', 'uses')}

    with (sidebar / 'recipe-focus.jsonl').open(encoding='utf-8') as source:
        rows = (json.loads(line) for line in source)
        focus = {row['key']: remap(row) for row in rows}
    assert len(focus) == summary['indexed_items']
    cases = [dict(remap(row), key=row['key']) for row in read(sidebar / 'recipe-lookups.json')]
    catalog_data = {'schema': 1, 'recipes': recipes, 'focus': focus, 'ingredient_sets': ingredient_sets,
                    'draw_table': draw_table, 'transfer_handlers': transfer_handlers(sidebar)}
    return catalog_data, cases, indices


def check_draw_table(recipes, table, summary):
    """Cross-check the written references and unique entries against the probe's counters."""
    assert summary['draw_budget_fair'] is True
    assert isinstance(table, list) and len(table) == summary['draw_unique_lists'] > 0
    assert all(isinstance(ops, list) and 1 <= len(ops) <= 256 for ops in table)
    assert sum(map(len, table)) == summary['draw_ops']
    fingerprints = {hashlib.sha256(json.dumps(ops, sort_keys=True).encode('utf-8')).digest() for ops in table}
    assert len(fingerprints) == len(table), 'duplicate draw lists in the catalog table'
    references = Counter()
    by_category = Counter()
    unique_lists = Counter()
    unique_ops = Counter()
    for recipe in recipes:
        for page in recipe['pages']:
            if page['slot_preview']:
                assert 'draw_ref' not in page and not page['draw']
                continue
            ref = page['draw_ref']
            assert type(ref) is int and 0 <= ref < len(table), f'invalid draw_ref {ref!r}'
            assert 'draw' not in page
            category = page['category']
            if ref not in references:
                unique_lists[category] += 1
                unique_ops[category] += len(table[ref])
            references[ref] += 1
            by_category[category] += 1
    assert len(references) == len(table), 'unused draw table entry'
    assert sum(references.values()) == summary['draw_references'] == summary['captured_recipes']
    assert by_category == summary['draw_captured']
    budgets = summary['draw_budget']['categories']
    assert set(unique_lists) <= budgets.keys()
    for category, usage in budgets.items():
        assert (unique_lists[category], unique_ops[category]) == (usage['unique_lists'], usage['unique_ops'])
    assert any(count > 1 for count in references.values()), 'the catalog did not share any draw entries'


def slot_ingredients(slot, ingredient_sets):
    if 'ingredient_set' in slot:
        return ingredient_sets[slot['ingredient_set']]
    return slot['ingredients']


def catalog_size(path, sidebar):
    """Report the actual Rust catalog size alongside the Java table size and reference counts."""
    summary_path = sidebar / 'recipe-catalog-summary.json'
    summary = read(summary_path)
    size = path.stat().st_size
    summary['catalog_bytes'] = size
    pending = summary_path.with_suffix('.json.tmp')
    write(pending, summary)
    pending.replace(summary_path)
    live = summary.get('live_lookup', {})
    return {'bytes': size, 'limit': CATALOG_LIMIT, 'target': CATALOG_TARGET,
            'java_files': summary['file_bytes'], 'draw_bytes': summary['draw_bytes'],
            'draw_unique_lists': summary['draw_unique_lists'], 'draw_references': summary['draw_references'],
            'lookup_time_chars': live.get('lookup_time_chars'), 'lookup_time_recipes': live.get('lookup_time_recipes')}


def stage_gui_assets(resources, server):
    mods = server / 'mods'
    with ZipFile(next(mods.glob('jei-*-neoforge-*.jar'))) as archive:
        sprites = [member for member in archive.namelist()
                   if member.startswith('assets/jei/textures/gui/sprites/')
                   and member.endswith(('.png', '.png.mcmeta'))]
        assert 'assets/jei/textures/gui/sprites/gui_background_v2.png' in sprites
        for member in sprites:
            path = PurePosixPath(member)
            assert '..' not in path.parts and not path.is_absolute()
            target = resources.joinpath(*path.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(archive.read(member))
    neoforge = server / 'libraries/net/neoforged/neoforge/21.1.265/neoforge-21.1.265-universal.jar'
    for jar, member in (
        (next(mods.glob('titanium-*.jar')), 'assets/titanium/textures/gui/background.png'),
        (neoforge, 'assets/neoforge/textures/gui/icons.png'),
    ):
        with ZipFile(jar) as archive:
            target = resources / member
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(archive.read(member))


def catalog_textures(data):
    """The mod texture files the catalog's captured draws sample, as jar members (jei::gui_textures)."""
    members = set()
    inline = (page.get('draw', ()) for recipe in data['recipes'] for page in recipe['pages'])
    for ops in chain(data.get('draw_table', ()), inline):
        for draw in ops:
            op = draw['op']
            if op not in ('blit', 'blit_scaled', 'sprite', 'animated_blit'):
                continue
            texture = draw['args'][0]
            if op == 'sprite':
                namespace, _, name = texture.rpartition(':')
                texture = f'{namespace}:textures/gui/sprites/{name}.png'
            namespace, _, path = texture.partition(':')
            member = PurePosixPath('assets', namespace, path)
            if (namespace not in ('', 'minecraft') and path.startswith('textures/') and path.endswith('.png')
                    and '..' not in member.parts and not member.is_absolute()):
                members.add(member.as_posix())
    return members


def stage_catalog_textures(resources, server, data):
    """Copy the mod textures the captured draws sample from the pack's jars into the
    client resources, where the HUD atlas packs them (hud::set_jei_textures)."""
    wanted = catalog_textures(data)
    staged = 0
    for jar in sorted((server / 'mods').glob('*.jar')):
        if not wanted:
            break
        with ZipFile(jar) as archive:
            for member in sorted(wanted.intersection(archive.namelist())):
                target = resources.joinpath(*PurePosixPath(member).parts)
                if not target.is_file():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(archive.read(member))
                    staged += 1
                wanted.discard(member)
    return {'staged': staged, 'missing': sorted(wanted)}


def console(server, *commands):
    assert server.poll() is None, 'NeoForge exited'
    server.stdin.write(('\n'.join(commands) + '\n').encode())
    server.stdin.flush()


def wait(observe, condition, seconds, label, interval=0.05):
    started = time.monotonic()
    deadline = started + seconds
    value = None
    while True:
        value = observe()
        if condition(value):
            return value
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        step = interval if time.monotonic() - started < 1.0 else max(interval, 0.2)
        time.sleep(min(step, remaining))
    raise TimeoutError(f'{label}; last observed: {value!r}')


class Client:
    def __init__(self, horizon, control_socket, evidence):
        self.ctl = [str(horizon / 'target/fast/horizon-ctl'), '--socket', str(control_socket)]
        self.socket_path = Path(control_socket)
        self.evidence = evidence
        self._sock = None
        self._reader = None

    def close(self):
        if self._reader is not None:
            try:
                self._reader.close()
            except OSError:
                pass
            self._reader = None
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    def _connect(self, timeout):
        if self._sock is None:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(timeout)
            sock.connect(str(self.socket_path))
            self._sock = sock
            self._reader = sock.makefile('r', encoding='utf-8', newline='\n')
        else:
            self._sock.settimeout(timeout)

    def invoke(self, *args, timeout=22):
        parts = [str(arg) for arg in args]
        if parts and parts[0] == 'screenshot' and len(parts) >= 2:
            parts[1] = str(Path(parts[1]).resolve())
        line = ' '.join(parts)
        if '\n' in line or '\r' in line:
            raise ValueError(f'control line contains newline: {line!r}')
        if not hasattr(socket, 'AF_UNIX'):
            result = subprocess.run([*self.ctl, '--timeout', str(timeout), *parts],
                                    capture_output=True, text=True, timeout=timeout + 10)
            if result.returncode:
                detail = result.stderr.strip() or result.stdout.strip()
                raise RuntimeError(f'{args[0]}: {detail[:400]}')
            return json.loads(result.stdout)
        payload = (line + '\n').encode('utf-8')
        for attempt in range(2):
            reused = self._sock is not None
            try:
                self._connect(timeout)
                self._sock.sendall(payload)
                reply = self._reader.readline()
                if not reply:
                    raise ConnectionResetError('the game closed the connection')
                data = json.loads(reply)
                if isinstance(data, dict) and 'error' in data:
                    raise RuntimeError(f'{args[0]}: {json.dumps(data)[:400]}')
                return data
            except (OSError, json.JSONDecodeError) as error:
                self.close()
                if attempt == 0 and reused and isinstance(error, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)):
                    continue
                raise RuntimeError(f'{args[0]}: {str(error)[:400]}') from error
        raise RuntimeError(f'{args[0]}: connection failed')

    def click(self, rect):
        x, y, w, h = rect
        self.invoke('click-at', x + w / 2, y + h / 2)

    def snapshot(self, name):
        path = self.evidence / f'{name}.png'
        self.invoke('screenshot', path, timeout=35)
        assert path.stat().st_size > 4096
        return path

    def jei(self):
        state = self.invoke('status')['jei']
        if state is None:
            raise RuntimeError('Horizon did not load its JEI recipe catalog')
        return state

    def sidebar(self):
        return self.invoke('status')['jei_sidebar']


def sidebar_search(client, query):
    """Clear and type a navigation query into the JEI sidebar search via the control socket."""
    x, y, w, h = client.sidebar()['search']
    client.invoke('click-at', x + w / 2, y + h / 2, 'right')
    client.invoke('type', query)


def compare_layout(view, java, ingredient_sets=()):
    fields = ('category', 'source_ids', 'bounds', 'rarity_pointer')
    assert all(view[key] == java.get(key, 0) for key in fields), view['category']
    expected = [{'role': slot['role'], 'rect': slot['rect'],
                 'ingredients': [item['id'] for item in slot_ingredients(slot, ingredient_sets)]}
                for slot in java['slots']]
    assert view['slots'] == expected, f"Slot data differs in {view['category']}"


def crop_pixels(path, view, area=None):
    x, y, w, h = view['area'] if area is None else area
    width, height = view['gui']
    px, py, pw, ph = round(x * 1280 / width), round(y * 720 / height), round(w * 1280 / width), round(h * 720 / height)
    return subprocess.check_output(['convert', str(path), '-crop', f'{pw}x{ph}+{px}+{py}', 'rgb:-'], timeout=20)


def crop_hash(path, view, area=None):
    return hashlib.sha256(crop_pixels(path, view, area)).digest()


def assert_java_panel(path):
    # The unobstructed panel paint is RGB C6C6C6 at this point in all three
    # Java screenshots, including both Create and Industrial Foregoing.
    assert_java_patch(path, '5x5+409+235', 25, 0xc6, 3, 'JEI panel skin')


def assert_java_patch(path, crop, count, color, tolerance, label):
    pixels = subprocess.check_output(
        ['convert', str(path), '-crop', crop, '+repage', '-depth', '8', 'rgb:-'], timeout=20)
    assert len(pixels) == 3 * count and all(abs(value - color) <= tolerance for value in pixels), label


def test_workbench(client, server, reference, java, evidence):
    assert client.jei()['transfer_available'], 'JEI transfer is unavailable'
    console(server, 'gamerule doDaylightCycle false', 'time set 6000', 'difficulty peaceful',
            'forceload add -2 -2 3 3', 'fill -2 80 -2 3 80 3 minecraft:stone',
            'fill -2 81 -2 3 84 3 minecraft:air', 'setblock 0 81 2 minecraft:crafting_table',
            'gamemode survival HorizonBench', 'clear HorizonBench', 'give HorizonBench minecraft:oak_planks 2',
            'tp HorizonBench 0.5 81 0.5 0 0')
    wait(lambda: client.invoke('state'),
         lambda s: s.get('player') and s['player']['block_pos'] == [0, 81, 0], 60, 'bench teleport')
    wait(lambda: client.invoke('inventory'), lambda inventory: 'minecraft:oak_planks' in json.dumps(inventory),
         35, 'bench inventory')

    def aim_at_workbench():
        if client.invoke('block', 0, 81, 2)['block'] != 'minecraft:crafting_table':
            return False
        try:
            client.invoke('look-at', 'block', 0, 81, 2)
        except RuntimeError as error:
            if 'no face of block [0, 81, 2] is visible from here' not in str(error):
                raise
            return False
        return True

    wait(aim_at_workbench, bool, 35, 'receive and aim at the workbench')
    client.invoke('mouse', 'right', 'click')
    wait(lambda: client.invoke('screen'), lambda s: s.get('craft_size') == 3, 35, 'open workbench')
    client.click([6, 6, 78, 14])
    start = wait(client.jei, lambda s: s['open'], 10, 'open recipe viewer')
    compare_layout(start, reference['recipes'][0]['pages'][0])
    plus_frame = client.snapshot('01-workbench-plus')
    client.click(start['view']['plus'])
    wait(client.jei, lambda s: s['transfer_result'] is True, 20, 'JEI transfer response')
    expected = read(java / 'transfer.json')

    def received(ui):
        slots = {slot['slot']: slot for slot in ui.get('slots', [])}
        grid = [slots[i] for i in range(100, 109) if slots.get(i, {}).get('item')]
        result = slots.get(200, {})
        return (len(grid) == expected['occupied'] and sum(s['count'] for s in grid) == 2
                and all(s['item'] == 'minecraft:oak_planks' for s in grid)
                and (result.get('item'), result.get('count')) == (expected['result'], expected['count']))

    write(evidence / 'transfer.json', wait(lambda: client.invoke('screen'), received, 35, 'server crafting grid'))
    client.snapshot('01-workbench-after')
    assert_java_panel(plus_frame)


def open_recipes(client):
    screen = client.invoke('screen')
    if 'craft_size' not in screen:
        client.invoke('open-inventory')
    if not client.jei()['open']:
        client.click([6, 6, 78, 14])
    wait(client.jei, lambda s: s['open'], 10, 'open recipe viewer')


def test_assembly(client, reference, evidence):
    open_recipes(client)
    client.click(client.jei()['view']['tabs'][1])
    assembly = wait(client.jei, lambda s: s['category'] == 'create:sequenced_assembly', 10, 'assembly tab')
    compare_layout(assembly, reference['recipes'][1]['pages'][0])
    write(evidence / 'assembly.json', assembly)
    view = assembly['view']
    left, top = view['area'][:2]
    # Check each hand below the ingredients, separately from the full view.
    step_slots = (slot['rect'] for slot in assembly['slots'][2:])
    hand_areas = [(left + x + 2, top + y + 31, 12, 18) for x, y, _, _ in step_slots]
    assert len(hand_areas) == 3, 'expected three deployers in the precision mechanism'

    def frame(name):
        path = client.snapshot(name)
        assert_java_panel(path)
        assert_java_patch(path, '3x3+487+570', 9, 0xea, 8, 'Create recipe arrow position')
        return [crop_hash(path, view, area) for area in [None, *hand_areas]]

    first = frame('02-assembly')
    wait(lambda: frame('02-assembly-later'),
         lambda hashes: all(now != before for now, before in zip(hashes, first, strict=True)),
         20, 'motion in each Rust assembly deployer')


def test_laser(client, reference, evidence):
    open_recipes(client)
    client.click(client.jei()['view']['tabs'][2])
    for rarity, expected in enumerate(reference['recipes'][2]['pages']):
        laser = wait(client.jei, lambda s: s['category'] == expected['category']
                     and s['rarity_pointer'] == rarity, 10, 'laser rarity page')
        compare_layout(laser, expected)
        assert laser['rarity_count'] == expected['rarity_count']
        assert laser['text'] == [draw['args'][0] for draw in expected['draw'] if draw['op'] == 'text']
        write(evidence / f'laser-{rarity}.json', laser)
        screenshot = client.snapshot(f'03-laser-{rarity}')
        assert_java_panel(screenshot)
        crop = '3x3+843+536' if rarity == 0 else '3x3+427+535'
        assert_java_patch(screenshot, crop, 9, 0x55, 3, 'Titanium rarity arrow')
        if rarity + 1 < laser['rarity_count']:
            client.click(laser['view']['rarity_buttons'][1])
    client.click(laser['view']['rarity_buttons'][0])
    wait(client.jei, lambda s: s['rarity_pointer'] == laser['rarity_count'] - 2, 10, 'laser left arrow')
    client.invoke('key', 'escape', 'tap')
    wait(client.jei, lambda s: not s['open'], 10, 'close recipe view')
    assert client.invoke('screen').get('craft_size') == 3, 'Escape returns to the workbench'


def test_sidebar(client, java, game, evidence):
    expected = read(java / 'sidebar-reference.json')
    layout = read(java / 'sidebar-catalog.json')
    all_items = [item['key'] for item in layout]
    if client.jei()['open']:
        client.invoke('key', 'escape', 'tap')
    if not client.invoke('screen').get('craft_size'):
        client.invoke('open-inventory')
    initial = wait(client.sidebar, lambda data: data and data['tiles'], 12, 'open Rust item catalog')
    assert initial['count'] == len(all_items)

    def keys(state):
        return [tile['key'] for tile in state['tiles']]

    assert keys(initial) == all_items[:len(initial['tiles'])]
    assert keys(initial)[:8] == expected['initial'][:8], 'first items compared with Java'
    client.snapshot('04-catalog')
    client.click(initial['arrows'][1])
    second = wait(client.sidebar, lambda state: state['page'] == 1, 10, 'next Rust catalog page')
    page_size = len(initial['tiles'])
    assert keys(second) == all_items[page_size:page_size + len(second['tiles'])]
    assert keys(second)[:8] == expected['second'][:8], 'second page compared with Java'
    x, y, w, h = second['tiles'][0]['rect']
    client.invoke('scroll-at', x + w / 2, y + h / 2, 1)
    wait(client.sidebar, lambda state: state['page'] == 0, 10, 'wheel goes back one page')

    window = subprocess.check_output(
        ['xdotool', 'search', '--onlyvisible', '--name', '^Horizon$'], text=True, timeout=15).splitlines()[-1]
    subprocess.run(['xdotool', 'windowfocus', '--sync', window], check=True, timeout=15)
    observed = {}
    for query, match in expected['searches'].items():
        x, y, w, h = initial['search']
        client.invoke('click-at', x + w / 2, y + h / 2, 'right')
        subprocess.run(['xdotool', 'type', '--clearmodifiers', '--delay', '16', query], check=True, timeout=15)
        state = wait(client.sidebar, lambda data: data['query'] == query, 10, f'Rust search {query!r}')
        assert state['page'] == 0 and state['focus']
        assert state['count'] == len(match), f'{query!r}: Java {len(match)}, Rust {state["count"]}'
        assert keys(state) == match[:len(state['tiles'])], f'{query!r}: Rust results differ from Java'
        observed[query] = {'count': state['count'], 'items': keys(state)}
    write(evidence / 'sidebar-search.json', observed)

    client.snapshot('05-catalog-search')
    tile = next(item for item in state['tiles'] if item['key'] == expected['item'])
    client.invoke('key', 'escape', 'tap')
    assert not client.sidebar()['focus'], 'Escape leaves the search field'
    x, y, w, h = tile['rect']
    client.invoke('scroll-at', x + w / 2, y + h / 2, 0)
    client.invoke('key', 'a', 'tap')
    added = wait(client.sidebar, lambda data: bool(data['bookmarks']), 10, 'add Rust bookmark with A')
    entry = {'type': 'ingredient', 'id': expected['item']}
    assert [b['entry'] for b in added['bookmarks']] == [entry]
    store = game / 'config/jei-bookmarks.json'
    assert read(store) == [entry], 'bookmark saved to the Horizon profile'
    client.snapshot('06-bookmark')
    x, y, w, h = added['bookmarks'][0]['rect']
    client.invoke('scroll-at', x + w / 2, y + h / 2, 0)
    client.invoke('key', 'a', 'tap')
    wait(client.sidebar, lambda data: not data['saved'], 10, 'remove Rust bookmark with A')
    assert read(store) == []
    write(evidence / 'sidebar-bookmarks.json', {'added': [entry], 'removed': True})
    return {'catalog_search': True, 'catalog_paging': True, 'catalog_bookmarks': True}


def test_recipe_catalog(client, catalog_data, cases, java, evidence):
    items = {row['key']: row for row in read(java / 'sidebar-catalog.json')}
    assert len(cases) >= 4, 'Java recipe and use lookups need multiple representative items'
    assert sum(bool(case['recipes']) for case in cases) >= 2
    assert sum(bool(case['uses']) for case in cases) >= 2
    observed = []
    saw_preview = False
    for case in cases:
        key = case['key']
        query = '&' + items[key]['id']
        for mode in ('recipes', 'uses'):
            expected = case[mode]
            if not expected:
                continue
            if client.jei()['open']:
                client.invoke('key', 'escape', 'tap')
            sidebar_search(client, query)
            filtered = wait(client.sidebar, lambda state: state['query'] == query and state['tiles'],
                            12, f'find the sidebar item for {mode}')
            tile = next(tile for tile in filtered['tiles'] if tile['key'] == key)
            client.invoke('key', 'escape', 'tap')
            x, y, w, h = tile['rect']
            client.invoke('click-at', x + w / 2, y + h / 2, 'right' if mode == 'uses' else 'left')
            view = wait(client.jei, lambda state: state['open'], 15, f'open {mode} for {query}')
            assert view['focus_matches'] == expected, f'{mode} for {query} differ from Java lookup order'
            assert view['recipe_index'] == expected[0] and view['focus_position'] == 0
            page = catalog_data['recipes'][expected[0]]['pages'][0]
            compare_layout(view, page, catalog_data['ingredient_sets'])
            saw_preview |= page.get('slot_preview', False)
            if len(expected) > 1:
                client.click(view['view']['recipe_arrows'][1])
                next_view = wait(client.jei, lambda state: state['focus_position'] == 1,
                                 10, f'next {mode} for {query}')
                assert next_view['recipe_index'] == expected[1]
                next_page = catalog_data['recipes'][expected[1]]['pages'][0]
                compare_layout(next_view, next_page, catalog_data['ingredient_sets'])
                saw_preview |= next_page.get('slot_preview', False)
                client.click(next_view['view']['recipe_arrows'][0])
                previous = wait(client.jei, lambda state: state['focus_position'] == 0,
                                10, f'previous {mode} for {query}')
                assert previous['recipe_index'] == expected[0]
            observed.append({'item': key, 'mode': mode, 'count': len(expected)})
    assert saw_preview, 'expected an observed category beyond the three captured recipes'
    write(evidence / 'recipe-lookups.json', observed)


def lava_preview_slot(page, ingredient_sets):
    for slot in page['slots']:
        for ingredient in slot_ingredients(slot, ingredient_sets):
            if ingredient['id'] == 'minecraft:lava':
                visual = ingredient.get('fluid_visual')
                assert visual, 'Create Spout lava has no exported fluid texture'
                assert visual['texture'] == 'minecraft:block/lava_still'
                return slot['rect']
    raise AssertionError('The Create Spout recipe has no lava slot')


def test_recipe_rendering(client, catalog_data, evidence):
    expected = catalog_data['focus']['create:blaze_cake']['recipes']
    index = next(i for i in expected if 'create:filling/blaze_cake' in catalog_data['recipes'][i]['pages'][0]['source_ids'])
    layout = catalog_data['recipes'][index]['pages'][0]
    sx, sy, sw, sh = lava_preview_slot(layout, catalog_data['ingredient_sets'])
    if client.jei()['open']:
        client.invoke('key', 'escape', 'tap')
    query = '&create:blaze_cake'
    sidebar_search(client, query)
    filtered = wait(client.sidebar, lambda value: value['query'] == query and value['tiles'],
                    12, 'find the Create Blaze Cake')
    tile = next(tile for tile in filtered['tiles'] if tile['key'] == 'create:blaze_cake')
    client.invoke('key', 'escape', 'tap')
    client.click(tile['rect'])
    state = wait(client.jei, lambda value: value['open'] and value['recipe_index'] == index,
                 12, 'open the Create Spout fluid recipe')
    compare_layout(state, layout, catalog_data['ingredient_sets'])
    view = state['view']
    left, top, *_ = view['area']
    center = (left + sx + 3, top + sy + 3, sw - 6, sh - 6)

    def lava_frame(name):
        pixels = crop_pixels(client.snapshot(name), view, center)
        red = sum(r > g + 25 and r > b + 45 for r, g, b in zip(pixels[::3], pixels[1::3], pixels[2::3]))
        assert red >= len(pixels) // 6, 'Lava texture must fill the sampled slot interior'
        return hashlib.sha256(pixels).digest()

    before = lava_frame('07-spout-lava')
    wait(lambda: lava_frame('07-spout-lava-later'), lambda after: after != before,
         15, 'animated lava texture in the Create Spout recipe')
    write(evidence / 'recipe-rendering.json', {'category': state['category'], 'lava_animated': True})


def boat_crafting_layout(catalog_data):
    for index in catalog_data['focus']['minecraft:oak_boat']['recipes']:
        page = catalog_data['recipes'][index]['pages'][0]
        if page['category'] != 'minecraft:crafting' or 'minecraft:oak_boat' not in page['source_ids']:
            continue
        assert page['slot_preview'], 'the oak boat must use a catalog preview'
        ingredients = [slot_ingredients(slot, catalog_data['ingredient_sets']) for slot in page['slots']]
        assert [item['id'] for item in ingredients[0]] == ['minecraft:oak_boat']
        targets = {100 + i for i, alternatives in enumerate(ingredients[1:]) if alternatives}
        assert targets == {103, 105, 106, 107, 108}, 'unexpected server grid from the Java crafting layout'
        return index, targets
    raise AssertionError('no Java crafting recipe for the oak boat')


def assert_catalog_transfer_button(view):
    assert view['plus'][2] > 0 and view['plus'][3] > 0, 'catalog crafting needs a real transfer button'


def test_catalog_transfer(client, server, catalog_data, evidence):
    index, targets = boat_crafting_layout(catalog_data)
    if client.jei()['open']:
        client.invoke('key', 'escape', 'tap')
    if client.invoke('screen').get('craft_size'):
        client.invoke('key', 'escape', 'tap')
        wait(lambda: client.invoke('screen'), lambda s: not s.get('craft_size'), 15, 'close the old workbench')
    console(server, 'clear HorizonBench', 'give HorizonBench minecraft:oak_planks 4')
    wait(lambda: client.invoke('inventory'), lambda data: 'minecraft:oak_planks' in json.dumps(data),
         25, 'deliver four planks')
    client.invoke('look-at', 'block', 0, 81, 2)
    client.invoke('mouse', 'right', 'click')
    wait(lambda: client.invoke('screen'), lambda s: s.get('craft_size') == 3, 25, 'reopen the workbench')
    query = '&minecraft:oak_boat'
    sidebar_search(client, query)
    sidebar = wait(client.sidebar, lambda s: s['query'] == query and s['tiles'], 12, 'find the oak boat')
    tile = next(tile for tile in sidebar['tiles'] if tile['key'] == 'minecraft:oak_boat')
    client.invoke('key', 'escape', 'tap')
    client.click(tile['rect'])
    recipe = wait(client.jei, lambda s: s['open'] and s['recipe_index'] == index,
                  15, 'open the exported oak boat recipe')
    assert_catalog_transfer_button(recipe['view'])
    assert recipe['transfer_enabled'] is False and recipe['transfer_result'] is None
    client.click(recipe['view']['plus'])

    def grid(screen):
        return {s['slot']: (s['item'], s['count']) for s in screen.get('slots', [])
                if (100 <= s['slot'] <= 108 or s['slot'] == 200) and s.get('item')}

    assert client.jei()['transfer_result'] is None
    assert not grid(client.invoke('screen')), 'insufficient ingredients must leave the workbench empty'
    console(server, 'give HorizonBench minecraft:oak_planks 6')
    recipe = wait(client.jei, lambda s: s['transfer_enabled'], 25, 'enable transfer with enough planks')
    client.invoke('key', 'shift', 'down')
    try:
        client.click(recipe['view']['plus'])
    finally:
        client.invoke('key', 'shift', 'up')
    wait(client.jei, lambda s: s['transfer_result'] is True, 20, 'NeoForge accepts the exported recipe')
    expected = {slot: ('minecraft:oak_planks', 2) for slot in targets}
    expected[200] = ('minecraft:oak_boat', 1)
    screen = wait(lambda: client.invoke('screen'), lambda s: grid(s) == expected,
                  35, 'server workbench with two complete sets of boat ingredients')
    write(evidence / 'catalog-transfer.json', {'insufficient_disabled': True, 'shift_transfer': grid(screen)})


# Slot-only categories before this lane, one of each kind, in preference order; any other
# captured category of the group stands in when none of these opens from the sidebar.
DRAW_2D_GROUPS = (
    ('vanilla', lambda namespace: namespace == 'minecraft',
     ('minecraft:smelting', 'minecraft:blasting', 'minecraft:smoking', 'minecraft:campfire_cooking')),
    ('create', lambda namespace: namespace == 'create', ('create:mystery_conversion',)),
    ('other', lambda namespace: namespace not in ('minecraft', 'create', 'jei'),
     ('apotheosis:salvaging', 'apotheosis:gem_cutting', 'irons_spellbooks:arcane_anvil',
      'irons_spellbooks:scroll_forge', 'industrialforegoing:fluid_extractor', 'industrialforegoing:laser_fluid')),
)
# A Rust vertex box against a Java JOML box, and a sampled sprite fraction.
DRAW_BOX_TOLERANCE = 0.51
DRAW_UV_TOLERANCE = 1e-3
# The item must be among the first sidebar results of its `&id` search.
SEARCH_REACH = 8
MIN_RECIPE_COLOURS = 8


def atlas_key(texture):
    """HudAtlas::pack's key for a texture file `ns:textures/<path>.png`: `<path>` for vanilla, `ns:<path>` for a mod."""
    namespace, _, path = texture.rpartition(':')
    path = path.removeprefix('textures/').removesuffix('.png')
    return path if namespace in ('', 'minecraft') else f'{namespace}:{path}'


def hud_rgba(argb):
    """A Java ARGB int as the HUD's rgba word (red in the low byte)."""
    argb &= 0xFFFFFFFF
    return (argb >> 16 & 0xFF) | (argb >> 8 & 0xFF) << 8 | (argb & 0xFF) << 16 | (argb >> 24) << 24


def text_rgba(argb):
    """Font.adjustColor: a text colour with nothing in its top six alpha bits is opaque."""
    argb &= 0xFFFFFFFF
    return hud_rgba(argb if argb & 0xFC000000 else argb | 0xFF000000)


def compare_draw_ops(painted, expected):
    """Rust's drawn calls (status draw_ops) against the Java capture's JOML boxes, call by call."""
    assert isinstance(painted, list), 'Rust reported no draw calls for a captured page'
    assert len(painted) == len(expected), f'Rust drew {len(painted)} calls, Java {len(expected)}'
    depth = 0
    for number, (rust, java) in enumerate(zip(painted, expected)):
        kind = java['kind']
        where = f'call {number} ({kind})'
        assert rust['kind'] == kind, f'{where}: Rust drew a {rust["kind"]}'
        if kind == 'scissor_pop':
            depth -= 1
        key = atlas_key(java['key']) if kind in ('region', 'animated') else java['key']
        assert rust['key'] == key, f'{where}: Rust key {rust["key"]!r}, Java {key!r}'
        size = 4 if kind in ('region', 'fill', 'animated', 'gradient', 'scissor_push') else 2
        if depth == 0 or kind in ('text', 'item', 'scissor_push', 'scissor_pop'):
            assert all(abs(a - b) <= DRAW_BOX_TOLERANCE for a, b in zip(rust['rect'][:size], java['rect'][:size])), \
                f'{where}: Rust box {rust["rect"]}, Java {java["rect"]}'
        if kind in ('region', 'animated'):
            assert rust['uv'] and all(abs(a - b) <= DRAW_UV_TOLERANCE for a, b in zip(rust['uv'], java['uv'])), \
                f'{where}: Rust uv {rust["uv"]}, Java {java["uv"]}'
        if 'color' in java:
            color = text_rgba(java['color']) if kind == 'text' else hud_rgba(java['color'])
            assert rust['color'] == color, f'{where}: Rust colour {rust["color"]:#x}, Java {color:#x}'
        if 'bottom' in java:
            assert rust['bottom'] == hud_rgba(java['bottom']), f'{where}: gradient bottom differs'
        if kind != 'item' and depth == 0:
            assert rust['drawn'] is True, f'{where}: Rust could not draw {key!r}'
        if kind == 'scissor_push':
            depth += 1


def draw_mutations(painted):
    """Changed copies of Rust's calls that compare_draw_ops must reject."""
    first = painted[0]
    yield 'call moved by one pixel', [dict(first, rect=[first['rect'][0] + 1, *first['rect'][1:]]), *painted[1:]]
    yield 'missing last call', painted[:-1]
    if len(painted) > 1 and painted[0] != painted[1]:
        yield 'swapped first two calls', [painted[1], painted[0], *painted[2:]]


def slot_preview_categories(catalog_data):
    """The catalog's slot-only recipes per category: what Rust still draws as bare slots."""
    return Counter(recipe['pages'][0]['category'] for recipe in catalog_data['recipes']
                   if recipe['pages'][0].get('slot_preview'))


def search_position(items, key):
    """Where the item is among the sidebar's `&id` results, in catalog order (jei::sidebar::Term)."""
    target = items[key]['id'].lower()
    return [name for name, row in items.items() if target in row['id'].lower()].index(key)


def draw_2d_sources(catalog_data, indices, evidence_rows, items):
    """Captured recipes with Java evidence by catalog index, and the sidebar clicks that open each first."""
    captured = {}
    for row in evidence_rows:
        index = indices[row['index']]
        page = catalog_data['recipes'][index]['pages'][0]
        assert page['category'] == row['category'] and not page['slot_preview'] and 'draw_ref' in page, \
            f'Java draw evidence {row["index"]} does not match catalog recipe {index}'
        captured[index] = row
    openers = {}
    for key, row in catalog_data['focus'].items():
        for mode in ('recipes', 'uses'):
            if key in items and row[mode] and row[mode][0] in captured:
                openers.setdefault(row[mode][0], []).append((key, mode))
    return captured, openers


def draw_preference(row, preferred):
    category = row['category']
    rank = preferred.index(category) if category in preferred else len(preferred)
    # Pages that sample only GUI textures first.
    other_textures = any(op['kind'] in ('region', 'animated') and not op['key'].partition(':')[2].startswith('textures/gui/')
                         for op in row['ops'])
    return rank, other_textures


def open_from_sidebar(client, items, key, mode):
    """Search the sidebar for the item's id and click its tile: left for recipes, right for uses."""
    if client.jei()['open']:
        client.invoke('key', 'escape', 'tap')
    query = '&' + items[key]['id']
    sidebar_search(client, query)
    filtered = wait(client.sidebar, lambda state: state['query'] == query and state['tiles'],
                    12, f'find {key} in the sidebar')
    tile = next(tile for tile in filtered['tiles'] if tile['key'] == key)
    client.invoke('key', 'escape', 'tap')
    x, y, w, h = tile['rect']
    client.invoke('click-at', x + w / 2, y + h / 2, 'right' if mode == 'uses' else 'left')


def check_draw_2d_group(client, catalog_data, items, captured, openers, group, member, preferred):
    choices = sorted((draw_preference(row, preferred), index) for index, row in captured.items()
                     if member(row['category'].partition(':')[0]) and index in openers)
    for _, index in choices:
        reachable = [(key, mode) for key, mode in openers[index] if search_position(items, key) < SEARCH_REACH]
        if reachable:
            break
    else:
        raise AssertionError(f'unreachable: no captured {group} recipe with Java evidence opens from the sidebar')
    key, mode = reachable[0]
    row = captured[index]
    page = catalog_data['recipes'][index]['pages'][0]
    open_from_sidebar(client, items, key, mode)
    state = wait(client.jei, lambda value: value['open'] and value['recipe_index'] == index,
                 15, f'open the captured {group} recipe')
    assert state['preview'] == 'captured', f'{group}: Rust shows a {state["preview"]} page'
    compare_layout(state, page, catalog_data['ingredient_sets'])
    compare_draw_ops(state['draw_ops'], row['ops'])
    for name, changed in draw_mutations(state['draw_ops']):
        try:
            compare_draw_ops(changed, row['ops'])
        except AssertionError:
            continue
        raise AssertionError(f'{group}: the comparison accepted a {name}')
    pixels = crop_pixels(client.snapshot(f'08-draw-2d-{group}'), state['view'])
    colours = set(zip(pixels[::3], pixels[1::3], pixels[2::3]))
    assert len(colours) >= MIN_RECIPE_COLOURS, f'{group}: the recipe area has only {len(colours)} colours'
    return {'category': row['category'], 'recipe': index, 'item': key, 'mode': mode, 'calls': len(row['ops']),
            'kinds': dict(Counter(op['kind'] for op in row['ops'])),
            'undrawn_items': [op['key'] for op in state['draw_ops'] if op['kind'] == 'item' and not op['drawn']]}


def test_recipe_draw_2d(client, catalog_data, indices, java, evidence):
    """Rust's replay of captured 2D draw for three formerly slot-only categories (vanilla,
    Create, another mod) against the Java capture's JOML boxes, then a slot-only page."""
    items = {row['key']: row for row in read(java / 'sidebar-catalog.json')}
    with (java / 'recipe-draw-evidence.jsonl').open(encoding='utf-8') as source:
        evidence_rows = [json.loads(line) for line in source]
    evidence_rows = [row for row in evidence_rows if all(op['kind'] != 'scene' for op in row['ops'])]
    captured, openers = draw_2d_sources(catalog_data, indices, evidence_rows, items)
    errors = (AssertionError, IndexError, KeyError, OSError, RuntimeError, StopIteration, subprocess.SubprocessError)
    checked, failures = {}, {}
    for group, member, preferred in DRAW_2D_GROUPS:
        try:
            checked[group] = check_draw_2d_group(client, catalog_data, items, captured, openers,
                                                 group, member, preferred)
        except errors as error:
            failures[group] = f'{type(error).__name__}: {error}'
    try:
        boat, _ = boat_crafting_layout(catalog_data)
        open_from_sidebar(client, items, 'minecraft:oak_boat', 'recipes')
        slots = wait(client.jei, lambda state: state['open'] and state['recipe_index'] == boat,
                     15, 'open the slot-only oak boat recipe')
        assert slots['preview'] == 'slots' and slots['draw_ops'] is None, \
            'a slot-only page must not replay draw calls'
        client.invoke('key', 'escape', 'tap')
    except errors as error:
        failures['slot_only'] = f'{type(error).__name__}: {error}'
    summary = read(java / 'recipe-catalog-summary.json')
    reasons = Counter()
    for counts in summary.get('draw_fallback', {}).values():
        reasons.update(counts)
    remaining = slot_preview_categories(catalog_data)
    write(evidence / 'recipe-draw-2d.json', {
        'checked': checked, 'failures': failures, 'captured_recipes': summary.get('captured_recipes'),
        'slot_preview_recipes': sum(remaining.values()), 'slot_preview_categories': dict(remaining.most_common()),
        'fallback_reasons': dict(reasons.most_common())})
    assert not failures, failures


# catalog_dynamic_lookups: evidence keys of each kind (RecipeCatalogProbe.recordEvidence) that the
# Rust client opens, outside the reference items, at most one key per item id.
DYNAMIC_SAMPLE = (('lookup_time', 6), ('variant', 4), ('plain', 4))
# A sampled key must be among this many results of its `&id` search.
DYNAMIC_SEARCH_REACH = 160
# Sidebar pages the opener may turn to reach it.
DYNAMIC_PAGE_TURNS = 8


def recipe_descriptor(page, ingredient_sets):
    """RecipeCatalogProbe.descriptor for a catalog page: category, source ids and each role's
    ingredients as sorted id*amount."""
    roles = {}
    for slot in page['slots']:
        roles.setdefault(slot['role'], []).extend(
            f"{item['id']}*{item['amount']}" for item in slot_ingredients(slot, ingredient_sets))
    return {'category': page['category'], 'source_ids': page['source_ids'],
            'roles': {role: sorted(values) for role, values in roles.items()}}


def compare_lookup(catalog_data, found, expected):
    """How the recipes at catalog indices `found` differ from a Java live lookup's descriptors
    (recipe-live-evidence.jsonl), as (category, detail) pairs; empty when they agree in order."""
    differences = []
    if len(found) != expected['n']:
        differences.append(('length', f"{len(found)} recipes, Java {expected['n']}"))
    for position, (index, java) in enumerate(zip(found, expected['recipes'])):
        rust = recipe_descriptor(catalog_data['recipes'][index]['pages'][0], catalog_data['ingredient_sets'])
        if rust != java:
            differences.append((java['category'], f"position {position}: catalog recipe {index} is "
                                f"{rust['category']} {rust['source_ids']}, Java {java['source_ids']}"))
    return differences


def scan_prediction(catalog_data, key, item_id, mode):
    """jei::Catalog::recipe_matches with the focus map stripped: the item-id scan, which stands
    only for the plain stack (jei::scans_as_plain_stack)."""
    if key and key.split('|', 1)[0] != item_id:
        return []
    roles = ('INPUT', 'CATALYST') if mode == 'uses' else ('OUTPUT',)
    sets = catalog_data['ingredient_sets']
    return [index for index, recipe in enumerate(catalog_data['recipes'])
            if any(slot['role'] in roles and any(item['id'] == item_id for item in slot_ingredients(slot, sets))
                   for page in recipe['pages'] for slot in page['slots'])]


def shown_ids(state):
    """The recipe Rust shows (status jei): category, source ids and each role's sorted ingredient ids."""
    roles = {}
    for slot in state['slots']:
        roles.setdefault(slot['role'], []).extend(slot['ingredients'])
    return state['category'], state['source_ids'], {role: sorted(ids) for role, ids in roles.items()}


def descriptor_ids(descriptor):
    return descriptor['category'], descriptor['source_ids'], {
        role: sorted(value.rpartition('*')[0] for value in values) for role, values in descriptor['roles'].items()}


def dynamic_sample(evidence_rows, items, references):
    """The evidence rows the Rust client opens: per kind, the first keys its sidebar search reaches."""
    chosen, ids = [], set()
    for kind, count in DYNAMIC_SAMPLE:
        taken = 0
        for row in evidence_rows:
            if taken == count:
                break
            key = row['key']
            if (row['kind'] != kind or key in references or key not in items or row['id'] in ids
                    or search_position(items, key) >= DYNAMIC_SEARCH_REACH):
                continue
            chosen.append(row)
            ids.add(row['id'])
            taken += 1
    return chosen


def open_key(client, items, key, mode):
    """Search the sidebar for the key's id, turn pages until its tile shows, and click it: left
    for recipes, right for uses."""
    if client.jei()['open']:
        client.invoke('key', 'escape', 'tap')
        wait(client.jei, lambda state: not state['open'], 10, 'close the recipe view')
    query = '&' + items[key]['id']
    sidebar_search(client, query)
    state = wait(client.sidebar, lambda value: value['query'] == query and value['tiles'],
                 12, f'find {key} in the sidebar')
    client.invoke('key', 'escape', 'tap')
    for _ in range(DYNAMIC_PAGE_TURNS):
        if any(tile['key'] == key for tile in state['tiles']) or state['page'] + 1 >= state['pages']:
            break
        page = state['page']
        client.click(state['arrows'][1])
        state = wait(client.sidebar, lambda value: value['page'] == page + 1, 10, f'next sidebar page for {key}')
    tile = next(tile for tile in state['tiles'] if tile['key'] == key)
    x, y, w, h = tile['rect']
    client.invoke('click-at', x + w / 2, y + h / 2, 'right' if mode == 'uses' else 'left')


def check_dynamic_list(client, catalog_data, items, row, mode, report):
    """One sampled key's recipes or uses in the Rust client against the Java live lookup. Returns
    the differences, and records the mutations the comparison must reject."""
    expected = row[mode]
    label = f"{row['key']} {mode}"
    open_key(client, items, row['key'], mode)
    state = wait(client.jei, lambda value: value['open'] and value['focus_matches'], 15, f'open {label}')
    found = state['focus_matches']
    assert state['recipe_index'] == found[0] and state['focus_position'] == 0, f'{label}: Rust opened another recipe'
    differences = compare_lookup(catalog_data, found, expected)
    if expected['recipes'] and shown_ids(state) != descriptor_ids(expected['recipes'][0]):
        differences.append((expected['recipes'][0]['category'], "the opened recipe differs from Java's first"))
    sets = catalog_data['ingredient_sets']
    mutations = [('dropped last', found[:-1])]
    if len(found) > 1 and (recipe_descriptor(catalog_data['recipes'][found[0]]['pages'][0], sets)
                           != recipe_descriptor(catalog_data['recipes'][found[1]]['pages'][0], sets)):
        mutations.append(('swapped first two', [found[1], found[0], *found[2:]]))
    for name, changed in mutations:
        report['mutations'][f'{label}: {name}'] = 'accepted' if not compare_lookup(
            catalog_data, changed, expected) else 'rejected'
    scan = scan_prediction(catalog_data, row['key'], row['id'], mode)
    scan_differs = bool(compare_lookup(catalog_data, scan, expected))
    report['rust'].append({'key': row['key'], 'kind': row['kind'], 'mode': mode, 'recipes': len(found),
                           'categories': sorted({recipe['category'] for recipe in expected['recipes']}),
                           'scan_differs': scan_differs, 'differences': len(differences)})
    return differences


def test_dynamic_lookups(client, catalog_data, cases, java, evidence):
    """Recipe and use lists for keys outside the reference items, recipes plugins create at lookup
    time included, against the Java live lookups of the same run, compared by recipe content:
    every evidence key through the catalog's focus map, then a sample opened in the Rust client."""
    summary = read(java / 'recipe-catalog-summary.json')
    live = summary.get('live_lookup', {})
    items = {row['key']: row for row in read(java / 'sidebar-catalog.json')}
    with (java / 'recipe-live-evidence.jsonl').open(encoding='utf-8') as source:
        evidence_rows = [json.loads(line) for line in source]
    references = {case['key'] for case in cases}
    report = {'java': live, 'evidence_rows': len(evidence_rows), 'rust': [], 'mutations': {}, 'failures': {}}
    catalog_mismatches = Counter()
    for row in evidence_rows:
        focus = catalog_data['focus'].get(row['key'], {'recipes': [], 'uses': []})
        for mode in ('recipes', 'uses'):
            for category, detail in compare_lookup(catalog_data, focus[mode], row[mode]):
                catalog_mismatches[category] += 1
                report['failures'].setdefault('catalog', []).append(f"{row['key']} {mode}: {detail}")
    report['catalog_mismatches_by_category'] = dict(catalog_mismatches.most_common())
    sample = dynamic_sample(evidence_rows, items, references)
    report['sample'] = [(row['key'], row['kind']) for row in sample]
    errors = (AssertionError, IndexError, KeyError, OSError, RuntimeError, StopIteration, subprocess.SubprocessError)
    rust_mismatches = Counter()
    for row in sample:
        for mode in ('recipes', 'uses'):
            if not row[mode]['n']:
                continue
            try:
                differences = check_dynamic_list(client, catalog_data, items, row, mode, report)
            except errors as error:
                differences = [('unopened', f'{type(error).__name__}: {error}')]
            for category, detail in differences:
                rust_mismatches[category] += 1
                report['failures'].setdefault('rust', []).append(f"{row['key']} {mode}: {detail}")
    if client.jei()['open']:
        client.invoke('key', 'escape', 'tap')
    report['rust_mismatches_by_category'] = dict(rust_mismatches.most_common())
    accepted = [name for name, outcome in report['mutations'].items() if outcome == 'accepted']
    if accepted:
        report['failures']['mutations'] = accepted
    # Beyond the fixed reference keys, at least two full batches of RecipeCatalogProbe.LIVE_BATCH (512) keys.
    live_floor = len(references) + 2 * 512
    if live.get('live_keys', 0) < live_floor:
        report['failures']['live'] = (f"the probe ran live lookups for {live.get('live_keys', 0)} keys, "
                                      f"fewer than {live_floor} (stop {live.get('stop')}, heap peak "
                                      f"{live.get('heap_peak_mb')} of {live.get('heap_max_mb')} MiB, "
                                      f"{live.get('full_collections')} full collections)")
    if not report['rust']:
        report['failures']['sample'] = 'no evidence key opened in the Rust client'
    if live.get('lookup_time_keys', 0) and not any(entry['kind'] == 'lookup_time' for entry in report['rust']):
        report['failures']['lookup_time'] = (f"Java found lookup-time recipes for {live['lookup_time_keys']} keys, "
                                             'but none was compared in the Rust client')
    # Report only: for plain keys the id scan can follow JEI's order; the mutations above prove the
    # comparison tells lists apart.
    report['scan_differs_lists'] = sum(entry['scan_differs'] for entry in report['rust'])
    write(evidence / 'recipe-dynamic.json', report)
    assert not report['failures'], {name: value if isinstance(value, str) else value[:6]
                                    for name, value in report['failures'].items()}
    return len(report['rust'])


def test_mapped_transfer(client, server, catalog_data, sidebar, evidence, fixture):
    fixtures = read(sidebar / 'recipe-transfer-fixtures.json')
    items = {row['key']: row for row in read(sidebar / 'sidebar-catalog.json')}
    menu_slots = 3 if fixture == 'furnace' else 9

    def machine_slots():
        return sorted([s['slot'] - 300, s['item'], s['count']] for s in client.invoke('screen')['slots']
                      if 300 <= s['slot'] < 300 + menu_slots and s.get('item'))

    receipts = {}
    for action in ('single', 'max'):
        java = fixtures[f'{fixture}-{action}']
        if client.jei()['open']:
            client.invoke('key', 'escape', 'tap')
        previous = client.invoke('screen')
        expected_after_close = Counter()
        if previous['screen'] == 'inventory':
            if previous.get('craft_size') == 3:
                for slot in previous['slots']:
                    if 100 <= slot['slot'] <= 108 and slot.get('item'):
                        expected_after_close[slot['item']] += slot['count']
                if expected_after_close:
                    expected_after_close.update(client.invoke('inventory')['counts'])
            client.invoke('key', 'escape', 'tap')
        wait(lambda: client.invoke('screen'), lambda state: state['screen'] != 'inventory', 15, 'close previous menu')
        # The server returns the crafting inputs after the client's screen has closed.
        if expected_after_close:
            wait(lambda: Counter(client.invoke('inventory')['counts']),
                 lambda counts: counts >= expected_after_close, 35, 'receive returned workbench items')
        # The case before leaves the same block behind: the client must see it go before the new one lands.
        console(server, 'clear HorizonBench', 'setblock 0 81 2 minecraft:air')
        wait(lambda: client.invoke('inventory')['counts'], lambda counts: not counts, 60, 'empty fixture inventory')
        wait(lambda: client.invoke('block', 0, 81, 2), lambda state: state['block'] == 'minecraft:air',
             60, 'remove the previous fixture block')
        console(server, f"setblock 0 81 2 {java['menu']}")
        wait(lambda: client.invoke('block', 0, 81, 2), lambda state: state['block'] == java['menu'],
             60, 'receive the fixture block')
        client.invoke('look-at', 'block', 0, 81, 2)
        client.invoke('mouse', 'right', 'click')
        wait(client.jei, lambda state: state['transfer_menu'] == java['menu'], 60, 'open transfer menu')
        assert not machine_slots(), 'fresh menu has occupied machine slots'

        output = java['output']
        key = output if output in items else next(key for key, row in items.items() if row['id'] == output)
        open_key(client, items, key, 'recipes')
        page = wait(client.jei, lambda state: state['open'], 15, f'open recipes for {output}')
        pages = catalog_data['recipes']
        matches = page['focus_matches']
        target = next(pos for pos, index in enumerate(matches)
                      if pages[index]['pages'][0]['category'] == java['category']
                      and pages[index]['pages'][0]['source_ids'] == java['source_ids'])
        for position in range(page['focus_position'] + 1, target + 1):
            client.click(page['view']['recipe_arrows'][1])
            page = wait(client.jei, lambda state: state['focus_position'] == position, 10, 'advance to fixture')
        assert page['focus_position'] == target and page['source_ids'] == java['source_ids']
        assert page['transfer_available'] is True
        assert_catalog_transfer_button(page['view'])
        assert page['transfer_enabled'] is False
        client.click(page['view']['plus'])
        assert client.jei()['transfer_result'] is None and not machine_slots(), 'missing items changed the menu'

        console(server, *(f'give HorizonBench {item} {count}' for item, count in java['supplies'].items()))
        def supplies_delivered():
            inventory = client.invoke('inventory')
            found = Counter()
            for slot in inventory['hotbar'] + inventory['main']:
                if slot.get('item') in java['supplies']:
                    found[slot['item']] += slot['count']
            return dict(found)

        wait(supplies_delivered, lambda found: found == java['supplies'], 60, 'deliver all fixture items')
        page = wait(client.jei, lambda state: state['transfer_enabled'], 60, 'complete fixture ingredients')
        assert page['transfer_plan'] == java['operations'], (page['transfer_plan'], java['operations'])
        if action == 'max':
            client.invoke('key', 'shift', 'down')
        try:
            client.click(page['view']['plus'])
        finally:
            if action == 'max':
                client.invoke('key', 'shift', 'up')
        wait(client.jei, lambda state: state['transfer_result'] is True, 60, 'server accepted mapped transfer')
        confirmed = wait(machine_slots, lambda slots: slots == java['slots'], 25, 'server-confirmed machine slots')
        receipts[action] = {'missing_disabled': True, 'plan': page['transfer_plan'], 'slots': confirmed}
    write(evidence / f'{fixture}-recipe-transfer.json', receipts)


def synced_recipe_revision(view):
    revision = view.get('server_recipe_revision')
    assert isinstance(revision, int) and revision > 0, 'JEI has no verified server recipe revision'
    return revision


def test_recipe_sync(client, server, server_home, evidence):
    if client.jei()['open']:
        client.invoke('key', 'escape', 'tap')
    initial = wait(client.jei, lambda s: s.get('server_recipe_revision', 0) > 0, 40,
                   'initial horizon_sync recipe snapshot')
    baseline = synced_recipe_revision(initial)
    pack = server_home / 'world/datapacks/horizon-jei-sync'
    directory = pack / 'data/horizon_jei_ci/recipe'
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / 'reload_fixture.json'

    def stage_recipe(amount):
        pending = path.with_suffix('.tmp')
        write(pending, {'type': 'minecraft:crafting_shaped', 'pattern': ['P'],
                        'key': {'P': {'item': 'minecraft:oak_planks'}},
                        'result': {'id': 'minecraft:nether_star', 'count': amount}})
        pending.replace(path)

    query = '&minecraft:nether_star'
    sidebar_search(client, query)
    wait(client.sidebar, lambda s: s['query'] == query and s['tiles'], 12, 'find the nether star')
    client.invoke('key', 'escape', 'tap')

    def click_result():
        tile = next(tile for tile in client.sidebar()['tiles'] if tile['key'] == 'minecraft:nether_star')
        client.click(tile['rect'])

    def reload_after(previous, command):
        console(server, command)
        state = wait(client.jei, lambda view: view.get('server_recipe_revision', 0) > previous,
                     150, 'apply a complete new horizon_sync recipe revision')
        return synced_recipe_revision(state)

    def result(expected):
        click_result()
        state = wait(client.jei, lambda s: s['open'], 12, 'open the live datapack recipe')
        assert state['source_ids'] == ['horizon_jei_ci:reload_fixture']
        assert state['recipe_output'] == [['minecraft:nether_star', expected]]
        client.invoke('key', 'escape', 'tap')

    click_result()
    assert client.jei()['open'] is False, 'the fixture recipe must be absent before the reload'
    stage_recipe(2)
    added = reload_after(baseline, 'reload')
    result(2)
    stage_recipe(3)
    edited = reload_after(added, 'reload')
    result(3)
    removed = reload_after(edited, 'datapack disable "file/horizon-jei-sync"')
    click_result()
    assert client.jei()['open'] is False, 'the disabled datapack recipe must disappear from JEI'
    write(evidence / 'recipe-sync.json', {'revisions': [baseline, added, edited, removed],
                                        'outputs': [2, 3], 'removed': True})


SCENE_PIXELS = 2


def scene_crop(source, target, area, sizes, name):
    x, y, w, h = area
    width, height, gui_w, gui_h = sizes
    left, top = round(x * width / gui_w), round(y * height / gui_h)
    right, bottom = round((x + w) * width / gui_w), round((y + h) * height / gui_h)
    subprocess.run(['convert', str(source), '-crop', f'{right-left}x{bottom-top}+{left}+{top}',
                    '+repage', '-scale', f'{w * SCENE_PIXELS}x{h * SCENE_PIXELS}!',
                    str(target / name)], check=True, timeout=20)
    return target / name


def scene_pixels(path):
    raw = subprocess.check_output(['convert', str(path), '-depth', '8', 'rgb:-'], timeout=20)
    return list(zip(raw[::3], raw[1::3], raw[2::3]))


def scene_mask(image, baseline, width, slots):
    """Isolate machine pixels by subtracting a real frame with just those models hidden."""
    assert len(image) == len(baseline) and len(image) % width == 0
    factor = SCENE_PIXELS
    masked = set()
    for offset, (visible, hidden) in enumerate(zip(image, baseline)):
        if max(abs(a - b) for a, b in zip(visible, hidden)) < 14:
            continue
        x, y = offset % width, offset // width
        if not any((sx - 2) * factor <= x < (sx + sw + 2) * factor
                   and (sy - 2) * factor <= y < (sy + sh + 2) * factor
                   for sx, sy, sw, sh in slots):
            masked.add((x, y))
    return masked


def scene_box(mask):
    assert len(mask) >= 200, f'only {len(mask)} machine pixels differ from the hidden frame'
    xs, ys = zip(*mask)
    return min(xs), min(ys), max(xs), max(ys)


def compare_scene_masks(java, rust):
    java_box, rust_box = scene_box(java), scene_box(rust)
    overlap = len(java & rust) / len(java | rust)
    assert max(abs(a - b) for a, b in zip(java_box, rust_box)) <= 5 * SCENE_PIXELS, \
        f'machine bounds differ: Java {java_box}, Rust {rust_box}'
    assert overlap >= 0.55, f'machine pixel overlap {overlap:.3f} is below 0.55'
    return {'java_box': java_box, 'rust_box': rust_box, 'mask_iou': round(overlap, 3)}


SCENE_NAMES = ('mixing', 'pressing', 'fan_haunting')
# Heated mixing (blaze burner head, rods, flame), fan washing and blasting (fluid block at Z=2),
# spout filling (nozzle stages, fluid column) and item draining (fluid volume).
SCENE_NAMES_MORE = ('mixing_heated', 'fan_washing', 'fan_blasting', 'spout_filling', 'draining')
STATIC_SCENES = ('draining',)


def test_recipe_scene_3d(client, catalog_data, indices, java, evidence, clock,
                         reference_file='recipe-scene-reference.json', expected=SCENE_NAMES,
                         report_file='recipe-scene-3d.json'):
    reference = read(java / reference_file)
    assert [case.get('name') or case['category'].split(':')[1] for case in reference] == list(expected)
    items = {row['key']: row for row in read(java / 'sidebar-catalog.json')}
    report = {}
    for case in reference:
        category = case['category']
        name = case.get('name') or category.split(':')[1]
        index = indices[case['index']]
        page = catalog_data['recipes'][index]['pages'][0]
        assert page['category'] == category and page['source_ids'] == case['source_ids']
        assert 'draw_ref' in page and not page['slot_preview']
        open_key(client, items, case['key'], case['mode'])
        state = wait(client.jei, lambda s: s['open'] and s['focus_position'] == 0, 15, name)
        for position in range(1, case['position'] + 1):
            client.click(state['view']['recipe_arrows'][1])
            state = wait(client.jei, lambda s: s['focus_position'] == position, 10, name)
        assert state['recipe_index'] == index
        compare_layout(state, page, catalog_data['ingredient_sets'])
        assert state['preview'] == 'captured'
        client.invoke('click-at', 2, 2, 'right')
        view = state['view']
        width = page['bounds'][2] * SCENE_PIXELS
        slots = [slot['rect'] for slot in page['slots']]
        masks, frames = {}, {}
        for label, frame in (('hidden', 'hidden'), ('start', '0'), ('later', '10')):
            pending = clock.with_suffix('.tmp')
            pending.write_text(frame, encoding='ascii')
            os.replace(pending, clock)
            # The scratch render in status also confirms that the clock change took effect.
            wait(client.jei, lambda s: any(op['kind'] == 'scene' and op['drawn'] == (label != 'hidden')
                                          for op in s['draw_ops']), 10, f'{name} {label}')
            rust = client.snapshot(f'scene-{name}-{label}-rust')
            sample = case['frames'][label]
            assert sample['bounds'][2:] == page['bounds'][2:]
            java_crop = scene_crop(java / sample['file'], evidence, sample['bounds'], sample['sizes'],
                                   f'scene-{name}-{label}-java-crop.png')
            rust_area = [view['area'][0], view['area'][1], *page['bounds'][2:]]
            rust_crop = scene_crop(rust, evidence, rust_area, [1280, 720, *view['gui']],
                                   f'scene-{name}-{label}-rust-crop.png')
            javap, rustp = scene_pixels(java_crop), scene_pixels(rust_crop)
            if label == 'hidden':
                java_base, rust_base = javap, rustp
                continue
            subprocess.run(['convert', str(java_crop), str(rust_crop), '+append',
                            str(evidence / f'scene-{name}-{label}-java-rust.png')], check=True, timeout=20)
            frames[label] = (javap, rustp)
            masks[label] = (scene_mask(javap, java_base, width, slots),
                            scene_mask(rustp, rust_base, width, slots))
        checks = {label: compare_scene_masks(*pair) for label, pair in masks.items()}
        java_mask, rust_mask = masks['start']
        shifted = {(x + 12 * SCENE_PIXELS, y) for x, y in rust_mask}
        try:
            compare_scene_masks(java_mask, shifted)
        except AssertionError:
            pass
        else:
            raise AssertionError(f'{name}: comparison accepted a 12-GUI-pixel translation')
        for side, label in enumerate(('java', 'rust')):
            before, after = frames['start'][side], frames['later'][side]
            footprint = masks['start'][side] | masks['later'][side]
            changed = sum(max(abs(a - b) for a, b in zip(before[y * width + x], after[y * width + x])) >= 14
                          for x, y in footprint)
            if name not in STATIC_SCENES:
                assert changed >= 20, f'{name}: {label} animation changed only {changed} sampled pixels'
            checks[f'{label}_changed'] = changed
        report[name] = checks
    write(evidence / report_file, report)
    client.invoke('key', 'escape', 'tap')


def set_draw_clock(clock, frame):
    pending = clock.with_suffix('.tmp')
    pending.write_text(str(frame), encoding='ascii')
    os.replace(pending, clock)


def draw_deltas(image, baseline, width, area, excluded=()):
    assert len(image) == len(baseline) and len(image) % width == 0
    x, y, w, h = (value * SCENE_PIXELS for value in area)
    ignored = [tuple(value * SCENE_PIXELS for value in rect) for rect in excluded]
    deltas = {}
    for offset, (visible, hidden) in enumerate(zip(image, baseline)):
        px, py = offset % width, offset // width
        if (x <= px < x + w and y <= py < y + h
                and not any(sx <= px < sx + sw and sy <= py < sy + sh for sx, sy, sw, sh in ignored)):
            delta = tuple(a - b for a, b in zip(visible, hidden))
            if max(map(abs, delta)) >= 12:
                deltas[px, py] = delta
    return deltas


def compare_draw_pixels(java, rust):
    shared = java.keys() & rust.keys()
    union = java.keys() | rust.keys()
    assert len(shared) >= 16, f'only {len(shared)} shared changed pixels'
    overlap = len(shared) / len(union)
    assert overlap >= 0.80, f'changed pixel overlap is {overlap:.3f}'
    close = sum(max(abs(a - b) for a, b in zip(java[pixel], rust[pixel])) <= 24 for pixel in shared)
    assert close / len(shared) >= 0.85, f'RGB deltas agree at only {close}/{len(shared)} pixels'
    return {'changed_pixels': len(shared), 'overlap': round(overlap, 3), 'rgb_matches': close}


def draw_pixel_area(draw, origin, width, height):
    if draw['op'] == 'scissor_push':
        # Removing a scissor can affect any recipe pixel outside the clip.
        return (0, 0, width, height)
    x, y, w, h = draw['args'][1:5] if draw['op'] == 'animated_blit' else draw['args'][:4]
    ox, oy = origin
    corners = ((x, y), (x + w, y), (x, y + h), (x + w, y + h))
    if (pose := draw.get('pose')) is not None:
        corners = [(pose[0] * px + pose[4] * py + pose[12],
                    pose[1] * px + pose[5] * py + pose[13]) for px, py in corners]
    xs, ys = zip(*corners)
    left, top = max(0, math.floor(min(xs) - ox)), max(0, math.floor(min(ys) - oy))
    right, bottom = min(width, math.ceil(max(xs) - ox)), min(height, math.ceil(max(ys) - oy))
    return (left, top, right - left, bottom - top)


def test_recipe_draw_fidelity(client, catalog_data, indices, java, evidence, clock, name):
    case = read(java / 'recipe-draw-fidelity-reference.json')[name]
    items = {row['key']: row for row in read(java / 'sidebar-catalog.json')}
    index = indices[case['index']]
    page = catalog_data['recipes'][index]['pages'][0]
    assert page['category'] == case['category'] and page['source_ids'] == case['source_ids']
    if 'descriptor' in case:
        assert recipe_descriptor(page, catalog_data['ingredient_sets']) == case['descriptor']
    assert not page['slot_preview'] and 'draw_ref' in page
    open_key(client, items, case['key'], case['mode'])
    state = wait(client.jei, lambda s: s['open'] and s['focus_position'] == 0, 15, name)
    for position in range(1, case['position'] + 1):
        client.click(state['view']['recipe_arrows'][1])
        state = wait(client.jei, lambda s: s['focus_position'] == position, 10, name)
    assert state['recipe_index'] == index and state['preview'] == 'captured'
    compare_layout(state, page, catalog_data['ingredient_sets'])
    client.invoke('click-at', 2, 2, 'right')
    view = state['view']
    w, h = page['bounds'][2:]
    width = w * SCENE_PIXELS
    kind = case['draw']['op']
    area = draw_pixel_area(case['draw'], case['origin'], w, h)
    # Independently cycling slot variants do not provide evidence about the effect.
    cycling_slots = [slot['rect'] for slot in page['slots']
                     if len(slot_ingredients(slot, catalog_data['ingredient_sets'])) > 1]
    if name == 'animated':
        key = atlas_key(case['draw']['args'][0])
    expected_kind = {'animated_blit': 'animated', 'gradient': 'gradient', 'scissor_push': 'scissor_push'}[kind]
    deltas, checks = {}, {}
    for label, sample in case['frames'].items():
        set_draw_clock(clock, sample['mode'] or sample['tick'])
        if label == 'baseline':
            wait(client.jei, lambda s: not any(op['kind'] == expected_kind for op in s['draw_ops']),
                 10, f'{name} baseline')
        else:
            painted = wait(client.jei, lambda s: any(op['kind'] == expected_kind and op['drawn']
                            for op in s['draw_ops']), 10, f'{name} {label}')
            if name == 'animated':
                assert any(op['kind'] == 'animated' and op['key'] == key and op['drawn']
                           for op in painted['draw_ops'])
        rust = client.snapshot(f'draw-{name}-{label}-rust')
        rust_area = [*view['area'][:2], w, h]
        assert sample['bounds'][2:] == [w, h]
        jc = scene_crop(java / sample['file'], evidence, sample['bounds'], sample['sizes'],
                        f'draw-{name}-{label}-java-crop.png')
        rc = scene_crop(rust, evidence, rust_area, [1280, 720, *view['gui']],
                        f'draw-{name}-{label}-rust-crop.png')
        jp, rp = scene_pixels(jc), scene_pixels(rc)
        if label == 'baseline':
            java_base, rust_base = jp, rp
            continue
        jd = draw_deltas(jp, java_base, width, area, cycling_slots)
        rd = draw_deltas(rp, rust_base, width, area, cycling_slots)
        deltas[label] = (jd, rd)
        checks[label] = compare_draw_pixels(jd, rd)
    if name == 'animated':
        rejected_label, mutated = 'shifted tick', deltas['second'][1]
    else:
        offset = max(2, w // 5) * SCENE_PIXELS
        rejected_label = 'effect translated'
        mutated = {(x + offset, y): delta for (x, y), delta in deltas['first'][1].items()}
    try:
        compare_draw_pixels(deltas['first'][0], mutated)
    except AssertionError:
        checks['rejected'] = rejected_label
    else:
        raise AssertionError(f'{name}: accepted {rejected_label}')
    write(evidence / f'recipe-draw-{name}.json', {'category': case['category'], 'recipe': index, **checks})
    client.invoke('key', 'escape', 'tap')


def test_screens(client, server, reference, cases, java, game, evidence, server_home, indices):
    client.invoke('wait-for', 'loaded', '--timeout', '480', timeout=495)
    write(evidence / 'joined.json', client.invoke('status'))
    result = {'failures': {}}
    for key, check, args in (
        ('crafting_transfer', test_workbench, (client, server, reference, java, evidence)),
        ('assembly_animation', test_assembly, (client, reference, evidence)),
        ('laser_rarity_paging', test_laser, (client, reference, evidence)),
    ):
        try:
            check(*args)
        except (AssertionError, KeyError, OSError, RuntimeError, subprocess.SubprocessError) as error:
            result[key] = False
            result['failures'][key] = f'{type(error).__name__}: {error}'
        else:
            result[key] = True
    try:
        result.update(test_sidebar(client, java / 'sidebar', game, evidence))
    except (AssertionError, IndexError, KeyError, OSError, RuntimeError, StopIteration, subprocess.SubprocessError) as error:
        result['failures']['sidebar'] = f'{type(error).__name__}: {error}'
        for key in ('catalog_search', 'catalog_paging', 'catalog_bookmarks'):
            result[key] = False
    try:
        test_recipe_catalog(client, reference, cases, java / 'sidebar', evidence)
    except (AssertionError, IndexError, KeyError, OSError, RuntimeError, StopIteration, subprocess.SubprocessError) as error:
        result['failures']['catalog_recipes_uses'] = f'{type(error).__name__}: {error}'
        result['catalog_recipes_uses'] = False
    else:
        result['catalog_recipes_uses'] = True
    try:
        test_recipe_rendering(client, reference, evidence)
    except (AssertionError, IndexError, KeyError, OSError, RuntimeError, StopIteration, subprocess.SubprocessError) as error:
        result['failures']['recipe_rendering'] = f'{type(error).__name__}: {error}'
        result['recipe_rendering'] = False
    else:
        result['recipe_rendering'] = True
    result['recipe_draw_2d_slot_preview'] = sum(slot_preview_categories(reference).values())
    draw_clock = game / 'jei-draw-check.txt'
    set_draw_clock(draw_clock, 'full')
    try:
        test_recipe_draw_2d(client, reference, indices, java / 'sidebar', evidence)
    except (AssertionError, IndexError, KeyError, OSError, RuntimeError, StopIteration, subprocess.SubprocessError) as error:
        result['failures']['recipe_draw_2d'] = f'{type(error).__name__}: {error}'
        result['recipe_draw_2d'] = False
    else:
        result['recipe_draw_2d'] = True
    finally:
        draw_clock.unlink(missing_ok=True)
    for name in ('scissor_gradient', 'animated'):
        key = f'recipe_draw_{name}'
        try:
            test_recipe_draw_fidelity(client, reference, indices, java / 'sidebar', evidence, draw_clock, name)
        except (AssertionError, IndexError, KeyError, OSError, RuntimeError, StopIteration, subprocess.SubprocessError) as error:
            result['failures'][key] = f'{type(error).__name__}: {error}'
            result[key] = False
        else:
            result[key] = True
        finally:
            draw_clock.unlink(missing_ok=True)
    clock = game / 'jei-scene-check.txt'
    try:
        test_recipe_scene_3d(client, reference, indices, java / 'sidebar', evidence, clock)
    except (AssertionError, IndexError, KeyError, OSError, RuntimeError, StopIteration, subprocess.SubprocessError) as error:
        result['failures']['recipe_scene_3d'] = f'{type(error).__name__}: {error}'
        result['recipe_scene_3d'] = False
    else:
        result['recipe_scene_3d'] = True
    finally:
        clock.unlink(missing_ok=True)
    try:
        test_recipe_scene_3d(client, reference, indices, java / 'sidebar', evidence, clock,
                             'recipe-scene-reference-more.json', SCENE_NAMES_MORE, 'recipe-scene-3d-more.json')
    except (AssertionError, IndexError, KeyError, OSError, RuntimeError, StopIteration, subprocess.SubprocessError) as error:
        result['failures']['recipe_scene_3d_more'] = f'{type(error).__name__}: {error}'
        result['recipe_scene_3d_more'] = False
    else:
        result['recipe_scene_3d_more'] = True
    finally:
        clock.unlink(missing_ok=True)
    # Before test_recipe_sync, which hides and adds recipes.
    try:
        result['catalog_dynamic_lookups_sampled'] = test_dynamic_lookups(
            client, reference, cases, java / 'sidebar', evidence)
    except (AssertionError, IndexError, KeyError, OSError, RuntimeError, StopIteration, subprocess.SubprocessError) as error:
        result['failures']['catalog_dynamic_lookups'] = f'{type(error).__name__}: {error}'
        result['catalog_dynamic_lookups'] = False
    else:
        result['catalog_dynamic_lookups'] = True
    try:
        test_catalog_transfer(client, server, reference, evidence)
    except (AssertionError, IndexError, KeyError, OSError, RuntimeError, StopIteration, subprocess.SubprocessError) as error:
        result['failures']['catalog_crafting_transfer'] = f'{type(error).__name__}: {error}'
        result['catalog_crafting_transfer'] = False
    else:
        result['catalog_crafting_transfer'] = True
    try:
        test_recipe_sync(client, server, server_home, evidence)
    except (AssertionError, IndexError, KeyError, OSError, RuntimeError, StopIteration, subprocess.SubprocessError) as error:
        result['failures']['catalog_datapack_sync'] = f'{type(error).__name__}: {error}'
        result['catalog_datapack_sync'] = False
    else:
        result['catalog_datapack_sync'] = True
    for fixture in ('furnace', 'pot'):
        check = f'{fixture}_recipe_transfer'
        try:
            test_mapped_transfer(client, server, reference, java / 'sidebar', evidence, fixture)
        except (AssertionError, IndexError, KeyError, OSError, RuntimeError, StopIteration, subprocess.SubprocessError) as error:
            result['failures'][check] = f'{type(error).__name__}: {error}'
            result[check] = False
        else:
            result[check] = True
    return result


def test_creative_mod_tabs(client, server, evidence):
    target = 'create:cogwheel'
    if client.jei()['open']:
        client.invoke('key', 'escape', 'tap')
    if client.invoke('screen')['screen'] != 'playing':
        client.invoke('key', 'escape', 'tap')
    wait(lambda: client.invoke('screen'), lambda s: s['screen'] == 'playing', 20, 'close fixture menu')
    console(server, 'clear HorizonBench', 'gamemode creative HorizonBench')
    wait(lambda: client.invoke('state'),
         lambda s: (s.get('player') or {}).get('gamemode') == 'creative', 35, 'server creative mode')
    if client.invoke('screen')['screen'] != 'creative':
        client.invoke('open-inventory')

    def widgets():
        return {widget['id']: widget for widget in client.invoke('ui')['widgets']}

    def displayed(nodes):
        return {name: node['stack'] for name, node in nodes.items()
                if name.startswith('slot-') and int(name[5:]) >= 900 and node.get('stack')}

    vanilla = 'creative-tab-minecraft:building_blocks'
    search = 'creative-tab-minecraft:search'
    mod_tab = 'creative-tab-mod:create'
    wait(widgets, lambda nodes: vanilla in nodes and search in nodes, 20, 'vanilla creative tabs')
    client.invoke('click', vanilla)
    base = wait(widgets, lambda nodes: nodes.get(vanilla, {}).get('selected') is True, 15, 'vanilla selection')
    assert any(stack['item'].startswith('minecraft:') for stack in displayed(base).values())
    visited = set()
    while mod_tab not in widgets():
        current = widgets()
        page = tuple(sorted(name for name in current if name.startswith('creative-tab-')))
        assert page not in visited and 'creative-page-next' in current, 'Create tab missing from creative pages'
        visited.add(page)
        client.invoke('click', 'creative-page-next')
        wait(widgets, lambda nodes: tuple(sorted(name for name in nodes if name.startswith('creative-tab-')))
             != page, 15, 'advance creative tab page')
    client.invoke('click', mod_tab)
    modded = wait(widgets, lambda nodes: nodes.get(mod_tab, {}).get('selected') is True, 15, 'Create selection')
    entries = displayed(modded)
    assert entries and all(stack['item'].startswith('create:') for stack in entries.values())
    client.snapshot('creative-create-tab')

    client.invoke('click', search)
    wait(widgets, lambda nodes: nodes.get(search, {}).get('selected') is True, 15, 'creative search tab')
    client.invoke('type', target)
    result = wait(lambda: displayed(widgets()), lambda slots: any(s['item'] == target for s in slots.values()),
                  20, 'find Create cogwheel in creative search')
    selected_slot = next(name for name, stack in result.items() if stack['item'] == target)
    client.invoke('click', selected_slot)
    wait(lambda: client.invoke('inventory'), lambda inv: (inv.get('carried') or {}).get('item') == target,
         15, 'take the mod item from the creative grid')
    client.invoke('click', 'slot-0')
    wait(lambda: client.invoke('inventory'), lambda inv: inv['hotbar'][0].get('item') == target,
         15, 'place the mod item into the hotbar')
    message = 'Horizon creative item verified'

    def grant_received():
        console(server, f'execute if items entity HorizonBench hotbar.0 {target} run say {message}')
        return f'[Server] {message}' in (evidence / 'server.log').read_text(encoding='utf-8', errors='replace')

    wait(grant_received, bool, 25, 'NeoForge confirms the granted item', interval=0.25)
    write(evidence / 'creative-mod-tabs.json', {'tab': mod_tab, 'item': target, 'server_received': True})


def write_catalog(path, data, table_path):
    """Embed the measured Java table bytes verbatim and stream the remaining fields."""
    with path.open('w', encoding='utf-8') as file, table_path.open(encoding='utf-8') as table:
        file.write('{"draw_table":')
        shutil.copyfileobj(table, file)
        for key, value in data.items():
            file.write(',')
            json.dump(key, file)
            file.write(':')
            json.dump(value, file, ensure_ascii=False, separators=(',', ':'))
        file.write('}\n')


def observe(horizon, world, game, output):
    assert os.environ['GITHUB_REPOSITORY'] == 'kwent-theking/marrow-fennel-orchard-8d600ba59b28534efccb'
    server_home = world / 'server'
    java, evidence = output / 'java', output / 'rust'
    evidence.mkdir(exist_ok=True)
    resource = horizon / '.local/horizon-client/26.3'
    stage_gui_assets(resource, server_home)
    data, cases, indices = catalog(java, server_home / 'mods')
    write(evidence / 'catalog-textures.json', stage_catalog_textures(resource, server_home, data))
    catalog_path = game / 'jei-catalog.json'
    data.pop('draw_table')  # The driver only needs the indexed pages during the screen checks.
    write_catalog(catalog_path, data, java / 'sidebar/recipe-draw-table.json')
    size = catalog_size(catalog_path, java / 'sidebar')
    write(evidence / 'catalog-size.json', size)
    assert size['bytes'] <= CATALOG_LIMIT, f'JEI catalog exceeds the stand size ceiling: {size}'
    shutil.copyfile(catalog_path, evidence / 'catalog.json')
    seed_world = os.environ.get('HORIZON_SEED_WORLD_DIR')
    if seed_world and not (server_home / 'world/level.dat').is_file():
        source_world = Path(seed_world)
        if (source_world / 'level.dat').is_file():
            shutil.rmtree(server_home / 'world', ignore_errors=True)
            shutil.copytree(source_world, server_home / 'world',
                            ignore=shutil.ignore_patterns('session.lock'))
    states, states_cached = export_server_states(horizon, server_home, evidence)
    pack = server_home / 'world/datapacks/horizon-jei-sync'
    shutil.rmtree(pack, ignore_errors=True)
    pack.mkdir(parents=True)
    write(pack / 'pack.mcmeta', {'pack': {'pack_format': 48, 'description': 'Horizon CI recipe reload'}})
    started = time.monotonic()
    with (evidence / 'client.log').open('wb') as log, running_server(server_home, evidence, heap='2700M') as server:
        marker = '[Server] Horizon Rust JEI server tick ready'
        console(server, 'say Horizon Rust JEI server tick ready')
        control_socket = game / 'control.sock'
        control_socket.unlink(missing_ok=True)
        env = dict(os.environ, HORIZON_HOME=str(game), HORIZON_JEI_CATALOG=str(catalog_path),
                   HORIZON_JEI_INGREDIENTS=str(java / 'sidebar/sidebar-catalog.json'),
                   HORIZON_JEI_SCENE_CHECK=str(game / 'jei-scene-check.txt'),
                   HORIZON_JEI_DRAW_CHECK=str(game / 'jei-draw-check.txt'),
                   HORIZON_SERVER_STATES=str(states),
                   HORIZON_NO_AUDIO='1', HORIZON_LAUNCHER_NO_SELF_UPDATE='1')
        # Launch horizon-client as soon as Done ( appears so local resource/catalog loading
        # and Vulkan setup overlap with horizon_sync rev 1; connect once the server ticks.
        process = subprocess.Popen([str(horizon / 'target/fast/horizon-client'), '--resources', str(resource),
            '--control', '--control-socket', str(control_socket),
            '--name', 'HorizonBench', '--render-distance', '3', '--width', '1280', '--height', '720'],
            cwd=game, env=env, stdout=log, stderr=subprocess.STDOUT)
        client = Client(horizon, control_socket, evidence)
        try:
            def server_tick_status():
                if server.poll() is not None:
                    raise RuntimeError(f'NeoForge exited with {server.returncode} before tick ready')
                if process.poll() is not None:
                    raise RuntimeError(f'Rust client exited with {process.returncode} during server warmup')
                return (evidence / 'server.log').read_text(encoding='utf-8', errors='replace')

            wait(server_tick_status, lambda text: marker in text, 180, 'NeoForge console readiness', interval=0.25)
            wait(lambda: process.poll(), lambda rc: rc is not None or control_socket.is_socket(), 450,
                 'Rust control socket')
            assert process.poll() is None, f'Rust client exited with {process.returncode}'
            client.invoke('connect', '127.0.0.1:25565', 'HorizonBench', timeout=120)
            result = test_screens(client, server, data, cases, java, game, evidence, server_home, indices)
            if os.environ.get('HORIZON_TEST_CREATIVE_TABS') == '1':
                try:
                    test_creative_mod_tabs(client, server, evidence)
                except (AssertionError, IndexError, KeyError, OSError, RuntimeError, StopIteration) as error:
                    result['failures']['creative_mod_tabs'] = f'{type(error).__name__}: {error}'
                    result['creative_mod_tabs'] = False
                else:
                    result['creative_mod_tabs'] = True
            write(evidence / 'summary.json', {
                **result, 'recipe_draw_table': True, 'catalog_bytes': size['bytes'],
                'draw_bytes': size['draw_bytes'], 'draw_unique_lists': size['draw_unique_lists'],
                'draw_references': size['draw_references'],
                'java_cache_hit': os.environ.get('HORIZON_JAVA_CACHE_HIT') == '1',
                'server_states_cache_hit': states_cached,
                'elapsed_s': round(time.monotonic() - started, 1),
            })
        finally:
            client.close()
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=10)


if __name__ == '__main__':
    observe(*(Path(arg).resolve() for arg in sys.argv[1:]))
