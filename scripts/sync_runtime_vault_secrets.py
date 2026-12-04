#!/usr/bin/env python3
"""Verify, initialize, rotate, or recover runtime Vault values."""

import argparse
import base64
import binascii
import hashlib
import hmac
import io
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
import zipfile

from datetime import datetime
from pathlib import Path


MANUAL_SECRETS = (
    ("admin_password_hash", "AUTOGRAPHS_ADMIN_PASSWORD_HASH", b"AUTOGRAPHS_UNCONFIGURED_ADMIN_PASSWORD_HASH"),
    ("oracle_db_wallet_password", "ORACLE_DB_WALLET_PASSWORD", b"AUTOGRAPHS_UNCONFIGURED_ORACLE_DB_WALLET_PASSWORD"),
)
WALLET_CREDENTIAL, _, WALLET_PLACEHOLDER = MANUAL_SECRETS[1]


class SyncError(Exception):
    pass


def command(argv):
    result = subprocess.run(argv, capture_output=True, check=False)
    if result.returncode != 0:
        raise SyncError("Required Terraform or OCI command failed; no secret content was logged")
    return result.stdout


def secret_ids():
    try:
        outputs = json.loads(command(["terraform", "output", "-json"]))
        ids = outputs["runtime_secret_ids"]["value"]
        manual_ids = {name: ids[name] for name, _, _ in MANUAL_SECRETS}
    except KeyError as error:
        raise SyncError("Runtime Vault bootstrap incomplete: Terraform state is missing manual Vault secret IDs") from error
    except (ValueError, TypeError) as error:
        raise SyncError("Terraform returned invalid runtime secret outputs") from error
    if not all(isinstance(value, str) and value.strip() for value in manual_ids.values()):
        raise SyncError("Runtime Vault bootstrap incomplete: Terraform state is missing manual Vault secret IDs")
    return manual_ids


def secret_bundle(oci_bin, config_file, secret_id, selector):
    try:
        data = json.loads(command([
            oci_bin, "secrets", "secret-bundle", "get",
            "--config-file", config_file,
            "--secret-id", secret_id, *selector,
        ]))["data"]
        content = base64.b64decode(data["secret-bundle-content"]["content"], validate=True)
        version = int(data["version-number"])
        return content, version, data.get("version-name")
    except (ValueError, KeyError, TypeError) as error:
        raise SyncError("OCI returned an invalid secret bundle") from error


def current_bundle(oci_bin, config_file, secret_id, *, include_name=False):
    bundle = secret_bundle(oci_bin, config_file, secret_id, ["--stage", "CURRENT"])
    return bundle if include_name else bundle[:2]


def source_value(github_env, placeholder):
    value = os.environ.get(github_env, "").encode("utf-8")
    if not value:
        raise SyncError(f"{github_env} is missing or empty")
    if value == placeholder:
        raise SyncError(f"{github_env} still contains the invalid bootstrap placeholder")
    return value


def current_etag(oci_bin, config_file, secret_id, expected_version):
    try:
        result = json.loads(command([
            oci_bin, "vault", "secret", "get", "--config-file", config_file, "--secret-id", secret_id,
        ]))
        version = int(result["data"]["current-version-number"])
        etag = result["etag"]
        if not isinstance(etag, str) or not etag:
            raise ValueError
    except (KeyError, TypeError, ValueError) as error:
        raise SyncError("Vault did not return current version and concurrency metadata") from error
    if version != expected_version:
        raise SyncError("The Vault version changed before the update")
    return etag


def update_current(oci_bin, config_file, secret_id, name, value, previous_version, operation, *,
                   etag=None, version_name=None):
    version_name = version_name or write_version_name(operation, name)
    arguments = [
        oci_bin, "vault", "secret", "update-base64",
        "--config-file", config_file,
        "--secret-id", secret_id,
        "--secret-content-name", version_name,
        "--secret-content-stage", "CURRENT",
        "--wait-for-state", "ACTIVE",
        "--force",
    ]
    if etag is not None:
        arguments.extend(("--if-match", etag, "--max-wait-seconds", "180"))
    with tempfile.TemporaryDirectory() as directory:
        payload = Path(directory) / "secret-content.json"
        payload.write_text(json.dumps({
            "secretContentContent": base64.b64encode(value).decode("ascii"),
        }), encoding="utf-8")
        command([*arguments, "--from-json", payload.as_uri()])
    for attempt in range(6):
        actual, version, actual_name = current_bundle(oci_bin, config_file, secret_id, include_name=True)
        if version > previous_version and actual_name == version_name and hmac.compare_digest(actual, value):
            return version
        if attempt < 5:
            time.sleep(5)
    raise SyncError(f"{name} update did not become CURRENT")


