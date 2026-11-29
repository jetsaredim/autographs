#!/usr/bin/env python3

import base64
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone


API_VERSION = "2022-11-28"
SEMVER_TAG_RE = r"v[0-9]+\.[0-9]+\.[0-9]+"
DIGEST_RE = r"sha256:[0-9a-f]{64}"


@dataclass(frozen=True)
class ImageReference:
    tag: str
    digest: str
    reason: str
    allow_platform_digest: bool = False

    def __post_init__(self):
        if not re.fullmatch(SEMVER_TAG_RE, self.tag) or not re.fullmatch(DIGEST_RE, self.digest):
            raise ValueError(f"Invalid image tag or digest for {self.reason}")


def main() -> int:
    token = require_env("GITHUB_TOKEN")
    image_repository = require_env("GHCR_IMAGE_REPOSITORY")
    retain_count = parse_positive_int(os.getenv("GHCR_CLEANUP_RETAIN_DEPLOYED"), 3)
    min_age_days = parse_positive_int(os.getenv("GHCR_CLEANUP_MIN_AGE_DAYS"), 7)
    protected_tags = parse_csv_set(os.getenv("GHCR_CLEANUP_PROTECTED_TAGS"))
    dry_run = (
        os.getenv("GITHUB_REF", "refs/heads/main") != "refs/heads/main"
        or os.getenv("GHCR_CLEANUP_DRY_RUN", "true").lower() != "false"
    )

    package_info = parse_ghcr_image_repository(image_repository)
    versions = list_package_versions(token, package_info)
    cutoff_time = time.time() - min_age_days * 24 * 60 * 60
    resolve_children = make_child_resolver(token, package_info)
    try:
        references = deployment_references(retain_count)
        references += runtime_references(image_repository, references)
        draft_tags, draft_references = draft_protections(require_env("GITHUB_REPOSITORY"))
        selections = select_versions(
            versions, references + draft_references, cutoff_time,
            protected_tags, draft_tags, resolve_children,
        )
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as error:
        print(f"::warning::GHCR inventory unverified. Deletion disabled. {error}")
        for version in versions:
            print(f"GHCR version {version['id']}: {format_tags(version_tags(version))}")
        return 0 if dry_run else 1

    candidate_count = 0
    failed_count = 0
    for version, reasons in selections:
        print(f"GHCR version {version['id']}: {format_tags(version_tags(version))} ({', '.join(reasons) if reasons else 'deletion candidate'})")
    for version, reasons in selections:
        if reasons:
            continue
        if dry_run:
            print(f"Would delete GHCR version {version['id']}")
        else:
            if delete_package_version(token, package_info, str(version["id"])):
                print(f"Deleted GHCR version {version['id']}")
            else:
                failed_count += 1
                print(f"GHCR version {version['id']} returned 404: already deleted, or the token lacks permission to delete it")
        candidate_count += 1
    deleted_count = candidate_count - failed_count
    summary = f"GHCR cleanup complete for {image_repository}: {deleted_count} {'would delete' if dry_run else 'deleted'}, {len(versions) - candidate_count} kept"
    if failed_count:
        summary += f", {failed_count} not deleted (404)"
    print(summary)
    return 1 if failed_count else 0


def git(*args):
    return subprocess.check_output(["git", *args], text=True, timeout=60).strip()


def deployment_references(retain_count):
    path = ".release-status.json"
    main = "refs/remotes/origin/main"
    if git("rev-parse", "--is-shallow-repository") != "false":
        raise RuntimeError("Full main history is required for deployment retention")
    status = json.loads(git("show", f"{main}:{path}"))
    references = [ImageReference(status["deployedControllerVersion"], status["deployedControllerDigest"], "ledger active")]
    previous_tag = status.get("previousControllerVersion", "")
    previous_digest = status.get("previousControllerDigest", "")
    if previous_tag or previous_digest:
        references.append(ImageReference(previous_tag, previous_digest, "ledger previous"))

    seen = {references[0].digest}
    for revision in git("log", "--first-parent", "--format=%H", main, "--", path).splitlines():
        if len(seen) >= retain_count:
            break
        historical = json.loads(git("show", f"{revision}:{path}"))
        tag = historical.get("deployedControllerVersion", "")
        digest = historical.get("deployedControllerDigest", "")
        if not tag and not digest:
            break  # The release ledger was initialized before the first deployment.
        if tag and not digest:
            raise ValueError(f"Deployment history for {tag} predates recorded digests. Choose a retention count within the verified history.")
        reference = ImageReference(tag, digest, "deployment history")
        if digest not in seen:
            references.append(reference)
            seen.add(digest)
    return references


