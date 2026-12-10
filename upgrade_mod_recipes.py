"""Bring the carried 1.21.1 vanilla-type recipes of a Horizon mod set to 26.3.

The porter keeps a mod's recipe unchanged when it carries NeoForge load
conditions or a 1.21.1 ingredient object.  The 26.3 client reads only string
ingredients (``"id"``, ``"#tag"``, ``["id", ...]``), so such recipes never
load.  This pass evaluates each recipe's conditions against the installed
set, drops the ones that would not load in the original game, and rewrites
the rest into the 26.3 shape.  A recipe with an unknown condition or an
ingredient without a 26.3 form is left as it was.

Usage: upgrade_mod_recipes.py MODS_DIR RESOURCES_DIR [--report FILE]
MODS_DIR holds package folders and ``.hmod`` archives plus
``../horizon-mods.txt``; RESOURCES_DIR is the prepared ``26.3`` folder.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterator

ALWAYS_LOADED = {"minecraft", "neoforge", "c", "horizon"}
RENAMED_IDS = {"minecraft:chain": "minecraft:iron_chain"}
INGREDIENT_FIELDS = ("ingredient", "base", "addition", "template")
# Feature switches whose shipped defaults enable the gated recipe.
DEFAULT_ENABLED = {
    "supplementaries:flag", "suppsquared:flag", "create_dragons_plus:config_feature",
    "farmersdelight:vanilla_crates_enabled", "ars_additions:config",
}
RECIPE_PATH = re.compile(r"^data/[^/]+/recipe/.+\.json$")


@dataclass
class Package:
    name: str
    path: Path
    entries: dict[str, Callable[[], bytes]]

    def json_files(self, pattern: re.Pattern[str]) -> Iterator[tuple[str, bytes]]:
        for name, read in self.entries.items():
            if pattern.match(name):
                yield name, read()


def open_package(path: Path) -> Package:
    if path.is_dir():
        entries = {
            f.relative_to(path).as_posix(): f.read_bytes
            for f in path.rglob("*") if f.is_file()
        }
        return Package(path.name, path, entries)
    archive = zipfile.ZipFile(path)
    entries = {n: (lambda n=n: archive.read(n)) for n in archive.namelist() if not n.endswith("/")}
    return Package(path.stem, path, entries)


def packages(mods: Path) -> list[Package]:
    return [open_package(p) for p in sorted(mods.iterdir())
            if p.is_dir() or p.suffix == ".hmod"]


def loads(data: bytes) -> object | None:
    try:
        return json.loads(data)
    except (ValueError, UnicodeDecodeError):
        return None


@dataclass
class Registry:
    items: set[str] = field(default_factory=set)
    fluids: set[str] = field(default_factory=set)
    enabled_mods: set[str] = field(default_factory=set)
    item_tags: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))
    fluid_tags: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))

    def tag_members(self, kind: str, tag: str, seen: set[str] | None = None) -> set[str]:
        table, known = (self.item_tags, self.items) if kind == "item" else (self.fluid_tags, self.fluids)
        seen = seen if seen is not None else set()
        if tag in seen:
            return set()
        seen.add(tag)
        out: set[str] = set()
        for value in table.get(tag, ()):
            if value.startswith("#"):
                out |= self.tag_members(kind, value[1:], seen)
            elif value in known or kind == "fluid":
                out.add(value)
        return out


TAG_PATH = re.compile(r"^data/([^/]+)/tags/(item|fluid)s?/(.+)\.json$")
DECL_PATH = re.compile(r"^data/([^/]+)/horizon/(item|block|fluid)/(.+)\.json$")


def add_tag(registry: Registry, name: str, data: bytes) -> None:
    match = TAG_PATH.match(name)
    doc = loads(data) if match else None
    if not isinstance(doc, dict):
        return
    ns, kind, path = match.groups()
    table = registry.item_tags if kind == "item" else registry.fluid_tags
    key = f"{ns}:{path}"
    if doc.get("replace"):
        table[key] = []
    for value in doc.get("values", ()):
        ident = value.get("id") if isinstance(value, dict) else value
        if isinstance(ident, str):
            table[key].append(ident)


def build_registry(mods: list[Package], resources: Path, enabled: set[str]) -> Registry:
    registry = Registry(enabled_mods=enabled | ALWAYS_LOADED)
    registry.items |= set(json.loads((resources / "items.json").read_bytes()))
    vanilla = resources / "data"
    for kind in ("item", "fluid"):
        for root in (vanilla / "minecraft" / "tags" / kind, vanilla / "minecraft" / "tags" / f"{kind}s"):
            for f in root.rglob("*.json") if root.is_dir() else ():
                rel = f.relative_to(vanilla).as_posix()
                add_tag(registry, f"data/{rel}", f.read_bytes())
    registry.fluids |= {"minecraft:water", "minecraft:lava", "minecraft:flowing_water", "minecraft:flowing_lava"}
    for package in mods:
        for name, read in package.entries.items():
            if (match := DECL_PATH.match(name)):
                ns, kind, path = match.groups()
                ident = f"{ns}:{path}"
                if kind == "fluid":
                    registry.fluids.add(ident)
                    continue
                doc = loads(read())
                if kind == "item" or not (isinstance(doc, dict) and doc.get("item") is False):
                    registry.items.add(ident)
            elif TAG_PATH.match(name):
                add_tag(registry, name, read())
    return registry


def condition(c: object, registry: Registry) -> bool | None:
    """Whether one NeoForge load condition passes; ``None`` when unknown."""
    if not isinstance(c, dict):
        return None
    kind = c.get("type")

    def many(values: object) -> list[bool | None]:
        return [condition(v, registry) for v in values] if isinstance(values, list) else [None]

    match kind:
        case "neoforge:true":
            return True
        case "neoforge:false":
            return False
        case "neoforge:not":
            inner = condition(c.get("value"), registry)
            return None if inner is None else not inner
        case "neoforge:and":
            results = many(c.get("values"))
            return False if False in results else (None if None in results else True)
        case "neoforge:or":
            results = many(c.get("values"))
            return True if True in results else (None if None in results else False)
        case "neoforge:mod_loaded":
            return c.get("modid") in registry.enabled_mods
        case "neoforge:item_exists":
            return c.get("item") in registry.items
        case "neoforge:tag_empty":
            return not registry.tag_members("item", str(c.get("tag", "")))
        case "createaddition:has_fluid_tag":
            return bool(registry.tag_members("fluid", str(c.get("fluidTag", ""))))
        case "createfood:enabled":
            ident = str(c.get("id", ""))
            ident = ident if ":" in ident else f"createfood:{ident}"
            return ident in registry.items or ident in registry.fluids
        case "sophisticatedcore:item_enabled":
            return c.get("itemRegistryName") in registry.items
        case "copycats:feature_enabled":
            return not c.get("invert", False)
        case "l2core:bool_config":
            return bool(c.get("expected", True))
        case _ if kind in DEFAULT_ENABLED:
            return True
    return None


def ingredient(v: object) -> object | None:
    """A 1.21.1 ingredient as 26.3's string form; ``None`` when it has none."""
    if isinstance(v, str):
        return RENAMED_IDS.get(v, v)
    if isinstance(v, dict) and len(v) == 1:
        if isinstance(v.get("item"), str):
            return RENAMED_IDS.get(v["item"], v["item"])
        if isinstance(v.get("tag"), str):
            return f"#{v['tag']}"
        return None
    if isinstance(v, list) and v:
        parts = [ingredient(x) for x in v]
        if any(p is None or isinstance(p, list) for p in parts):
            return None
        if len(parts) == 1:
            return parts[0]
        return None if any(p.startswith("#") for p in parts) else parts
    return None


