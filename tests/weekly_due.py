#!/usr/bin/env python3
"""weekly-due.yml's "Look for changes" step must skip a weekly run only when no file the caller's
checks read has changed since a run that really tested the branch.

Runs the step as written, over a fixture repo, with a stand-in for gh. Needs PyYAML and jq.

    python3 tests/weekly_due.py
"""

import json
import os
import subprocess
import tempfile
import unittest

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Without the caller's GIT_DIR (set inside git hooks) or global config and hooks, so fixture
# commits stay in the fixture repo.
ENV = {**{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
       "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
       "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}

# Answers `gh api PATH --jq FILTER` from $GH_DATA/runs.json and $GH_DATA/<run id>.json
GH = r"""#!/usr/bin/env bash
case $2 in
  "repos/owner/repo/actions/workflows/test.yml/runs?branch=main&status=completed&per_page=100") f=runs ;;
  repos/owner/repo/actions/runs/*/jobs*) f=${2%/jobs*}; f=${f##*/} ;;
  *) exit 64 ;;
esac
exec jq -r "$4" "$GH_DATA/$f.json"
"""


def workflow():
    with open(os.path.join(ROOT, ".github", "workflows", "weekly-due.yml"), encoding="utf-8") as f:
        return yaml.safe_load(f)


class WeeklyDue(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.temp, self.repo, self.bin = (os.path.join(folder.name, d) for d in ("temp", "repo", "bin"))
        for d in (self.temp, self.repo, self.bin):
            os.mkdir(d)
        with open(os.path.join(self.bin, "gh"), "w", encoding="utf-8") as f:
            f.write(GH)
        os.chmod(os.path.join(self.bin, "gh"), 0o755)
        self.git("init", "-q", "-b", "main")
        self.old = self.commit("Core/Foo.cs")

    def git(self, *args):
        return subprocess.run(["git", "-C", self.repo, *args], check=True, env=ENV, capture_output=True,
                              text=True).stdout.strip()

    def commit(self, *paths):
        for path in paths:
            full = os.path.join(self.repo, path)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "a", encoding="utf-8") as f:
                f.write("x\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "c")
        return self.git("rev-parse", "HEAD")

    def runs(self, *runs):
        """Earlier runs, newest first: (conclusion, commit, steps of the test job)."""
        # Another repository's branch may be called main too, so pull requests are listed as well
        listed = [{"event": "pull_request", "conclusion": "success", "id": 99, "head_sha": self.git("rev-parse", "HEAD")}]
        for n, (conclusion, sha, steps) in enumerate(runs):
            listed.append({"event": "schedule", "conclusion": conclusion, "id": n, "head_sha": sha})
            self.write(str(n), {"jobs": [{"name": "due / due", "steps": [{}]},
                                         {"name": "test / test", "steps": [{}] * steps}]})
        self.write("runs", {"workflow_runs": listed})

    def write(self, name, data):
        with open(os.path.join(self.temp, name + ".json"), "w", encoding="utf-8") as f:
            json.dump(data, f)

    def due(self, *runs, **inputs):
        if runs:
            self.runs(*runs)
        w = workflow()
        step = next(s for s in w["jobs"]["due"]["steps"] if s.get("name") == "Look for changes")
        # YAML 1.1 reads the key `on` as true
        defaults = {k: v["default"] for k, v in w[True]["workflow_call"]["inputs"].items()}
        given = {**defaults, **inputs}
        output = os.path.join(self.temp, "output")
        open(output, "w", encoding="utf-8").close()
        r = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]], cwd=self.repo,
                           capture_output=True, text=True, timeout=60, check=False,
                           env={**ENV, "PATH": self.bin + os.pathsep + os.environ["PATH"], "GH_DATA": self.temp,
                                "GITHUB_REPOSITORY": "owner/repo", "GITHUB_REF_NAME": "main",
                                "GITHUB_WORKFLOW_REF": "owner/repo/.github/workflows/test.yml@refs/heads/main",
                                "GITHUB_OUTPUT": output, "GITHUB_STEP_SUMMARY": os.path.join(self.temp, "summary"),
                                "CHECKED": given["paths"], "IGNORED": given["ignore"]})
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(output, encoding="utf-8") as f:
            text = f.read()
        self.assertIn(text, ("due=true\n", "due=false\n"))
        return text == "due=true\n"

    def test_not_due_without_changes_or_with_docs_only(self):
        self.assertFalse(self.due(("success", self.old, 1)))
        self.commit("README.md", "docs/a/b.md", ".gitignore", ".github/pull_request_template.md")
        self.assertFalse(self.due(("success", self.old, 1)))

    def test_due_once_a_checked_file_changed(self):
        for path in ("Core/Foo.cs", "Core.Tests/case.md", "Directory.Build.props", ".github/workflows/test.yml"):
            with self.subTest(path=path):
                old = self.git("rev-parse", "HEAD")
                self.commit(path)
                self.commit("README.md")
                self.assertTrue(self.due(("success", old, 1)))

    def test_only_the_given_paths_count(self):
        inputs = {"paths": ".github/** *.yml"}
        self.commit("Core/Foo.cs")
        self.assertFalse(self.due(("success", self.old, 1), **inputs))
        for path in (".github/workflows/x.yml", "a.yml"):
            with self.subTest(path=path):
                old = self.git("rev-parse", "HEAD")
                self.commit(path)
                self.assertTrue(self.due(("success", old, 1), **inputs))

    def test_nothing_ignored(self):
        self.commit("README.md")
        self.assertTrue(self.due(("success", self.old, 1), ignore=""))

    def test_counts_from_the_newest_run_that_got_a_runner(self):
        new = self.commit("Core/Foo.cs")
        for newest, want in ((("failure", new, 0), True),  # refused: no minutes left
                             (("cancelled", new, 1), True),
                             (("failure", new, 1), False)):  # red, but it tested this
            with self.subTest(newest=newest):
                self.assertEqual(self.due(newest, ("success", self.old, 1)), want)

    def test_due_when_it_cant_tell(self):
        self.assertTrue(self.due())  # gh fails
        self.runs()
        self.assertTrue(self.due())  # no earlier run
        self.assertTrue(self.due(("success", "0" * 40, 1)))  # a commit that isn't here
        self.runs(("failure", self.old, 1))
        os.remove(os.path.join(self.temp, "0.json"))
        self.assertTrue(self.due())  # gh fails on the jobs


if __name__ == "__main__":
    unittest.main()
