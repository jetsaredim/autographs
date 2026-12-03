#!/usr/bin/env python3
"""Maintain the VM-local wallet recovery record and verify Oracle connectivity."""

import argparse
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile


class RotationError(Exception):
    pass


def read_json(path):
    return json.loads(path.read_text())


def write_record(path, record):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as handle:
        json.dump(record, handle, sort_keys=True)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(handle.name, path)


def probe(root, wallet, password=None):
    quadlet = Path("/etc/containers/systemd/autographs-controller.container").read_text()
    images = re.findall(r"^Image=(\S+)$", quadlet, re.MULTILINE)
    if len(images) != 1:
        raise RotationError("Cannot identify the installed controller image")
    compatibility = subprocess.run([
        "podman", "image", "inspect", "--format",
        '{{ index .Labels "io.autographs.oracle-wallet-probe" }}', images[0],
    ], capture_output=True, text=True, timeout=15)
    if compatibility.returncode or compatibility.stdout.strip() != "1":
        raise RotationError("Deploy a controller release with the Oracle wallet probe before rotating")
    with tempfile.TemporaryDirectory(dir=root / "private") as temporary:
        staged = Path(temporary) / "wallet"
        shutil.copytree(wallet, staged)
        cmd = [
            "podman", "run", "--rm", "--pull=never", "--read-only", "--cap-drop=all",
            "--security-opt=no-new-privileges", "--network=autographs",
            "--env-file", str(root / "env/app.env"),
            "--env-file", str(root / "env/controller.env"),
            "--volume", f"{staged}:/opt/autographs/wallet:ro,Z",
        ]
        arguments = ["oracle-wallet-probe"]
        if password:
            cmd.extend(["--volume", f"{password}:/run/autographs-wallet-password:ro,Z"])
            arguments.extend(["--wallet-password-file", "/run/autographs-wallet-password"])
        result = subprocess.run(cmd + [images[0]] + arguments, capture_output=True, text=True, timeout=90)
    identity = result.stdout.strip()
    if result.returncode or not re.fullmatch(r"[0-9a-f]{64}", identity):
        raise RotationError("Oracle wallet probe failed; verify the candidate and the installed controller probe")
    return identity


def stage_archive(archive, wallet, destination):
    data = base64.b64decode(b"".join(archive.read_bytes().split()), validate=True)
    destination.mkdir(mode=0o700)
    with zipfile.ZipFile(io.BytesIO(data)) as bundle:
        entries = bundle.infolist()
        names = {entry.filename for entry in entries}
        if (len(entries) != len(names)
                or not {"ewallet.pem", "tnsnames.ora"} <= names
                or any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name) for name in names)
                or sum(entry.file_size for entry in entries) > 10 * 1024 * 1024):
            raise RotationError("Invalid staged wallet archive")
        for entry in entries:
            if entry.filename != "sqlnet.ora":
                (destination / entry.filename).write_bytes(bundle.read(entry))
    shutil.copyfile(wallet / "sqlnet.ora", destination / "sqlnet.ora")


def prepare(root, directory, record_path, expected, archive, password, current_version):
    wallet = root / "wallet"
    freeze_exists = (root / "private/publish-freeze.json").exists()
    existing = record_path.exists() and read_json(record_path).get("run") == expected["run"]
    if existing:
        record = require_record(record_path, expected)
    else:
        if current_version != expected["previous_version"]:
            raise RotationError("Cannot reconstruct a previous wallet after Vault advanced")
        if freeze_exists:
            raise RotationError("A prior publication freeze must be resolved before staging a wallet")
        record = {**expected, "oracle_identity": probe(root, wallet)}
    with tempfile.TemporaryDirectory(dir=root / "private") as temporary:
        candidate = Path(temporary) / "wallet"
        stage_archive(archive, wallet, candidate)
        trusted_wallet = directory / "previous" if existing else wallet
        if (candidate / "tnsnames.ora").read_bytes() != (trusted_wallet / "tnsnames.ora").read_bytes():
            raise RotationError("Candidate wallet changes the trusted Oracle network definition")
        if probe(root, candidate, password) != record["oracle_identity"]:
            raise RotationError("Candidate wallet connects to a different Oracle database or service")
    if not existing:
        directory.mkdir(mode=0o700, exist_ok=True)
        previous = directory / "previous"
        record_path.unlink(missing_ok=True)
        if previous.exists():
            # A previous attempt can stop before it atomically records the backup.
            shutil.rmtree(previous)
        copy_wallet(wallet, previous)
        write_record(record_path, record)


