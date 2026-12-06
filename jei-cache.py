"""Authenticated encrypted cache, input-manifest, and Rust base-cache helpers for the JEI stand.

Uses only Python 3 stdlib + system `tar`, `openssl`, and optional `zstd`/`gzip` (zero pip installs).
Encrypt-then-MAC format (`HJC1`):
  header = b"HJC1" || comp_byte (b"Z"|b"G") || nonce (16B) || uint16_be(len(purpose)) || purpose
  enc_key, mac_key = HKDF-SHA256(salt=nonce, ikm=STAND_CACHE_KEY)
  ciphertext = openssl enc -aes-256-cbc -pbkdf2 -iter 100000 -salt -pass env:_JEI_CACHE_ENC_KEY
  tag = HMAC-SHA256(mac_key, header || ciphertext)
  archive = header || ciphertext || tag

HMAC is verified in constant time BEFORE calling `openssl enc -d` or touching the destination.
Key material is never printed, logged, written to disk, or passed in argv.
"""

import argparse
import hashlib
import hmac
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import struct
import subprocess
import sys
import time


MAGIC = b"HJC1"
NONCE_BYTES = 16
TAG_BYTES = 32
CHUNK_BYTES = 1024 * 1024
SCHEMA_VERSION = 1
NEOFORGE_VERSION = "21.1.265"
ORACLE_SUFFIXES = {".java", ".json", ".toml"}
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
TEST_RESULT_RE = re.compile(r"test result:\s+(ok|FAILED)\.\s+(\d+)\s+passed;\s+(\d+)\s+failed;")

CARGO_PROFILES = {
    "fast-o1": (
        "[profile.fast]\n"
        "opt-level = 1\n"
        "codegen-units = 64\n"
        "debug = false\n"
        "debug-assertions = false\n"
        "overflow-checks = false\n"
        "incremental = false\n"
        "\n"
        '[profile.fast.package."*"]\n'
        "opt-level = 2\n"
        "\n"
        "[profile.fast.package.horizon-world]\n"
        "opt-level = 2\n"
    ),
    "fast-o3": (
        "[profile.fast]\n"
        "opt-level = 3\n"
        "codegen-units = 16\n"
        "debug = false\n"
        "debug-assertions = false\n"
        "overflow-checks = false\n"
        "incremental = false\n"
    ),
}


def sha256_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(CHUNK_BYTES), b""):
            digest.update(chunk)
    return digest.hexdigest()


def collect_tree(root, prefix, suffixes=None, skip_dirs=()):
    if not root.is_dir():
        raise SystemExit(f"jei-cache: missing required directory: {root}")
    entries = []
    skip = set(skip_dirs)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in skip and not d.startswith("."))
        base = Path(dirpath)
        for name in sorted(filenames):
            path = base / name
            if suffixes is not None and path.suffix not in suffixes:
                continue
            rel = path.relative_to(root).as_posix()
            entries.append((f"{prefix}/{rel}", path))
    return entries


def build_manifest(kind, meta, file_entries):
    files = {}
    for logical, path in sorted(file_entries, key=lambda item: item[0]):
        if not path.is_file():
            raise SystemExit(f"jei-cache: missing required input file: {path}")
        files[logical] = sha256_file(path)
    body = {"schema": SCHEMA_VERSION, "kind": kind, "meta": meta, "files": files}
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    body["digest"] = hashlib.sha256(canonical).hexdigest()
    return body