def runtime_references(repository, ledger):
    snapshot = json.loads(require_env("GHCR_CLEANUP_RUNTIME_REFERENCES"))

    def reference(role, allow_platform_digest=False):
        image, digest = snapshot[role]
        actual_repository, _, tag = image.rpartition(":")
        if actual_repository != repository:
            raise ValueError(f"{role} controller belongs to an unexpected registry repository")
        return ImageReference(tag, digest, f"VM {role}", allow_platform_digest)

    references = [reference("running", allow_platform_digest=True), reference("current")]
    if snapshot["previous"] != ["", ""]:
        references.append(reference("previous"))
    elif any(item.reason == "ledger previous" or item.digest != references[1].digest for item in ledger):
        raise ValueError("The VM has no previous image despite recorded deployment history")
    return references


def gh_api(*args):
    return subprocess.check_output(["gh", "api", *args], text=True, timeout=90)


def draft_protections(github_repository):
    pages = json.loads(gh_api("--paginate", "--slurp", f"repos/{github_repository}/releases?per_page=100"))
    tags = set()
    references = []
    for page in pages:
        for release in page:
            if not release["draft"]:
                continue
            tag = release["tag_name"]
            if not re.fullmatch(SEMVER_TAG_RE, tag):
                continue
            # A build may have pushed the release tag before attaching its manifest.
            tags.add(tag)
            assets = [asset for asset in release["assets"] if asset["name"] == "release-manifest.json"]
            if assets:
                asset_id = int(assets[0]["id"])
                manifest = json.loads(gh_api(
                    "-H", "Accept: application/octet-stream",
                    f"repos/{github_repository}/releases/assets/{asset_id}",
                ))
                if manifest["repositoryVersion"] != tag:
                    raise ValueError(f"Draft {tag} has a mismatched release manifest")
                controller = manifest["controller"]
                references.append(ImageReference(controller["tag"], controller["digest"], f"draft {tag}"))
    return tags, references


def version_tags(version):
    return version.get("metadata", {}).get("container", {}).get("tags", [])


def select_versions(versions, references, cutoff_time, protected_tags, draft_tags, resolve_children):
    by_digest = {version["name"]: version for version in versions}
    if len(by_digest) != len(versions):
        raise ValueError("GHCR lists multiple versions for the same digest")
    by_tag = {}
    for version in versions:
        for tag in version_tags(version):
            if tag in by_tag:
                raise ValueError(f"GHCR lists multiple versions for tag {tag}")
            by_tag[tag] = version

    reasons = {version["name"]: [] for version in versions}
    for version in versions:
        keep_reasons = reasons[version["name"]]
        tags = set(version_tags(version))
        keep_reasons.extend(f"protected tag {tag}" for tag in sorted(tags & protected_tags))
        keep_reasons.extend(f"unresolved draft {tag}" for tag in sorted(tags & draft_tags))
        if parse_created_at(version["created_at"]) > cutoff_time:
            keep_reasons.append("newer than minimum age")

    manifest_children = {}

    def descendants(root):
        pending = [root]
        visited = {root}
        while pending:
            digest = pending.pop()
            if digest not in manifest_children:
                manifest_children[digest] = resolve_children(by_digest.get(digest, {"name": digest}))
            for child in manifest_children[digest]:
                if child not in visited:
                    visited.add(child)
                    pending.append(child)
        return visited - {root}

    for reference in references:
        version = by_tag.get(reference.tag)
        if version is None:
            raise ValueError(f"GHCR tag {reference.tag} is missing for {reference.reason}")
        digest = version["name"]
        if digest != reference.digest and (
            not reference.allow_platform_digest or reference.digest not in descendants(digest)
        ):
            raise ValueError(f"GHCR tag {reference.tag} has a mismatched digest for {reference.reason}")
        reasons[digest].append(f"{reference.reason} {reference.tag}")

    # Resolve every retained manifest before allowing any package deletion.
    for digest, keep_reasons in list(reasons.items()):
        if keep_reasons:
            for child in sorted(descendants(digest) & reasons.keys()):
                reasons[child].append(f"referenced by retained manifest {digest}")
    return sorted(
        ((version, reasons[version["name"]]) for version in versions),
        key=lambda selection: bool(selection[1]),
        reverse=True,
    )


