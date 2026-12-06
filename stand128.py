"""Provision the exact pack and probe a disposable, loopback-only NeoForge server."""

import argparse
import base64
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parent
MAVEN = "https://maven.neoforged.net/releases/net/neoforged/neoforge"
INSTALLER_HASH = "a547ccc30a80a675d1c61d04b55d10c45c39a86971e09731482c50a24399d1a2"
PORT = 25565
SECRET_FILES = {
    "loginbypass-1.0.9.jar": "LOGINBYPASS_JAR_B64",
    "modsync_sender-1.0.0.jar": "MODSYNC_SENDER_JAR_B64",
}
TWILIGHT = {
    "twilightforest-1.21.1-4.8.3345-universal.jar":
        "https://edge.forgecdn.net/files/7797/302/twilightforest-1.21.1-4.8.3345-universal.jar",
}
DOWNLOAD_HOSTS = {"cdn.modrinth.com", "edge.forgecdn.net", "mediafilez.forgecdn.net", "maven.neoforged.net"}
CHUNK_PACKET = "play/level_chunk_with_light"


def read_inputs():
    lock = json.loads((ROOT / "pack.lock.json").read_text(encoding="utf-8"))
    public_sources = json.loads((ROOT / "modrinth.sources.json").read_text(encoding="utf-8"))
    if (lock["schema"], lock["minecraft"], lock["neoforge"]) != (1, "1.21.1", "21.1.265"):
        raise SystemExit("Unexpected stand version")
    files = lock["files"]
    names = {item["file"] for item in files}
    sources = set(public_sources) | set(TWILIGHT) | set(SECRET_FILES)
    if len(files) != 128 or len({name.casefold() for name in names}) != 128 or names != sources:
        raise SystemExit("The lock and source maps must cover the same 128 distinct JARs")
    for item in files:
        name = item["file"]
        if not re.fullmatch(r"[^/\\\x00-\x1f]+\.jar", name) or item["bytes"] < 1:
            raise SystemExit(f"Invalid JAR entry: {name}")
        if not re.fullmatch(r"[a-f0-9]{64}", item["sha256"]):
            raise SystemExit(f"Invalid SHA-256: {name}")
        if not item["mods"] or any(not mod["version"] or "${" in mod["version"] for mod in item["mods"]):
            raise SystemExit(f"Missing declared mod version: {name}")
    return lock, public_sources


def verified_write(path, stream, expected_hash, expected_size=None):
    temporary = path.with_suffix(".part")
    sha256 = hashlib.sha256()
    size = 0
    try:
        with temporary.open("wb") as target:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                size += len(chunk)
                if expected_size is not None and size > expected_size:
                    raise ValueError(f"Size mismatch: {path.name}")
                sha256.update(chunk)
                target.write(chunk)
        if (expected_size is not None and size != expected_size) or sha256.hexdigest() != expected_hash:
            raise ValueError(f"SHA-256 or size mismatch: {path.name}")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def download(url, path, expected_hash, expected_size=None):
    for attempt in range(3):
        try:
            with urlopen(Request(url, headers={"User-Agent": "stand-ci/1.0"}), timeout=45) as response:
                destination = urlsplit(response.url)
                if destination.scheme != "https" or destination.hostname not in DOWNLOAD_HOSTS:
                    raise ValueError(f"Unexpected source host: {path.name}")
                verified_write(path, response, expected_hash, expected_size)
            return
        except OSError:
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)


def provision(home):
    from io import BytesIO

    lock, public_sources = read_inputs()
    mods = home / "mods"
    mods.mkdir(parents=True)
    for item in lock["files"]:
        name = item["file"]
        path = mods / name
        if name in SECRET_FILES:
            secret = os.environ.get(SECRET_FILES[name], "").strip()
            if not secret:
                raise SystemExit(f"Missing stand secret: {SECRET_FILES[name]}")
            try:
                value = base64.b64decode(secret, validate=True)
            except ValueError:
                raise SystemExit(f"Invalid Base64 in {SECRET_FILES[name]}") from None
            verified_write(path, BytesIO(value), item["sha256"], item["bytes"])
        else:
            url = TWILIGHT[name] if name in TWILIGHT else public_sources[name]["url"]
            if urlsplit(url).scheme != "https" or urlsplit(url).hostname not in DOWNLOAD_HOSTS:
                raise SystemExit(f"Invalid source for {name}")
            download(url, path, item["sha256"], item["bytes"])
    print(f"Verified {len(lock['files'])}/128 JARs by size and SHA-256", flush=True)
    version = lock["neoforge"]
    installer = home / "installer.jar"
    download(f"{MAVEN}/{version}/neoforge-{version}-installer.jar", installer, INSTALLER_HASH)


