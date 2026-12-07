"""Observe three real JEI screens on the private disposable stand."""

from base64 import b64decode
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time
from zipfile import ZipFile

from stand128 import SECRET_FILES, provision, running_server

# The export captures each layout's draw; jei-2d measured nothing yet and allowed this long.
EXPORT_WAIT_S = 1200
# Live focused lookups for every sidebar key stop this long after observe-sidebar starts
# (RecipeCatalogProbe.liveDeadline). In run 47472516762 the driver started 41 s into the
# 48-minute workflow step, so the deadline leaves about 6 minutes for the grace below and
# the client's exit.
LIVE_DEADLINE_S = 40 * 60
# After the deadline: the last batch of 512 keys, the static rows of the keys left and the summary.
LIVE_GRACE_S = 150


def java_cpus():
    override = os.environ.get('HORIZON_JAVA_CPUS', '').strip()
    if override:
        return str(max(1, int(override)))
    return str(max(1, os.cpu_count() or 2))


def _command_cpus(command):
    override = os.environ.get('HORIZON_JAVA_CPUS', '').strip()
    if override:
        cpus = str(max(1, int(override)))
        for i, arg in enumerate(command):
            if arg.startswith('-XX:ActiveProcessorCount='):
                command[i] = f'-XX:ActiveProcessorCount={cpus}'
        return cpus
    for arg in command:
        if arg.startswith('-XX:ActiveProcessorCount='):
            value = arg.split('=', 1)[1].strip()
            if value:
                return value
    return java_cpus()


def _ensure_symlink(link, target, *, target_is_directory=False):
    if link.is_symlink() or link.exists():
        if link.is_symlink() and link.readlink() == Path(target):
            return
        if link.is_dir() and not link.is_symlink():
            shutil.rmtree(link)
        else:
            link.unlink()
    link.symlink_to(target, target_is_directory=target_is_directory)


def _copy_world(source, destination):
    if destination.exists() or destination.is_symlink():
        if destination.is_dir() and not destination.is_symlink():
            shutil.rmtree(destination)
        else:
            destination.unlink()
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, destination, ignore=shutil.ignore_patterns('session.lock'))


def install_server(home, evidence):
    provision(home)
    for name in SECRET_FILES.values():
        os.environ.pop(name, None)
    with (evidence / 'install-server.log').open('wb') as log:
        subprocess.run(['java', '-jar', str(home / 'installer.jar'), '--installServer'], cwd=home,
                       stdout=log, stderr=subprocess.STDOUT, timeout=600, check=True)


def client_command(horizon, home, evidence, heap):
    version = '21.1.265'
    os.environ['HORIZON_NEOFORGE'] = version
    sys.path.insert(0, str(horizon / 'tools'))
    import lab
    import neoforge_oracle as oracle
    import vanilla_client

    oracle.LOCAL = home.parent / 'official-neoforge'
    oracle.LOCAL.mkdir(parents=True, exist_ok=True)
    _ensure_symlink(oracle.LOCAL / version, home, target_is_directory=True)
    _ensure_symlink(oracle.LOCAL / f'neoforge-{version}-installer.jar', home / 'installer.jar')
    neo, _, base, jars = oracle.client()
    game = home.parent / 'client'
    mods = game / 'mods'
    mods.mkdir(parents=True, exist_ok=True)
    pack = sorted((home / 'mods').glob('*.jar'))
    assert len(pack) == 128
    for jar in pack:
        _ensure_symlink(mods / jar.name, jar)
    universal = neo / 'libraries' / 'net' / 'neoforged' / 'neoforge' / version / f'neoforge-{version}-universal.jar'
    mixin_extras = home.parent / 'mixinextras-neoforge-0.5.5.jar'
    with ZipFile(universal) as jar:
        mixin_extras.write_bytes(jar.read(f'META-INF/jarjar/{mixin_extras.name}'))
    classpath = os.pathsep.join([oracle.client_classpath(neo), str(mixin_extras), *map(str, pack)])
    source = Path(__file__).resolve().parent / 'jei-oracle'
    probe = oracle.build(neo, source, 'horizon-jei-probe.jar', classpath)
    _ensure_symlink(mods / probe.name, probe)
    vanilla_client.write_options(game, {'fullscreen': 'false', 'renderDistance': '2', 'simulationDistance': '5',
                                        'maxFps': '25', 'mipmapLevels': '0', 'enableVsync': 'false', 'lang': 'en_us',
                                        'tutorialStep': 'none', 'notificationDisplayTime': '0.0'})
    natives = game / 'natives'
    vanilla_client.extract_natives(jars, natives)
    assets = game / 'assets'
    index_entry = base['assetIndex']
    index = assets / 'indexes' / f"{index_entry['id']}.json"
    lab.download(index_entry['url'], index, index_entry['sha1'])
    hashes = {obj['hash'] for obj in json.loads(index.read_bytes())['objects'].values()}

    def fetch(digest):
        relative = f'{digest[:2]}/{digest}'
        for attempt in range(3):
            try:
                lab.download(f'https://resources.download.minecraft.net/{relative}', assets / 'objects' / relative, digest)
                return
            except OSError:
                if attempt == 2:
                    raise
                time.sleep(2 ** attempt)

    with ThreadPoolExecutor(max_workers=12) as pool:
        list(pool.map(fetch, hashes))
    _, command = oracle.client_command('java', heap, game, natives, assets,
        jvm=[f'-XX:ActiveProcessorCount={java_cpus()}', '-XX:+ExitOnOutOfMemoryError', f'-Dhorizon.jei.output={evidence}'],
        game=['--width', '1280', '--height', '720'])
    return game, command


