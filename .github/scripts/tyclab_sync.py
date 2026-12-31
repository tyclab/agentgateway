#!/usr/bin/env python3
"""Carry the fork recipe to each upstream release the fork has no tag for: push main and `<version>-tyclab`."""

import json
import os
import re
import subprocess
import tempfile
import tomllib
import urllib.request
from pathlib import Path

UPSTREAM = "agentgateway/agentgateway"
FORK = "tyclab/agentgateway"
VERSION = r"[0-9]+\.[0-9]+\.[0-9]+"
BRANCH = "main"  # the fork's main carries each upstream release with the fork recipe
FORK_FILES = [
    ".github/workflows/tyclab-release.yml",
    ".github/workflows/tyclab-sync.yml",
    ".github/scripts/tyclab_sync.py",
    ".github/tests/numeric_roundtrip.py",
    ".github/tests/test_tyclab_sync.py",
]


def github(url):
    request = urllib.request.Request(url)
    if os.environ.get("GITHUB_TOKEN"):
        request.add_header("Authorization", "Bearer " + os.environ["GITHUB_TOKEN"])
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response), response.headers.get("Link", "")


def version_key(version):
    return tuple(map(int, version.split(".")))


def current_version(fork):
    """The newest upstream version that the fork has a tag for."""
    refs = subprocess.check_output(["git", "ls-remote", "--refs", "--tags", fork], text=True)
    versions = re.findall(rf"^\S+\trefs/tags/({VERSION})-tyclab(?:\.[0-9]+)?$", refs, re.M)
    return max(versions, key=version_key)


def pending_versions(current):
    url = f"https://api.github.com/repos/{UPSTREAM}/releases?per_page=100"
    versions = []
    while url:
        releases, links = github(url)
        for release in releases:
            tag = release["tag_name"]
            if (not release["draft"] and not release["prerelease"] and re.fullmatch("v" + VERSION, tag)
                    and version_key(tag[1:]) > version_key(current)):
                versions.append(tag[1:])
        next_page = re.search(r'<([^>]+)>; rel="next"', links)
        url = next_page[1] if next_page else None
    return sorted(versions, key=version_key)


def prepare(version, upstream, fork, directory):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=directory, text=True).strip()

    tag = version + "-tyclab"
    git("clone", "--filter=blob:none", "--no-tags", "--no-checkout", "--single-branch", "--branch", BRANCH, fork, ".")
    previous = git("rev-parse", "HEAD")
    git("remote", "add", "upstream", upstream)
    git("fetch", "--no-tags", "upstream", f"refs/tags/v{version}")
    source = git("rev-parse", "FETCH_HEAD^{commit}")
    git("switch", "--detach", source)
    git("config", "user.name", "tyclab sync")
    git("config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com")
    # Keep the new upstream tree even when stable release lines diverge. Recording the
    # fork parent lets us fast-forward main without carrying older backports.
    git("merge", "--strategy=ours", "--no-commit", "--no-ff", previous)
    git("restore", "--source", previous, "--staged", "--worktree", "--", *FORK_FILES)
    cargo = Path(directory) / "Cargo.toml"
    original = cargo.read_text()
    expected = tomllib.loads(original)
    features = expected["workspace"]["dependencies"]["serde_json"]["features"]
    if "float_roundtrip" not in features:
        features.insert(0, "float_roundtrip")
        changed, count = re.subn(r'^(serde_json\s*=\s*\{[^}]*?features\s*=\s*\[)', r'\1"float_roundtrip", ',
                                 original, flags=re.M)
        if count != 1 or tomllib.loads(changed) != expected:
            raise ValueError("Could not enable only the workspace serde_json float_roundtrip feature")
        cargo.write_text(changed)
    git("add", "Cargo.toml")
    git("commit", "-m", f"build: carry the float round-trip fix to v{version}")

    # The tag push starts tyclab-release.yml, which builds, checks and publishes the release.
    git("push", "--atomic", "origin", f"HEAD:refs/heads/{BRANCH}", f"HEAD:refs/tags/{tag}")
    print(f"Pushed {BRANCH} and tag {tag} for upstream {source}.")


def main():
    # The workflow's GIT_SSH_COMMAND selects the deploy key: the workflow's own token cannot push
    # upstream's changes to workflow files, and a tag it pushes starts no workflow.
    fork = f"git@github.com:{FORK}.git"
    versions = pending_versions(current_version(fork))
    if not versions:
        print("The fork has a tag for every upstream release.")
    for version in versions:
        with tempfile.TemporaryDirectory() as directory:
            prepare(version, f"https://github.com/{UPSTREAM}.git", fork, directory)


if __name__ == "__main__":
    main()