def configure_server(home, port=PORT):
    (home / "eula.txt").write_text("eula=true\n", encoding="utf-8")
    (home / "server.properties").write_text(
        f"server-ip=127.0.0.1\nserver-port={port}\nonline-mode=false\n"
        "enable-query=false\nenable-rcon=false\nenforce-secure-profile=false\n"
        "max-players=2\nview-distance=4\nsimulation-distance=4\nlevel-seed=1833\nmax-tick-time=-1\n",
        encoding="utf-8",
    )


def server_args(home):
    lock, _ = read_inputs()
    return '@' + str(home / 'libraries' / 'net' / 'neoforged' / 'neoforge' / lock['neoforge'] / 'unix_args.txt')


@contextmanager
def running_server(home, evidence, *, heap='4G'):
    configure_server(home)
    server_log = evidence / "server.log"
    with server_log.open("wb") as output:
        server = subprocess.Popen(["java", f"-Xmx{heap}", server_args(home), "nogui"], cwd=home,
                                  stdin=subprocess.PIPE, stdout=output, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 900
            with server_log.open(encoding="utf-8", errors="replace") as log:
                while time.monotonic() < deadline:
                    if server.poll() is not None:
                        raise SystemExit("NeoForge stopped before startup completed")
                    if any('Done (' in line and 'For help, type "help"' in line for line in log):
                        break
                    time.sleep(2)
                else:
                    raise SystemExit("NeoForge startup timeout")
            print("NeoForge started on loopback", flush=True)
            yield server
        finally:
            if server.poll() is None:
                try:
                    server.stdin.write(b"stop\n")
                    server.stdin.flush()
                    server.wait(timeout=60)
                except (BrokenPipeError, subprocess.TimeoutExpired):
                    server.kill()
                    server.wait()


def run(home, probe, evidence):
    with running_server(home, evidence):
        time.sleep(30)
        with (evidence / "probe.jsonl").open("w", encoding="utf-8") as output, \
                (evidence / "probe.log").open("w", encoding="utf-8") as errors:
            result = subprocess.run([str(probe), f"127.0.0.1:{PORT}", "HorizonQA", "--seconds", "45"],
                                    stdout=output, stderr=errors, timeout=165)
        if result.returncode:
            raise SystemExit(f"Horizon probe exited {result.returncode}")
        with (evidence / "probe.jsonl").open(encoding="utf-8") as rows:
            for line in rows:
                sample = json.loads(line)
                if "joined" in sample:
                    summary = sample
                    break
            else:
                raise SystemExit("No Horizon probe summary")
        chunks = summary["packets"].get(CHUNK_PACKET, 0)
        rejected = summary["decode_errors"].get(CHUNK_PACKET, {}).get("count", 0)
        if not summary["joined"] or summary["kicked"] or chunks <= rejected:
            raise SystemExit("Horizon did not join and decode any terrain")
        print(f"Horizon joined and decoded {chunks - rejected}/{chunks} terrain packets", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_subparsers(dest="action", required=True)
    action.add_parser("validate")
    action.add_parser("provision").add_argument("home", type=Path)
    run_args = action.add_parser("run")
    run_args.add_argument("home", type=Path)
    run_args.add_argument("probe", type=Path)
    run_args.add_argument("evidence", type=Path)
    args = parser.parse_args()
    if args.action == "validate":
        read_inputs()
        print("Validated the lock and 128 file sources")
    elif args.action == "provision":
        provision(args.home)
    else:
        run(args.home.resolve(), args.probe.resolve(), args.evidence.resolve())


if __name__ == "__main__":
    main()
