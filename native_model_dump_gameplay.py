"""A model dump installed by horizon-port-pack draws a native mob with its own model."""

import json
import math
import subprocess
from pathlib import Path

from network_mowzie_gameplay import GUEST

ENTITY = 'born_in_chaos_v1:barrel_zombie'
HEALTH = 30.0
CONTROL = 'naturalist:bear'
LAYER = 'ci_dump:barrel#main'
TEXTURE = 'born_in_chaos_v1:textures/entity/barrel_zombie.png'
MODEL_SOURCES = ('vanilla', 'gecko')


def _cube():
    """Six faces of a 12-unit cube on the ground, one UV quarter each."""
    faces = (
        ((-6, 0, -6), (6, 0, -6), (6, 12, -6), (-6, 12, -6), (0, 0, -1)),
        ((6, 0, 6), (-6, 0, 6), (-6, 12, 6), (6, 12, 6), (0, 0, 1)),
        ((-6, 0, 6), (-6, 0, -6), (-6, 12, -6), (-6, 12, 6), (-1, 0, 0)),
        ((6, 0, -6), (6, 0, 6), (6, 12, 6), (6, 12, -6), (1, 0, 0)),
        ((-6, 12, -6), (6, 12, -6), (6, 12, 6), (-6, 12, 6), (0, 1, 0)),
        ((-6, 0, 6), (6, 0, 6), (6, 0, -6), (-6, 0, -6), (0, -1, 0)),
    )
    uv = ((0.0, 0.0), (0.5, 0.0), (0.5, 0.5), (0.0, 0.5))
    polygons = [[[*corner, *uv[i]] for i, corner in enumerate(face[:4])] for face in faces]
    normals = [list(face[4]) for face in faces]
    return polygons, normals


def build_dump(source):
    """A minimal dump for ENTITY: one cube model, one coloured texture."""
    from PIL import Image
    texture = source / 'modded-entity-textures' / TEXTURE.replace(':', '/', 1)
    texture.parent.mkdir(parents=True)
    Image.new('RGBA', (16, 16), (200, 90, 20, 255)).save(texture)
    polygons, normals = _cube()
    root = {'pose': [0, 24, 0, 0, 0, 0, 1, 1, 1], 'polygons': [], 'normals': [], 'children': {
        'body': {'pose': [0, 0, 0, 0, 0, 0, 1, 1, 1], 'polygons': polygons, 'normals': normals,
                 'children': {}}}}
    dump = {'format': 1,
            'entities': {ENTITY: {'living': True, 'layer': LAYER, 'texture': TEXTURE,
                                  'width': 0.8, 'height': 1.9, 'eye_height': 1.6}},
            'models': {LAYER: root}}
    (source / 'modded-entity-models.json').write_text(json.dumps(dump), encoding='utf-8')


def install(port_pack, work, evidence):
    """Build the dump and install it with horizon-port-pack; returns the folder for HORIZON_MODEL_DUMP."""
    source, target = work / 'model-dump-source', work / 'model-dump'
    source.mkdir(parents=True)
    build_dump(source)
    done = subprocess.run([str(port_pack), 'install-models', str(source), str(target)],
                          capture_output=True, text=True, timeout=120, check=False)
    (evidence / 'full-0704-model-dump-install.log').write_text(done.stdout + done.stderr, encoding='utf-8')
    if done.returncode != 0:
        raise RuntimeError(f'install-models exited {done.returncode}')
    for name in ('modded-entity-models.json', TEXTURE.replace(':', '/', 1)):
        path = target / name if name.endswith('.json') else target / 'modded-entity-textures' / name
        if not path.is_file():
            raise RuntimeError(f'install-models left no {path.name}')
    return target


def scene(ctl, wait, evidence, pos, *, console=None):
    """The dumped mob keeps its table health and AI but reports its dumped model and texture; a mob
    the dump does not list still reports its template's. With a console the server summons."""
    x, y, z = pos
    target = GUEST if console is not None else '@s'
    prefix = 'dedicated-' if console is not None else ''

    def command(*values):
        if console is not None:
            console.reply(*values)
        else:
            for value in values:
                ctl('command', value)

    def find(entity):
        return [row for row in ctl('entities', 32, entity)['entities'] if row.get('kind') == 'mob']

    report = {}
    command('gamerule spawn_mobs false', 'time set 18000', f'gamemode creative {target}',
            f'fill {x - 6} {y - 1} {z - 6} {x + 12} {y - 1} {z + 8} minecraft:smooth_stone',
            f'tp {target} {x} {y} {z}')
    wait('model-dump-arena', lambda: ctl('status'),
         lambda value: math.dist(value['player']['position'], (x + 0.5, y, z + 0.5)) < 0.3, 30)
    try:
        for index, entity in enumerate((ENTITY, CONTROL)):
            command(f'summon {entity} {x + 4 + 3 * index} {y} {z + 4}')
            report[entity] = wait(f'model-dump-{entity.split(":", 1)[1]}', lambda: find(entity),
                                  lambda rows: len(rows) == 1, 20)[0]
        ctl('look-at', x + 4, y + 1, z + 4)
        ctl('screenshot', evidence / f'full-0704-{prefix}model-dump.png', timeout=45)
    finally:
        for entity in (ENTITY, CONTROL):
            try:
                command(f'kill @e[type={entity}]')
            except ValueError:
                pass
        try:
            command('time set 6000')
        except ValueError:
            pass
        (evidence / f'full-0704-{prefix}model-dump.json').write_text(
            json.dumps(report, indent=2) + '\n', encoding='utf-8')
    dumped, control = report[ENTITY], report[CONTROL]
    problems = []
    if dumped.get('model_source') != 'modded':
        problems.append(f'{ENTITY} model_source is {dumped.get("model_source")}, not modded')
    if not str(dumped.get('texture', '')).startswith('born_in_chaos_v1:'):
        problems.append(f'{ENTITY} texture is {dumped.get("texture")}')
    if abs(dumped['health'] - HEALTH) > 0.6:
        problems.append(f'{ENTITY} has {dumped["health"]} health, its data says {HEALTH}')
    if control.get('model_source') not in MODEL_SOURCES or not control.get('texture'):
        problems.append(f'{CONTROL} reports {control.get("model_source")} / {control.get("texture")}')
    if problems:
        raise RuntimeError('; '.join(problems))
    return {'dumped': {k: dumped[k] for k in ('model_source', 'texture', 'health')},
            'control': {k: control[k] for k in ('model_source', 'texture')}}
