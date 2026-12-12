"""Mobs drawn from the real NeoForge entity-model dump of the pinned 0704 mods.

The dump (full_0704_model_dump.py) lists the Java models of the mods' entities. This module picks a
few mobs from it, summons them in a leg and checks that the client draws each with its dumped model.
"""

import json
import math
import os
import re
from pathlib import Path

from network_mowzie_gameplay import GUEST

DUMP_ENV = 'HORIZON_REAL_MODEL_DUMP'
MODEL_FILE = 'modded-entity-models.json'
TEXTURES = 'modded-entity-textures'
NATIVE_TABLE = Path('crates/horizon-client/src/mobs/native_mobs.json')
# Rust sources whose entity ids have their own type or controller, so they never take a dumped model.
BESPOKE_SOURCES = (
    'crates/horizon-client/src/mobs/native_boss.rs',
    'crates/horizon-client/src/mobs/mowzie_ai.rs',
    'crates/horizon-client/src/mobs/mowzie_native.rs',
    'crates/horizon-client/src/mobs/gecko/profiles_builtin.rs',
)
# Namespaces in the order they are drawn from, and how many mobs each gives.
NAMESPACES = ('cataclysm', 'naturalist', 'graveyard', 'aquamirae', 'born_in_chaos_v1')
PER_NAMESPACE = 2
MIN_MOBS = 2
# A dumped mob on a water or flying template does not stand on the arena.
OFF_GROUND = frozenset(('minecraft:cod', 'minecraft:salmon', 'minecraft:squid', 'minecraft:vex',
                        'minecraft:phantom', 'minecraft:bat', 'minecraft:bee', 'minecraft:ghast'))
SPACING = 6


def real_dump_root():
    """The folder of the real dump; a missing one is a failure, never a fallback to the synthetic."""
    value = os.environ.get(DUMP_ENV, '').strip()
    if not value:
        raise RuntimeError(f'{DUMP_ENV} is not set: the real model dump step did not run')
    root = Path(value)
    if not (root / MODEL_FILE).is_file():
        raise RuntimeError(f'the real model dump has no {MODEL_FILE}')
    return root


def sprite(texture):
    """The atlas id the client gives a dumped texture (modded.rs sprite())."""
    namespace, _, path = texture.rpartition(':')
    if not path.startswith('textures/') or not path.endswith('.png'):
        return None
    rest = path[len('textures/'):-len('.png')]
    return rest if namespace in ('', 'minecraft') else f'{namespace}:{rest}'


def drawable(entry, models, textures):
    """What Library::drawable in modded.rs accepts: living, a dumped layer, a texture file."""
    if entry.get('living') is not True or entry.get('layer') not in models:
        return None
    texture = entry.get('texture')
    if not isinstance(texture, str) or ':' not in texture or '..' in texture:
        return None
    namespace, _, path = texture.partition(':')
    if not (textures / namespace / path).is_file():
        return None
    return sprite(texture)


def shape(tree):
    """Parts holding cubes, and the cubes (six polygons each), of a dumped part tree."""
    polygons = len(tree.get('polygons') or ())
    parts = 1 if polygons else 0
    for child in (tree.get('children') or {}).values():
        child_parts, child_polygons = shape(child)
        parts += child_parts
        polygons += child_polygons
    return parts, polygons


def load(root):
    return json.loads((root / MODEL_FILE).read_text(encoding='utf-8'))


def bespoke_ids(horizon):
    found = set()
    for name in BESPOKE_SOURCES:
        path = horizon / name
        if path.is_file():
            found.update(re.findall(r'"([a-z0-9_.-]+:[a-z0-9_./-]+)"', path.read_text(encoding='utf-8')))
    return found


def table(horizon):
    rows = json.loads((horizon / NATIVE_TABLE).read_text(encoding='utf-8'))['mobs']
    return {row['id']: row.get('template', '') for row in rows}


