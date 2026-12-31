#!/usr/bin/env python3
"""Carry the fork recipe to each upstream release the fork has no tag for, and start its release build."""

import json
import os
import re
import shutil
import subprocess
import tempfile
import tomllib
import urllib.error
import urllib.request
from pathlib import Path

UPSTREAM = "agentgateway/agentgateway"
FORK = "tyclab/agentgateway"
BINARY = "agentgateway-x86_64-unknown-linux-gnu"
RELEASE_WORKFLOW = "tyclab-release.yml"
VERSION = r"[0-9]+\.[0-9]+\.[0-9]+"
BRANCH = "main"  # the fork's main carries each upstream release with the fork recipe
WORKFLOWS = ".github/workflows"
FORK_FILES = [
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


def fork_tags(fork):
    """The fork's newest tag of each upstream version that it has one for."""
    refs = subprocess.check_output(["git", "ls-remote", "--refs", "--tags", fork], text=True)
    found = re.findall(rf"^\S+\trefs/tags/(({VERSION})-tyclab(?:\.([0-9]+))?)$", refs, re.M)
    return {version: tag for tag, version, counter in sorted(found, key=lambda row: int(row[2] or 0))}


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
    # The workflow files stay as they are on the fork: GitHub refuses a push from a workflow's own
    # token that creates or changes one, and upstream's workflows have no use here.
    git("rm", "-r", "--quiet", "--cached", "--ignore-unmatch", "--", WORKFLOWS)
    shutil.rmtree(Path(directory) / WORKFLOWS, ignore_errors=True)
    git("restore", "--source", previous, "--staged", "--worktree", "--", WORKFLOWS, *FORK_FILES)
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

    helper = '!f() { if test "$1" = get; then printf "%s\\n" username=x-access-token "password=$GITHUB_TOKEN"; fi; }; f'
    git("-c", "credential.helper=", "-c", "credential.helper=" + helper, "push", "--atomic", "origin",
        f"HEAD:refs/heads/{BRANCH}", f"HEAD:refs/tags/{tag}")
    print(f"Pushed {BRANCH} and tag {tag} for upstream {source}.")
    return tag


def published(tag):
    try:
        release, _ = github(f"https://api.github.com/repos/{FORK}/releases/tags/{tag}")
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return False
        raise
    return not release["draft"] and any(asset["name"] == BINARY for asset in release["assets"])


def building(tag):
    runs, _ = github(f"https://api.github.com/repos/{FORK}/actions/workflows/{RELEASE_WORKFLOW}/runs?branch={tag}")
    return any(run["status"] != "completed" for run in runs["workflow_runs"])


def build(tag):
    # A tag pushed with the workflow's own token starts no workflow; a dispatch does.
    subprocess.check_call(["gh", "workflow", "run", RELEASE_WORKFLOW, "--repo", FORK, "--ref", tag])
    print(f"Started {RELEASE_WORKFLOW} on {tag}.")


def main():
    fork = f"https://github.com/{FORK}.git"
    tags = fork_tags(fork)
    current = max(tags, key=version_key)
    # A build that never started or did not publish leaves a tag without its release.
    if not published(tags[current]) and not building(tags[current]):
        build(tags[current])
    for version in pending_versions(current):
        with tempfile.TemporaryDirectory() as directory:
            build(prepare(version, f"https://github.com/{UPSTREAM}.git", fork, directory))


if __name__ == "__main__":
    main()
