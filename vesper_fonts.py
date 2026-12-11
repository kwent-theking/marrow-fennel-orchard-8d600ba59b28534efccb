#!/usr/bin/env python3
"""Fetches Ysabeau and Ysabeau Office (SIL OFL 1.1) from google/fonts at a pinned commit, checks each
file against its git blob id, and bakes the static instances the launcher embeds.

GPUI picks a font file by family and weight, so each weight becomes its own static file named as a
plain family (as the launcher's Bricolage cuts are). Ysabeau: Medium, SemiBold, Bold (headings, the
wordmark, Play). Ysabeau Office: Regular, Medium, SemiBold (the UI).

    python -I vesper_fonts.py <launcher/assets/fonts>
"""

import hashlib
import io
import sys
import urllib.parse
import urllib.request
from pathlib import Path

from fontTools.ttLib import TTFont
from fontTools.varLib.instancer import instantiateVariableFont

COMMIT = "97b86ff6f36da243cc5de16185f9e82eebec2970"
YSABEAU = "ofl/ysabeau/Ysabeau[wght].ttf"
OFFICE = "ofl/ysabeauoffice/YsabeauOffice[wght].ttf"
LICENSE = "ofl/ysabeau/OFL.txt"
BLOBS = {
    YSABEAU: "bfa7081be20daf2e9fd6c220c10cb79e091d3efa",
    OFFICE: "cdde1455114758bd51aa1e63f95b53a6aaa7c11d",
    LICENSE: "b0530d60f24044f2ab7a9bbe9bd837bb2b0e7a45",
}
CUTS = [
    (YSABEAU, "Ysabeau", "Medium", 500),
    (YSABEAU, "Ysabeau", "SemiBold", 600),
    (YSABEAU, "Ysabeau", "Bold", 700),
    (OFFICE, "Ysabeau Office", "Regular", 400),
    (OFFICE, "Ysabeau Office", "Medium", 500),
    (OFFICE, "Ysabeau Office", "SemiBold", 600),
]


def fetch(path: str) -> bytes:
    url = f"https://raw.githubusercontent.com/google/fonts/{COMMIT}/{urllib.parse.quote(path)}"
    with urllib.request.urlopen(url, timeout=60) as response:
        data = response.read()
    blob = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
    if blob != BLOBS[path]:
        raise SystemExit(f"{path}: git blob {blob}, expected {BLOBS[path]}")
    return data


def rename(font: TTFont, family: str, style: str) -> None:
    """Names the instance as a plain static family: GPUI matches the family (1, 16) and weight."""
    full = f"{family} {style}"
    ps = f"{family.replace(' ', '')}-{style}"
    names = font["name"]
    names.names = [n for n in names.names if n.nameID not in (16, 17, 21, 22, 25)]
    for nid, value in [(1, family), (2, style), (3, ps), (4, full), (6, ps), (16, family), (17, style)]:
        names.setName(value, nid, 3, 1, 0x409)
        names.removeNames(nameID=nid, platformID=1)
    for table in ("STAT", "fvar", "avar", "HVAR", "MVAR", "gvar"):
        if table in font:
            del font[table]


def bake(data: bytes, family: str, style: str, weight: int) -> TTFont:
    font = instantiateVariableFont(TTFont(io.BytesIO(data)), {"wght": weight})
    rename(font, family, style)
    os2 = font["OS/2"]
    os2.usWeightClass = weight
    # fsSelection: bit 0 italic, 5 bold, 6 regular. macStyle bit 0 bold.
    os2.fsSelection &= ~((1 << 0) | (1 << 5) | (1 << 6))
    if weight == 700:
        os2.fsSelection |= 1 << 5
    elif weight == 400:
        os2.fsSelection |= 1 << 6
    font["head"].macStyle = 1 if weight == 700 else 0
    return font


def main() -> None:
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    sources = {path: fetch(path) for path in BLOBS}
    (out / "OFL-Ysabeau.txt").write_bytes(sources[LICENSE])
    for path, family, style, weight in CUTS:
        name = f"{family.replace(' ', '')}-{style}.ttf"
        bake(sources[path], family, style, weight).save(out / name)
        check = TTFont(out / name)
        assert check["OS/2"].usWeightClass == weight, name
        assert check["name"].getDebugName(1) == family, name
        assert ord("Ж") in check.getBestCmap(), f"{name} lacks Cyrillic"
        print(f"{name}: {(out / name).stat().st_size} bytes")


if __name__ == "__main__":
    main()
