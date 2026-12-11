#!/usr/bin/env python3
"""mutation.yml's "Plan mutants" step must leave Stryker exactly the mutants that touch a line the PR
adds or changes in product code, and keep the caller's own mutate list.

Runs the "Plan kill report" and "Plan mutants" steps as written over fixture branches in throwaway git
repos, then reads the patterns the way Stryker.NET does (FilePattern and FilePatternMutantFilter): a
mutant is tested when some include pattern matches it and no exclude pattern does, and a pattern with
spans matches only mutants wholly inside one of them.

    python3 tests/changed_line_mutants.py
"""

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from kill_report_plan import ENV, git, step_script  # noqa: E402

BOM = "﻿"
CALC = "class Calc\n{\n    int A() => 1 + 1;\n    int B() => 2 + 2;\n    int C() => 3 + 3;\n}\n"
CALC_B = CALC.replace("2 + 2", "2 - 2")


def glob_regex(glob):
    """Stryker's globs, for the syntax used here: **, *, ? and [x]."""
    parts = re.split(r"(\*\*/|\*\*|\*|\?|\[.\])", glob)
    special = {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]"}
    return "".join(special.get(p) or re.escape(p[1] if re.fullmatch(r"\[.\]", p) else p) for p in parts)


def units(text):
    return len(text.encode("utf-16-le")) // 2