def xdo(*args):
    if args[:2] == ('mousemove', '--sync'):
        # --sync waits for a motion event, which never comes when the pointer already sits on the
        # target (run 47671622437 hung on a second move to the 5,5 corner), so step off it first.
        *place, x, y = args[2:]
        subprocess.check_output(['xdotool', 'mousemove', *map(str, place), str(int(x) + 4), str(int(y) + 4)],
                                text=True, timeout=15)
    return subprocess.check_output(['xdotool', *map(str, args)], text=True, timeout=15).strip()


def wait_for(evidence, file, client, seconds=90):
    path = evidence / file
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if path.is_file():
            return json.loads(path.read_bytes())
        if client.poll() is not None:
            raise RuntimeError(f'Java client stopped before {file}')
        time.sleep(0.05)
    raise TimeoutError(f'No evidence for {file}')


def screen(window, path):
    subprocess.run(['import', '-window', window, str(path)], timeout=20, check=True)
    if path.stat().st_size < 4096:
        raise RuntimeError(f'Empty capture: {path.name}')


def screen_click(window, snap, rect):
    x, y, w, h = rect
    width, height, gui_width, gui_height = snap['sizes']
    assert min(w, h, width, height, gui_width, gui_height) > 0
    xp = round((x + w / 2) * width / gui_width)
    yp = round((y + h / 2) * height / gui_height)
    assert 0 <= xp < width and 0 <= yp < height
    xdo('mousemove', '--sync', '--window', window, xp, yp)
    time.sleep(0.2)
    xdo('click', '1')


def region_hash(image, snap):
    x, y, w, h = snap['bounds']
    width, height, gui_width, gui_height = snap['sizes']
    px = round(x * width / gui_width)
    py = round(y * height / gui_height)
    pw = round(w * width / gui_width)
    ph = round(h * height / gui_height)
    return hashlib.sha256(subprocess.check_output(['convert', str(image), '-crop', f'{pw}x{ph}+{px}+{py}',
                                                  'rgb:-'], timeout=20)).hexdigest()


def assert_layout(layout):
    assert layout['slots'], layout['category']
    assert any(slot['ingredients'] for slot in layout['slots']), layout['category']
    assert layout['draw'], layout['category']


def wait_for_server_tick(server, evidence):
    marker = 'Horizon JEI CI server tick ready'
    server.stdin.write(f'say {marker}\n'.encode())
    server.stdin.flush()
    deadline = time.monotonic() + 180
    with (evidence / 'server.log').open(encoding='utf-8', errors='replace') as log:
        while time.monotonic() < deadline:
            if server.poll() is not None:
                raise RuntimeError('NeoForge stopped before processing its first console command')
            if any(marker in line for line in log):
                return
            time.sleep(0.2)
    raise TimeoutError('NeoForge did not process its first console command')


def crafting_transfer(server, client, evidence, window):
    # The fixed arrangement is created only in this loopback world and only after the client joins.
    commands = (
        'gamerule doDaylightCycle false', 'time set 6000', 'difficulty peaceful',
        'forceload add -2 -2 3 3', 'fill -2 80 -2 3 80 3 minecraft:stone',
        'fill -2 81 -2 3 84 3 minecraft:air', 'setblock 0 81 2 minecraft:crafting_table',
        'gamemode survival Bench', 'clear Bench', 'give Bench minecraft:oak_planks 2',
        'tp Bench 0.5 81 0.5 0 0',
    )
    server.stdin.write(('\n'.join(commands) + '\n').encode())
    server.stdin.flush()
    craft = wait_for(evidence, 'craft.json', client)
    assert_layout(craft)
    assert 'minecraft:stick' in craft['source_ids']
    screen(window, evidence / '01-workbench-plus.png')
    screen_click(window, craft, craft['transfer_button'])
    transfer = wait_for(evidence, 'transfer.json', client, 35)
    assert (transfer['result'], transfer['count'], transfer['occupied']) == ('minecraft:stick', 4, 2)
    assert {packet['outbound'] for packet in transfer['packets']} == {True, False}
    return craft


def assembly_animation(client, evidence, window):
    (evidence / 'assembly.go').touch()
    assembly = wait_for(evidence, 'assembly.json', client)
    assert_layout(assembly)
    xdo('mousemove', '--window', window, 4, 4)
    before, after = evidence / '02-sequenced-assembly.png', evidence / '02-sequenced-assembly-later.png'
    screen(window, before)
    first_frame = region_hash(before, assembly)
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        time.sleep(0.65)
        screen(window, after)
        if region_hash(after, assembly) != first_frame:
            return assembly
    raise AssertionError('Sequenced Assembly recipe region did not change within 20 seconds')


def laser_rarity_paging(client, evidence, window):
    (evidence / 'laser.go').touch()
    laser = wait_for(evidence, 'laser.json', client)
    assert_layout(laser)
    assert len(laser['input_rects']) >= 2 and laser['rarity_count'] >= 2
    screen(window, evidence / '03-if-laser-drill.png')
    x, y, w, h = max(laser['input_rects'], key=lambda rect: rect[0])
    origin_x, origin_y, _, _ = laser['bounds']
    screen_click(window, laser, (origin_x + x, origin_y + y, w, h))
    changed = wait_for(evidence, 'laser-after.json', client, 25)
    assert changed['rarity_pointer'] == laser['rarity_pointer'] + 1
    screen(window, evidence / '03-if-laser-drill-next.png')
    return laser


