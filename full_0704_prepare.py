"""Regenerate the public portion of 0704 from pinned distributions on Actions."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tomllib
from urllib.parse import urlsplit
from zipfile import ZipFile

from client128 import game_files
from stand128 import DOWNLOAD_HOSTS, SECRET_FILES, TWILIGHT, download, read_inputs
import upgrade_mod_recipes


PUBLIC_MODS = frozenset("""
ae2 aether apotheosis apothic_enchanting apothic_spawners aquamirae ars_additions ars_nouveau artifacts
betterdeserttemples betterdungeons betterfortresses bettermineshafts betteroceanmonuments betterstrongholds
betterwitchhuts biomesoplenty biomeswevegone born_in_chaos_v1 bosses_of_mass_destruction cataclysm chipped
computercraft copycats create create_dragons_plus create_enchantment_industry create_mechanical_extruder
create_new_age createaddition createbigcannons createdeco createfood creategoggles createoreexcavation
deep_aether dndecor dungeons_arise enderscape farmersdelight gardens_of_the_dead gateways graveyard handcrafted
immersive_armors incendium industrialforegoing irons_spellbooks l2artifacts mahoutsukai mowziesmobs naturalist
nullscape occultism pipez regions_unexplored relics reliquified_twilight_forest sereneseasons solsrelicsystem
sophisticatedbackpacks supplementaries suppsquared tombstone toms_storage waystones yungscavebiomes
""".split())
AERO = frozenset(("aeronautics", "offroad", "simulated"))
PRIVATE = {
    "id": "kwent_mods", "version": "1.0.0", "state": "omitted",
    "reason": "private native content available in the owner's tester installation",
}
AERO_BUNDLE = "create-aeronautics-bundled-1.21.1-1.3.2.jar"
PRIORITY = {
    "create": ("creative_motor", "shaft", "mechanical_press", "depot", "water_wheel"),
    "aeronautics": ("andesite_propeller", "gas_thruster", "gyroscopic_bearing"),
    "simulated": ("physics_assembler", "bearing", "redstone_resistor"),
    "ars_nouveau": ("scribes_table", "imbuement_chamber", "enchanters_gauntlet"),
    "mowziesmobs": ("earthrend_gauntlet", "sculptor_staff", "umvuthana_mask_bliss"),
}


def source_rows():
    lock, public_sources = read_inputs()
    by_mod = {}
    by_file = {row["file"]: row for row in lock["files"]}
    for entry in lock["files"]:
        for mod in entry["mods"]:
            name = mod["id"]
            if name in PUBLIC_MODS:
                if name in by_mod:
                    raise ValueError(f"Ambiguous locked source for mod {name}")
                by_mod[name] = entry
    if len(PUBLIC_MODS) != 67 or len(AERO) != 3 or set(by_mod) != PUBLIC_MODS:
        raise ValueError(f"Incomplete 0704 lock mapping: missing {sorted(PUBLIC_MODS - by_mod.keys())}")
    by_mod.update({key: by_file[AERO_BUNDLE] for key in AERO})
    names = {row["file"] for row in by_mod.values()}
    if len(names) != 68 or names.intersection(SECRET_FILES):
        raise ValueError("0704 requires 68 public input files and no stand secrets")
    sources = {}
    for name in names:
        url = public_sources.get(name, {}).get("url") or TWILIGHT.get(name)
        parsed = urlsplit(url or "")
        if parsed.scheme != "https" or parsed.hostname not in DOWNLOAD_HOSTS:
            raise ValueError(f"Missing authorized public source: {name}")
        sources[name] = url
    return by_mod, sources


def require_runner(*paths):
    if os.environ.get("GITHUB_ACTIONS") != "true" or "RUNNER_TEMP" not in os.environ:
        raise RuntimeError("0704 preparation requires a hosted GitHub Actions runner")
    root = Path(os.environ["RUNNER_TEMP"]).resolve(strict=True)
    if not all(path.is_relative_to(root) and path != root for path in paths):
        raise RuntimeError("Use separate disposable runner directories")


def lower_hash(path, algorithm="sha256"):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, algorithm).hexdigest()


def fetch_locked(rows, sources, jars):
    by_file = {entry["file"]: entry for entry in rows.values()}

    def fetch(entry):
        name = entry["file"]
        target = jars / name
        download(sources[name], target, entry["sha256"], entry["bytes"])
        if lower_hash(target, "sha512") != entry["sha512"]:
            raise RuntimeError(f"SHA-512 mismatch: {name}")

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(fetch, by_file.values()))


def unpack_aero(bundle, mods):
    witnesses = {}
    with ZipFile(bundle) as jar:
        for key in sorted(AERO):
            suffix = f".{key}-neoforge-1.21.1-1.3.2.jar"
            member, = (name for name in jar.namelist()
                       if name.startswith("META-INF/jarjar/") and name.endswith(suffix))
            target = mods / f"{key}.jar"
            with jar.open(member) as source, target.open("xb") as output:
                shutil.copyfileobj(source, output)
            witnesses[key] = lower_hash(target)
    return witnesses


def choose_samples(ids, namespace):
    preferred = [f"{namespace}:{item}" for item in PRIORITY.get(namespace, ())]
    return [item for item in dict.fromkeys(preferred + sorted(ids)) if item in ids][:8]


def declarations(path, owned):
    blocks = set()
    items = set()
    for namespace in owned:
        horizon = path / "data" / namespace / "horizon"
        for folder, results in (("block", blocks), ("item", items)):
            base = horizon / folder
            for declaration in base.rglob("*.json"):
                key = f"{namespace}:{declaration.relative_to(base).with_suffix('').as_posix()}"
                value = json.loads(declaration.read_text(encoding="utf-8"))
                if not isinstance(value, dict) or not value.get("template"):
                    raise ValueError(f"Invalid 0704 declaration: {key}")
                results.add(key)
                if folder == "block" and value.get("item", True):
                    items.add(key)
    return blocks, items


def package_rows(work, records, source, witnesses, home):
    report = []
    mods = home / "horizon-mods"
    mods.mkdir()
    for key in sorted(source):
        record = records[key]
        directory = work / "mods" / record["key"] / "carry"
        path = directory / "horizon-mod.toml"
        if not path.is_file():
            raise RuntimeError(f"The pinned {key} mod produced no loadable 0704 content")
        manifest = tomllib.loads(path.read_text(encoding="utf-8"))
        if manifest.get("id") != key or not manifest.get("version") or manifest.get("api") != "0.2":
            raise RuntimeError(f"Unexpected Horizon manifest for the locked {key} mod")
        version = manifest["version"]
        if key in AERO:
            version_allowed = version.startswith("1.3.2")
        else:
            expected, = (mod["version"] for mod in source[key]["mods"] if mod["id"] == key)
            version_allowed = version == expected
        if not version_allowed:
            raise RuntimeError(f"Carried {key} version differs from its locked metadata: {version}")
        owned = sorted(set(manifest.get("namespaces", ())) | {key})
        blocks, items = declarations(directory, owned)
        count = sum(child.is_file() for child in directory.rglob("*")) - 1
        if count < 1:
            raise RuntimeError(f"Carried {key} only produced a manifest")
        report.append({
            "id": key, "version": version, "state": "carried", "namespaces": owned,
            "blocks": choose_samples(blocks, key), "items": choose_samples(items, key),
            "block_count": len(blocks), "item_count": len(items), "file_count": count,
            "jar_sha256": witnesses.get(key, source[key]["sha256"]),
            "public_source_file": source[key]["file"],
        })
        shutil.move(directory, mods / key)
    (home / "horizon-mods.txt").write_text(
        "".join(f"mod.{row['id']}:true\n" for row in report), encoding="utf-8",
    )
    return report


def prepare(horizon, home, evidence):
    require_runner(home, evidence)
    home.mkdir(parents=True)
    evidence.mkdir(parents=True, exist_ok=True)
    source, urls = source_rows()
    source_root = home.parent / "0704-public-inputs"
    jars = source_root / "verified"
    mods = source_root / "input" / "mods"
    jars.mkdir(parents=True)
    mods.mkdir(parents=True)
    work = home.parent / "0704-import"
    game, server = game_files(horizon)
    fetch_locked(source, urls, jars)
    witnesses = unpack_aero(jars / AERO_BUNDLE, mods)
    for entry in source.values():
        name = entry["file"]
        if name != AERO_BUNDLE and not (mods / name).exists():
            (mods / name).hardlink_to(jars / name)
    bins = horizon / "target" / "fast"
    porter = bins / "horizon-port-pack"
    resources = horizon / ".local" / "horizon-client" / "26.3"
    with (evidence / "full-0704-prepare.log").open("wb") as log:
        def run(*command):
            subprocess.run(command, cwd=horizon, stdout=log, stderr=subprocess.STDOUT,
                           timeout=1200, check=True)

        run(bins / "horizon-prepare", "--prepare", "--root", horizon,
            "--minecraft-dir", game, "--server-jar", server)
        run(bins / "horizon-prepare", "sounds", "--root", horizon, "--minecraft-dir", game)
        run(porter, "import", source_root / "input", work)
        run(porter, "inventory", work, "--offline")
        inventory = json.loads((work / "inventory.json").read_text(encoding="utf-8"))
        selected = {}
        for row in inventory:
            info = row.get("info") or {}
            identifier = info.get("mod_id")
            if identifier in source:
                if identifier in selected or not row.get("jar"):
                    raise RuntimeError(f"Duplicate or missing JAR inventory for {identifier}")
                selected[identifier] = row
        if selected.keys() != source.keys():
            raise RuntimeError(f"0704 importer did not identify {sorted(source.keys() - selected.keys())}")
        run(porter, "carry", work, "--resources", resources, *(row["key"] for row in selected.values()))
    receipt = {
        "schema": 1, "profile": "0704",
        "required": package_rows(work, selected, source, witnesses, home) + [PRIVATE],
        "public_coverage": {"installed": 71, "expected_in_ci": 70, "private_omissions": 1},
    }
    # Carried 1.21.1 recipes with load conditions or ingredient objects never
    # load in 26.3; evaluate and rewrite them, and keep one crafting sample.
    recipes = upgrade_mod_recipes.run(home / "horizon-mods", resources,
                                      pack_lock=Path(__file__).with_name("pack.lock.json"))
    if recipes["totals"].get("upgraded", 0) < 3000 or not recipes["sample"]:
        raise RuntimeError(f"Recipe upgrade fell short: {recipes['totals']}")
    (evidence / "full-0704-recipes.json").write_text(
        json.dumps(recipes, indent=2) + "\n", encoding="utf-8")
    (home / "full-0704-recipe-sample.json").write_text(
        json.dumps(recipes["sample"], indent=2) + "\n", encoding="utf-8")
    # Include only the generated declaration in the existing encrypted evidence.
    blade = home / "horizon-mods/aeronautics/data/aeronautics/horizon/block/andesite_propeller.json"
    shutil.copyfile(blade, evidence / "full-0704-andesite-propeller.json")
    data = json.dumps(receipt, indent=2) + "\n"
    (home / "full-0704-roster.json").write_text(data, encoding="utf-8")
    (evidence / "full-0704-roster.json").write_text(data, encoding="utf-8")
    print("Prepared all 70 publicly reproducible entries from the 71-entry 0704 profile")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("horizon", type=lambda value: Path(value).resolve())
    parser.add_argument("home", type=lambda value: Path(value).resolve())
    parser.add_argument("evidence", type=lambda value: Path(value).resolve())
    args = parser.parse_args()
    prepare(args.horizon, args.home, args.evidence)


if __name__ == "__main__":
    main()
