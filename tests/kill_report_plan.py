#!/usr/bin/env python3
"""mutation.yml's "Plan kill report" step must split a PR's files into tests and product as
revert-check does, or it drops kill reports revert-check could feed, or pays for ones it can't.

Runs both over fixture branches in throwaway git repos and checks they agree on whether there is
anything to prove. The step's script is taken from mutation.yml as written. revert-check runs with
a test command that fails, so it stops right after its split: "Nothing to prove" when the split
leaves nothing, "the tests fail at HEAD" when it goes on.

    REVERT_CHECK=path/to/Buildingway.Tools/Scripts/revert-check python3 tests/kill_report_plan.py
"""

import os
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REVERT_CHECK = os.path.abspath(os.environ["REVERT_CHECK"]) if os.environ.get("REVERT_CHECK") else ""
# Without the caller's GIT_DIR (set inside git hooks) or global config and hooks, so fixture
# commits stay in the fixture repo.
ENV = {**{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
       "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}

# (name, .claude/checks text or None, {path: "A" | "M" | "D"}) on top of a base holding every
# M and D path. Files hold a test function, changed on M, so revert-check finds one; an "A plain"
# or "M plain" file holds none, like a test helper.
CASES = [
    ("default rule, test and product", None, {"Foo.Tests/FooTests.cs": "A", "src/Foo.cs": "M"}),
    ("default rule, product only", None, {"src/Foo.cs": "M"}),
    ("default rule, tests only", None, {"Foo.Tests/FooTests.cs": "M"}),
    ("tests/ dir", None, {"tests/a.py": "A", "src/a.py": "M"}),
    ("test/ dir", None, {"test/a.py": "A", "src/a.py": "M"}),
    ("__tests__/ dir", None, {"web/__tests__/a.js": "A", "web/a.js": "M"}),
    ("test_ prefix", None, {"pkg/test_a.py": "A", "pkg/a.py": "M"}),
    ("_test suffix", None, {"pkg/a_test.go": "A", "pkg/a.go": "M"}),
    (".spec. infix", None, {"web/a.spec.ts": "A", "web/a.ts": "M"}),
    (".test. infix", None, {"web/a.test.ts": "A", "web/a.ts": "M"}),
    ("Tests. name", None, {"FooTests.cs": "A", "Foo.cs": "M"}),
    ("Tests/ dir in a name", None, {"Foo.UnitTests/Bar.cs": "A", "Foo/Bar.cs": "M"}),
    ("near miss is product", None, {"src/contest.py": "A", "src/testing.py": "M"}),
    ("tests with .claude and .github only", None,
     {"tests/a.py": "A", ".claude/checks": "A", ".github/workflows/ci.yml": "M"}),
    ("test under .github counts", None, {".github/tests/a.py": "A", "src/a.py": "M"}),
    ("deleted test with product", None, {"tests/old.py": "D", "src/a.py": "M"}),
    ("deleted and added tests with product", None,
     {"tests/old.py": "D", "tests/new.py": "A", "src/a.py": "M"}),
    ("deleted product with test", None, {"tests/a.py": "M", "src/gone.py": "D"}),
    ("docs with test", None, {"tests/a.py": "A", "README.md": "M", "docs/guide.rst": "A"}),
    ("other doc formats with test", None,
     {"tests/a.py": "A", "CHANGES.markdown": "M", "docs/a.adoc": "A"}),
    ("upper-case doc with test", None, {"tests/a.py": "A", "NOTES.MD": "M"}),
    ("doc under tests/ is a test", None, {"tests/README.md": "A", "src/a.py": "M"}),
    ("docs, test and product", None, {"tests/a.py": "A", "README.md": "M", "src/a.py": "M"}),
    ("revert_docs empty: docs are product", "revert_docs=\n", {"tests/a.py": "A", "README.md": "M"}),
    ("revert_docs set: .md is product", "revert_docs=*.txt\n", {"tests/a.py": "A", "README.md": "M"}),
    ("revert_docs set: matches", "revert_docs = *.txt  docs/*\n",
     {"tests/a.py": "A", "notes.txt": "M", "docs/x.py": "A"}),
    ("revert_tests glob", "revert_tests=spec/*\n", {"spec/foo_spec.rb": "A", "lib/foo.rb": "M"}),
    ("revert_tests glob, default-rule test is product", "revert_tests=spec/*\n",
     {"tests/test_a.py": "M", "spec/a_spec.rb": "A"}),
    ("revert_tests glob, no match", "revert_tests=spec/*\n", {"tests/test_a.py": "A"}),
    ("revert_tests globs, second matches", "revert_tests=spec/* checks/*.sh\n",
     {"checks/a.sh": "A", "lib/a.rb": "M"}),
    ("revert_tests glob is case-sensitive", "revert_tests=spec/*\n", {"Spec/a.rb": "A", "spec/b.rb": "A"}),
    ("revert_tests * spans directories", "revert_tests=*_spec.rb\n", {"a/b/c_spec.rb": "A", "lib/c.rb": "M"}),
    ("revert_tests empty: default rule", "revert_tests=\n", {"tests/a.py": "A", "src/a.py": "M"}),
    ("first revert_tests wins", "revert_tests=spec/*\nrevert_tests=tests/*\n",
     {"tests/a.py": "A", "src/a.py": "M"}),
    ("commented revert_tests ignored", "# revert_tests=spec/*\n", {"tests/a.py": "A", "src/a.py": "M"}),
    ("indented keys", "  revert_tests = spec/*\n  revert_docs =\n",
     {"spec/a.rb": "A", "README.md": "M"}),
    ("CRLF revert_docs", "revert_docs=*.txt\r\n", {"tests/a.py": "A", "notes.txt": "M"}),
    ("CRLF revert_tests", "revert_tests=spec/*\r\n", {"spec/a.rb": "A", "lib/a.rb": "M"}),
    ("helper with a changed test", None, {"tests/helpers.py": "M plain", "tests/a.py": "M", "src/a.py": "M"}),
]

# Where they knowingly differ, as (name, checks, changes, step plans a report, revert-check goes on).
# revert-check goes on only when a test function changed; the step stops at the file split, since
# copying revert-check's per-language test spans into bash isn't worth the Stryker time it saves.
KNOWN_DIFFERENCES = [
    ("changed helper, no test function", None, {"tests/helpers.py": "M plain", "src/a.py": "M"}, True, False),
    ("added helper, no test function", None, {"tests/conftest.py": "A plain", "src/a.py": "M"}, True, False),
]


def step_script(name):
    with open(os.path.join(ROOT, ".github", "workflows", "mutation.yml"), encoding="utf-8") as f:
        wf = yaml.safe_load(f)
    for step in wf["jobs"]["mutation"]["steps"]:
        if step.get("name") == name:
            return step["run"]
    raise LookupError(f"mutation.yml has no {name!r} step")


def git(repo, *args):
    subprocess.run(["git", "-C", repo, *args], check=True, env=ENV, capture_output=True, text=True)


def write(repo, path, text):
    full = os.path.join(repo, path)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w", encoding="utf-8", newline="") as f:
        f.write(text)


def make_repo(repo, checks, changes):
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "t")
    git(repo, "config", "user.email", "t@example.invalid")
    git(repo, "config", "commit.gpgsign", "false")
    write(repo, "base.txt", "base\n")
    if checks is not None:
        write(repo, ".claude/checks", checks)
    for path, status in changes.items():
        if status[0] in "MD":
            write(repo, path, "x = 1\n" if status.endswith("plain") else "def test_before():\n    pass\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    git(repo, "checkout", "-q", "-b", "pr")
    for path, status in changes.items():
        if status == "D":
            os.remove(os.path.join(repo, path))
        else:
            write(repo, path, "x = 2\n" if status.endswith("plain") else "def test_after():\n    pass\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "pr")


def workflow_plans_report(repo, script, tmp):
    out = os.path.join(tmp, "github_output")
    open(out, "w").close()
    env = {**ENV, "SINCE": "main", "KILL_REPORT": "true", "GITHUB_OUTPUT": out, "RUNNER_TEMP": tmp}
    r = subprocess.run(["bash", "--noprofile", "--norc", "-e", "-c", script],
                       check=False, cwd=repo, env=env, capture_output=True, text=True)
    if r.returncode:
        raise AssertionError(f"Plan kill report failed ({r.returncode}):\n{r.stdout}{r.stderr}")
    with open(out, encoding="utf-8") as f:
        outputs = dict(ln.split("=", 1) for ln in f.read().splitlines() if "=" in ln)
    return outputs["all-killers"] == "true", r.stdout.strip()


def revert_check_goes_on(repo, tmp):
    env = {**ENV, "CI": "true", "REVERT_CHECK_MEMORY_MB": "0",
           "REVERT_CHECK_LOG": os.path.join(tmp, "revert-check.log")}
    r = subprocess.run([sys.executable, REVERT_CHECK, "--base", "main", "--test-cmd", "false"],
                       check=False, cwd=repo, env=env, capture_output=True, text=True)
    text = r.stdout + r.stderr
    if "Nothing to prove" in text:
        return False, text.strip()
    if "the tests fail at HEAD" in text:
        return True, text.strip()
    raise AssertionError(f"revert-check stopped somewhere unexpected ({r.returncode}):\n{text}")


class KillReportPlan(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not REVERT_CHECK:
            raise unittest.SkipTest("set REVERT_CHECK to Buildingway.Tools/Scripts/revert-check")
        if not os.path.isfile(REVERT_CHECK):
            raise FileNotFoundError(REVERT_CHECK)
        cls.script = step_script("Plan kill report")

    def test_cases(self):
        for name, checks, changes in CASES:
            with self.subTest(name), tempfile.TemporaryDirectory(prefix="kill-report-plan-") as tmp:
                repo = os.path.join(tmp, "repo")
                os.mkdir(repo)
                make_repo(repo, checks, changes)
                wf, wf_says = workflow_plans_report(repo, self.script, tmp)
                rc, rc_says = revert_check_goes_on(repo, tmp)
                self.assertEqual(wf, rc, f"\nchanges: {changes}\nchecks: {checks!r}\n"
                                         f"mutation.yml: {wf_says}\nrevert-check: {rc_says}")

    def test_known_differences(self):
        for name, checks, changes, wf_expected, rc_expected in KNOWN_DIFFERENCES:
            with self.subTest(name), tempfile.TemporaryDirectory(prefix="kill-report-plan-") as tmp:
                repo = os.path.join(tmp, "repo")
                os.mkdir(repo)
                make_repo(repo, checks, changes)
                wf, wf_says = workflow_plans_report(repo, self.script, tmp)
                rc, rc_says = revert_check_goes_on(repo, tmp)
                self.assertEqual((wf, rc), (wf_expected, rc_expected),
                                 f"\nchanges: {changes}\nmutation.yml: {wf_says}\nrevert-check: {rc_says}\n"
                                 "If this is now agreement, move the case to CASES and update the docs.")

    def test_cases_cover_both_outcomes(self):
        # A rule that always says the same thing would agree on a one-sided fixture set.
        outcomes = set()
        for _, checks, changes in CASES:
            with tempfile.TemporaryDirectory(prefix="kill-report-plan-") as tmp:
                repo = os.path.join(tmp, "repo")
                os.mkdir(repo)
                make_repo(repo, checks, changes)
                outcomes.add(revert_check_goes_on(repo, tmp)[0])
            if len(outcomes) == 2:
                return
        self.fail("every case gives the same outcome")


if __name__ == "__main__":
    unittest.main()