def checks(server, client, evidence):
    try:
        joined = wait_for(evidence, 'joined.json', client, 480)
    except (RuntimeError, TimeoutError):
        if client.poll() is None:
            try:
                window = xdo('search', '--onlyvisible', '--name', 'Minecraft').splitlines()[-1]
                screen(window, evidence / '00-no-join.png')
            except (IndexError, OSError, RuntimeError, subprocess.SubprocessError):
                pass
        raise
    assert joined['categories'] >= 3
    window = xdo('search', '--onlyvisible', '--name', 'Minecraft').splitlines()[-1]
    xdo('windowfocus', '--sync', window)
    result = {'categories': joined['categories'], 'slots': [], 'draw_calls': [], 'failures': {}}
    for name, check, args in (
        ('crafting_transfer', crafting_transfer, (server, client, evidence, window)),
        ('assembly_animation', assembly_animation, (client, evidence, window)),
        ('laser_rarity_paging', laser_rarity_paging, (client, evidence, window)),
    ):
        try:
            layout = check(*args)
        except (AssertionError, KeyError, OSError, RuntimeError, subprocess.SubprocessError) as error:
            result[name] = False
            result['failures'][name] = f'{type(error).__name__}: {error}'
            result['slots'].append(None)
            result['draw_calls'].append(None)
        else:
            result[name] = True
            result['slots'].append(len(layout['slots']))
            result['draw_calls'].append(len(layout['draw']))
    return result


def sidebar_checks(client, evidence):
    ready = wait_for(evidence, 'joined.json', client, 1300)
    assert ready['local'] and ready['categories'] >= 3, 'expected the real local JEI runtime'
    window = xdo('search', '--onlyvisible', '--name', 'Minecraft').splitlines()[-1]
    xdo('windowfocus', '--sync', window)
    (evidence / 'sidebar.go').touch()
    index = 0

    def capture():
        nonlocal index
        name = f'sidebar-{index}'
        index += 1
        (evidence / f'{name}.go').touch()
        return wait_for(evidence, f'{name}.json', client, 70)

    def save(name, value):
        (evidence / f'{name}.json').write_text(json.dumps(value) + '\n', encoding='utf-8')

    def await_sample(condition, label, timeout=10.0, interval=0.1, initial_delay=None, min_attempts=10):
        deadline = None
        attempts = 0
        delay = interval if initial_delay is None else initial_delay
        while True:
            if delay > 0:
                time.sleep(delay)
            delay = interval
            state = capture()
            attempts += 1
            if condition(state):
                return state
            if deadline is None:
                deadline = time.monotonic() + timeout
            if attempts >= min_attempts and time.monotonic() >= deadline:
                raise AssertionError(label)

    def move(state, rect):
        x, y, w, h = rect
        width, height, gui_width, gui_height = state['sizes']
        xdo('mousemove', '--sync', '--window', window, round((x + w / 2) * width / gui_width),
            round((y + h / 2) * height / gui_height))

    # Join overlays can exclude two grid rows; poll until the normal inventory viewport settles.
    initial = await_sample(lambda state: len(state['visible']) == 60 and state['first_item']
                           and state['first_item'][1] < 35,
                           'stable Java inventory and item grid', timeout=20.0, interval=0.5, initial_delay=0.1)
    assert initial['query'] == '' and len(initial['filtered']) > len(initial['visible']) > 0
    assert len(set(initial['filtered'])) == len(initial['filtered']), 'JEI variants must have distinct keys'
    assert initial['first_item']
    time.sleep(0.25)
    screen(window, evidence / '04-catalog.png')
    _, _, gui_width, gui_height = initial['sizes']
    next_page = initial['filtered'][len(initial['visible']):2 * len(initial['visible'])]
    move(initial, [initial['first_item'][0] + 3, 88, 12, 12])
    xdo('click', '5')
    second = await_sample(lambda state: state['visible'] == next_page, 'next Java item page')
    xdo('click', '4')
    await_sample(lambda state: state['visible'] == initial['visible'], 'previous Java item page')
    save('sidebar-navigation', {'first': initial['visible'], 'second': second['visible']})

    screen_click(window, initial, [gui_width - 57, gui_height - 24, 12, 12])
    await_sample(lambda state: state['focus'], 'focus Java search field')
    results = {}
    for query in ('oak planks', '$planks', '#rarity', 'oak planks | precision mechanism',
                  '@create precision mechanism'):
        xdo('key', 'ctrl+a')
        xdo('type', '--clearmodifiers', '--delay', 16, query)
        state = await_sample(lambda data: data['query'] == query, f'Java typed search {query!r}')
        results[query] = state['filtered']
    assert all(0 < len(results[q]) <= len(initial['filtered']) for q in (
        '$planks', '#rarity', '@create precision mechanism')), 'expected live Java search results'
    save('sidebar-searches', results)
    focused = state
    assert focused['first_item']
    time.sleep(0.25)
    screen(window, evidence / '05-catalog-search.png')

    # The item key must reach JEI's overlay after the typing check.
    (evidence / 'sidebar-defocus.go').touch()
    await_sample(lambda state: not state['focus'], 'leave Java search field')
    move(focused, focused['first_item'])
    hovered = await_sample(lambda state: state['hovered'] != '', 'hover Java result')
    item = hovered['hovered']
    xdo('key', 'a')
    added = await_sample(lambda state: bool(state['first_bookmark']), 'add Java bookmark with A')
    move(added, added['first_bookmark'])
    await_sample(lambda state: state['bookmark_hovered'] == item, 'Java bookmark shows selected item')
    screen(window, evidence / '06-bookmark.png')
    xdo('key', 'a')
    await_sample(lambda state: not state['first_bookmark'], 'remove Java bookmark with A')
    save('sidebar-reference', {
        'searches': results, 'item': item, 'initial': initial['visible'], 'second': second['visible'],
        'sizes': initial['sizes'], 'container': initial['container'], 'first_item': initial['first_item'],
        'first_bookmark': added['first_bookmark'],
    })
    return {'catalog_search': True, 'catalog_paging': True, 'catalog_bookmarks': True, 'failures': {}}