class Plan:
    """One PR: files before and after (None: absent), and the patterns planned for it."""

    def __init__(self, before, after, mutate=None, checks=None):
        self.after = after
        with tempfile.TemporaryDirectory(prefix="changed-line-mutants-") as tmp:
            self.repo = os.path.join(os.path.realpath(tmp), "repo")
            os.mkdir(self.repo)
            git(self.repo, "init", "-q", "-b", "main")
            for key, value in (("user.name", "t"), ("user.email", "t@example.invalid"),
                               ("commit.gpgsign", "false"), ("core.autocrlf", "false")):
                git(self.repo, "config", key, value)
            config = {"project": "Calc.csproj", **({"mutate": mutate} if mutate else {})}
            self.write("Calc.Tests/stryker-config.json", json.dumps({"stryker-config": config}))
            if checks:
                self.write(".claude/checks", checks)
            for path, text in before.items():
                self.write(path, text)
            git(self.repo, "add", "-A")
            git(self.repo, "commit", "-q", "-m", "base")
            git(self.repo, "checkout", "-q", "-b", "pr")
            for path in before.keys() - after.keys():
                os.remove(os.path.join(self.repo, path))
            for path, text in after.items():
                self.write(path, text)
            git(self.repo, "add", "-A")
            git(self.repo, "commit", "-q", "--allow-empty", "-m", "pr")

            summary = os.path.join(tmp, "summary")
            out = os.path.join(tmp, "output")
            env = {**ENV, "SINCE": "main", "KILL_REPORT": "false", "TEST_PROJECT": "Calc.Tests",
                   "RUNNER_TEMP": tmp, "GITHUB_OUTPUT": out, "GITHUB_STEP_SUMMARY": summary}
            for shell, step in ((["bash", "--noprofile", "--norc", "-e", "-c"], "Plan kill report"),
                                ([sys.executable, "-c"], "Plan mutants")):
                r = subprocess.run([*shell, step_script(step)], check=False, cwd=self.repo, env=env,
                                   capture_output=True, text=True)
                if r.returncode:
                    raise AssertionError(f"{step} failed ({r.returncode}):\n{r.stdout}{r.stderr}")
            with open(out, encoding="utf-8") as f:
                self.skip = dict(ln.split("=", 1) for ln in f.read().splitlines()).get("skip")
            self.summary = ""
            if os.path.exists(summary):
                with open(summary, encoding="utf-8") as f:
                    self.summary = f.read()
            with open(os.path.join(tmp, "mutate"), encoding="utf-8") as f:
                self.patterns = f.read().splitlines()

    def write(self, path, content):
        full = os.path.join(self.repo, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as f:
            f.write(content if isinstance(content, bytes) else content.encode("utf-8"))

    def tests(self, path, code):
        """Whether Stryker would test a mutant of `code`, which must occur once in the file."""
        text = self.after[path].removeprefix(BOM)
        assert text.count(code) == 1, (code, text)
        start = units(text[:text.index(code)])
        end = start + units(code)

        def matches(pattern):
            glob, spans = re.fullmatch(r"(.*?)((?:\{\d+\.\.\d+\})*)", pattern).groups()
            if not re.fullmatch(glob_regex(glob), os.path.join(self.repo, path)):
                return False
            spans = re.findall(r"(\d+)\.\.(\d+)", spans)
            return not spans or any(int(a) <= start and end <= int(b) for a, b in spans)

        includes = [p for p in self.patterns if not p.startswith("!")] or ["**/*"]
        excludes = [p[1:] for p in self.patterns if p.startswith("!")]
        return any(map(matches, includes)) and not any(map(matches, excludes))


class ChangedLineMutants(unittest.TestCase):
    def check(self, plan, path, tested=(), untested=()):
        for code, expected in [(c, True) for c in tested] + [(c, False) for c in untested]:
            with self.subTest(path=path, code=code):
                self.assertEqual(plan.tests(path, code), expected, "\n".join(plan.patterns))

    def test_encodings_and_line_endings(self):
        # Wide text before, on and after the changed line moves every later offset.
        text = ('// 日本語のコメント 😀\nclass Calc\n{\n    string A() => "東京" + "😀";\n'
                '    string B() => "大阪😀" + "x";\n    string C() => "京都" + "z";\n}\n')
        for name, encode in {
            "LF": lambda t: t,
            "CRLF": lambda t: t.replace("\n", "\r\n"),
            "BOM": lambda t: BOM + t,
            "BOM and CRLF": lambda t: BOM + t.replace("\n", "\r\n"),
            "no final newline": lambda t: t.rstrip("\n"),
        }.items():
            with self.subTest(name):
                plan = Plan({"Calc/Calc.cs": encode(text.replace('"x"', '"y"'))}, {"Calc/Calc.cs": encode(text)})
                self.check(plan, "Calc/Calc.cs", ['"大阪😀" + "x"', '"x"', 'string B() => "大阪😀" + "x";'],
                           ['"東京" + "😀"', 'string A() => "東京" + "😀";', 'string C() => "京都" + "z";', '"z"'])

    def test_bom_with_code_at_line_starts(self):
        text = BOM + "int a = 1;\nint b = 2;\nint c = 3;\n"
        plan = Plan({"Calc/Calc.cs": text.replace("2", "4")}, {"Calc/Calc.cs": text})
        self.check(plan, "Calc/Calc.cs", ["int b = 2;"], ["int a = 1;", "int c = 3;"])

    def test_mutant_spanning_changed_and_unchanged_lines(self):
        text = "class Calc\n{\n    int A()\n    {\n        return 1\n            + 2;\n    }\n    int B() { return 3; }\n}\n"
        plan = Plan({"Calc/Calc.cs": text.replace("+ 2", "- 2")}, {"Calc/Calc.cs": text})
        self.check(plan, "Calc/Calc.cs", ["1\n            + 2", "{\n        return 1\n            + 2;\n    }"],
                   ["{ return 3; }"])

    def test_first_last_and_several_lines(self):
        before = "".join(f"int v{i} = {i};\n" for i in range(6))
        after = before.replace("= 0", "= 10").replace("= 3", "= 13").replace("= 5", "= 15")
        plan = Plan({"Calc/Calc.cs": before}, {"Calc/Calc.cs": after})
        self.check(plan, "Calc/Calc.cs", ["int v0 = 10;", "int v3 = 13;", "int v5 = 15;"],
                   ["int v1 = 1;", "int v2 = 2;", "int v4 = 4;"])

    def test_added_and_renamed_files_are_all_changed(self):
        plan = Plan({"Calc/Old.cs": CALC}, {"Calc/New.cs": CALC, "Calc/Added.cs": CALC_B})
        self.check(plan, "Calc/New.cs", ["1 + 1", "3 + 3"])
        self.check(plan, "Calc/Added.cs", ["1 + 1", "2 - 2"])

    def test_unchanged_files_and_tests_are_left_out(self):
        test = {"Calc.Tests/CalcTests.cs": CALC}
        plan = Plan({"Calc/Calc.cs": CALC, "Calc/Same.cs": CALC, **test},
                    {"Calc/Calc.cs": CALC_B, "Calc/Same.cs": CALC, "Calc.Tests/CalcTests.cs": CALC_B})
        self.check(plan, "Calc/Calc.cs", ["2 - 2"], ["1 + 1"])
        self.check(plan, "Calc/Same.cs", [], ["1 + 1", "2 + 2"])
        self.check(plan, "Calc.Tests/CalcTests.cs", [], ["2 - 2"])

    def test_same_file_name_further_down(self):
        plan = Plan({"Calc.cs": CALC, "src/Calc.cs": CALC}, {"Calc.cs": CALC, "src/Calc.cs": CALC_B})
        self.check(plan, "src/Calc.cs", ["2 - 2"], ["1 + 1"])
        self.check(plan, "Calc.cs", [], ["2 + 2"])

    def test_caller_mutate_list_still_applies(self):
        before = {f"Calc/{n}.cs": CALC for n in ("Calc", "Shell", "Other")}
        after = {f"Calc/{n}.cs": CALC_B for n in ("Calc", "Shell", "Other")}
        for name, mutate in {"include and exclude": ["**/*.cs", "!**/Shell.cs"], "exclude only": ["!**/Shell.cs"]}.items():
            with self.subTest(name):
                plan = Plan(before, after, mutate)
                self.check(plan, "Calc/Calc.cs", ["2 - 2"], ["1 + 1"])
                self.check(plan, "Calc/Shell.cs", [], ["2 - 2"])
        plan = Plan(before, after, ["**/Calc.cs"])
        self.check(plan, "Calc/Calc.cs", ["2 - 2"])
        self.check(plan, "Calc/Other.cs", [], ["2 - 2"])

    def test_odd_paths(self):
        for path in ("Calc/日本 語.cs", "Calc/a[1]*?.cs", 'Calc/q"uote.cs', "Calc/{1..2}.cs"):
            with self.subTest(path):
                plan = Plan({path: CALC, "Calc/Same.cs": CALC}, {path: CALC_B, "Calc/Same.cs": CALC})
                self.check(plan, path, ["2 - 2"], ["1 + 1", "3 + 3"])

    def test_file_git_calls_binary_is_all_changed(self):
        plan = Plan({"Calc/Wide.cs": CALC.encode("utf-16")}, {"Calc/Wide.cs": CALC_B.encode("utf-16")})
        self.assertIsNone(plan.skip)
        self.assertFalse([p for p in plan.patterns if "Wide.cs" in p], plan.patterns)

    def test_skips_without_changed_product_lines(self):
        base = {"Calc/Calc.cs": CALC, "Calc.Tests/CalcTests.cs": CALC, "README.md": "a\n", "Calc/Calc.csproj": "a\n"}
        for name, after in {
            "tests only": {**base, "Calc.Tests/CalcTests.cs": CALC_B},
            "docs only": {**base, "README.md": "b\n"},
            "project file only": {**base, "Calc/Calc.csproj": "b\n"},
            "lines only deleted": {**base, "Calc/Calc.cs": CALC.replace("    int B() => 2 + 2;\n", "")},
            "file deleted": {k: v for k, v in base.items() if k != "Calc/Calc.cs"},
        }.items():
            with self.subTest(name):
                plan = Plan(base, after)
                self.assertIn("no lines of C# product code", plan.skip or "")
                self.assertIn(plan.skip, plan.summary)
        plan = Plan(base, {**base, "Calc/Calc.cs": CALC_B})
        self.assertIsNone(plan.skip)
        self.assertEqual(plan.summary, "")

    def test_tests_follow_revert_tests(self):
        plan = Plan({"spec/Calc.cs": CALC}, {"spec/Calc.cs": CALC_B}, checks="revert_tests=spec/*\n")
        self.assertIsNotNone(plan.skip)


if __name__ == "__main__":
    unittest.main()
