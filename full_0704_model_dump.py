"""A real NeoForge client entity-model dump of the pinned public 0704 mods, on Actions only.

    plan   <horizon> <work> <evidence>   fetch the required libraries, print the cache key
    dump   <horizon> <work> <evidence>   run the NeoForge client, install the dump with horizon-port-pack
    verify <horizon> <work> <evidence>   check the installed dump (also on a cache hit)

The public log gets counts and error classes only; everything else goes to the encrypted evidence.
"""

import argparse
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import tomllib
from zipfile import ZipFile

from full_0704_prepare import AERO, fetch_locked, lower_hash, require_runner
from stand128 import INSTALLER_HASH, MAVEN, SECRET_FILES, TWILIGHT, download, read_inputs
import real_mob_models

RECIPE = 'v2'
INPUT_MODS = Path('0704-public-inputs/input/mods')
STAGE_MODS, STAGE_DEPS = 'dump-mods', 'dump-deps'
DUMP_DIR = 'real-model-dump'
RAW_DIR = 'real-model-raw'
IGNORED_IDS = frozenset(('minecraft', 'neoforge', 'forge', 'java', 'fml'))
TOOL_FILES = ('tools/neoforge_client_dump.py', 'tools/neoforge_oracle.py', 'tools/lab.py')
DUMP_SOURCE = Path('mods/horizon/src/neoforge-client-dump')
DUMP_TIMEOUT = 900
MIN_DRAWABLE = 10
REQUIRED_NAMESPACES = ('cataclysm', 'naturalist')


def toml_of(jar):
    names = set(jar.namelist())
    member = next((n for n in ('META-INF/neoforge.mods.toml', 'META-INF/mods.toml') if n in names), None)
    return None if member is None else tomllib.loads(jar.read(member).decode('utf-8'))


def collect(jar, ids, required, depth=0):
    """Mod ids and required dependency ids of a jar and of the jars nested in it (jar-in-jar)."""
    data = toml_of(jar)
    if data is not None:
        ids.update(mod['modId'] for mod in data.get('mods', ()) if 'modId' in mod)
        for entries in (data.get('dependencies') or {}).values():
            for entry in entries if isinstance(entries, list) else ():
                kind = str(entry.get('type', 'required')).lower()
                if (kind == 'required' and entry.get('mandatory') is not False
                        and str(entry.get('side', 'BOTH')).upper() != 'SERVER' and 'modId' in entry):
                    required.add(entry['modId'])
    if depth < 2:
        for name in jar.namelist():
            if name.startswith('META-INF/jarjar/') and name.endswith('.jar'):
                with ZipFile(io.BytesIO(jar.read(name))) as nested:
                    collect(nested, ids, required, depth + 1)


def declared(path):
    """(mod ids, required dependency ids) of a jar and its nested jars."""
    ids, required = set(), set()
    with ZipFile(path) as jar:
        collect(jar, ids, required)
    return ids, required


def public_url(name, sources):
    return sources.get(name, {}).get('url') or TWILIGHT.get(name)