def upgrade(recipe: dict, registry: Registry) -> tuple[str, dict | None]:
    """``(outcome, recipe)``: outcome is upgraded, dropped, current or kept."""
    kind = recipe.get("type", "")
    if not isinstance(kind, str) or not kind.startswith("minecraft:"):
        return "kept", None
    conditions = recipe.get("neoforge:conditions", [])
    results = [condition(c, registry) for c in conditions] if isinstance(conditions, list) else [None]
    if False in results:
        return "dropped", None
    if None in results:
        return "kept", None
    out = {k: v for k, v in recipe.items() if k not in ("neoforge:conditions", "fabric:load_conditions")}
    if isinstance(out.get("key"), dict):
        key = {}
        for symbol, value in out["key"].items():
            if (new := ingredient(value)) is None:
                return "kept", None
            key[symbol] = new
        out["key"] = key
    if isinstance(out.get("ingredients"), list):
        listed = [ingredient(x) for x in out["ingredients"]]
        if None in listed:
            return "kept", None
        out["ingredients"] = listed
    for name in INGREDIENT_FIELDS:
        if name in out:
            if (new := ingredient(out[name])) is None:
                return "kept", None
            out[name] = new
    result = out.get("result")
    if isinstance(result, dict) and "item" in result and "id" not in result:
        out["result"] = {"id" if k == "item" else k: v for k, v in result.items()}
    if out == recipe:
        return "current", None
    return "upgraded", out