def prepare(horizon, temporary, evidence):
    evidence.mkdir(parents=True, exist_ok=True)
    home = temporary / 'server'
    install_server(home, evidence)
    print('NeoForge server setup completed', flush=True)
    prepare_existing(horizon, temporary, evidence)


def prepare_existing(horizon, temporary, evidence):
    evidence.mkdir(parents=True, exist_ok=True)
    _, client_heap = heaps()
    game, command = client_command(horizon, temporary / 'server', evidence, client_heap)
    (temporary / 'launch.json').write_text(json.dumps([str(game), command]), encoding='utf-8')
    print('Java client assets and JEI probe prepared', flush=True)


def heaps():
    server_override = os.environ.get('HORIZON_JAVA_SERVER_HEAP', '').strip()
    client_override = os.environ.get('HORIZON_JAVA_CLIENT_HEAP', '').strip()
    if server_override and client_override:
        return (server_override, client_override)
    memory = {key: int(value.split()[0]) for key, value in
              (line.split(':', 1) for line in Path('/proc/meminfo').read_text().splitlines())}
    server_heap, client_heap = ('4G', '6G') if memory['MemTotal'] > 12000000 else ('2400M', '5200M')
    return (server_override or server_heap, client_override or client_heap)


def observe(temporary, evidence, run_checks=checks):
    server_heap, _ = heaps()
    game, command = json.loads((temporary / 'launch.json').read_bytes())
    cpus = _command_cpus(command)
    with (evidence / 'client.log').open('wb') as log:
        client = subprocess.Popen(command, cwd=game, env={**os.environ, 'ALSOFT_DRIVERS': 'null',
                                  'LIBGL_ALWAYS_SOFTWARE': '1', 'LP_NUM_THREADS': cpus},
                                  stdout=log, stderr=subprocess.STDOUT)
        try:
            # Preserve the Actions runner and its encrypted diagnostics if Linux runs out of memory.
            Path(f'/proc/{client.pid}/oom_score_adj').write_text('500', encoding='ascii')
            wait_for(evidence, 'title.json', client, 840)
            print('Java client reached its title screen', flush=True)
            # The menu stays resident, but can be swapped out while the server loads the same pack.
            client.send_signal(signal.SIGSTOP)
            with running_server(temporary / 'server', evidence, heap=server_heap) as server:
                wait_for_server_tick(server, evidence)
                print('NeoForge processed a console command', flush=True)
                client.send_signal(signal.SIGCONT)
                (evidence / 'connect.go').touch()
                result = run_checks(server, client, evidence)
                (evidence / 'summary.json').write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
        finally:
            if client.poll() is None:
                client.send_signal(signal.SIGCONT)
                client.terminate()
                try:
                    client.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    client.kill()
                    client.wait(timeout=10)


def decode_transfer(packet):
    assert packet['id'] == 'jei:recipe_transfer_with_result', packet['id']
    body = iter(b64decode(packet['codec_body_base64'], validate=True))

    def varint():
        result = 0
        for shift in range(0, 35, 7):
            value = next(body)
            result |= (value & 127) << shift
            if value < 128:
                return result
        raise AssertionError('invalid transfer VarInt')

    operations = [[varint(), varint()] for _ in range(varint())]
    recipe_slots = [varint() for _ in range(varint())]
    inventory_slots = [varint() for _ in range(varint())]
    max_transfer, complete = next(body), next(body)
    request_id = varint()
    assert next(body, None) is None and max_transfer in (0, 1) and complete in (0, 1)
    return {'operations': operations, 'recipe_slots': recipe_slots, 'inventory_slots': inventory_slots,
            'max_transfer': bool(max_transfer), 'require_complete_sets': bool(complete), 'request': request_id}


