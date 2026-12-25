# buildingway-ci

Shared GitHub Actions for Dalamud plugin projects: reusable workflows that a project calls from
thin caller workflows, and the composite action they use to install a pinned Dalamud.

| Workflow | Jobs (check names are `<caller job> / <job>`) | Inputs |
|---|---|---|
| `test.yml` | `test`; `revert-check` on pull requests (informs only; don't require it) | `test-project` (required), `revert-check` (default true), `dotnet-version` |
| `pr-build.yml` | `build`: format check, Release build, plugin artifact | `plugin` (required), `dotnet-version` |
| `workflow-lint.yml` | `actionlint`, `zizmor` | none |
| `release.yml` | `test`, `tag`, `build`, `publish`: run the tests, then tag main's `<Version>`, build, GitHub release, repo.json PR | `plugin` (required), `test-project` (required), `channel`, `checks`, `dotnet-version` |
| `pr-size.yml` | `size` on pull requests: fails a PR over `max-lines` changed lines, lockfiles left out (require it; no override label); passes on other events | `max-lines` (default 2000), `exclude` |
| `changelog.yml` | `changelog` on pull requests: fails when plugin code changed but the changelog didn't (informs only; skipped for the `no-changelog` label and Dependabot) | `paths` (required), `changelog` (default `CHANGELOG.md`) |
| `mutation.yml` | `mutation`: Stryker.NET with one test runner per core unless `stryker-config.json` sets `concurrency`; pull requests test only mutants touching changed product lines, and skip Stryker when there are none, unless labelled `mutation`. `mutation-check` on those changed-line runs: fails when a mutant survived or no test reaches it (shows red, but don't require it). `kill-report` on pull requests: which new and changed tests kill mutants on the changed lines, joined with `test.yml`'s revert-check (informs only) | `test-project` (required), `buildingway-project`, `mutation-check` (default true), `kill-report` (default true), `dotnet-version` |
| `plogon-build.yml` | `plogon-build`: the plugin built offline the way Plogon builds it for D17, from nuget.org packages only (what it copies from Plogon is in its comments) | `project-dir` (required), `sdk-version`, `force-packages` |
| `security-scan.yml` | `vulnerable-packages`: `dotnet list package --vulnerable --include-transitive`; `secrets`: gitleaks over the PR's commits, or all history on other events. Both inform only (warnings and a summary table, never a failure on a finding); don't require them | `project` (default: the solution in the root), `dotnet-version` |
| `weekly-due.yml` | `due` on a weekly schedule: whether a file the caller's checks read has changed since the branch was last tested (see [below](#testing-main-weekly)); skipped on other events | `paths` (default all), `ignore` (default top-level and `docs/` Markdown, `.gitignore`, the PR template) |

| Action | Does |
|---|---|
| `.github/actions/install-dalamud` | Installs the Dalamud pinned in the project's `.github/dalamud.env` (see the comment in its `action.yml`), by default where Dalamud.NET.Sdk finds it on Windows, or into the directory in its `path` input |

## Using them

Pin each to a full commit SHA with the tag in a comment, so Dependabot's `github-actions`
updates propose new versions as PRs:

```yaml
# .github/workflows/test.yml in the plugin repo
name: Tests
on:
  pull_request:
    branches: [ main ]
  schedule:
    - cron: '23 5 * * 1'
  workflow_dispatch:
permissions:
  contents: read
  packages: read
jobs:
  due:
    permissions:
      actions: read
      contents: read
    uses: Cellar-Mander/buildingway-ci/.github/workflows/weekly-due.yml@<sha> # v0.13.0
  test:
    needs: due
    if: ${{ !cancelled() && needs.due.outputs.due != 'false' }}
    uses: Cellar-Mander/buildingway-ci/.github/workflows/test.yml@<sha> # v0.1.0
    with:
      test-project: MyPlugin.Core.Tests
```

The caller's `permissions:` caps what the called jobs get. `changelog.yml`,
`pr-size.yml`, `workflow-lint.yml` and `plogon-build.yml` need only `contents: read`; `test.yml`, `pr-build.yml`, `mutation.yml` and `security-scan.yml`
also need `packages: read` (see below), or the run fails to start. `mutation.yml` also needs
`actions: read`: its `kill-report` reads the revert-check artifact from the caller's Tests run. A workflow that builds the plugin itself (a release, say) can use the action
directly after checking out:

```yaml
    - uses: Cellar-Mander/buildingway-ci/.github/actions/install-dalamud@<sha> # v0.1.0
```

`changelog.yml` and `mutation.yml` read the caller's pull request labels, so the caller must
trigger on the label events (`labeled`, plus `unlabeled` for the changelog) and the repo needs the
`no-changelog`, `mutation` and `mutation-followup` labels (`buildingway setup-repo` creates them). Keep the caller's own triggers: `workflow_dispatch` for full
mutation runs on demand, and a path filter naming the code under test.

On pull requests `mutation.yml` gives Stryker only the mutants that touch a product line changed
against the base branch, within the `mutate` list in `stryker-config.json` (which must be JSON
without comments). It skips Stryker, and the run summary says so, when the PR adds or changes no
lines of C# product code. Tests and product are split as for the kill report below. A PR run
therefore can't show a weakened or deleted test that stops catching mutants in unchanged code; label
such a PR `mutation`, or start a full run by hand.

After a changed-line run, `mutation-check` fails when a mutant on the changed lines survived, when no test
reaches one, or when there is no readable report. Timeouts, mutants that don't compile and suppressed
ones don't count. It lists the survivors in its log and the run summary
(`dotnet buildingway mutant-triage check`, so it needs `Buildingway.Tools` 0.7.0 or later; pass
`mutation-check: false` without it). It is meant to be seen, not to block: don't make it a required
check, since mutation results are only weak evidence of real faults. To let a PR's survivors through,
for code copied from another repository, say, a maintainer adds the label `mutation-followup` and
re-runs the failed job, which takes a minute, not a whole mutation run. In a private repo the re-run
can't see the new label; the next push does. Full runs are never judged.

`security-scan.yml` reports presence, not exposure: a vulnerable package may never be reached
from the plugin's code, and many secret matches are test fixtures. Advisories appear without code
changes, so add a weekly `schedule` to the caller. To accept a false positive, put the fingerprint
from the `secrets` summary in `.gitleaksignore` at the repo root, with a `#` comment saying why.

`test.yml`'s `revert-check` runs `dotnet buildingway revert-check`, so the caller's
`.config/dotnet-tools.json` must list `Buildingway.Tools`
([buildingway-tools](https://github.com/Cellar-Mander/buildingway-tools)); set
`revert-check: false` if it doesn't, and pass `kill-report: false` and `mutation-check: false` to
`mutation.yml` too.

`mutation.yml`'s `kill-report` joins the mutation report with the revert-check verdicts that
`test.yml` uploads for the same commit (`dotnet buildingway mutant-triage tests`), waiting up to 20
minutes while a revert-check job for that commit is unfinished (no other jobs or workflows). A
passed revert-check job with no verdicts had nothing to prove, and the kill report says so. It needs `Buildingway.Tools` 0.2.0 or later (for
`revert-check --json` and `mutant-triage tests`) and the `json` reporter in `stryker-config.json`.
It runs only on changed-line runs, where Stryker runs every test against each mutant
(`--disable-bail`) so the report names all its killers; it says why and passes when either report
is missing. That costs about a fifth more Stryker time, so Stryker keeps bailing, and the kill
report says why it skipped, when it can have nothing to join: Stryker was skipped, the PR changes no test files or only
test files (split as revert-check splits them, including `revert_tests=` and `revert_docs=` in
`.claude/checks`; docs, `.claude/` and `.github/` count as neither), or
the caller passes `kill-report: false`. It doesn't check, as revert-check does, that a test
function changed, so a PR that changes only test helpers still pays and gets no kill report.
`Buildingway.Tools` itself can't list itself in its tool manifest, so it passes
`buildingway-project: Buildingway.Tools`, and `mutation-check` and `kill-report` run the tool the PR
builds instead.

`Buildingway.Tools` and the `Buildingway.Build` MSBuild SDK
([buildingway-build](https://github.com/Cellar-Mander/buildingway-build)) come from GitHub
Packages, which needs a token even for public packages. Every job that restores, builds or
formats the caller's projects (`test.yml`, `pr-build.yml`, `mutation.yml` and `release.yml`'s
build) passes `github.token` for a feed the caller's `nuget.config` names `buildingway` (see
buildingway-tools' README). So the caller must grant `packages: read`, and each package's
settings must give the caller's repo Read under "Manage Actions access". That grant also lets
Dependabot update them. A caller without these packages loses nothing by granting it.

## Testing main weekly

A run on every merge to main mostly repeats the pull request's run on the same files. The example
above runs weekly instead, and not at all in a week without changes that its checks could fail on.
A fault that shows only on main is then found up to a week later.

`weekly-due.yml` compares main with the commit of the newest run of the calling workflow there that
got a runner, whether it passed or not. Give a workflow that reads only some files their `paths`,
such as `.github/**` for a lint of the workflows. A manual run always runs everything:
`gh workflow run test.yml --ref main`.

- Use both lines, `needs: due` and the `if:`, on every other job. On a pull request `due` is
  skipped, and without the `if:` a job that needs it would be skipped too. Check names don't change.
- A weekly run that had nothing to test is green, and its other jobs show as skipped.
- In a public repo GitHub turns schedules off after 60 days without activity. Turn it on again
  under Actions, or with `gh workflow enable`.

## release.yml

The caller runs on a pushed `v*` tag and on `workflow_dispatch` with a `channel` choice. It must
set `concurrency: release` at its top level (two runs would race on repo.json; the reusable
workflow can't set the same group without cancelling itself) and grant the four permissions
the jobs need:

```yaml
# .github/workflows/release.yml in the plugin repo
name: Release
on:
  push:
    tags: [ 'v*' ]
  workflow_dispatch:
    inputs:
      channel:
        description: Channel to publish main's <Version> to
        type: choice
        options: [ testing, stable ]
        default: testing
concurrency: release
permissions: {}
jobs:
  release:
    permissions:
      actions: write        # dispatches the required checks on the repo.json PR
      contents: write       # pushes the tag, the release and the repo.json branch
      packages: read        # Buildingway.* packages from GitHub Packages for the build
      pull-requests: write  # opens the repo.json PR
    uses: Cellar-Mander/buildingway-ci/.github/workflows/release.yml@<sha> # v0.2.0
    with:
      plugin: MyPlugin
      test-project: MyPlugin.Core.Tests
      channel: ${{ inputs.channel }}
```

It runs all of `test-project`'s tests (through `test.yml`) on the commit being released before
anything else, for stable releases, testing builds and hand-pushed tags alike. If they don't pass,
nothing is tagged, built or published.

The project needs `<plugin>/<plugin>.csproj` with `<Version>`, a Keep a Changelog `CHANGELOG.md`
with `## Unreleased` and `## <version>` sections, `.github/dalamud.env` for install-dalamud, and
in Settings → Actions → General "Allow GitHub Actions to create and approve pull requests".

`checks` lists the workflow files of every required check (default
`test.yml workflow-lint.yml pr-build.yml`). Pushes and PRs made with `github.token` start no
workflows, so the release dispatches these on the repo.json branch; a required check missing
from the list never reports and blocks the PR, so each needs `workflow_dispatch` too. A caller of
`pr-size.yml` adds its workflow to `checks`; it passes on a dispatch, as there is no PR to measure.

What each step guards against is in the comments in `release.yml`.

## Checking workflows locally

Install [actionlint](https://github.com/rhysd/actionlint) (with shellcheck) and
[zizmor](https://docs.zizmor.sh), then from the project's root run `actionlint && zizmor .`.
CI's zizmor config lives in `workflow-lint.yml`; it only disables rules, so a clean local run
means a clean CI run.

## Changing this repo

The reusable workflows pin this repo's own action to an earlier commit, since a reusable
workflow can't name the commit it runs from. To change the action: commit the change, then
bump the SHA in the workflows that use it in a later commit. The `self-pins` job fails while a
pin points at an older version of an action. Tag each release `vX.Y.Z` so Dependabot sees it.

`mutation.yml`'s "Plan kill report" step copies revert-check's split of a PR's files into tests and
product. The `kill-report-plan` job runs both over fixture branches and fails when they disagree,
against `buildingway-tools`' main. When either side changes, change the other to match and add a case
to `tests/kill_report_plan.py`. Its `KNOWN_DIFFERENCES` pins where they differ on purpose. To run it locally (needs PyYAML):
`REVERT_CHECK=../buildingway-tools/Buildingway.Tools/Scripts/revert-check python3 tests/kill_report_plan.py`.

`tests/mutation_check.py` runs `mutation.yml`'s "Mutation check" step over fixture reports with `mutant-triage` from
`buildingway-tools`' main, also in the `kill-report-plan` job. Locally:
`MUTANT_TRIAGE=../buildingway-tools/Buildingway.Tools/Scripts/mutant-triage python3 tests/mutation_check.py`.

`tests/weekly_due.py` (needs PyYAML and jq) runs `weekly-due.yml`'s step over a fixture repo.

`mutation.yml`'s "Plan mutants" step turns the changed lines into Stryker `--mutate` patterns.
`tests/changed_line_mutants.py` (also needs PyYAML) runs it over fixture changes and reads the
patterns by Stryker.NET 5.1's rules.