def require_record(path, expected):
    record = read_json(path)
    if any(value is not None and record.get(key) != value for key, value in expected.items()):
        raise RotationError("Wallet recovery record belongs to a different run, version, or cutover")
    return record


def require_freeze(root, record):
    path = root / "private/publish-freeze.json"
    freeze = read_json(path)
    if freeze.get("release_tag") != record["release"] or freeze.get("controller_digest") != record["digest"]:
        raise RotationError("Wallet recovery does not match the active cutover freeze")
    # The freeze audit may be replayed by the original run. Bind the
    # immutable committed publication state. The deployment role can refresh
    # marker evidence during its own re-audit.
    state = {key: freeze[key] for key in (
        "release_tag", "controller_digest", "current_target",
        "current_manifest_sha256", "history_digest",
    )}
    fingerprint = hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()
    if "freeze_digest" in record and record["freeze_digest"] != fingerprint:
        raise RotationError("The active cutover freeze changed since the rotation was bound")
    return fingerprint


def copy_wallet(source, destination):
    shutil.copytree(source, destination)
    for path in [source, *source.iterdir()]:
        metadata = path.stat()
        os.chown(destination / path.relative_to(source), metadata.st_uid, metadata.st_gid)


def restore_wallet(root, directory):
    from exchange_wallet_directories import exchange

    with tempfile.TemporaryDirectory(dir=root) as temporary:
        staged = Path(temporary) / "wallet"
        copy_wallet(directory / "previous", staged)
        exchange(staged, root / "wallet")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("prepare", "bind", "verify", "recover-check", "restore", "finish"))
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--run", required=True)
    parser.add_argument("--previous-version", type=int, required=True)
    parser.add_argument("--current-version", type=int)
    parser.add_argument("--release")
    parser.add_argument("--digest")
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--password-file", type=Path)
    args = parser.parse_args()
    if not re.fullmatch(r"[1-9][0-9]*", args.run) or args.previous_version < 2:
        parser.error("Invalid original run ID or previous Vault version")
    if args.operation == "prepare" and not all((
        args.release, args.digest, args.archive, args.password_file, args.current_version,
    )):
        parser.error("Wallet preparation requires the cutover identity and candidate files")
    directory = args.root / "private/wallet-rotation"
    record_path = directory / "state.json"
    expected = {"run": args.run, "previous_version": args.previous_version,
                "release": args.release, "digest": args.digest}
    try:
        if args.operation == "prepare":
            prepare(args.root, directory, record_path, expected, args.archive, args.password_file,
                    args.current_version)
            return 0
        record = require_record(record_path, expected)
        if args.operation == "finish":
            if (args.root / "private/publish-freeze.json").exists():
                raise RotationError("Publication must unfreeze before deleting the previous wallet")
            shutil.rmtree(directory)
            return 0
        fingerprint = require_freeze(args.root, record)
        if args.operation == "bind":
            if "freeze_digest" not in record:
                record["freeze_digest"] = fingerprint
                write_record(record_path, record)
            return 0
        if not record.get("freeze_digest") or not (directory / "previous").is_dir():
            raise RotationError("Wallet recovery is missing the bound freeze or previous wallet")
        if args.operation == "restore":
            restore_wallet(args.root, directory)
        if args.operation == "verify" and probe(args.root, args.root / "wallet") != record["oracle_identity"]:
            raise RotationError("Installed wallet connects to a different Oracle database or service")
    except RotationError as error:
        print(error, file=sys.stderr)
        return 1
    except (KeyError, OSError, ValueError, subprocess.SubprocessError, zipfile.BadZipFile):
        print("Could not complete wallet rotation verification or recovery", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