def observe_menu_transfers(client, evidence):
    """Capture packets from real + clicks and read the integrated server's own menu slots."""
    wait_for(evidence, 'joined.json', client, 1300)
    window = xdo('search', '--onlyvisible', '--name', 'Minecraft').splitlines()[-1]
    xdo('windowfocus', '--sync', window)
    fixtures = {}
    for menu in ('furnace', 'pot'):
        for action in ('single', 'max'):
            name = f'xfer-{menu}-{action}'
            (evidence / f'{name}.go').touch()
            layout = wait_for(evidence, f'{name}-layout.json', client, 300)
            if action == 'max':
                xdo('keydown', 'Shift_L')
            try:
                screen_click(window, layout, layout['transfer_button'])
            finally:
                if action == 'max':
                    xdo('keyup', 'Shift_L')
            observed = wait_for(evidence, f'{name}-result.json', client, 180)
            request, = [p for p in observed['packets'] if p['outbound']]
            response, = [p for p in observed['packets'] if not p['outbound']]
            assert response['id'] == 'jei:recipe_transfer_result'
            response_body = b64decode(response['codec_body_base64'], validate=True)
            assert len(response_body) >= 2 and response_body[-1] == 1
            assert b64decode(request['codec_body_base64'], validate=True).endswith(response_body[:-1])
            decoded = decode_transfer(request)
            assert decoded['max_transfer'] is (action == 'max')
            assert sorted(slot for _, slot in decoded['operations']) == sorted(slot for slot, _, _ in observed['slots'])
            assert len(observed['slots']) >= (1 if menu == 'furnace' else 2)
            assert all(count == (1 if action == 'single' else 4) for _, _, count in observed['slots'])
            rows = [row for row in observed['handlers'] if row.get('menu') == observed['menu']
                    and row.get('category') == layout['category'] and row.get('path') == 'jei_basic']
            row, = rows
            for field in ('recipe_slots', 'inventory_slots', 'require_complete_sets'):
                assert row[field] == decoded[field], (name, field)
            output = next(item['id'] for slot in layout['slots'] if slot['role'] == 'OUTPUT'
                          for item in slot['ingredients'])
            fixtures[f'{menu}-{action}'] = {
                'menu': observed['menu'], 'category': layout['category'], 'source_ids': layout['source_ids'],
                'slots': observed['slots'], 'supplies': observed['supplies'], 'output': output,
                'registration': row,
                **decoded,
            }
    (evidence / 'recipe-transfer-fixtures.json').write_text(
        json.dumps(fixtures, indent=2) + '\n', encoding='utf-8')


def check_draw_budget(summary, table_bytes):
    """Verify the unique table caps and ensure a category within its share loses no captures to budget."""
    budget = summary['draw_budget']
    assert (budget['ops_limit'], budget['bytes_limit']) == (600_000, 48 * 1024 * 1024)
    assert 0 <= summary['draw_ops'] <= budget['ops_limit']
    assert 2 <= summary['draw_bytes'] == table_bytes <= budget['bytes_limit']
    captured, fallback = summary['draw_captured'], summary['draw_fallback']
    moved = summary['slot_preview_to_draw_jei_2f_by_category']
    extended = summary['scissor_gradient_draw_jei_2f_by_category']
    assert summary['slot_preview_to_draw_jei_2f'] == sum(moved.values())
    assert all(0 < count <= extended[category] for category, count in moved.items())
    assert all(0 < count <= captured[category] for category, count in extended.items())
    categories = budget['categories']
    assert 0 <= summary['draw_unique_lists'] <= summary['draw_references'] == sum(captured.values())
    assert sum(row['unique_lists'] for row in categories.values()) == summary['draw_unique_lists']
    assert sum(row['unique_ops'] for row in categories.values()) == summary['draw_ops']
    # The producer reserves one comma per list. The first table entry doesn't use one.
    assert sum(row['unique_bytes'] for row in categories.values()) == table_bytes - (
        1 if summary['draw_unique_lists'] else 2)
    assert sum(sum(reasons.values()) for reasons in fallback.values()) == summary['slot_preview_recipes']
    assert sum(captured.values()) + summary['slot_preview_recipes'] == summary['recipes']
    for category, usage in categories.items():
        ops_limit, bytes_limit = budget['category_ops_limit'], budget['category_bytes_limit']
        assert 0 <= usage['unique_ops'] <= ops_limit, category
        assert 0 <= usage['unique_bytes'] <= bytes_limit, category
        assert usage['unique_lists'] <= captured.get(category, 0), category
        guaranteed = min(ops_limit // usage['max_candidate_ops'],
                         bytes_limit // usage['max_candidate_bytes'])
        assert usage['guaranteed_recipes'] == guaranteed, category
    for category, reasons in fallback.items():
        if reasons.get('budget', 0):
            assert captured.get(category, 0) > 0, f'{category}: budget prevented every draw'
            recipes = captured[category] + sum(reasons.values())
            guaranteed = categories[category]['guaranteed_recipes']
            assert recipes > guaranteed, f'{category}: budget fallback within {guaranteed}-recipe share'


def print_draw_capture(summary):
    """The export's 2D draw capture (RecipeCatalogProbe): recipes captured, recipes left as slot previews, and why."""
    reasons = {}
    for counts in summary.get('draw_fallback', {}).values():
        for reason, count in counts.items():
            reasons[reason] = reasons.get(reason, 0) + count
    top = sorted(reasons.items(), key=lambda item: (-item[1], item[0]))[:8]
    print(f"draw capture: {summary.get('captured_recipes', 0)} recipes captured in "
          f"{len(summary.get('draw_captured', {}))} categories, "
          f"{summary['draw_unique_lists']} unique lists / {summary['draw_references']} references, "
          f"{summary['draw_ops']} unique calls, {summary['draw_bytes']} draw bytes, "
          f"{summary['catalog_source_bytes']} catalog source bytes, "
          f"{summary.get('slot_preview_recipes', 0)} slot previews; most common reasons {top}", flush=True)


def print_live_lookups(summary):
    """The export's live focused lookups (RecipeCatalogProbe): keys covered, time, heap, and the
    recipes plugins created at lookup time, by category and by recipe class."""
    live = summary.get('live_lookup', {})

    def top(counts):
        return sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:8]

    print(f"live lookups: {live.get('live_keys', 0)} of {summary.get('items', 0)} keys in "
          f"{live.get('live_seconds')} s (stop {live.get('stop')}, deadline {live.get('deadline')}, "
          f"heap peak {live.get('heap_peak_mb')} of {live.get('heap_max_mb')} MiB, {live.get('heap_measure')}); "
          f"{live.get('lookup_time_recipes', 0)} lookup-time recipes for {live.get('lookup_time_keys', 0)} keys; "
          f"by category {top(live.get('lookup_time_categories', {}))}; "
          f"by recipe class {top(live.get('lookup_time_classes', {}))}; files {summary.get('file_bytes')}",
          flush=True)


