"""Check the Void Blossom's native spike, dodge and render phases."""

import math

from native_gecko_gameplay import MOD, animation_trace, visible_motion
from native_mowzie_gameplay import combat_damage
from network_mowzie_gameplay import GUEST


BLOSSOM = f'{MOD}:void_blossom'
BLOSSOM_HEALTH = 260
PLAYER_HEALTH = 20
SPIKE_DAMAGE = 8
SPIKE_WINDUP = 24
LOOT = {f'{MOD}:void_thorn', f'{MOD}:crystal_fruit'}


def rendered_spike(samples):
    expected = (('idle', 'idle'), ('windup', 'spike'), ('strike', 'spike'), ('recovery', 'idle'))
    shape = {}
    index = 0
    for phase, clip in expected:
        for index in range(index, len(samples)):
            row = samples[index]
            if row['phase'] == phase and row['clip'] == clip:
                shape[phase] = row
                index += 1
                break
        else:
            return None
    windup, strike, recovery = (shape[phase] for phase in ('windup', 'strike', 'recovery'))
    if (windup['phase_ticks'] != SPIKE_WINDUP
            or not windup['server_phase_tick'] < strike['server_phase_tick'] < recovery['server_phase_tick']):
        raise RuntimeError('The Void Blossom did not render ordered native combat cues')
    attack = [row for row in samples if row['phase'] == 'strike' and row['clip'] == 'spike'
              and strike['tick'] <= row['tick'] < recovery['tick']]
    motion = visible_motion(attack)
    return {**shape, 'visible_motion': motion} if motion else None


