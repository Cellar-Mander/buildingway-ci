#!/usr/bin/env python3
"""mutation.yml's "Mutation check" step must fail on survivors on a PR's changed lines, and let them
through with the label mutation-followup as the PR has it now.

Runs the step as written, over a fixture repo and Stryker report, with the real mutant-triage behind
stand-ins for dotnet and gh.

    MUTANT_TRIAGE=path/to/Buildingway.Tools/Scripts/mutant-triage python3 tests/mutation_check.py
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MUTANT_TRIAGE = os.path.abspath(os.environ["MUTANT_TRIAGE"]) if os.environ.get("MUTANT_TRIAGE") else ""
# Without the caller's GIT_DIR (set inside git hooks) or global config and hooks, so fixture
# commits stay in the fixture repo.
ENV = {**{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
       "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
SOURCE = ["class Foo", "{", "    bool Old(int i) => i > 0;", "    bool New(int i) => i > 1;", "}"]
OLD, NEW = 3, 4  # the lines of the two members; the PR adds the second

# Logs its arguments, and runs mutant-triage for `dotnet buildingway mutant-triage ...` and for
# `dotnet run ... -- mutant-triage ...`
DOTNET = '''#!/usr/bin/env bash
echo "$*" >> "$RUNNER_TEMP/dotnet.log"
case $1 in
  buildingway) shift ;;
  run) while [ "$1" != -- ]; do shift; done; shift ;;
  *) exit 0 ;;
esac
[ "$1" = mutant-triage ] || exit 64
shift
exec "$PYTHON" "$MUTANT_TRIAGE" "$@"
'''
# The PR's labels now, or a refusal: gh prints the error's body on stdout too
GH = '''#!/usr/bin/env bash
[ "$2" = "repos/owner/repo/issues/7/labels?per_page=100" ] || exit 64
if [ "$LABELS_NOW" = refused ]; then echo mutation-followup; exit 1; fi
printf %s "$LABELS_NOW"
'''


def step_script():
    with open(os.path.join(ROOT, ".github", "workflows", "mutation.yml"), encoding="utf-8") as f:
        steps = yaml.safe_load(f)["jobs"]["mutation-check"]["steps"]
    return next(s["run"] for s in steps if s.get("name") == "Mutation check")


class MutationCheck(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.temp = os.path.join(folder.name, "temp")
        self.repo = os.path.join(folder.name, "repo")
        self.bin = os.path.join(folder.name, "bin")
        for d in (os.path.join(self.temp, "mutation"), os.path.join(self.repo, "Core"), self.bin):
            os.makedirs(d)
        for name, text in (("dotnet", DOTNET), ("gh", GH)):
            with open(os.path.join(self.bin, name), "w", encoding="utf-8") as f:
                f.write(text)
            os.chmod(os.path.join(self.bin, name), 0o755)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "t")
        self.git("config", "user.email", "t@example.invalid")
        self.git("config", "commit.gpgsign", "false")
        self.commit([line for n, line in enumerate(SOURCE, 1) if n != NEW])
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.commit(SOURCE)

    def git(self, *args):
        subprocess.run(["git", "-C", self.repo, *args], check=True, env=ENV, capture_output=True)

    def commit(self, lines):
        with open(os.path.join(self.repo, "Core", "Foo.cs"), "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "c")

    def check(self, statuses, now="", event=(), project=""):
        """The step's result, given {line: mutant status} (None: no report) and the labels now and in the event."""
        if statuses is not None:
            core = os.path.join(self.repo, "Core")
            mutants = [{"id": str(line), "mutatorName": "Equality mutation", "replacement": "i < 9", "status": status,
                        "location": {"start": {"line": line, "column": 24}, "end": {"line": line, "column": 29}}}
                       for line, status in statuses.items()]
            with open(os.path.join(self.temp, "mutation", "mutation-report.json"), "w", encoding="utf-8") as f:
                json.dump({"projectRoot": core, "files": {
                    os.path.join(core, "Foo.cs"): {"source": "\n".join(SOURCE) + "\n", "mutants": mutants}}}, f)
        env = {**ENV, "PATH": self.bin + os.pathsep + os.environ["PATH"], "PYTHON": sys.executable,
               "MUTANT_TRIAGE": MUTANT_TRIAGE, "LABELS_NOW": now, "EVENT_LABELS": json.dumps(list(event)),
               "REPO": "owner/repo", "PR": "7", "SINCE": "origin/main", "BUILDINGWAY_PROJECT": project,
               "RUNNER_TEMP": self.temp, "GITHUB_STEP_SUMMARY": os.path.join(self.temp, "summary.md")}
        # bash -e, as the runner starts a step that names no shell
        return subprocess.run(["bash", "-e", "-c", step_script()], check=False, cwd=self.repo, env=env,
                              capture_output=True, text=True)

    def assert_exit(self, code, result):
        self.assertEqual(code, result.returncode, result.stdout + result.stderr)

    def test_a_survivor_on_a_changed_line_fails_and_is_in_the_summary(self):
        self.assert_exit(1, self.check({OLD: "Killed", NEW: "Survived"}))
        with open(os.path.join(self.temp, "summary.md"), encoding="utf-8") as f:
            self.assertIn(f"Core/Foo.cs:{NEW}:24", f.read())

    def test_a_changed_line_that_no_test_reaches_fails(self):
        self.assert_exit(1, self.check({NEW: "NoCoverage"}))

    def test_a_survivor_on_an_unchanged_line_passes(self):
        self.assert_exit(0, self.check({OLD: "Survived", NEW: "Killed"}))

    def test_timeouts_and_compile_errors_pass(self):
        for status in ("Timeout", "CompileError"):
            with self.subTest(status):
                self.assert_exit(0, self.check({OLD: "Killed", NEW: status}))

    def test_no_report_fails(self):
        result = self.check(None)
        self.assert_exit(1, result)
        self.assertIn("no mutation report", result.stdout)

    def test_the_label_added_since_the_event_lets_survivors_through(self):
        self.assert_exit(0, self.check({NEW: "Survived"}, now="bug\nmutation-followup\n"))

    def test_the_label_removed_since_the_event_doesnt(self):
        self.assert_exit(1, self.check({NEW: "Survived"}, now="mutation\n", event=["mutation-followup"]))

    def test_the_events_labels_count_when_the_labels_now_cant_be_read(self):
        self.assert_exit(0, self.check({NEW: "Survived"}, now="refused", event=["bug", "mutation-followup"]))
        self.assert_exit(1, self.check({NEW: "Survived"}, now="refused", event=["bug"]))

    def test_buildingway_tools_builds_and_runs_its_own_project(self):
        self.assert_exit(1, self.check({NEW: "Survived"}, project="Buildingway.Tools"))
        with open(os.path.join(self.temp, "dotnet.log"), encoding="utf-8") as f:
            build, run = f.read().splitlines()
        self.assertTrue(build.startswith("build Buildingway.Tools "), build)
        self.assertTrue(run.startswith("run --project Buildingway.Tools "), run)


if __name__ == "__main__":
    if not MUTANT_TRIAGE:
        sys.exit("set MUTANT_TRIAGE to buildingway-tools' Scripts/mutant-triage")
    unittest.main()