def request_recipe_export(evidence, deadline):
    """Start the export with its live-lookup deadline. JeiProbe polls for the file, so it appears whole."""
    pending = evidence / 'recipe-catalog.go.tmp'
    pending.write_text(json.dumps({'live_deadline_ms': int(deadline * 1000)}), encoding='utf-8')
    os.replace(pending, evidence / 'recipe-catalog.go')


# name -> (JEI category, test on the exported scene motions and whether a fluid box is drawn)
SCENE_CASES = {
    'mixing': ('create:mixing', lambda scene: 'mixer_head' in scene['motions'] and 'burner_rods' not in scene['motions']),
    'pressing': ('create:pressing', lambda scene: 'press_head' in scene['motions']),
    'fan_haunting': ('create:fan_haunting', lambda scene: 'fan_rotor' in scene['motions']),
}
SCENE_CASES_MORE = {
    'mixing_heated': ('create:mixing', lambda scene: {'mixer_head', 'burner_rods', 'burner_flame'} <= scene['motions']),
    'fan_washing': ('create:fan_washing', lambda scene: 'fan_rotor' in scene['motions'] and scene['fluid']),
    'fan_blasting': ('create:fan_blasting', lambda scene: 'fan_rotor' in scene['motions'] and scene['fluid']),
    'spout_filling': ('create:spout_filling', lambda scene: {
        'spout_nozzle_middle', 'spout_nozzle_bottom', 'spout_stream'} <= scene['motions'] and scene['fluid']),
    'draining': ('create:draining', lambda scene: scene['fluid']),
}


def scene_references(client, evidence, cases=None, first_request=0):
    """Real Java frames (models hidden, tick 0 and tick 10) of exported recipes that draw 3D scenes."""
    cases = SCENE_CASES if cases is None else cases
    table = json.loads((evidence / 'recipe-draw-table.json').read_bytes())
    scenes = {}
    for i, ops in enumerate(table):
        found = [op['args'] for op in ops if op['op'] == 'scene']
        scenes[i] = {'motions': {args['motion'] for args in found}, 'fluid': any('fluid' in args for args in found)}
    del table
    candidates = {}
    with (evidence / 'recipe-data.jsonl').open(encoding='utf-8') as recipes:
        for index, line in enumerate(recipes):
            page = json.loads(line)['pages'][0]
            scene = scenes.get(page.get('draw_ref'))
            if scene is None or not page['source_ids']:
                continue
            for name, (category, wanted) in cases.items():
                if page['category'] == category and wanted(scene):
                    candidates.setdefault(index, []).append((name, category, page['source_ids']))
    items = json.loads((evidence / 'sidebar-catalog.json').read_bytes())
    ids = {row['key']: row['id'] for row in items}
    order = {row['key']: i for i, row in enumerate(items)}
    selected = {}
    with (evidence / 'recipe-focus.jsonl').open(encoding='utf-8') as focus:
        for line in focus:
            row = json.loads(line)
            key = row['key']
            if key not in ids:
                continue
            for mode in ('recipes', 'uses'):
                for position, index in enumerate(row[mode][:8]):
                    for name, category, sources in candidates.get(index, ()):
                        if name in selected and selected[name]['position'] <= position:
                            continue
                        item = ids[key].lower()
                        if sum(item in entry['id'].lower() for entry in items[:order[key]]) >= 8:
                            continue
                        selected[name] = dict(name=name, category=category, source_ids=sources, index=index,
                                              key=key, mode=mode, position=position)
    assert set(selected) == set(cases), f'missing visible Java scenes: {set(cases) - set(selected)}'
    window = xdo('search', '--onlyvisible', '--name', 'Minecraft').splitlines()[-1]
    xdo('mousemove', '--sync', '--window', window, 5, 5)
    index = first_request
    for name in cases:
        case = selected[name]
        frames = {}
        for label, tick in (('hidden', 0), ('start', 0), ('later', 10)):
            request = evidence / f'scene-{index}.go'
            pending = request.with_suffix('.tmp')
            pending.write_text(json.dumps(dict(case, tick=tick, hidden=label == 'hidden')), encoding='utf-8')
            os.replace(pending, request)
            sample = wait_for(evidence, f'scene-{index}.json', client, 35)
            assert (sample['category'], sample['source_ids']) == (case['category'], case['source_ids'])
            time.sleep(0.2)
            filename = f'{name}-{label}.png'
            screen(window, evidence / filename)
            frames[label] = dict(sample, file=filename)
            index += 1
        case['frames'] = frames
    return [selected[name] for name in cases]


