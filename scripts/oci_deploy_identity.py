#!/usr/bin/env python3
"""Load the primary OCI deploy credential or a staged candidate for verification."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

FINGERPRINT = re.compile(r"(?:[0-9a-f]{2}:){15}[0-9a-f]{2}")
OCID = re.compile(r"ocid1\.(?:user|tenancy)\.[a-z0-9.]+")
REGION = "us-ashburn-1"


def key_fingerprint(pem):
    result = subprocess.run(
        ["openssl", "pkey", "-pubout", "-outform", "DER"],
        input=pem.encode(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False,
    )
    if result.returncode or not result.stdout or not pem.startswith(
        ("-----BEGIN PRIVATE KEY-----", "-----BEGIN RSA PRIVATE KEY-----")
    ):
        raise ValueError("OCI signing key is missing or unreadable.")
    # OCI identifies API signing keys by the MD5 fingerprint of the DER public key.
    return hashlib.md5(result.stdout, usedforsecurity=False).digest().hex(":")


def credentials(source="primary", expected_fingerprint=None):
    raw = os.environ.get(f"OCI_DEPLOY_KEY_{source.upper()}", "")
    if source == "primary" and not raw:
        pem = os.environ.get("OCI_PRIVATE_KEY_PEM", "")
        fingerprint = os.environ.get("OCI_FINGERPRINT", "")
        user = os.environ.get("OCI_CLI_USER_OCID", "")
    else:
        try:
            bundle = json.loads(raw)
            pem, fingerprint = bundle["private_key_pem"], bundle["fingerprint"]
        except (TypeError, KeyError, ValueError):
            raise ValueError(f"OCI {source} signing-key bundle is missing or invalid.") from None
        user = os.environ.get("OCI_DEPLOY_USER_OCID", "")
    tenancy = os.environ.get("OCI_TENANCY_OCID", "")
    if not OCID.fullmatch(user) or not user.startswith("ocid1.user."):
        raise ValueError("OCI deploy user OCID is missing or invalid.")
    if not OCID.fullmatch(tenancy) or not tenancy.startswith("ocid1.tenancy."):
        raise ValueError("OCI tenancy OCID is missing or invalid.")
    if (
        not isinstance(pem, str)
        or not isinstance(fingerprint, str)
        or (expected_fingerprint is not None and fingerprint != expected_fingerprint)
        or fingerprint != key_fingerprint(pem)
    ):
        raise ValueError(f"OCI {source} signing key fingerprint does not match.")
    return user, tenancy, fingerprint, pem


def load(source="primary", expected_fingerprint=None):
    user, tenancy, fingerprint, pem = credentials(source, expected_fingerprint)
    os.umask(0o077)
    directory = Path(os.environ["RUNNER_TEMP"], "oci")
    directory.mkdir(mode=0o700, exist_ok=True)
    path = directory / "api_key.pem"
    path.write_text(pem.rstrip() + "\n")
    path.chmod(0o600)
    cli_config = directory / "config"
    cli_config.write_text(
        f"[DEFAULT]\nuser={user}\ntenancy={tenancy}\nfingerprint={fingerprint}\n"
        f"key_file={path}\nregion={REGION}\n"
    )
    cli_config.chmod(0o600)
    # Export identifiers and paths only. Terraform's OCI backend and provider
    # each use their own set of names.
    env = {
        "OCI_CLI_USER_OCID": user, "OCI_TENANCY_OCID": tenancy,
        "OCI_FINGERPRINT": fingerprint, "OCI_PRIVATE_KEY_PATH": path,
        "OCI_REGION": REGION,
    }
    for key, value in (
        ("tenancy_ocid", tenancy), ("user_ocid", user),
        ("fingerprint", fingerprint), ("private_key_path", path),
    ):
        env[key] = value
        env[f"TF_VAR_{key}"] = value
    with open(os.environ["GITHUB_ENV"], "a", encoding="utf-8") as target:
        for key, value in env.items():
            target.write(f"{key}={value}\n")
    print(f"Loaded OCI {source} signing key.")


def main():
    command = argparse.ArgumentParser()
    subcommands = command.add_subparsers(dest="command", required=True)
    subcommands.add_parser("load")
    subcommands.add_parser("verify-plan-identity")
    verify = subcommands.add_parser("verify")
    verify.add_argument("--source", choices=("primary", "candidate"), required=True)
    verify.add_argument("--fingerprint", required=True)
    args = command.parse_args()
    try:
        if args.command == "load":
            load()
        elif args.command == "verify-plan-identity":
            plan_user, _, _, _ = credentials()
            deploy_user = os.environ.get("OCI_DEPLOY_USER_OCID", "")
            if not OCID.fullmatch(deploy_user) or not deploy_user.startswith("ocid1.user."):
                raise ValueError("OCI deploy user OCID is missing or invalid.")
            if plan_user == deploy_user:
                raise ValueError("Configure the separate OCI planning user before retiring the outgoing key.")
        else:
            if not FINGERPRINT.fullmatch(args.fingerprint):
                raise ValueError("Invalid expected OCI fingerprint.")
            load(args.source, args.fingerprint)
    except ValueError as error:
        command.exit(1, f"OCI signing-key check: {error}\n")


if __name__ == "__main__":
    main()
