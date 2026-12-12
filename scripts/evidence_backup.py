#!/usr/bin/env python3
"""Create and verify versioned, authenticated local backups outside the checkout."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
import zlib
from datetime import datetime, timezone
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

ROOT = Path(__file__).resolve().parents[1]
STORE = Path.home() / "Library/Application Support/IllinoisPropertyScanner/Backups"
KEY = Path.home() / ".config/illinois-property-scanner/evidence.key"
PRIVATE = ("audit", "history", "preview", "raw", "public_records")
STAMP = re.compile(r"\d{8}T\d{12}Z")


def _private_directory(path):
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError(f"Expected a private, owner-only directory at {path}")


def _atomic_create(path, data):
    """A new name may never overwrite an older snapshot, key or object."""
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    try:
        os.link(tmp, path)
    finally:
        tmp.unlink()


def _cipher(store, key, *, create=False):
    if create:
        _private_directory(store)
        _private_directory(key.parent)
        if not key.exists():
            if any(store.iterdir()):
                raise RuntimeError("Missing backup key for populated store. Recover the original key.")
            _atomic_create(key, AESGCM.generate_key(bit_length=256))
    info = key.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o077):
        raise PermissionError("Unsafe key permissions")
    return AESGCM(key.read_bytes())


def _seal(cipher, name, data):
    nonce = os.urandom(12)
    return nonce + cipher.encrypt(nonce, zlib.compress(data, 3), name.encode())


def _open(cipher, path):
    if path.is_symlink():
        raise ValueError("Invalid backup object")
    raw = path.read_bytes()
    return zlib.decompress(cipher.decrypt(raw[:12], raw[12:], path.name.encode()))


def _sources(root, include_git_inputs):
    for folder in PRIVATE:
        directory = root / "data" / folder
        if directory.is_symlink():
            raise ValueError("Refusing redirected evidence path")
        for path in sorted(directory.glob("*")):
            if path.is_symlink():
                raise ValueError("Refusing symlink in evidence")
            if not path.is_file() or path.name.startswith("."):
                continue
            if folder == "public_records" and path.suffix.lower() != ".csv":
                continue
            yield path.relative_to(root).as_posix(), path.read_bytes()
    if include_git_inputs:
        def git(*args):
            return subprocess.check_output(["git", *args], cwd=root, timeout=60)
        rev = git("log", "--reverse", "--format=%H", "--", "data/raw").decode().splitlines()[0]
        for name in git("ls-tree", "-r", "--name-only", rev, "data/raw").decode().splitlines():
            if re.fullmatch(r"data/raw/[\w.-]+\.json", name):
                yield f"archived-inputs/{Path(name).name}", git("show", f"{rev}:{name}")


def backup(root=ROOT, store=STORE, key=KEY, *, include_git_inputs=False):
    cipher = _cipher(store, key, create=True)
    objects = store / "objects"
    _private_directory(objects)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    manifest = {}
    for name, raw in _sources(root, include_git_inputs):
        digest = hashlib.sha256(raw).hexdigest()
        path = objects / (digest + ".aesgcm")
        if not path.exists():
            _atomic_create(path, _seal(cipher, path.name, raw))
        if _open(cipher, path) != raw:
            raise ValueError("Backup readback mismatch")
        manifest[name] = digest
    if not manifest:
        raise ValueError("Refusing an empty backup")
    path = store / (stamp + ".aesgcm")
    _atomic_create(path, _seal(cipher, path.name, json.dumps(manifest, sort_keys=True).encode()))
    if json.loads(_open(cipher, path)) != manifest:
        raise ValueError("Backup inventory failed verification")
    print(f"Verified local encrypted backup {stamp} with {len(manifest)} files", flush=True)
    return stamp


def verify(stamp, store=STORE, key=KEY, *, restore_to=None):
    """Verify every object and optionally extract only into a new, private folder."""
    if stamp == "latest":
        stamp = max(p.stem for p in store.glob("*.aesgcm") if STAMP.fullmatch(p.stem))
    if not STAMP.fullmatch(stamp):
        raise ValueError("Expected a backup timestamp")
    cipher = _cipher(store, key)
    manifest = json.loads(_open(cipher, store / (stamp + ".aesgcm")))
    if restore_to is not None:
        restore_to.mkdir(mode=0o700, exist_ok=False)
    for name, digest in manifest.items():
        if (Path(name).is_absolute() or ".." in Path(name).parts
                or not re.fullmatch(r"[0-9a-f]{64}", digest)):
            raise ValueError("Invalid backup manifest")
        raw = _open(cipher, store / "objects" / (digest + ".aesgcm"))
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("Backup checksum failed")
        if restore_to is not None:
            path = restore_to / name
            path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            _atomic_create(path, raw)
    print(f"Verified {len(manifest)} files in {stamp}")
    return len(manifest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--include-git-inputs", action="store_true")
    parser.add_argument("--verify", metavar="STAMP_OR_LATEST")
    parser.add_argument("--restore-to", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    if args.verify:
        verify(args.verify, restore_to=args.restore_to)
    elif args.restore_to:
        parser.error("--restore-to requires --verify")
    else:
        backup(include_git_inputs=args.include_git_inputs)