def draw_layout_descriptor(page, alternatives_path):
    """Match a synthetic recipe by the contents of its visible slots."""
    needed = {slot['ingredient_set'] for slot in page['slots']}
    with alternatives_path.open(encoding='utf-8') as alternatives:
        sets = {index: json.loads(line) for index, line in enumerate(alternatives) if index in needed}
    roles = {}
    for slot in page['slots']:
        roles.setdefault(slot['role'], []).extend(
            f"{item['id']}*{item['amount']}" for item in sets[slot['ingredient_set']])
    return {'category': page['category'], 'source_ids': page['source_ids'],
            'roles': {role: sorted(values) for role, values in roles.items()}}


def draw_fidelity_candidates(evidence):
    """Select real exported layouts and capture their actual Java GUI pixels."""
    table = json.loads((evidence / 'recipe-draw-table.json').read_bytes())
    draw_lists = {}
    for index, ops in enumerate(table):
        if any(op['op'] == 'scene' for op in ops):
            continue
        gradient = next((op for op in ops if op['op'] == 'gradient'
                         and ((op['args'][4] | op['args'][5]) & 0xff000000) != 0), None)
        scissor = next((op for op in ops if op['op'] == 'scissor_push'), None)
        arrows = [op for op in ops if op['op'] == 'animated_blit'
                  and op['args'][12]['direction'] in ('left', 'right')
                  and op['args'][12]['ticks'] >= 8 and op['args'][3] >= 16
                  and 3 <= op['args'][4] <= op['args'][3]]
        if gradient or scissor or arrows:
            draw_lists[index] = (gradient or scissor, arrows[0] if arrows else None)
    del table
    candidates = {}
    with (evidence / 'recipe-data.jsonl').open(encoding='utf-8') as recipes:
        for index, line in enumerate(recipes):
            page = json.loads(line)['pages'][0]
            reference = page.get('draw_ref')
            if reference in draw_lists:
                candidates[index] = (page, draw_lists[reference])
    items = json.loads((evidence / 'sidebar-catalog.json').read_bytes())
    item_order = {row['key']: i for i, row in enumerate(items)}
    selected, ranks = {}, {}
    with (evidence / 'recipe-focus.jsonl').open(encoding='utf-8') as focus:
        for line in focus:
            row = json.loads(line)
            key = row['key']
            if key not in item_order:
                continue
            for mode in ('recipes', 'uses'):
                for position, index in enumerate(row[mode][:8]):
                    if index not in candidates:
                        continue
                    page, draws = candidates[index]
                    category = page['category']
                    for name, draw in zip(('scissor_gradient', 'animated'), draws):
                        if draw is None or (name == 'animated' and not page['source_ids']):
                            continue
                        if name == 'scissor_gradient':
                            # Dissolution clips a full fluid tile to the partially filled gauge.
                            rank = (draw['op'] != 'gradient', category != 'industrialforegoing:dissolution', position)
                        else:
                            rank = (category != 'minecraft:smelting' and 'arrow' not in draw['args'][0], position)
                        if name in ranks and ranks[name] <= rank:
                            continue
                        item = items[item_order[key]]['id'].lower()
                        if sum(item in entry['id'].lower() for entry in items[:item_order[key]]) >= 8:
                            continue
                        selected[name] = dict(category=category, source_ids=page['source_ids'], index=index,
                                              key=key, mode=mode, position=position, draw=draw,
                                              origin=page['bounds'][:2])
                        ranks[name] = rank
    assert set(selected) == {'scissor_gradient', 'animated'}, f'missing 2D reference cases: {set(selected)}'
    for case in selected.values():
        if not case['source_ids']:
            page, _ = candidates[case['index']]
            case['descriptor'] = draw_layout_descriptor(page, evidence / 'recipe-alternatives.jsonl')
    return selected