def choose_sample(mods: list[Package], registry: Registry, owner: str,
                  converted: bool) -> dict | None:
    """A shapeless 2x2 recipe of ``owner`` this pass made loadable, preferring
    one with a tag ingredient, with a registered concrete item per input."""
    found: list[tuple[bool, str, dict]] = []
    for package in mods:
        if package.name != owner:
            continue
        for name, data in package.json_files(RECIPE_PATH):
            recipe = loads(data)
            if isinstance(recipe, dict) and not converted:
                outcome, upgraded = upgrade(recipe, registry)
                recipe = upgraded if outcome == "upgraded" else None
            if not isinstance(recipe, dict) or recipe.get("type") != "minecraft:crafting_shapeless":
                continue
            listed = recipe.get("ingredients")
            result = (recipe.get("result") or {}).get("id")
            if not isinstance(listed, list) or not 2 <= len(listed) <= 4 or result not in registry.items:
                continue
            inputs = []
            for value in listed:
                if not isinstance(value, str):
                    break
                options = (sorted(registry.tag_members("item", value[1:]))
                           if value.startswith("#") else [value] if value in registry.items else [])
                options = [o for o in options if o not in inputs]
                if not options:
                    break
                inputs.append(options[0])
            else:
                tagged = any(v.startswith("#") for v in listed)
                found.append((not tagged, name, {"recipe": name, "result": result,
                                                 "ingredients": listed, "inputs": inputs}))
    tagged = [row for row in found if not row[0]]
    plain = [row for row in found if row[0]]
    return {"tagged": min(tagged)[2] if tagged else None,
            "plain": min(plain)[2] if plain else None} if found else None


def rewrite(package: Package, changes: dict[str, bytes | None]) -> None:
    if not changes:
        return
    if package.path.is_dir():
        for name, data in changes.items():
            target = package.path / name
            if data is None:
                target.unlink()
            else:
                target.write_bytes(data)
        return
    pending = package.path.with_suffix(".hmod.pending")
    with zipfile.ZipFile(package.path) as old, zipfile.ZipFile(pending, "w", zipfile.ZIP_DEFLATED) as new:
        for info in old.infolist():
            if info.filename in changes:
                if changes[info.filename] is not None:
                    new.writestr(info, changes[info.filename], zipfile.ZIP_DEFLATED)
            else:
                new.writestr(info, old.read(info), info.compress_type)
    os.replace(pending, package.path)


def original_mods(pack_lock: Path | None) -> set[str]:
    """Mod ids the original NeoForge pack loaded, libraries included."""
    if pack_lock is None:
        return set()
    lock = json.loads(pack_lock.read_text(encoding="utf-8"))
    return {mod["id"] for entry in lock["files"] for mod in entry.get("mods", ())}


def run(mods_dir: Path, resources: Path, dry_run: bool = False, pack_lock: Path | None = None) -> dict:
    listing = mods_dir.parent / "horizon-mods.txt"
    enabled = original_mods(pack_lock) | {line.split(":", 1)[0].removeprefix("mod.")
               for line in listing.read_text(encoding="utf-8").splitlines()
               if line.strip().endswith(":true")}
    mods = packages(mods_dir)
    registry = build_registry(mods, resources, enabled)
    report: dict[str, dict[str, int]] = {}
    sample = choose_sample(mods, registry, "createfood", converted=False)
    for package in mods:
        counts: Counter[str] = Counter()
        changes: dict[str, bytes | None] = {}
        for name, data in package.json_files(RECIPE_PATH):
            recipe = loads(data)
            if not isinstance(recipe, dict):
                counts["unreadable"] += 1
                continue
            outcome, new = upgrade(recipe, registry)
            counts[outcome] += 1
            if outcome == "dropped":
                changes[name] = None
            elif outcome == "upgraded":
                changes[name] = json.dumps(new, indent=2).encode("utf-8")
        if not dry_run:
            rewrite(package, changes)
        if counts["upgraded"] or counts["dropped"]:
            report[package.name] = dict(counts)
    totals = Counter()
    for counts in report.values():
        totals.update(counts)
    return {"schema": 1, "packages": report, "totals": dict(totals), "sample": sample}


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("mods", type=Path)
    parser.add_argument("resources", type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--pack-lock", type=Path)
    args = parser.parse_args(argv)
    result = run(args.mods, args.resources, args.dry_run, args.pack_lock)
    text = json.dumps(result, indent=2) + "\n"
    if args.report:
        args.report.write_text(text, encoding="utf-8")
    print(json.dumps(result["totals"]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