def emit_manifest(manifest, out_path):
    if out_path:
        target = Path(out_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    print(manifest["digest"][:32])


def load_cache_key():
    raw = os.environ.get("STAND_CACHE_KEY", "").strip().encode("utf-8")
    if len(raw) < 32:
        raise SystemExit("jei-cache: STAND_CACHE_KEY is missing or shorter than 32 bytes")
    return raw


def derive_subkeys(raw_key, nonce):
    prk = hmac.new(nonce, raw_key, hashlib.sha256).digest()
    enc_key = hmac.new(prk, b"horizon-jei-cache-enc-v1\x01", hashlib.sha256).hexdigest()
    mac_key = hmac.new(prk, b"horizon-jei-cache-mac-v1\x01", hashlib.sha256).digest()
    return enc_key, mac_key


def child_env_with_enc_key(enc_key):
    env = {k: v for k, v in os.environ.items() if k != "STAND_CACHE_KEY"}
    env["_JEI_CACHE_ENC_KEY"] = enc_key
    return env


def validate_purpose(purpose):
    raw = purpose.encode("utf-8")
    if not (1 <= len(raw) <= 128) or not re.fullmatch(r"[A-Za-z0-9._-]+", purpose):
        raise SystemExit(f"jei-cache: invalid purpose identifier: {purpose!r}")
    return raw


def pick_compression(requested):
    if requested == "zstd":
        if not shutil.which("zstd"):
            raise SystemExit("jei-cache: zstd requested but not found in PATH")
        return b"Z"
    if requested == "gzip":
        if not shutil.which("gzip"):
            raise SystemExit("jei-cache: gzip requested but not found in PATH")
        return b"G"
    if shutil.which("zstd"):
        return b"Z"
    if shutil.which("gzip"):
        return b"G"
    raise SystemExit("jei-cache: neither zstd nor gzip found in PATH")


def validate_relpaths(src, paths):
    checked = []
    for item in paths:
        posix = PurePosixPath(item.replace("\\", "/"))
        if posix.is_absolute() or ".." in posix.parts or not posix.parts:
            raise SystemExit(f"jei-cache: unsafe relative path: {item!r}")
        full = src / Path(*posix.parts)
        if not full.exists():
            raise SystemExit(f"jei-cache: missing pack source path: {full}")
        checked.append(posix.as_posix())
    return checked


def cmd_pack_enc(args):
    raw_key = load_cache_key()
    purpose_bytes = validate_purpose(args.purpose)
    src = Path(args.src).resolve()
    if not src.is_dir():
        raise SystemExit(f"jei-cache: pack source directory does not exist: {src}")
    relpaths = validate_relpaths(src, args.paths) if args.paths else ["."]
    comp = pick_compression(args.compress)
    nonce = os.urandom(NONCE_BYTES)
    enc_key, mac_key = derive_subkeys(raw_key, nonce)
    header = MAGIC + comp + nonce + struct.pack(">H", len(purpose_bytes)) + purpose_bytes

    out = Path(args.out).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")

    tar_cmd = ["tar", "-cf", "-", "-C", str(src), *relpaths]
    comp_cmd = ["zstd", "-T0", "-3", "-q"] if comp == b"Z" else ["gzip", "-1"]
    ssl_cmd = ["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-iter", "100000", "-salt",
               "-pass", "env:_JEI_CACHE_ENC_KEY"]

    mac = hmac.new(mac_key, header, hashlib.sha256)
    total_cipher = 0
    tar_proc = comp_proc = ssl_proc = None
    try:
        tar_proc = subprocess.Popen(tar_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        comp_proc = subprocess.Popen(comp_cmd, stdin=tar_proc.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        tar_proc.stdout.close()
        ssl_proc = subprocess.Popen(
            ssl_cmd, stdin=comp_proc.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=child_env_with_enc_key(enc_key),
        )
        comp_proc.stdout.close()

        with tmp.open("wb") as handle:
            handle.write(header)
            while True:
                chunk = ssl_proc.stdout.read(CHUNK_BYTES)
                if not chunk:
                    break
                mac.update(chunk)
                handle.write(chunk)
                total_cipher += len(chunk)
            ssl_proc.stdout.close()

            tar_err = tar_proc.stderr.read().decode("utf-8", errors="replace")
            comp_err = comp_proc.stderr.read().decode("utf-8", errors="replace")
            ssl_err = ssl_proc.stderr.read().decode("utf-8", errors="replace")
            rc_tar = tar_proc.wait()
            rc_comp = comp_proc.wait()
            rc_ssl = ssl_proc.wait()
            if rc_tar or rc_comp or rc_ssl or total_cipher < 32:
                raise SystemExit(
                    f"jei-cache: pack-enc pipeline failed (tar={rc_tar}, comp={rc_comp}, ssl={rc_ssl}, "
                    f"bytes={total_cipher})\ntar: {tar_err.strip()}\ncomp: {comp_err.strip()}\nssl: {ssl_err.strip()}"
                )
            handle.write(mac.digest())

        os.replace(tmp, out)
    except BaseException:
        for proc in (ssl_proc, comp_proc, tar_proc):
            if proc is not None and proc.poll() is None:
                proc.kill()
                proc.wait()
        tmp.unlink(missing_ok=True)
        raise

    comp_name = "zstd" if comp == b"Z" else "gzip"
    print(f"jei-cache: packed {args.purpose} ({comp_name}, {out.stat().st_size} bytes)")


def read_exact(handle, count, label):
    data = handle.read(count)
    if len(data) != count:
        raise SystemExit(f"jei-cache: truncated archive header ({label})")
    return data


def cmd_unpack_enc(args):
    raw_key = load_cache_key()
    expected_purpose = validate_purpose(args.purpose)
    archive = Path(args.infile).resolve()
    if not archive.is_file():
        raise SystemExit(f"jei-cache: encrypted archive not found: {archive}")
    size = archive.stat().st_size

    with archive.open("rb") as handle:
        fixed = read_exact(handle, 4 + 1 + NONCE_BYTES + 2, "prefix")
        magic = fixed[:4]
        comp = fixed[4:5]
        nonce = fixed[5:5 + NONCE_BYTES]
        purpose_len = struct.unpack(">H", fixed[5 + NONCE_BYTES:5 + NONCE_BYTES + 2])[0]
        if magic != MAGIC or comp not in (b"Z", b"G") or not (1 <= purpose_len <= 128):
            raise SystemExit("jei-cache: invalid encrypted archive header")
        purpose_bytes = read_exact(handle, purpose_len, "purpose")
        if purpose_bytes != expected_purpose:
            raise SystemExit(
                f"jei-cache: archive purpose mismatch (expected {args.purpose!r}, "
                f"got {purpose_bytes.decode('utf-8', errors='replace')!r})"
            )
        header = fixed + purpose_bytes
        header_len = len(header)
        cipher_len = size - header_len - TAG_BYTES
        if cipher_len < 32:
            raise SystemExit("jei-cache: archive ciphertext too short")

        enc_key, mac_key = derive_subkeys(raw_key, nonce)
        mac = hmac.new(mac_key, header, hashlib.sha256)
        remaining = cipher_len
        while remaining > 0:
            chunk = handle.read(min(CHUNK_BYTES, remaining))
            if not chunk:
                raise SystemExit("jei-cache: unexpected EOF during HMAC verification")
            mac.update(chunk)
            remaining -= len(chunk)
        stored_tag = read_exact(handle, TAG_BYTES, "tag")
        if not hmac.compare_digest(mac.digest(), stored_tag):
            raise SystemExit("jei-cache: HMAC verification failed (wrong key or tampered/corrupt archive)")

        dest = Path(args.dest).resolve()
        dest.mkdir(parents=True, exist_ok=True)
        decomp_cmd = ["zstd", "-d", "-T0", "-q"] if comp == b"Z" else ["gzip", "-d"]
        ssl_cmd = ["openssl", "enc", "-d", "-aes-256-cbc", "-pbkdf2", "-iter", "100000",
                   "-pass", "env:_JEI_CACHE_ENC_KEY"]
        tar_cmd = ["tar", "-xf", "-", "-C", str(dest)]

        handle.seek(header_len)
        ssl_proc = decomp_proc = tar_proc = None
        try:
            ssl_proc = subprocess.Popen(
                ssl_cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                env=child_env_with_enc_key(enc_key),
            )
            decomp_proc = subprocess.Popen(
                decomp_cmd, stdin=ssl_proc.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
            ssl_proc.stdout.close()
            tar_proc = subprocess.Popen(
                tar_cmd, stdin=decomp_proc.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
            decomp_proc.stdout.close()

            remaining = cipher_len
            try:
                while remaining > 0:
                    chunk = handle.read(min(CHUNK_BYTES, remaining))
                    if not chunk:
                        raise SystemExit("jei-cache: unexpected EOF during decryption")
                    ssl_proc.stdin.write(chunk)
                    remaining -= len(chunk)
            except BrokenPipeError:
                pass
            finally:
                try:
                    ssl_proc.stdin.close()
                except OSError:
                    pass

            tar_out, tar_err = tar_proc.communicate()
            decomp_err = decomp_proc.stderr.read()
            ssl_err = ssl_proc.stderr.read()
            rc_ssl = ssl_proc.wait()
            rc_decomp = decomp_proc.wait()
            rc_tar = tar_proc.returncode
            if rc_ssl or rc_decomp or rc_tar:
                raise SystemExit(
                    f"jei-cache: unpack-enc pipeline failed (ssl={rc_ssl}, decomp={rc_decomp}, tar={rc_tar})\n"
                    f"ssl: {ssl_err.decode('utf-8', errors='replace').strip()}\n"
                    f"decomp: {decomp_err.decode('utf-8', errors='replace').strip()}\n"
                    f"tar: {tar_err.decode('utf-8', errors='replace').strip()}"
                )
        except BaseException:
            for proc in (tar_proc, decomp_proc, ssl_proc):
                if proc is not None and proc.poll() is None:
                    proc.kill()
                    proc.wait()
            raise

    if args.expected_manifest:
        if not args.manifest_relpath:
            raise SystemExit("jei-cache: --expected-manifest requires --manifest-relpath")
        verify_manifest_files(Path(args.expected_manifest), dest / args.manifest_relpath)

    comp_name = "zstd" if comp == b"Z" else "gzip"
    print(f"jei-cache: unpacked {args.purpose} ({comp_name}, {size} bytes) -> {dest}")


def verify_manifest_files(expected_path, actual_path):
    if not expected_path.is_file():
        raise SystemExit(f"jei-cache: missing expected manifest: {expected_path}")
    if not actual_path.is_file():
        raise SystemExit(f"jei-cache: restored bundle missing manifest: {actual_path}")
    expected = json.loads(expected_path.read_text(encoding="utf-8"))
    actual = json.loads(actual_path.read_text(encoding="utf-8"))
    if expected == actual:
        return
    diffs = []
    for key in ("schema", "kind", "meta", "digest"):
        if expected.get(key) != actual.get(key):
            diffs.append(f"{key}: expected={expected.get(key)!r} actual={actual.get(key)!r}")
    exp_files = expected.get("files", {})
    act_files = actual.get("files", {})
    for name in sorted(set(exp_files) | set(act_files)):
        if exp_files.get(name) != act_files.get(name):
            diffs.append(f"file {name}: expected={exp_files.get(name)} actual={act_files.get(name)}")
    raise SystemExit("jei-cache: manifest verification failed:\n  " + "\n  ".join(diffs[:25]))


def cmd_verify_manifest(args):
    verify_manifest_files(Path(args.expected), Path(args.actual))
    print(f"jei-cache: verified manifest {args.actual}")


def cmd_hash_java_inputs(args):
    stand = Path(args.stand_dir).resolve()
    horizon = Path(args.horizon_dir).resolve()
    entries = [
        ("stand:pack.lock.json", stand / "pack.lock.json"),
        ("stand:modrinth.sources.json", stand / "modrinth.sources.json"),
        ("stand:stand128.py", stand / "stand128.py"),
        ("stand:jei-probe.py", stand / "jei-probe.py"),
        ("horizon:tools/neoforge_oracle.py", horizon / "tools" / "neoforge_oracle.py"),
        ("horizon:tools/vanilla_client.py", horizon / "tools" / "vanilla_client.py"),
        ("horizon:tools/lab.py", horizon / "tools" / "lab.py"),
    ]
    entries.extend(collect_tree(stand / "jei-oracle", "stand:jei-oracle", suffixes=ORACLE_SUFFIXES))
    meta = {
        "profile": args.profile,
        "java": "21",
        "neoforge": NEOFORGE_VERSION,
        "export_recipes": "1",
    }
    emit_manifest(build_manifest("java-inputs", meta, entries), args.out_manifest)


def cmd_hash_states_inputs(args):
    stand = Path(args.stand_dir).resolve()
    horizon = Path(args.horizon_dir).resolve()
    entries = [
        ("stand:pack.lock.json", stand / "pack.lock.json"),
        ("horizon:tools/neoforge_oracle.py", horizon / "tools" / "neoforge_oracle.py"),
    ]
    entries.extend(collect_tree(horizon / "mods" / "horizon" / "src" / "neoforge-oracle", "horizon:neoforge-oracle"))
    meta = {"java": "21", "neoforge": NEOFORGE_VERSION}
    emit_manifest(build_manifest("states-inputs", meta, entries), args.out_manifest)


def cmd_hash_world_inputs(args):
    stand = Path(args.stand_dir).resolve()
    entries = [("stand:pack.lock.json", stand / "pack.lock.json")]
    meta = {"seed": 1833, "neoforge": NEOFORGE_VERSION}
    emit_manifest(build_manifest("world-inputs", meta, entries), args.out_manifest)


def cmd_hash_neoforge_inputs(args):
    stand = Path(args.stand_dir).resolve()
    horizon = Path(args.horizon_dir).resolve()
    entries = [
        ("stand:pack.lock.json", stand / "pack.lock.json"),
        ("horizon:tools/neoforge_oracle.py", horizon / "tools" / "neoforge_oracle.py"),
        ("horizon:tools/vanilla_client.py", horizon / "tools" / "vanilla_client.py"),
        ("horizon:tools/lab.py", horizon / "tools" / "lab.py"),
    ]
    meta = {"java": "21", "neoforge": NEOFORGE_VERSION}
    emit_manifest(build_manifest("neoforge-inputs", meta, entries), args.out_manifest)


def cmd_hash_res_inputs(args):
    stand = Path(args.stand_dir).resolve()
    horizon = Path(args.horizon_dir).resolve()
    entries = [
        ("stand:jei-rust-resources.py", stand / "jei-rust-resources.py"),
        ("horizon:research-lock.json", horizon / "research-lock.json"),
        ("horizon:tools/lab.py", horizon / "tools" / "lab.py"),
    ]
    entries.extend(collect_tree(horizon / "crates" / "horizon-prepare", "horizon:crates/horizon-prepare",
                                skip_dirs=("target",)))
    meta = {"java": "25"}
    emit_manifest(build_manifest("res-inputs", meta, entries), args.out_manifest)


def cmd_hash_rust_base(args):
    horizon = Path(args.horizon_dir).resolve()
    profile_toml = CARGO_PROFILES.get(args.profile_mode)
    if profile_toml is None:
        raise SystemExit(f"jei-cache: unknown Rust profile mode: {args.profile_mode!r}")
    head = subprocess.check_output(["git", "-C", str(horizon), "rev-parse", "HEAD"], text=True).strip()
    entries = [
        ("horizon:Cargo.toml", horizon / "Cargo.toml"),
        ("horizon:Cargo.lock", horizon / "Cargo.lock"),
    ]
    meta = {
        "horizon_head": head,
        "rustc": args.rustc,
        "profile_mode": args.profile_mode,
        "profile_toml_sha256": hashlib.sha256(profile_toml.encode("utf-8")).hexdigest(),
        "test_debug": "0",
        "incremental": "0",
    }
    emit_manifest(build_manifest("rust-base", meta, entries), args.out_manifest)


def cmd_write_cargo_config(args):
    content = CARGO_PROFILES.get(args.mode)
    if content is None:
        raise SystemExit(f"jei-cache: unknown Rust profile mode: {args.mode!r}")
    out = Path(args.out).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(content, encoding="utf-8", newline="\n")


def cmd_normalize_mtimes(args):
    repo = Path(args.repo).resolve()
    ts = int(subprocess.check_output(["git", "-C", str(repo), "log", "-1", "--format=%ct"], text=True).strip())
    count = 0
    for dirpath, dirnames, filenames in os.walk(repo):
        dirnames[:] = [d for d in dirnames if d not in (".git", "target", ".local")]
        base = Path(dirpath)
        for name in filenames:
            path = base / name
            if not path.is_symlink():
                os.utime(path, (ts, ts))
                count += 1
    print(f"jei-cache: normalized mtimes for {count} files to {ts}")


def cmd_touch_patched(args):
    repo = Path(args.repo).resolve()
    target = Path(args.target).resolve()
    newest = 0.0
    if target.is_dir():
        for dirpath, _, filenames in os.walk(target):
            base = Path(dirpath)
            for name in filenames:
                try:
                    st = (base / name).lstat()
                except OSError:
                    continue
                if st.st_mtime > newest:
                    newest = st.st_mtime
    stamp = max(time.time(), newest + 2.0)
    raw = subprocess.check_output(["git", "-C", str(repo), "status", "--porcelain", "-uall", "-z"])
    parts = raw.split(b"\x00")
    idx = 0
    touched = 0
    while idx < len(parts):
        entry = parts[idx]
        idx += 1
        if not entry:
            continue
        status = entry[:2].decode("ascii", errors="replace")
        rel = entry[3:].decode("utf-8", errors="surrogateescape")
        if status[0] in ("R", "C") or status[1] in ("R", "C"):
            idx += 1
        path = repo / rel
        if path.is_file() and not path.is_symlink():
            os.utime(path, (stamp, stamp))
            touched += 1
    print(f"jei-cache: touched {touched} patched files to {stamp:.1f} (newest_target={newest:.1f})")


def cmd_check_cargo_tests(args):
    log = Path(args.log).resolve()
    if not log.is_file():
        raise SystemExit(f"jei-cache: unit test log missing: {log}")
    clean = ANSI_RE.sub("", log.read_text(encoding="utf-8", errors="replace"))
    matches = TEST_RESULT_RE.findall(clean)
    if not matches:
        raise SystemExit("jei-cache: no 'test result:' summary found in cargo test log")
    total_passed = 0
    total_failed = 0
    for status, passed, failed in matches:
        p, f = int(passed), int(failed)
        total_passed += p
        total_failed += f
        if status != "ok" or f != 0:
            raise SystemExit(f"jei-cache: cargo test reported failures ({status}: {p} passed, {f} failed)")
    if total_passed < args.min_passed:
        raise SystemExit(
            f"jei-cache: cargo test passed count {total_passed} < required floor {args.min_passed}"
        )
    print(f"cargo_jei_unit_tests_passed={total_passed} failed={total_failed}")


def cmd_write_sha256(args):
    base = Path(args.dir).resolve()
    files = {}
    for rel in validate_relpaths(base, args.files):
        files[rel] = sha256_file(base / rel)
    out = Path(args.out).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"schema": SCHEMA_VERSION, "files": files}, indent=2, sort_keys=True) + "\n",
                   encoding="utf-8", newline="\n")
    print(f"jei-cache: wrote sha256 manifest for {len(files)} files")


def cmd_verify_sha256(args):
    base = Path(args.dir).resolve()
    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    files = manifest.get("files", {})
    if not files:
        raise SystemExit("jei-cache: empty sha256 manifest")
    for rel, expected in sorted(files.items()):
        path = base / Path(*PurePosixPath(rel).parts)
        if not path.is_file():
            raise SystemExit(f"jei-cache: missing file in sha256 manifest: {rel}")
        actual = sha256_file(path)
        if actual != expected:
            raise SystemExit(f"jei-cache: sha256 mismatch for {rel}: expected {expected}, got {actual}")
    print(f"jei-cache: verified sha256 manifest ({len(files)} files)")


def main():
    parser = argparse.ArgumentParser(description="JEI stand encrypted cache and manifest helper")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("pack-enc")
    p.add_argument("--purpose", required=True)
    p.add_argument("--src", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--paths", nargs="*", default=[])
    p.add_argument("--compress", choices=("auto", "zstd", "gzip"), default="auto")
    p.set_defaults(func=cmd_pack_enc)

    p = sub.add_parser("unpack-enc")
    p.add_argument("--purpose", required=True)
    p.add_argument("--in", dest="infile", required=True)
    p.add_argument("--dest", required=True)
    p.add_argument("--expected-manifest", default="")
    p.add_argument("--manifest-relpath", default="")
    p.set_defaults(func=cmd_unpack_enc)

    p = sub.add_parser("verify-manifest")
    p.add_argument("--expected", required=True)
    p.add_argument("--actual", required=True)
    p.set_defaults(func=cmd_verify_manifest)

    p = sub.add_parser("hash-java-inputs")
    p.add_argument("--stand-dir", required=True)
    p.add_argument("--horizon-dir", required=True)
    p.add_argument("--profile", required=True)
    p.add_argument("--out-manifest", default="")
    p.set_defaults(func=cmd_hash_java_inputs)

    p = sub.add_parser("hash-states-inputs")
    p.add_argument("--stand-dir", required=True)
    p.add_argument("--horizon-dir", required=True)
    p.add_argument("--out-manifest", default="")
    p.set_defaults(func=cmd_hash_states_inputs)

    p = sub.add_parser("hash-world-inputs")
    p.add_argument("--stand-dir", required=True)
    p.add_argument("--out-manifest", default="")
    p.set_defaults(func=cmd_hash_world_inputs)

    p = sub.add_parser("hash-neoforge-inputs")
    p.add_argument("--stand-dir", required=True)
    p.add_argument("--horizon-dir", required=True)
    p.add_argument("--out-manifest", default="")
    p.set_defaults(func=cmd_hash_neoforge_inputs)

    p = sub.add_parser("hash-res-inputs")
    p.add_argument("--stand-dir", required=True)
    p.add_argument("--horizon-dir", required=True)
    p.add_argument("--out-manifest", default="")
    p.set_defaults(func=cmd_hash_res_inputs)

    p = sub.add_parser("hash-rust-base")
    p.add_argument("--horizon-dir", required=True)
    p.add_argument("--rustc", required=True)
    p.add_argument("--profile-mode", choices=tuple(CARGO_PROFILES), default="fast-o1")
    p.add_argument("--out-manifest", default="")
    p.set_defaults(func=cmd_hash_rust_base)

    p = sub.add_parser("write-cargo-config")
    p.add_argument("--mode", choices=tuple(CARGO_PROFILES), default="fast-o1")
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_write_cargo_config)

    p = sub.add_parser("normalize-mtimes")
    p.add_argument("--repo", required=True)
    p.set_defaults(func=cmd_normalize_mtimes)

    p = sub.add_parser("touch-patched")
    p.add_argument("--repo", required=True)
    p.add_argument("--target", required=True)
    p.set_defaults(func=cmd_touch_patched)

    p = sub.add_parser("check-cargo-tests")
    p.add_argument("--log", required=True)
    p.add_argument("--min-passed", type=int, default=50)
    p.set_defaults(func=cmd_check_cargo_tests)

    p = sub.add_parser("write-sha256")
    p.add_argument("--dir", required=True)
    p.add_argument("--files", nargs="+", required=True)
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_write_sha256)

    p = sub.add_parser("verify-sha256")
    p.add_argument("--dir", required=True)
    p.add_argument("--manifest", required=True)
    p.set_defaults(func=cmd_verify_sha256)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