def plan(horizon, work, evidence):
    require_runner(work, evidence)
    lock, sources = read_inputs()
    by_id = {}
    for entry in lock['files']:
        for mod in entry['mods']:
            by_id.setdefault(mod['id'], []).append(entry)
    content = [path for path in sorted((work / INPUT_MODS).glob('*.jar')) if path.stem not in AERO]
    if not content:
        raise RuntimeError('no prepared 0704 content jars')
    stage_mods, stage_deps = work / STAGE_MODS, work / STAGE_DEPS
    for stage in (stage_mods, stage_deps):
        shutil.rmtree(stage, ignore_errors=True)
        stage.mkdir(parents=True)
    for path in content:
        (stage_mods / path.name).hardlink_to(path)
    present, wanted, unreadable = set(), set(), 0
    pending = list(content)
    fetched = {}
    while pending:
        path = pending.pop()
        try:
            found = declared(path)
        except Exception:
            unreadable += 1
            continue
        present |= found[0]
        wanted |= found[1]
        missing = sorted(i for i in wanted - present - IGNORED_IDS if i in by_id)
        rows = {}
        for identifier in missing:
            entries = {e['file']: e for e in by_id[identifier]}
            if len(entries) != 1:
                raise RuntimeError(f'ambiguous locked source for library {identifier}')
            entry, = entries.values()
            if entry['file'] in SECRET_FILES:
                raise RuntimeError(f'the dump needs a private input: {identifier}')
            if not public_url(entry['file'], sources):
                raise RuntimeError(f'no public source for library {identifier}')
            rows[identifier] = entry
        if rows:
            urls = {e['file']: public_url(e['file'], sources) for e in rows.values()}
            fetch_locked(rows, urls, stage_deps)
            for identifier, entry in rows.items():
                fetched[identifier] = entry['file']
                present.add(identifier)
                pending.append(stage_deps / entry['file'])
    unresolved = sorted(wanted - present - IGNORED_IDS)
    jars = sorted((p.name, lower_hash(p)) for p in [*stage_mods.glob('*.jar'), *stage_deps.glob('*.jar')])
    digest = hashlib.sha256()
    for part in (RECIPE, lock['neoforge'], *(f'{name}:{sha}' for name, sha in jars)):
        digest.update(part.encode() + b'\n')
    for name in TOOL_FILES:
        digest.update((horizon / name).read_bytes())
    for source in sorted((horizon / DUMP_SOURCE).rglob('*')):
        if source.is_file():
            digest.update(source.relative_to(horizon).as_posix().encode() + source.read_bytes())
    key = f'real-model-dump-{RECIPE}-{digest.hexdigest()[:40]}'
    (evidence / 'full-0704-real-dump-jars.json').write_text(json.dumps({
        'key': key, 'neoforge': lock['neoforge'], 'content': [p.name for p in content],
        'libraries': dict(sorted(fetched.items())), 'unresolved_required': unresolved,
        'unreadable_mods_toml': unreadable}, indent=2) + '\n', encoding='utf-8')
    print(f'real model dump plan: {len(content)} content jars, {len(fetched)} library jars, '
          f'{len(unresolved)} unresolved required ids, {unreadable} unreadable; key {key}')
    github = os.environ.get('GITHUB_OUTPUT')
    if github:
        with open(github, 'a', encoding='utf-8') as out:
            out.write(f'key={key}\n')
    env = os.environ.get('GITHUB_ENV')
    if env:
        with open(env, 'a', encoding='utf-8') as out:
            out.write(f'{real_mob_models.DUMP_ENV}={work / DUMP_DIR}\n')


def error_classes(text):
    classes = {}
    for name in re.findall(r'\b((?:[a-z_]+\.)+[A-Z][A-Za-z]*(?:Exception|Error))\b', text):
        classes[name] = classes.get(name, 0) + 1
    return sorted(classes.items(), key=lambda row: -row[1])[:6]