def sync(mode, oci_bin, config_file):
    ids = secret_ids()
    checked = []
    for name, github_env, placeholder in MANUAL_SECRETS:
        github_value = source_value(github_env, placeholder)
        vault_value, version = current_bundle(oci_bin, config_file, ids[name])
        if hmac.compare_digest(vault_value, github_value):
            print(f"{name}: match")
        elif mode == "bootstrap" and version == 1 and vault_value == placeholder:
            checked.append((name, github_value, version))
        else:
            raise SyncError(f"{name} differs from GitHub and is not an untouched bootstrap placeholder")

    for name, github_value, version in checked:
        update_current(oci_bin, config_file, ids[name], name, github_value, version, "bootstrap")
        print(f"{name}: populated from GitHub and verified")


def wallet_archive():
    try:
        data = base64.b64decode(
            "".join(os.environ.get("ORACLE_DB_WALLET_ZIP_BASE64", "").split()), validate=True,
        )
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            names = {entry.filename for entry in entries}
            required = {"ewallet.pem", "ewallet.p12", "cwallet.sso", "tnsnames.ora"}
            if not required <= names or len(entries) != len(names):
                raise ValueError
            if any(
                not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", entry.filename)
                or entry.is_dir()
                or stat.S_ISLNK(entry.external_attr >> 16)
                or entry.filename in {"wallet.zip", "wallet.zip.b64"}
                or (entry.filename in required and entry.file_size == 0)
                for entry in entries
            ):
                raise ValueError
            if sum(entry.file_size for entry in entries) > 10 * 1024 * 1024 or archive.testzip():
                raise ValueError
            with tempfile.TemporaryDirectory() as directory:
                pem_path = Path(directory) / "ewallet.pem"
                # The Oracle driver reads the first encrypted PKCS#8 block from this UTF-8 file.
                pem = archive.read("ewallet.pem").decode("utf-8")
                key = re.search(
                    r"-----BEGIN ENCRYPTED PRIVATE KEY-----.*?-----END ENCRYPTED PRIVATE KEY-----",
                    pem, re.DOTALL,
                )
                if key is None:
                    raise ValueError
                pem_path.write_text(key.group() + "\n", encoding="utf-8")
                command([
                    "openssl", "pkcs8", "-in", str(pem_path), "-out", os.devnull,
                    "-passin", "env:ORACLE_DB_WALLET_PASSWORD",
                ])
    except (binascii.Error, OSError, RuntimeError, ValueError, zipfile.BadZipFile, SyncError) as error:
        raise SyncError("Wallet ZIP validation failed. Check the archive and its wallet password.") from error
    return data


def write_version_name(operation, name, *, run_id=None):
    run_id = run_id or os.environ.get("GITHUB_RUN_ID", "manual")
    return f"github-{operation}-{run_id}-{name}"


def recover_wallet(oci_bin, config_file, run_id, previous_version, *, expected_current_version=None, write=True):
    if not re.fullmatch(r"[1-9][0-9]{0,19}", run_id) or previous_version < 2:
        raise SyncError("Wallet recovery requires the recorded run ID and initialized prior Vault version")
    if expected_current_version is not None and expected_current_version <= previous_version:
        raise SyncError("Recorded wallet rotation version must be newer than the prior Vault version")

    secret_id = secret_ids()[WALLET_CREDENTIAL]
    current, version, version_name = current_bundle(oci_bin, config_file, secret_id, include_name=True)
    rotation_name = write_version_name("rotation", WALLET_CREDENTIAL, run_id=run_id)
    restore_name = f"github-wallet-recovery-{run_id}-v{previous_version}"
    if (version <= previous_version
            or version_name not in (rotation_name, restore_name)
            or (expected_current_version is not None and (
                (version_name == rotation_name and version != expected_current_version)
                or (version_name == restore_name and version <= expected_current_version)
            ))):
        raise SyncError("CURRENT wallet password is not owned by the recorded rotation or its recovery")

    previous, fetched_version, _ = secret_bundle(
        oci_bin, config_file, secret_id, ["--version-number", str(previous_version)],
    )
    if fetched_version != previous_version or not previous or previous == WALLET_PLACEHOLDER:
        raise SyncError("The recorded prior wallet password version is invalid")
    if version_name == restore_name:
        if not hmac.compare_digest(current, previous):
            raise SyncError("The recovered wallet password does not match the recorded prior version")
        return version
    if not write:
        return version
    etag = current_etag(oci_bin, config_file, secret_id, version)
    return update_current(
        oci_bin, config_file, secret_id, WALLET_CREDENTIAL, previous, version, "wallet-recovery",
        etag=etag, version_name=restore_name,
    )