def make_child_resolver(token: str, package_info: dict[str, str]):
    repo_path = f"{package_info['owner']}/{package_info['package_name']}".lower()
    actor = os.getenv("GITHUB_ACTOR", "github")
    cache: dict[str, str] = {}
    accept = ", ".join([
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    ])

    def registry_token() -> str:
        if "token" not in cache:
            query = urllib.parse.urlencode({"service": "ghcr.io", "scope": f"repository:{repo_path}:pull"})
            basic = base64.b64encode(f"{actor}:{token}".encode()).decode()
            status, body = http_get(f"https://ghcr.io/token?{query}", {"Authorization": f"Basic {basic}"})
            if status != 200:
                raise RuntimeError(f"Could not get a GHCR registry token: {status} {body}")
            cache["token"] = json.loads(body)["token"]
        return cache["token"]

    def child_digests(version: dict) -> list[str]:
        digest = version["name"]
        status, body = http_get(
            f"https://ghcr.io/v2/{repo_path}/manifests/{digest}",
            {"Authorization": f"Bearer {registry_token()}", "Accept": accept},
        )
        if status != 200:
            raise RuntimeError(f"Could not read manifest {digest} to prove what it references: {status} {body[:200]}")
        document = json.loads(body)
        if not isinstance(document, dict):
            raise ValueError(f"Unrecognized registry manifest for {digest}")
        if document.get("schemaVersion") == 2 and "manifests" in document:
            children = [entry["digest"] for entry in document["manifests"]]
            if children and all(re.fullmatch(DIGEST_RE, child) for child in children):
                return children
        elif document.get("schemaVersion") == 2 and "config" in document and "layers" in document:
            return []
        raise ValueError(f"Unrecognized registry manifest for {digest}")

    return child_digests


def http_get(url: str, headers: dict[str, str]) -> tuple[int, str]:
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, response.read().decode("utf-8")
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode("utf-8")


def require_env(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"{name} is required")
    return value


def parse_positive_int(value: str | None, fallback: int) -> int:
    try:
        parsed = int(value or "")
    except ValueError:
        return fallback
    return parsed if parsed > 0 else fallback


def parse_csv_set(value: str | None) -> set[str]:
    return {item.strip() for item in (value or "").split(",") if item.strip()}


def parse_ghcr_image_repository(repository: str) -> dict[str, str]:
    normalized = repository.removeprefix("https://").removeprefix("http://")
    parts = [part for part in normalized.split("/") if part]

    if len(parts) < 3 or parts[0] != "ghcr.io":
        raise RuntimeError(f"GHCR_IMAGE_REPOSITORY must look like ghcr.io/owner/package, got {repository}")

    return {
        "owner": parts[1],
        "package_name": "/".join(parts[2:]),
        "owner_kind": "",
    }


def list_package_versions(token: str, package_info: dict[str, str]) -> list[dict]:
    for owner_kind in ("orgs", "users"):
        package_info["owner_kind"] = owner_kind
        status, headers, body = github_request(token, package_info)

        if status == 404:
            continue

        if status < 200 or status >= 300:
            raise RuntimeError(f"Failed to list GHCR versions: {status} {body}")

        return paginate(token, package_info, json.loads(body), headers.get("link"))

    raise RuntimeError(
        f"Could not find GHCR package {package_info['owner']}/{package_info['package_name']} as an org or user package"
    )


def paginate(token: str, package_info: dict[str, str], first_page: list[dict], first_link_header: str | None) -> list[dict]:
    pages = list(first_page)
    next_url = get_next_url(first_link_header)

    while next_url:
        status, headers, body = github_request(token, package_info, next_url)

        if status < 200 or status >= 300:
            raise RuntimeError(f"Failed to paginate GHCR versions: {status} {body}")

        pages.extend(json.loads(body))
        next_url = get_next_url(headers.get("link"))

    return pages


def delete_package_version(token: str, package_info: dict[str, str], version_id: str) -> bool:
    status, _, body = github_request(token, package_info, version_id, method="DELETE")

    if status == 204:
        return True
    if status == 404:
        return False
    raise RuntimeError(f"Failed to delete GHCR version {version_id}: {status} {body}")


def github_request(
    token: str,
    package_info: dict[str, str],
    suffix_or_url: str | None = None,
    method: str = "GET",
) -> tuple[int, dict[str, str], str]:
    package_name = urllib.parse.quote(package_info["package_name"], safe="")
    base_path = (
        f"{package_info['owner_kind']}/{package_info['owner']}/packages/container/{package_name}/versions"
    )

    if suffix_or_url and suffix_or_url.startswith("https://"):
        url = suffix_or_url
    else:
        suffix = f"/{suffix_or_url}" if suffix_or_url else "?per_page=100"
        url = f"https://api.github.com/{base_path}{suffix}"

    request = urllib.request.Request(
        url,
        method=method,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": API_VERSION,
        },
    )

    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, normalize_headers(response.headers), response.read().decode("utf-8")
    except urllib.error.HTTPError as error:
        return error.code, normalize_headers(error.headers), error.read().decode("utf-8")


def normalize_headers(headers) -> dict[str, str]:
    return {key.lower(): value for key, value in headers.items()}


def get_next_url(link_header: str | None) -> str | None:
    if not link_header:
        return None

    for link in (part.strip() for part in link_header.split(",")):
        if link.endswith('rel="next"'):
            start = link.find("<")
            end = link.find(">")
            if start != -1 and end != -1:
                return link[start + 1 : end]

    return None


def parse_created_at(value: str) -> float:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc).timestamp()


def format_tags(tags: list[str]) -> str:
    return ", ".join(tags) if tags else "untagged"


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        print(f"error: {error}", file=sys.stderr)
        raise SystemExit(1)