def candidates(dump, root, horizon):
    """Per namespace the table's mobs that the dump draws with a shape of more than one cube."""
    models = dump['models']
    skip = bespoke_ids(horizon)
    known = table(horizon)
    found = {}
    for entity in sorted(dump['entities']):
        namespace = entity.partition(':')[0]
        if namespace not in NAMESPACES or entity not in known or entity in skip:
            continue
        if known[entity] in OFF_GROUND:
            continue
        entry = dump['entities'][entity]
        texture = drawable(entry, models, root / TEXTURES)
        if texture is None:
            continue
        parts, polygons = shape(models[entry['layer']])
        if parts > 1 and polygons > 6:
            found.setdefault(namespace, []).append(
                {'id': entity, 'texture': texture, 'parts': parts, 'cubes': polygons // 6,
                 'system': entry.get('system')})
    return found


def select(dump, root, horizon):
    found = candidates(dump, root, horizon)
    chosen = [row for namespace in NAMESPACES for row in found.get(namespace, [])[:PER_NAMESPACE]]
    if len(chosen) < MIN_MOBS or len({row['id'].partition(':')[0] for row in chosen}) < 2:
        counts = {namespace: len(rows) for namespace, rows in found.items()}
        raise RuntimeError(f'the real dump gives fewer than {MIN_MOBS} usable mobs in two namespaces: {counts}')
    return chosen, {namespace: len(rows) for namespace, rows in found.items()}


def scene(ctl, wait, evidence, pos, horizon, installed, *, console=None):
    """Each chosen real mob is summoned and must report the modded model source, the texture the dump
    names, and a dumped shape of more than one part and cube (counted from the installed file)."""
    x, y, z = pos
    target = GUEST if console is not None else '@s'
    prefix = 'dedicated-' if console is not None else ''
    dump = load(installed)
    chosen, available = select(dump, installed, horizon)

    def command(*values):
        if console is not None:
            console.reply(*values)
        else:
            for value in values:
                ctl('command', value)

    def find(entity):
        return [row for row in ctl('entities', 32, entity)['entities'] if row.get('kind') == 'mob']

    width = SPACING * len(chosen)
    report = {'available': available, 'mobs': {}}
    command('gamerule spawn_mobs false', 'time set 18000', f'gamemode creative {target}',
            f'fill {x - 6} {y - 1} {z - 6} {x + width + 8} {y - 1} {z + 10} minecraft:smooth_stone',
            f'tp {target} {x} {y} {z}')
    wait('real-model-arena', lambda: ctl('status'),
         lambda value: math.dist(value['player']['position'], (x + 0.5, y, z + 0.5)) < 0.3, 30)
    try:
        for index, row in enumerate(chosen):
            entity = row['id']
            command(f'summon {entity} {x + 4 + SPACING * index} {y} {z + 6}')
            report['mobs'][entity] = {'expected': row, 'seen': wait(
                f'real-model-{entity.replace(":", "-")}', lambda: find(entity),
                lambda rows: len(rows) == 1, 20)[0]}
        ctl('look-at', x + 4 + SPACING * (len(chosen) - 1) / 2, y + 1, z + 6)
        ctl('screenshot', evidence / f'full-0704-{prefix}real-model-dump.png', timeout=45)
    finally:
        for row in chosen:
            try:
                command(f'kill @e[type={row["id"]}]')
            except ValueError:
                pass
        try:
            command('time set 6000')
        except ValueError:
            pass
        (evidence / f'full-0704-{prefix}real-model-dump.json').write_text(
            json.dumps(report, indent=2) + '\n', encoding='utf-8')
    problems = []
    for entity, row in report['mobs'].items():
        expected, seen = row['expected'], row['seen']
        if seen.get('model_source') != 'modded':
            problems.append(f'{entity} model_source is {seen.get("model_source")}, not modded')
        if seen.get('texture') != expected['texture']:
            problems.append(f'{entity} texture is {seen.get("texture")}, the dump names {expected["texture"]}')
        if expected['parts'] <= 1 or expected['cubes'] <= 1:
            problems.append(f'{entity} has {expected["parts"]} parts and {expected["cubes"]} cubes')
    if problems:
        raise RuntimeError('; '.join(problems))
    return {entity: {'model_source': row['seen']['model_source'], 'texture': row['seen']['texture'],
                     'parts': row['expected']['parts'], 'cubes': row['expected']['cubes'],
                     'system': row['expected']['system']}
            for entity, row in report['mobs'].items()}
