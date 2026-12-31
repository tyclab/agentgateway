import importlib.util
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("tyclab_sync", Path(__file__).parents[1] / "scripts/tyclab_sync.py")
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


class SyncTest(unittest.TestCase):
    def test_release_selection_includes_skipped_stable_patches_in_version_order(self):
        def row(tag, prerelease=False):
            return {"tag_name": tag, "prerelease": prerelease, "draft": False}

        pages = [([row("v2.0.0"), row("v2.1.0", True)], '<next>; rel="next"'),
                 ([row("v1.8.15"), row("v1.8.6"), row("v1.8.5"), row("v2.0.0-rc.2")], "")]
        with patch.object(sync, "github", side_effect=pages):
            self.assertEqual(sync.pending_versions("1.8.5"), ["1.8.6", "1.8.15", "2.0.0"])

    def test_fork_tags_track_exact_upstream_tree_on_diverging_release_lines(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "source"
            source.mkdir()
            git(source, "init", "-q", "-b", "main")
            git(source, "config", "uploadpack.allowFilter", "true")
            git(source, "config", "user.name", "Fixture")
            git(source, "config", "user.email", "fixture@example.org")
            manifest = '[workspace.dependencies]\nserde_json = { version = "1.0", features = ["raw_value"] }\n'
            (source / "Cargo.toml").write_text(manifest)
            git(source, "add", ".")
            git(source, "commit", "-qm", "base")
            git(source, "tag", "v1.8.1")
            for name in sync.FORK_FILES:
                path = source / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(name)
            git(source, "add", ".")
            git(source, "commit", "-qm", "fork recipe")
            git(source, "tag", "1.8.1-tyclab")
            git(source, "tag", "1.7.0-tyclab.1", "v1.8.1")
            fork = root / "fork.git"
            git(root, "clone", "-q", "--bare", str(source), str(fork))
            git(fork, "config", "uploadpack.allowFilter", "true")
            self.assertEqual(sync.current_version(fork.as_uri()), "1.8.1")

            for version, filename in [("1.8.2", "backport"), ("1.9.0", "new-release")]:
                git(source, "switch", "-q", "--detach", "v1.8.1")
                (source / filename).write_text(version)
                git(source, "add", ".")
                git(source, "commit", "-qm", version)
                git(source, "tag", "v" + version)
                with tempfile.TemporaryDirectory() as clone:
                    sync.prepare(version, source.as_uri(), fork.as_uri(), clone)
                tag = version + "-tyclab"
                self.assertEqual(git(fork, "rev-parse", tag), git(fork, "rev-parse", "main"))
                self.assertEqual(set(git(fork, "diff", "--name-only", "v1.8.1", tag).splitlines()),
                                 {"Cargo.toml", filename, *sync.FORK_FILES})
                built = tomllib.loads(git(fork, "show", tag + ":Cargo.toml"))
                self.assertEqual(built["workspace"]["dependencies"]["serde_json"]["features"],
                                 ["float_roundtrip", "raw_value"])
                self.assertEqual(sync.current_version(fork.as_uri()), version)


if __name__ == "__main__":
    unittest.main()
