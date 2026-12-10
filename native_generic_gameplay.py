"""Summon one data-driven native mob per carried mod and check it is live."""

import json
import math
from pathlib import Path

from network_mowzie_gameplay import GUEST

# One land mob per mod from the built-in native mob table, with the
# max_health the table gives it (the template's own health differs).
SAMPLES = (
    ('born_in_chaos_v1:baby_skeleton', 10.0),
    ('cataclysm:amethyst_crab', 200.0),
    ('graveyard:acolyte', 24.0),
    ('mowziesmobs:elokosa_howler', 20.0),
    ('naturalist:bear', 30.0),
)


def write_json(path, value):
    Path(path).write_text(json.dumps(value, indent=2) + '\n', encoding='utf-8')


def scene(ctl, wait, evidence, pos, *, console=None):
    """With a console the dedicated server runs the commands and the guest
    reports what it was sent."""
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
        return [row for row in ctl('mobs', 32)['near'] if row['kind'] == entity]

    command('gamerule spawn_mobs false', 'time set 18000', f'gamemode creative {target}',
            f'fill {x - 6} {y - 1} {z - 6} {x + 20} {y - 1} {z + 8} minecraft:smooth_stone',
            f'tp {target} {x} {y} {z}')
    # Whole-number tp coordinates land on the block's centre.
    wait('generic-arena', lambda: ctl('status'),
         lambda value: math.dist(value['player']['position'], (x + 0.5, y, z + 0.5)) < 0.3, 30)
    report = {}
    try:
        for index, (entity, health) in enumerate(SAMPLES):
            name = entity.split(':', 1)[1]
            try:
                command(f'summon {entity} {x + 4 + 3 * index} {y} {z + 4}')
                first = wait(f'generic-{name}-summoned', lambda: find(entity),
                             lambda rows: len(rows) == 1, 20)[0]
                if abs(first['health'] - health) > 0.6:
                    raise RuntimeError(f'{entity} has {first["health"]} health, its data says {health}')
                command(f'damage @e[type={entity},limit=1] 4')
                hurt = wait(f'generic-{name}-hurt', lambda: find(entity),
                            lambda rows: len(rows) == 1 and rows[0]['health'] < first['health'] - 0.5,
                            15)[0]
                report[entity] = {'spawned': first, 'hurt': hurt}
            except Exception as error:
                report[entity] = {'error': f'{type(error).__name__}: {error}'}
        ctl('look-at', x + 10, y + 1, z + 4)
        ctl('screenshot', evidence / f'full-0704-{prefix}generic-mobs.png', timeout=45)
    finally:
        for entity, _ in SAMPLES:
            try:
                command(f'kill @e[type={entity}]')
            except ValueError:
                pass
        try:
            command('time set 6000')
        except ValueError:
            pass
        write_json(evidence / f'full-0704-{prefix}generic-mobs.json', report)
    failed = [entity for entity, row in report.items() if 'error' in row]
    if failed:
        raise RuntimeError(f'Native generic mobs failed: {json.dumps(report)[:1500]}')
    return report