def scene(ctl, wait, player_at, evidence, log, *, console=None):
    online = console is not None
    actor = GUEST if online else '@s'
    mode = 'dedicated' if online else 'integrated'
    x, y, z = player_at
    boss_at = (x + 7, y, z)
    dodge_at = (x, y, z + 4)
    selector = f'@e[type={BLOSSOM},limit=1]'

    def command(*lines):
        if online:
            console.reply(*lines)
        else:
            for line in lines:
                ctl('command', line)

    def status():
        return ctl('status', timeout=5)

    def clock():
        return ctl('simulation', timeout=5)['game_time']

    def health():
        return status()['player']['health']

    def mob():
        rows = [row for row in ctl('mobs', 24)['near'] if row['kind'] == BLOSSOM]
        if len(rows) > 1:
            raise RuntimeError('Multiple Void Blossoms in the arena')
        return rows[0] if rows else None

    def nearby_loot():
        return [row for row in ctl('entities', 16, 'minecraft:item')['entities']
                if row['item']['item'] in LOOT and row['item']['count'] > 0
                and math.dist(row['pos'], boss_at) < 4]

    def teleport(pos):
        return f'tp {actor} ' + ' '.join(map(str, pos))

    command(
        'difficulty normal',
        'gamerule spawn_mobs false',
        'gamerule natural_health_regeneration false',
        f'fill {math.floor(x) - 5} {y - 1} {math.floor(z) - 4} '
        f'{math.floor(x) + 12} {y - 1} {math.floor(z) + 8} minecraft:smooth_stone',
    )

    def round_trip(dodge):
        label = 'void-blossom-dodge' if dodge else 'void-blossom-hit'
        command(f'gamemode creative {actor}', f'clear {actor}', f'effect clear {actor}',
                f'effect give {actor} minecraft:instant_health 1 3 true', teleport(player_at),
                f'summon {BLOSSOM} ' + ' '.join(map(str, boss_at)))
        start = wait(f'{label}-ready', status, lambda value: (
            value['server']['game_mode'] == 1 and value['player']['health'] == PLAYER_HEALTH
            and math.dist(value['player']['position'], player_at) < 0.3
        ), 30)
        initial = wait(f'{label}-registered', mob, lambda row: (
            row is not None and row['health'] == BLOSSOM_HEALTH
            and math.dist(row['pos'], boss_at) < 0.3
        ), 25)
        entity_id = initial['id']
        bx, by, bz = initial['pos']
        ctl('look-at', bx, by + 1.3, bz)

        def trace():
            return animation_trace(log, entity_id, BLOSSOM)

        wait(f'{label}-idle', trace, lambda rows: any(
            row['phase'] == 'idle' and row['clip'] == 'idle' for row in rows
        ), 20)
        if not online:
            ctl('hurtlog')
        initial_tick = clock()
        damage = None
        dodge_tick = None
        if dodge:
            # Leave the real simulation frozen after its first few survival ticks so
            # frame scheduling on the runner cannot consume the dodge window.
            command('tick freeze')
            try:
                command(f'gamemode survival {actor}', 'tick step 8')
                wait(f'{label}-telegraph', trace, lambda rows: any(
                    row['phase'] == 'windup' and row['clip'] == 'spike' for row in rows
                ), 15, interval=0.08)
                command(teleport(dodge_at))
                reached = wait(f'{label}-repositioned', status, lambda value: (
                    value['server']['game_mode'] == 0
                    and math.dist(value['player']['position'], dodge_at) < 0.3
                ), 15)
                if reached['player']['health'] != PLAYER_HEALTH:
                    raise RuntimeError('The player was hurt before leaving the spike target')
                dodge_tick = console.health_and_time()[1] if online else clock()
                ctl('look-at', bx, by + 1.3, bz)
            finally:
                command('tick unfreeze')
        else:
            command(f'gamemode survival {actor}')
            if online:
                lower = clock()

                def guest_damage():
                    nonlocal lower
                    observed, now = health(), clock()
                    if observed < PLAYER_HEALTH:
                        if not 0 <= now - lower <= 20:
                            raise RuntimeError(f'Unbounded guest hit observation: {lower}, {now}')
                        return {'window': [lower, now], 'guest_health': observed}
                    lower = now
                    return None

                damage = wait(f'{label}-guest-damage', guest_damage, bool, 30, interval=0.06)
                server_health, server_time = console.health_and_time()
                damage.update(server_health=server_health, server_time=server_time)
                if damage['guest_health'] != PLAYER_HEALTH - SPIKE_DAMAGE or server_health != damage['guest_health']:
                    raise RuntimeError(f'The guest and server did not agree on a single spike hit: {damage}')
            else:
                def damage_wait(name, predicate, timeout, *, reader, interval):
                    return wait(f'{label}-{name}', reader, predicate, timeout, interval=interval)

                damage = combat_damage(ctl, damage_wait, 'minecraft:mob_attack', initial_tick)
                hits = damage['hits']
                if len(hits) != 1 or hits[0]['taken'] != SPIKE_DAMAGE or hits[0]['health'] != PLAYER_HEALTH - SPIKE_DAMAGE:
                    raise RuntimeError(f'Expected one {SPIKE_DAMAGE}-point spike hit, observed {hits}')

        playback = wait(f'{label}-animation-and-recovery', lambda: rendered_spike(trace()),
                        bool, 25, interval=0.08)
        strike_tick = playback['strike']['server_phase_tick']
        after = status()['player']
        if dodge:
            windup_tick = playback['windup']['server_phase_tick']
            if not windup_tick <= dodge_tick < strike_tick:
                raise RuntimeError(f'Dodge was outside the telegraph window: {windup_tick}, {dodge_tick}, {strike_tick}')
            if after['health'] != PLAYER_HEALTH or math.dist(after['position'], dodge_at) >= 0.3:
                raise RuntimeError(f'Expected an unharmed player outside the target, observed {after}')
            if online:
                damage = {'server_health': console.health_and_time()[0]}
                if damage['server_health'] != PLAYER_HEALTH:
                    raise RuntimeError('The authoritative server recorded damage during the dodge')
            else:
                damage = {'hits': [hit for row in ctl('hurtlog')['players'] for hit in row['hurts'] if hit['taken'] > 0]}
                if damage['hits']:
                    raise RuntimeError(f'The dodged spike caused damage: {damage}')
        else:
            # Hurt records use the player's health clock. The phase cue uses
            # world time, so match it against the world-time polling bracket.
            damage_start, damage_end = damage['window']
            tolerance = 2 if online else 0
            if not damage_start - tolerance <= strike_tick <= damage_end + tolerance:
                raise RuntimeError(f'Damage did not coincide with the rendered strike at tick {strike_tick}: {damage}')
        current = mob()
        if current is None or current['id'] != entity_id or math.dist(current['pos'], initial['pos']) >= 0.3:
            raise RuntimeError('The rooted Void Blossom moved during its spike or was replaced')
        command(f'gamemode creative {actor}')
        if dodge:
            ctl('screenshot', evidence / f'void-blossom-{mode}.png', timeout=45)
        elif nearby_loot():
            raise RuntimeError('The arena already contained Void Blossom loot before the first death')
        command(f'kill {selector}')
        playback['death'] = wait(f'{label}-death', lambda: next((
            row for row in trace() if row['phase'] == 'death' and row['clip'] == 'death'
        ), None), bool, 15)
        wait(f'{label}-removed', mob, lambda row: row is None, 15)
        proof = {'id': entity_id, 'initial_boss_position': initial['pos'],
                 'final_boss_position': current['pos'], 'health_before': start['player']['health'],
                 'health_after': after['health'], 'strike_target': player_at,
                 'player_after': after['position'], 'dodge_tick': dodge_tick,
                 'damage': damage, 'rendered_animation': playback}
        if not dodge:
            proof['loot'] = wait(f'{label}-stock-loot', nearby_loot, lambda rows: (
                {row['item']['item'] for row in rows} == LOOT
            ), 15)
        return proof

    return {'boss': BLOSSOM, 'mode': mode, 'hit': round_trip(False), 'dodge': round_trip(True)}
