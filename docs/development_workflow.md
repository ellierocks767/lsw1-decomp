# Development Workflow

How changes get from a branch to `main`. Build setup lives in [README.md](../README.md); C verification and promotion
live in [C matching](code_matching_workflow.md).

## Repositories

| Remote | Role |
|--------|------|
| [GitHub `ellierocks/lsw1-decomp`](https://github.com/ellierocks/lsw1-decomp) | Primary. All pushes go here; CI runs here. |

## Branches and pull requests

- `main` changes only through merged pull requests.
- `next_target.py --by-unit` recognizes `t3/sprint-<unit-leaf>` branches to skip
  occupied units. Other branch names and cross-unit work need direct overlap checks.

If GitHub SSH fails with `Permission denied (publickey)` while `gh` is authenticated,
use `python3 tools/git_origin.py fetch origin` or
`python3 tools/git_origin.py push -u origin HEAD`. The wrapper retries that specific
failure over HTTPS using the current `gh` login, with command-local configuration;
it does not change origin or stored credentials. Other failures remain failures.
`sprint_finish.py` uses this wrapper for its bounded fetch.

Binary tool downloads replace a completed temporary file atomically, so a running
shared `wibo` is never truncated and failed downloads retain the installed binary.
Finish initial setup before sweeping; archive extraction still needs a quiet toolchain.

## Checks

Portable checks need no retail input and run in CI on every PR:

```sh
python3 -m compileall -q configure.py tools tests
python3 -m unittest discover -s tests
python3 configure.py
mkdir -p artifacts && python3 tools/symbols_to_map.py --all --output artifacts/GL5E4F.map
bash -n build.sh tools/build_patched_dtk.sh tools/orig_crypt.sh
```

Retail checks need the original DOL at `orig/GL5E4F/sys/main.dol`, which must match
SHA-1 `95cca08a19224775d1a8d6cc64601fb7d0080981`:

```sh
bash build.sh                          # verify input, build tools, split, compile, report
python3 tools/matching_progress.py     # objdiff matching summary
```

Run the retail checks locally when a change touches splitting, configuration,
compiler wiring, candidate sources or the report. Pure tooling changes need only the
portable checks. Documentation-only changes need local link validation,
migrated-content preservation review and `git diff --check`, without unrelated
software builds. Required current-head CI still applies.

Before proposing a C candidate for matching, verify it with `tools/verify_fn.py`
(see [code matching workflow](code_matching_workflow.md)). A candidate is not linked
into the build until it matches.

## Continuous integration

| Job | Workflow file | Runs on | Purpose |
|-----|---------------|---------|---------|
| `changes` | `.github/workflows/build.yml` | push to `main`, PRs | Fast docs-only path filter so `tooling` and `retail` run in parallel |
| `tooling` | `.github/workflows/build.yml` | push to `main`, PRs | Portable checks above (parallel Python unit tests, configure, symbol map, shell syntax) |
| `retail` | `.github/workflows/build.yml` | push to `main`, same-repo PRs, dispatch | Decrypts the DOL with `ORIG_KEY`, runs `bash build.sh` with a cached `dtk_patched` binary, runs verifier tests (`VERIFY_FN_REQUIRE_RETAIL=1`), and uploads both `dashboard-progress` and `GL5E4F_report` for decomp.dev |
| `progress` | `.github/workflows/build.yml` | successful main push or main dispatch | Publishes allowlisted [website statistics](progress_site.md), history and the README image to `progress-data` |
| `build-map` | `.github/workflows/generate-map.yml` | changes to symbols or map tooling | Uploads the Dolphin map |

Fork PRs have no `ORIG_KEY`, so `retail` is skipped there without failing.

A PR is ready when its required checks succeed on its current head; skipped or
cancelled required checks are not success.

## Worktree cleanup

Sprint research (parked `status.md` notes, candidates, permuter outputs) lives in each
worktree's ignored `work/`, so it must not be lost when the worktree goes. After a merge,
run from any checkout:

```sh
python3 tools/worktree_cleanup.py                 # dry run
python3 tools/worktree_cleanup.py --apply --remote
```

It copies the `work/` of every merged, clean worktree idle for 6 hours or more (`--min-idle`) to the
main checkout's `work/archive/worktrees/NAME/` before running `git worktree remove`. It then
deletes local and `origin` branches merged into `origin/main` that no worktree uses, and rebuilds
`work/archive/worktrees/INDEX.md`: every parked or plateaued function with its state on main,
permuter base→best score and status note. Unmerged or dirty worktrees are kept. Pass
`--keep PATH_OR_BRANCH` for one whose thread is still active. Start the next sprint on a parked
function from `INDEX.md` rather than from an old worktree.

`--audit` is read-only apart from `INDEX.md`: one row per worktree (prunable or missing ones
flagged) with branch, commits ahead of `origin/main` by patch equivalence (squash and
cherry-pick merges count as merged) and behind it, uncommitted paths, commits not on the
upstream, idle hours and parked notes, then a "needs attention" list of dirty worktrees,
unpushed unmerged commits and unmerged branches whose upstream is gone. It does not fetch
unless given `--fetch`. `--audit` and `--index-only` also index parked notes still in live
worktrees, as `live:NAME` rows with absolute paths.

## Secrets

`ORIG_KEY` is the passphrase for `orig/GL5E4F/sys/main.dol.enc`. It is set as an
Actions secret on GitHub, the only forge that runs the retail job. Never commit the decrypted DOL,
and never print the key in logs. Rotation steps are in
[key rotation](#key-rotation).

## Matching evidence

The [matching tools](code_matching_workflow.md#measure-and-iterate) retain experiment
evidence; the [sprint record example](sprint_workflow.md#records) shows a PR summary. PRs
retain the baseline, best attempt, target addresses and exact verification
commands, promoted bytes and remaining limits. Local experiment snapshots stay
under ignored `work/`; include a
concise explanation of what improved and whether any bytes were promoted.

Symbol naming and matched code are separate measures. Naming (`config/GL5E4F/symbols.txt`)
moves quickly from donor evidence. Matched code is what the objdiff report and decomp.dev
measure. Report both, and state which one a change affects.

Donor projects (CrashWOC, the LSW1 and LSW2 Mac builds) are evidence, not sources to copy.
Project code is written from analysis of this binary, and no original game code or assets
are committed.

## Reports and splitter maintenance

The GitHub `retail` job uploads `build/GL5E4F/report.json` as `GL5E4F_report`.
decomp.dev consumes the latest successful `main` artifact. This measures objdiff
matched code, with strict relocation comparison (`functionRelocDiffs=all`),
separately from naming progress. Generating a report does not require a matching
whole-DOL checksum.

`tools/build_patched_dtk.sh` builds the pinned DTK commit with the patch in
`tools/patches/`. The patch tolerates ProDG exception tables and the target
symbol map. Do not substitute a release tag or unpatched splitter; see
[build configuration](build_config.md#splitter-and-startup-constraints).

Maintainers configure `ORIG_KEY` as an Actions secret on GitHub. Public
reporting additionally requires repository registration at decomp.dev and its
GitHub App for workflow-completion webhooks. The `GL5E4F-dolphin-map` artifact
comes from the separate GitHub map workflow.

### Key rotation

With the replacement `ORIG_KEY` supplied securely in the environment, run:

```sh
bash tools/orig_crypt.sh encrypt
```

Commit the new `orig/GL5E4F/sys/main.dol.enc`, then update the Actions secret on
GitHub. `orig_crypt.sh` checks the retail SHA-1 before encrypting and after
decrypting. Keep plaintext retail input and passphrases out of commits and logs.

## Automatic README progress

The README shows `progress.svg` from the `progress-data` branch. The `retail` job draws it with
`tools/progress_svg.py` from the exported snapshot and `symbols.txt`, on pull requests too, and the
`progress` job publishes it beside [the website's `progress.json`](progress_site.md#publication)
after a successful `main` build. Missing or impossible counts fail rather than publishing zeros.

CI never writes to `main`: its ruleset requires checks that a workflow's own commit cannot satisfy.

To draw it locally after `bash build.sh`:

```sh
python3 tools/export_progress.py --output work/progress.json
python3 tools/progress_svg.py work/progress.json --output work/progress.svg
```