def draw_fidelity_references(client, evidence):
    """Capture the actual Java GUI pixels of the selected exported layouts."""
    selected = draw_fidelity_candidates(evidence)
    window = xdo('search', '--onlyvisible', '--name', 'Minecraft').splitlines()[-1]
    xdo('mousemove', '--sync', '--window', window, 5, 5)
    sample_index = 0
    for name, case in selected.items():
        if name == 'animated':
            ticks = case['draw']['args'][12]['ticks']
            requests = [('baseline', 0, 'hidden'), ('first', ticks // 4, ''),
                        ('second', 3 * ticks // 4, '')]
        else:
            mode = 'no_gradient' if case['draw']['op'] == 'gradient' else 'no_scissor'
            requests = [('baseline', 0, mode), ('first', 0, '')]
        frames = {}
        for label, tick, mode in requests:
            request = evidence / f'draw-reference-{sample_index}.go'
            pending = request.with_suffix('.tmp')
            pending.write_text(json.dumps(dict(case, tick=tick, mode=mode)), encoding='utf-8')
            os.replace(pending, request)
            sample = wait_for(evidence, f'draw-reference-{sample_index}.json', client, 35)
            assert (sample['category'], sample['source_ids'], sample['tick'], sample['mode']) == (
                case['category'], case['source_ids'], tick, mode)
            if 'descriptor' in case:
                assert sample['descriptor'] == case['descriptor'], 'Java drew a different synthetic recipe'
            time.sleep(0.2)
            filename = f'draw-{name}-{label}-java.png'
            screen(window, evidence / filename)
            frames[label] = dict(sample, file=filename)
            sample_index += 1
        case['frames'] = frames
    return selected


def observe_sidebar(temporary, evidence):
    started = time.time()
    game, command = json.loads((temporary / 'launch.json').read_bytes())
    cpus = _command_cpus(command)
    server = temporary / 'server'
    server_world = server / 'world'
    seed_env = os.environ.get('HORIZON_SEED_WORLD_DIR', '').strip()
    seed_world = Path(seed_env) if seed_env else None
    if seed_world is not None and (seed_world / 'level.dat').is_file():
        world_source = seed_world
        if not (server_world / 'level.dat').is_file():
            _copy_world(seed_world, server_world)
        print('Using pre-seeded world for Java client fixture', flush=True)
    else:
        if not (server_world / 'level.dat').is_file():
            server_heap, _ = heaps()
            with running_server(server, evidence, heap=server_heap) as instance:
                wait_for_server_tick(instance, evidence)
        world_source = server_world
    save_env = os.environ.get('HORIZON_SAVE_SEED_WORLD_DIR', '').strip()
    if save_env:
        save_world = Path(save_env)
        if save_world.resolve() != world_source.resolve():
            _copy_world(world_source, save_world)
    name = 'jei-fixture'
    _copy_world(world_source, Path(game) / 'saves' / name)
    command.insert(1, '-Dhorizon.jei.sidebar.local=true')
    command.extend(['--quickPlaySingleplayer', name])
    with (evidence / 'client.log').open('wb') as log:
        client = subprocess.Popen(command, cwd=game, env={**os.environ, 'ALSOFT_DRIVERS': 'null',
                                  'LIBGL_ALWAYS_SOFTWARE': '1', 'LP_NUM_THREADS': cpus},
                                  stdout=log, stderr=subprocess.STDOUT)
        try:
            Path(f'/proc/{client.pid}/oom_score_adj').write_text('500', encoding='ascii')
            if os.environ.get('HORIZON_JEI_EXPORT_RECIPES') == '1':
                observe_menu_transfers(client, evidence)
            result = sidebar_checks(client, evidence)
            (evidence / 'summary.json').write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
            if os.environ.get('HORIZON_JEI_EXPORT_RECIPES') == '1':
                deadline = started + LIVE_DEADLINE_S
                request_recipe_export(evidence, deadline)
                # Each layout's draw is captured too, then live lookups run until the deadline.
                summary = wait_for(evidence, 'recipe-catalog-summary.json', client,
                                   max(EXPORT_WAIT_S, deadline - time.time() + LIVE_GRACE_S))
                assert 'error' not in summary, summary.get('error')
                assert summary['recipes'] > 3 and summary['indexed_items'] > 4, summary
                print_draw_capture(summary)
                check_draw_budget(summary, (evidence / 'recipe-draw-table.json').stat().st_size)
                summary['draw_budget_fair'] = True
                pending = evidence / 'recipe-catalog-summary.json.tmp'
                pending.write_text(json.dumps(summary, indent=2) + '\n', encoding='utf-8')
                os.replace(pending, evidence / 'recipe-catalog-summary.json')
                print_live_lookups(summary)
                (evidence / 'recipe-scene-reference.json').write_text(
                    json.dumps(scene_references(client, evidence), indent=2) + '\n', encoding='utf-8')
                result['recipe_scene_reference'] = True
                # Extra Create scenes (heat, fluids, spout) run before the draw-fidelity pass, which keeps the probe in its
                # draw-reference phase and would starve later scene requests. A miss here must not hide the rest.
                try:
                    (evidence / 'recipe-scene-reference-more.json').write_text(
                        json.dumps(scene_references(client, evidence, SCENE_CASES_MORE, 3 * len(SCENE_CASES)),
                                   indent=2) + '\n', encoding='utf-8')
                    result['recipe_scene_reference_more'] = True
                except (AssertionError, OSError, KeyError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                    (evidence / 'recipe-scene-reference-more.error.txt').write_text(
                        f'{type(error).__name__}: {error}\n', encoding='utf-8')
                    result['recipe_scene_reference_more'] = False
                (evidence / 'recipe-draw-fidelity-reference.json').write_text(
                    json.dumps(draw_fidelity_references(client, evidence), indent=2) + '\n', encoding='utf-8')
                result['recipe_draw_fidelity_reference'] = True
                (evidence / 'summary.json').write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
                print(f'recipe export finished {time.time() - started:.0f} s after observe-sidebar started',
                      flush=True)
        finally:
            if client.poll() is None:
                client.terminate()
                try:
                    client.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    client.kill()
                    client.wait(timeout=10)


if __name__ == '__main__':
    assert os.environ['GITHUB_REPOSITORY'] == 'kwent-theking/marrow-fennel-orchard-8d600ba59b28534efccb'
    phase, *paths = sys.argv[1:]
    {'prepare': prepare, 'prepare-existing': prepare_existing,
     'observe': observe, 'observe-sidebar': observe_sidebar}[phase](
        *(Path(value).resolve() for value in paths))