def rotation_inputs(oci_bin, config_file):
    ids = secret_ids()
    current = {}
    for name, _, placeholder in MANUAL_SECRETS:
        actual, version, version_name = current_bundle(
            oci_bin, config_file, ids[name], include_name=True,
        )
        if version < 2 or actual == placeholder:
            raise SyncError(f"Runtime Vault bootstrap incomplete: initialize the {name} CURRENT bundle")
        current[name] = (actual, version, version_name)
    return {
        name: (ids[name], source_value(github_env, placeholder), *current[name])
        for name, github_env, placeholder in MANUAL_SECRETS
    }


def validate_admin_hash(validator, candidate):
    if validator is None:
        raise SyncError("PR CI did not configure the admin hash validator")
    try:
        result = subprocess.run([validator], input=candidate, capture_output=True, env={}, check=False)
    except OSError as error:
        raise SyncError("The PR CI admin hash validator could not start") from error
    if result.returncode != 0:
        raise SyncError("The admin hash must be a valid Argon2id v19 hash within supported cost limits")


def validated_archive(name):
    if name == "admin_password_hash":
        return b""
    return wallet_archive()


def rotation_signature(record, secret_id, candidate, archive):
    key = os.environ.get("RUNTIME_SECRET_ROTATION_AUTH_KEY", "").encode("utf-8")
    if len(key) < 32:
        raise SyncError("Configure a random RUNTIME_SECRET_ROTATION_AUTH_KEY of at least 32 bytes")
    payload = json.dumps(
        [record, secret_id, base64.b64encode(candidate).decode("ascii"), hashlib.sha256(archive).hexdigest()],
        sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    return hmac.digest(key, payload, "sha256").hex()


def preflight_rotation(
    repository, pull_request, head, label_event, oci_bin, config_file, *,
    label_present=False, admin_hash_validator=None,
):
    inputs = rotation_inputs(oci_bin, config_file)
    drift = [name for name, (_, candidate, current, _, _) in inputs.items()
             if not hmac.compare_digest(candidate, current)]
    if not drift:
        if label_present or label_event:
            raise SyncError("GitHub and Vault already match. Remove approved-secret-rotation.")
        print("GitHub and OCI Vault match")
        return None
    if len(drift) > 1:
        raise SyncError("Both manual credentials differ from GitHub. Stage one at a time.")
    name = drift[0]
    secret_id, candidate, _, version, _ = inputs[name]
    if name == "admin_password_hash":
        validate_admin_hash(admin_hash_validator, candidate)
    if not label_event:
        raise SyncError(f"GitHub and Vault differ for {name}. Add approved-secret-rotation to review this PR.")
    archive = validated_archive(name)
    record = {
        "credential": name, "repository": repository, "pull_request": pull_request,
        "head": head, "label_event": label_event, "version": version,
        "checked_at": int(time.time()),
    }
    print(f"{name}: approved candidate checked against Vault CURRENT version {version}")
    return {"request": record, "signature": rotation_signature(record, secret_id, candidate, archive)}


def apply_rotation(approval, repository, pull_request, head, label_event, merged_at, oci_bin, config_file, *, write=True):
    try:
        record = approval["request"]
        signature = approval["signature"]
        name = record["credential"]
        merge_time = datetime.fromisoformat(merged_at.replace("Z", "+00:00")).timestamp()
        if (
            record["repository"] != repository or record["pull_request"] != pull_request
            or record["head"] != head or record["label_event"] != label_event
            or not isinstance(signature, str) or not 0 <= merge_time - record["checked_at"] <= 86400
            or name not in {name for name, _, _ in MANUAL_SECRETS}
            or type(record["version"]) is not int or record["version"] < 2
        ):
            raise ValueError
    except (KeyError, TypeError, ValueError) as error:
        raise SyncError("Rotation approval does not match the merged PR or has expired") from error

    inputs = rotation_inputs(oci_bin, config_file)
    for other, (_, candidate, current, _, _) in inputs.items():
        if other != name and not hmac.compare_digest(candidate, current):
            raise SyncError(f"{other} also differs from GitHub; stage one credential at a time")
    secret_id, candidate, current, version, version_name = inputs[name]
    archive = validated_archive(name)
    expected = rotation_signature(record, secret_id, candidate, archive)
    if not hmac.compare_digest(signature, expected):
        raise SyncError("The GitHub candidate changed after approval")
    if version == record["version"] and not hmac.compare_digest(current, candidate):
        if write:
            etag = current_etag(oci_bin, config_file, secret_id, version)
            version = update_current(
                oci_bin, config_file, secret_id, name, candidate, version, "rotation", etag=etag,
            )
    elif not (version > record["version"]
              and version_name == write_version_name("rotation", name)
              and hmac.compare_digest(current, candidate)):
        raise SyncError("The Vault version changed after approval")
    print(f"{name}: CURRENT version {version} verified" if write else f"{name}: rotation approval revalidated")
    return archive, record["version"], version


def write_wallet_output(path, archive):
    descriptor, staging = tempfile.mkstemp(dir=path.parent)
    staging = Path(staging)
    try:
        with os.fdopen(descriptor, "wb") as output:
            output.write(base64.b64encode(archive))
        staging.replace(path)
    finally:
        staging.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=(
        "verify", "bootstrap", "rotation-check", "rotation-validate", "rotation-apply",
        "rotation-check-wallet-recovery", "rotation-recover-wallet",
    ))
    parser.add_argument("--oci-bin", required=True)
    parser.add_argument("--oci-config-file", required=True)
    parser.add_argument("--repository", default=os.environ.get("GITHUB_REPOSITORY"))
    parser.add_argument("--pull-request", type=int)
    parser.add_argument("--head")
    parser.add_argument("--label-event", type=int, default=0)
    parser.add_argument("--label-present", action="store_true")
    parser.add_argument("--approval", type=Path)
    parser.add_argument("--admin-hash-validator", type=Path)
    parser.add_argument("--wallet-output", type=Path)
    parser.add_argument("--github-output", type=Path)
    parser.add_argument("--rotation-run-id")
    parser.add_argument("--previous-version", type=int)
    parser.add_argument("--expected-current-version", type=int)
    args = parser.parse_args()
    try:
        if args.mode in ("bootstrap", "verify"):
            sync(args.mode, args.oci_bin, args.oci_config_file)
        elif args.mode == "rotation-check":
            if (not args.repository or not args.pull_request or args.pull_request < 1
                    or not args.head or not re.fullmatch(r"[a-f0-9]{40}", args.head)
                    or args.approval is None):
                parser.error("rotation checking requires the repository, PR, head SHA and approval file")
            record = preflight_rotation(args.repository, args.pull_request, args.head, args.label_event,
                                        args.oci_bin, args.oci_config_file, label_present=args.label_present,
                                        admin_hash_validator=args.admin_hash_validator)
            if record:
                args.approval.write_text(json.dumps(record) + "\n", encoding="utf-8")
        elif args.mode in ("rotation-check-wallet-recovery", "rotation-recover-wallet"):
            if args.rotation_run_id is None or args.previous_version is None:
                parser.error("wallet recovery requires the recorded rotation run ID and prior version")
            write = args.mode == "rotation-recover-wallet"
            version = recover_wallet(
                args.oci_bin, args.oci_config_file, args.rotation_run_id, args.previous_version,
                expected_current_version=args.expected_current_version, write=write,
            )
            outcome = "restored prior password in" if write else "verified recovery ownership of"
            print(f"{WALLET_CREDENTIAL}: {outcome} CURRENT version {version}")
        else:
            if not args.repository or args.approval is None:
                parser.error("rotation requires the repository and resolved approval file")
            try:
                context = json.loads(args.approval.read_text(encoding="utf-8"))
                approval = context["approval"]
                merge = [context[key] for key in ("pull_request", "head", "label_event", "merged_at")]
            except (OSError, KeyError, TypeError, ValueError) as error:
                raise SyncError("Could not read the resolved rotation approval") from error
            write = args.mode == "rotation-apply"
            archive, previous_version, current_version = apply_rotation(
                approval, args.repository, *merge, args.oci_bin, args.oci_config_file, write=write,
            )
            if archive and args.wallet_output:
                write_wallet_output(args.wallet_output, archive)
            if args.github_output:
                with args.github_output.open("a", encoding="utf-8") as output:
                    output.write(f"previous_version={previous_version}\ncurrent_version={current_version}\n")
    except SyncError as error:
        print(f"Vault secret check failed: {error}", file=sys.stderr)
        return 1
    except OSError:
        print("Vault secret check failed: could not write rotation files", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