def dump(horizon, work, evidence):
    require_runner(work, evidence)
    started = time.monotonic()
    lock, _ = read_inputs()
    version = lock['neoforge']
    oracle = horizon / '.local' / 'neoforge-oracle'
    oracle.mkdir(parents=True, exist_ok=True)
    download(f'{MAVEN}/{version}/neoforge-{version}-installer.jar',
             oracle / f'neoforge-{version}-installer.jar', INSTALLER_HASH)
    raw, installed = work / RAW_DIR, work / DUMP_DIR
    for folder in (raw, installed):
        shutil.rmtree(folder, ignore_errors=True)
    raw.mkdir(parents=True)
    env = dict(os.environ, HORIZON_NEOFORGE=version, LIBGL_ALWAYS_SOFTWARE='1')
    java = env.get('JAVA21_HOME')
    if not java:
        raise RuntimeError('JAVA21_HOME is not set')
    env['JAVA_HOME'] = java
    env['PATH'] = os.pathsep.join((str(Path(java) / 'bin'), env['PATH']))
    command = [sys.executable, '-B', str(horizon / 'tools/neoforge_client_dump.py'), 'dump',
               '--jars', str(work / STAGE_MODS), '--deps', str(work / STAGE_DEPS),
               '--out', str(raw / real_mob_models.MODEL_FILE), '--timeout', str(DUMP_TIMEOUT)]
    log = evidence / 'full-0704-real-dump-tool.log'
    with log.open('wb') as stream:
        done = subprocess.run(command, cwd=horizon, env=env, stdout=stream, stderr=subprocess.STDOUT, check=False)
    client_log = raw / 'modded-entity-models.log'
    if client_log.is_file():
        shutil.copyfile(client_log, evidence / 'full-0704-real-dump-client.log')
    text = log.read_text(encoding='utf-8', errors='replace') + (
        client_log.read_text(encoding='utf-8', errors='replace') if client_log.is_file() else '')
    seconds = round(time.monotonic() - started)
    if done.returncode != 0 or not (raw / real_mob_models.MODEL_FILE).is_file():
        print(f'real model dump FAILED after {seconds}s: tool exit {done.returncode}, '
              f'error classes {error_classes(text)}')
        raise SystemExit(1)
    porter = horizon / 'target' / 'fast' / 'horizon-port-pack'
    install = subprocess.run([str(porter), 'install-models', str(raw), str(installed)],
                             capture_output=True, text=True, timeout=300, check=False)
    (evidence / 'full-0704-real-dump-install.log').write_text(install.stdout + install.stderr, encoding='utf-8')
    if install.returncode != 0:
        print(f'install-models failed after {seconds}s: exit {install.returncode}')
        raise SystemExit(1)
    shutil.rmtree(raw)
    print(f'real model dump done in {seconds}s; install-models: '
          f'{re.sub(r"^.*?: ", "", install.stdout.strip().splitlines()[-1])}')
    Path(evidence / 'full-0704-real-dump-seconds.txt').write_text(f'{seconds}\n', encoding='utf-8')


def verify(horizon, work, evidence):
    root = work / DUMP_DIR
    document = real_mob_models.load(root)
    models, entities = document['models'], document['entities']
    textures = root / real_mob_models.TEXTURES
    drawn = {name: real_mob_models.drawable(entry, models, textures) for name, entry in entities.items()}
    usable = {name: sprite for name, sprite in drawn.items() if sprite}
    counts = {namespace: sum(1 for name in usable if name.startswith(f'{namespace}:'))
              for namespace in REQUIRED_NAMESPACES}
    systems = {}
    for entry in entities.values():
        systems[entry.get('system')] = systems.get(entry.get('system'), 0) + 1
    with gzip.open(evidence / 'full-0704-real-model-dump.json.gz', 'wt', encoding='utf-8') as out:
        json.dump(document, out)
    available = {ns: len(rows) for ns, rows in real_mob_models.candidates(document, root, horizon).items()}
    print(f'real model dump: {len(entities)} entities, {len(models)} models, {len(usable)} drawable, '
          f'{sum(1 for _ in textures.rglob("*.png"))} textures, systems {dict(sorted(systems.items(), key=str))}, '
          f'required namespaces drawable {counts}, usable mobs per namespace {available}')
    if len(usable) < MIN_DRAWABLE or not all(counts.values()):
        raise SystemExit('the real model dump is too thin')
    real_mob_models.select(document, root, horizon)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('plan', 'dump', 'verify'))
    for name in ('horizon', 'work', 'evidence'):
        parser.add_argument(name, type=lambda value: Path(value).resolve())
    args = parser.parse_args()
    {'plan': plan, 'dump': dump, 'verify': verify}[args.action](args.horizon, args.work, args.evidence)


if __name__ == '__main__':
    main()
