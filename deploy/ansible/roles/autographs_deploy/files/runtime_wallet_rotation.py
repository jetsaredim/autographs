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
    staging = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as handle:
            staging = Path(handle.name)
            json.dump(record, handle, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        staging.replace(path)
        sync_directory(path.parent)
    finally:
        if staging:
            staging.unlink(missing_ok=True)


def sync_directory(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def local_caddy(domain, method, path):
    result = subprocess.run([
        "curl", "--silent", "--show-error", "--max-time", "10", "--noproxy", "*",
        "--resolve", f"{domain}:443:127.0.0.1",
        "--request", method, "--write-out", "\n%{http_code}", f"https://{domain}{path}",
    ], capture_output=True, text=True, timeout=15)
    body, _, status = result.stdout.rpartition("\n")
    if result.returncode or not re.fullmatch(r"[1-5][0-9]{2}", status):
        raise RotationError("Could not prove the local Caddy publication state")
    return status, body


def publication_state(domain):
    posts = [
        local_caddy(domain, "POST", f"/admin/api/publish/{mode}")
        for mode in ("full", "incremental")
    ]
    if all(status == "503" and body == "Publishing temporarily unavailable" for status, body in posts):
        return "frozen"
    if all(status in ("401", "403") for status, _ in posts):
        status, _ = local_caddy(domain, "GET", "/admin/api/publish/status")
        if status == "401":
            return "reopened"
    raise RotationError("Local Caddy publication responses do not prove a frozen or reopened cutover")


def runtime_identity(root, expected, domain):
    mapping = {}
    for line in (root / "env/app.env").read_text().splitlines():
        key, _, value = line.partition("=")
        if key in (
            "AUTOGRAPHS_REPO_VERSION", "AUTOGRAPHS_CONTROLLER_VERSION", "AUTOGRAPHS_CONTROLLER_DIGEST",
            "AUTOGRAPHS_SOURCE_REVISION", "AUTOGRAPHS_CONTROLLER_IMAGE",
        ):
            if key in mapping:
                raise RotationError("Installed controller release mapping is ambiguous")
            mapping[key] = value
    version = mapping.get("AUTOGRAPHS_CONTROLLER_VERSION", "")
    image = mapping.get("AUTOGRAPHS_CONTROLLER_IMAGE", "")
    if (mapping.get("AUTOGRAPHS_REPO_VERSION") != expected["release"]
            or mapping.get("AUTOGRAPHS_CONTROLLER_DIGEST") != expected["digest"]
            or mapping.get("AUTOGRAPHS_SOURCE_REVISION") != expected["source"]
            or not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", version)
            or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:/-]+:" + re.escape(version), image)):
        raise RotationError("Installed controller release mapping does not match the wallet rotation")
    desired_image = subprocess.run([
        "podman", "image", "inspect", "--format", "{{.Id}}", image,
    ], capture_output=True, text=True, timeout=15)
    running_image = subprocess.run([
        "podman", "container", "inspect", "--format", "{{.Image}}", "autographs-controller",
    ], capture_output=True, text=True, timeout=15)
    image_id = desired_image.stdout.strip()
    if (desired_image.returncode or running_image.returncode
            or not re.fullmatch(r"(?:sha256:)?[0-9a-f]{64}", image_id)
            or running_image.stdout.strip() != image_id):
        raise RotationError("Running controller image does not match the installed release mapping")
    status, body = local_caddy(domain, "GET", "/admin/api/health")
    health = json.loads(body) if status == "200" else {}
    release = health.get("release", {})
    if (release.get("repoVersion") != expected["release"] or release.get("sourceRevision") != expected["source"]
            or release.get("controllerVersion") != version or release.get("controllerImage") != image
            or health.get("controllerDbProvider") != "oracle" or health.get("oracleConfigured") is not True):
        raise RotationError("Local Caddy origin does not confirm the wallet rotation controller identity")
    return {"version": version, "image": image, "image_id": image_id}


def receipt_path(root, run):
    return root / "private/wallet-rotation-completions" / f"{run}.json"


def require_completion(root, expected, current_version):
    receipt = require_record(receipt_path(root, expected["run"]), {**expected, "current_version": current_version})
    if not all(receipt.get(field) for field in ("freeze_digest", "freeze_record_digest", "runtime")):
        raise RotationError("Wallet completion receipt lacks bound cutover evidence")
    return receipt


def classify(root, directory, record_path, expected, current_version, domain):
    if receipt_path(root, expected["run"]).exists():
        receipt = require_completion(root, expected, current_version)
        if publication_state(domain) != "reopened" or runtime_identity(root, expected, domain) != receipt["runtime"]:
            raise RotationError("Wallet completion receipt does not match the reopened runtime")
        freeze_path = root / "private/publish-freeze.json"
        if freeze_path.exists():
            require_freeze(root, receipt)
            if hashlib.sha256(freeze_path.read_bytes()).hexdigest() != receipt["freeze_record_digest"]:
                raise RotationError("Reopened wallet transaction has a conflicting leftover freeze")
            freeze_path.unlink()
            sync_directory(freeze_path.parent)
        return "complete"

    record = require_record(record_path, expected)
    require_bound_freeze(root, directory, record)
    if publication_state(domain) != "frozen":
        raise RotationError("Publication reopened without a wallet completion receipt; supervise recovery")
    if record.get("oracle_proof", {}).get("current_version", current_version) != current_version:
        raise RotationError("Wallet Oracle proof refers to a different applied Vault version")
    return "frozen"


def verified_cutover(root, directory, record_path, expected, current_version, domain, required_state):
    record = require_record(record_path, expected)
    fingerprint = require_bound_freeze(root, directory, record)
    if publication_state(domain) != required_state:
        raise RotationError("Caddy publication state does not match the wallet transaction step")
    runtime = runtime_identity(root, expected, domain)
    if record.get("oracle_proof") != {"current_version": current_version, "runtime": runtime}:
        raise RotationError("Wallet completion requires matching Oracle and runtime proof")
    return fingerprint, runtime


def complete(root, directory, record_path, expected, current_version, domain):
    fingerprint, runtime = verified_cutover(
        root, directory, record_path, expected, current_version, domain, "reopened",
    )
    freeze = root / "private/publish-freeze.json"
    receipt = {
        **expected, "current_version": current_version, "freeze_digest": fingerprint,
        "freeze_record_digest": hashlib.sha256(freeze.read_bytes()).hexdigest(), "runtime": runtime,
    }
    path = receipt_path(root, expected["run"])
    path.parent.mkdir(mode=0o700, exist_ok=True)
    sync_directory(path.parent.parent)
    if path.exists() and read_json(path) != receipt:
        raise RotationError("Wallet completion receipt is already bound to a different cutover")
    write_record(path, receipt)


def finish(root, directory, record_path, expected, current_version):
    require_completion(root, expected, current_version)
    if (root / "private/publish-freeze.json").exists():
        raise RotationError("Publication must unfreeze before deleting the previous wallet")
    if not directory.exists():
        return
    if record_path.exists():
        record = read_json(record_path)
        if record.get("run") != expected["run"]:
            return
        require_record(record_path, expected)
        previous = directory / "previous"
        if previous.exists():
            shutil.rmtree(previous)
        record_path.unlink()
    if not any(directory.iterdir()):
        directory.rmdir()
    sync_directory(directory.parent)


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
    if not path.is_file():
        raise RotationError("Wallet transaction record is missing")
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


def require_bound_freeze(root, directory, record):
    if not record.get("freeze_digest") or not (directory / "previous").is_dir():
        raise RotationError("Wallet recovery is missing the bound freeze or previous wallet")
    return require_freeze(root, record)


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
    parser.add_argument("operation", choices=(
        "prepare", "bind", "verify", "ready", "complete", "classify", "finish",
        "recover-check", "restore", "verify-restored",
    ))
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--run", required=True)
    parser.add_argument("--previous-version", type=int, required=True)
    parser.add_argument("--current-version", type=int)
    parser.add_argument("--release")
    parser.add_argument("--digest")
    parser.add_argument("--source")
    parser.add_argument("--domain", required=True)
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--password-file", type=Path)
    args = parser.parse_args()
    if (not re.fullmatch(r"[1-9][0-9]*", args.run) or args.previous_version < 2
            or not re.fullmatch(r"[a-z0-9.-]+", args.domain)):
        parser.error("Invalid original run ID, previous Vault version, or public domain")
    if args.operation in ("prepare", "bind", "verify", "ready", "complete", "classify", "finish"):
        if (not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", args.release or "")
                or not re.fullmatch(r"sha256:[0-9a-f]{64}", args.digest or "")
                or not re.fullmatch(r"[0-9a-f]{40}", args.source or "")
                or args.current_version is None or args.current_version < args.previous_version):
            parser.error("Wallet rotation requires a release, digest, source, and authenticated Vault version")
        if args.operation not in ("prepare", "bind") and args.current_version <= args.previous_version:
            parser.error("Wallet rotation verification requires an applied Vault version")
    if args.operation == "prepare" and not (args.archive and args.password_file):
        parser.error("Wallet preparation requires the verified candidate files")
    directory = args.root / "private/wallet-rotation"
    record_path = directory / "state.json"
    expected = {"run": args.run, "previous_version": args.previous_version,
                "release": args.release, "digest": args.digest, "source": args.source}
    recovery = args.operation in ("recover-check", "restore", "verify-restored")
    try:
        if args.operation == "classify":
            state = classify(args.root, directory, record_path, expected, args.current_version, args.domain)
            print(f"WALLET_ROTATION_STATE={state}")
            return 0
        if args.operation == "ready":
            if receipt_path(args.root, args.run).exists():
                raise RotationError("This wallet rotation has a completion receipt and cannot reenter unfreeze")
            verified_cutover(args.root, directory, record_path, expected, args.current_version, args.domain, "frozen")
            return 0
        if args.operation == "complete":
            complete(args.root, directory, record_path, expected, args.current_version, args.domain)
            return 0
        if args.operation == "finish":
            finish(args.root, directory, record_path, expected, args.current_version)
            return 0
        if receipt_path(args.root, args.run).exists():
            raise RotationError("This wallet rotation has a completion receipt and cannot reenter cutover")
        if args.operation == "prepare":
            prepare(args.root, directory, record_path, expected, args.archive, args.password_file,
                    args.current_version)
            return 0
        record = require_record(record_path, expected)
        if args.operation == "bind":
            record["freeze_digest"] = require_freeze(args.root, record)
            record.pop("oracle_proof", None)
            write_record(record_path, record)
            return 0
        require_bound_freeze(args.root, directory, record)
        if recovery and publication_state(args.domain) != "frozen":
            raise RotationError("Wallet recovery requires the matching active Caddy freeze")
        if args.operation == "restore":
            restore_wallet(args.root, directory)
        if args.operation in ("verify", "verify-restored"):
            if probe(args.root, args.root / "wallet") != record["oracle_identity"]:
                raise RotationError("Installed wallet connects to a different Oracle database or service")
            if args.operation == "verify":
                record["oracle_proof"] = {
                    "current_version": args.current_version,
                    "runtime": runtime_identity(args.root, expected, args.domain),
                }
                write_record(record_path, record)
    except RotationError as error:
        print(error, file=sys.stderr)
        return 1
    except (AttributeError, KeyError, OSError, ValueError, subprocess.SubprocessError, zipfile.BadZipFile):
        print("Could not complete wallet rotation verification or recovery", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
