# argo-pr-risk-index

Scores every pull request **0–100** for risk from five signals, posts the breakdown on
the PR, labels it, and (in `enforce` mode) decides how many human approvals it needs
and whether it can auto-merge. Each repo tunes it with one file, `.github/pr-risk-instructions.yml`
(or `.github/pr-risk.yml`, which still works).

```
PR opened / pushed ──► score from the diff ─────────────┐
Copilot reviews   ──► re-run: re-score with AI signal ──┼──► comment + risk:* label + pass/fail check
Person approves   ──► re-run: re-count approvals ───────┘        └─► auto-merge on/off (enforce mode)
```

## The five signals

Each is scored 0–100% and weighted; the weighted total is the score.

| Signal | Default weight | Measures |
| --- | ---: | --- |
| `size` | 0.20 | Lines added, plus deleted lines at `deletion_weight` (25%), on a log scale between `low_lines` and `high_lines`. Lockfiles etc. ignored. Lines from the author's PRs auto-merged in the last `recent_window_hours` (24) count too |
| `surface_area` | 0.15 | Files changed, and how many top-level `areas` are touched |
| `critical_files` | 0.30 | Highest % of any changed file, from the repo's `paths` map (auth, infra, money, CI). Per file, the first matching pattern wins |
| `deploy_blast_radius` | 0.15 | Highest % of any changed file: what a merge actually deploys. Per file, the first matching pattern wins |
| `validation` | 0.20 | Starts at `baseline`. Changed tests lower it in proportion to the code files they're named after; a clean AI review lowers it; each open AI review thread raises it. 0 when no code changed |

Weights are relative, so they don't have to add up to 1.

### Which tests count

A test file counts for a code file when it is named after that file (`test_foo.py`,
`foo_test.go`, `foo.test.ts`, `foo.spec.js`, `FooTest.java` all count for `foo.*`) or after a
folder the code file is in (`test_auth.py` counts for `src/auth/login.py`). With 3 code files
and tests for 1 of them, validation drops by a third of `tests_changed_with_code`. A test change
that only adds blank lines, re-indents, moves or deletes lines doesn't count. Set
`validation.match_tests: false` to let any changed test count for all the code.

### Splitting a change into small PRs

Size also counts the lines of the author's other PRs merged in the last `recent_window_hours`
from a tier that auto-merges (found by their `risk:*` label). So a large change split into small
PRs to skip review reaches a tier that needs a person once enough of it has auto-merged. Set
`recent_window_hours: 0` to turn this off.

### How to lower the score

The comment ends with up to three suggestions, biggest saving first, each worked out by
re-scoring the PR with that change made. The suggestions it can give:

- **Split out the riskiest files:** the files setting the critical (or blast radius) score go in their own PR, and the comment shows what both PRs would score.
- **Split out docs and non-code files:** they move to their own PR.
- **Add tests alongside the code.**
- **Get a clean AI review, or resolve its open threads:** this assumes the best case, a clean review with no open threads.
- **Keep the PR under `low_lines`.**

## Tiers

The first tier whose `max` is at or above the score applies:

| Score up to | Tier | Human approvals | AI review | Auto-merge |
| ---: | --- | ---: | --- | --- |
| 5 | none | 0 | no | yes |
| 15 | low | 0 | clean review of the latest commit (or 1 approval instead) | yes |
| 60 | medium | 1 | no | no |
| 100 | high | 2 | no | no |

### A minimum tier for critical paths

The score is a weighted average, so one file can only move it so far: a 10-line change to
`src/auth` scores around 40–50, the same tier as a typo fix without tests. `critical_files.min_tier`
maps a glob to the lowest tier a PR touching it can be in, whatever its score:

```yaml
signals:
  critical_files:
    min_tier:
      "src/auth/tests/**": none    # first matching pattern wins per file
      "src/auth/**": high
```

The comment then says which files raised the tier.

Approvals count only from people with at least `approvals.required_permission` (`write` by
default) on the repo, looked up through the API for each reviewer, never the PR author, bots
or the AI reviewer, using each person's latest decisive review. (An org member with read
access doesn't count.) An outstanding "Request changes" always blocks.
`approvals.max_required` caps the number for small teams.

If the action switched auto-merge on and the PR stops qualifying (say a later push takes it
into a tier that needs a person), it switches auto-merge off again. Auto-merge that a person
switched on is left alone.

## How the AI reviewer fits in (GitHub Copilot)

Copilot's review never counts as an approval here, even when it leaves an "Approve" review:
the tiers decide how many people must approve. It feeds the score instead:

- **Copilot reviewed the PR's latest commit and every thread is resolved or outdated:** validation risk drops by `ai_review_clean` (−30 by default). A review of an earlier commit doesn't count, so code pushed after Copilot looked is never treated as reviewed. If the threads can't be read, the review doesn't count.
- **Each open Copilot thread:** adds `ai_comment_each` (+10), capped at `ai_comment_cap`.
- **The `low` tier** (`require_ai_review: true`) passes, and in enforce mode auto-merges, only once Copilot has reviewed the latest commit and left no open threads. One human approval also does instead. So a low-risk PR goes:

  ```
  push ──► Copilot reviews ──► threads open? ──yes──► fix or resolve them ──► push / re-run
                                    │
                                    no
                                    ▼
                       check passes ──► auto-merge (once all checks pass)
  ```

  A later push switches auto-merge off again until Copilot has reviewed the new commit.

The scoring itself never asks the AI for a number. Size, critical files and blast radius
are measured from the diff, so Copilot liking a change can't make a risky one look safe.

Setup per repo (or once for the org):

1. **Turn on Copilot review:** in Settings → Rules → Rulesets, add a branch ruleset for the default branch with **"Automatically request Copilot code review"**, and tick its option to review new pushes. The low tier needs that option: without it, a PR pushed to after Copilot's first review waits for a human approval.
2. **Tell Copilot what matters:** add `.github/copilot-instructions.md` saying what matters in that repo. Its comments become sharper, and so does the signal.
3. **Check Copilot's reviewer name:** after the first Copilot review, check its login in the action log. It should match one of `ai_review.reviewers` (compared without `[bot]` and ignoring case).

**Waiting for Copilot.** GitHub holds workflow runs that Copilot's own review triggers until a
person approves them, so the re-score workflow can't pick up Copilot's review by itself. Set
`ai_review.wait_minutes` (e.g. 10) and the run started by a push waits for Copilot instead:
when Copilot hasn't reviewed the PR's latest commit and a clean review would put the PR in a
tier that needs one (low), the run polls every 15 seconds until it has, then scores with the
review counted.
This uses runner minutes while it waits (Copilot usually takes 1–3 minutes), but only when a clean review would put the PR in that tier.
that tier. A new push cancels a run that is still waiting.

The re-score workflow still re-runs the check when a person reviews. GitHub Actions has no
trigger for a thread being resolved: resolving Copilot's threads without pushing shows up on
the next push or review, or when you re-run the check.

## Adding it to a repo

1. **Allow the action:** the repo is public, so any repo can use it. If your organization only allows selected actions, add `argodevops/argo-pr-risk-index@*` to its allowed list.
2. **Add the workflows:** copy [`examples/workflow.yml`](examples/workflow.yml) to `.github/workflows/pr-risk.yml`, and [`examples/rescore-workflow.yml`](examples/rescore-workflow.yml) to `.github/workflows/pr-risk-rescore.yml`. See [Why two workflows](#why-two-workflows).
3. **Add the config:** copy [`examples/pr-risk-instructions.yml`](examples/pr-risk-instructions.yml) to `.github/pr-risk-instructions.yml`, then edit the paths and thresholds. Anything you leave out comes from [`pr_risk/default-config.yml`](pr_risk/default-config.yml).
4. **Run it in advisory mode first:** leave `mode: advisory` for a couple of weeks and compare the scores with your own judgement.
5. **Switch to enforce:**
   - set `mode: enforce`;
   - in the repo's branch ruleset, set required approvals to **0** and add the `pr-risk` job as a **required status check** (the check now decides how many approvals a PR needs);
   - make `.github/workflows/` need a code owner: add it to `CODEOWNERS` and turn on **Require review from Code Owners** in the same ruleset. A required check is matched by name, so otherwise a PR could add its own workflow with a job called `pr-risk` that always passes;
   - turn on **Settings → General → Allow auto-merge**;
   - pass a `merge-token`.

### Why auto-merge needs its own token

A merge made with `GITHUB_TOKEN` doesn't start `push` workflows, so a repo that deploys on
merge to `main` would silently not deploy. Give the action a GitHub App installation token
(e.g. from `actions/create-github-app-token`) or a fine-grained token with Pull requests:
write and Contents: write as `merge-token`. Without one, eligible PRs are reported but not
auto-merged.

### The config can't be loosened by the PR it judges

The config is always read from the PR's **base** branch. A PR that changes
`.github/pr-risk-instructions.yml`, `.github/pr-risk.yml` or the workflow scores 100% on critical files
(`overrides.protect_config`), and the new settings only apply once it has merged.

### Why two workflows

A `pull_request` workflow runs the PR's own copy of the workflow file, so a PR could change
it (to `mode: advisory`, or to a step that just passes) and pass its own check. The scoring
workflow uses `pull_request_target` instead, which always runs the base branch's copy. That is
safe because the action never checks out or runs the PR's code.

Reviews have no `pull_request_target` trigger. So the re-score workflow, on a review, doesn't
score anything: with `rescore: true` it re-runs the latest `pr-risk.yml` run for the PR, which
reads the new review. A PR can edit the re-score workflow, but it doesn't produce the required
check, so that gains it nothing. Its job must not be called `pr-risk`.

## Options

Everything is in [`pr_risk/default-config.yml`](pr_risk/default-config.yml) with comments.

The most used options:

- **`signals.critical_files.paths` and `signals.deploy_blast_radius.paths`:** map a glob to a %.
  - In globs, `**/` matches any folders (or none), `**` matches anything, and `*` matches within one folder.
  - **For each file, the first pattern that matches wins**, so list specific paths before broad ones (e.g. `"app/tests/**": 0` before `"app/**": 70`). The PR then scores its riskiest file.
  - A repo's map replaces the default map; it doesn't add to it.
  - Renamed files match on both their old and new names.
- **`signals.critical_files.min_tier`:** the lowest tier for a PR touching a path (see above).
- **`signals.validation.test_paths` and `non_code_paths`:** which changed files count as tests, and which need no tests at all. `match_tests` chooses whether a test only counts for the code it's named after.
- **`signals.size.deletion_weight` and `recent_window_hours`:** how much a deleted line counts, and how far back the author's auto-merged PRs count towards size.
- **`tiers`:** the score bands, with the approvals, AI review and auto-merge setting for each.
- **`ai_review.wait_minutes`:** how long a low-tier PR's run waits for Copilot's review (see above). 0 = don't wait.
- **`approvals.required_permission`:** `write` (default) or `admin`.
- **`approvals.max_required` and `approvals.count_stale`:** cap the approvals needed, and choose whether an approval given on an earlier commit still counts.
- **`overrides.force_review_label`:** anyone can add this label (default `needs-review`) to push a PR into the first tier that needs a person.
- **`overrides.never_auto_merge_authors`:** authors whose PRs are never auto-merged.

Action inputs:

| Input | Default | Use |
| --- | --- | --- |
| `github-token` | `github.token` | Read the PR, write the comment and label |
| `merge-token` | empty | Switch on auto-merge (see above) |
| `config-path` | `.github/pr-risk-instructions.yml`, else `.github/pr-risk.yml` | Config file, read from the base branch |
| `workflow-path` | `.github/workflows/pr-risk.yml` | The scoring workflow: changing it counts as critical, and `rescore` re-runs it |
| `mode` | from config | `enforce` to enforce even if the config says `advisory`. It can't turn enforce off |
| `comment` | `true` | Post/update the PR comment |
| `rescore` | `false` | On a review: re-run the scoring workflow instead of scoring (needs `actions: write`) |

Outputs: `score`, `tier`, `satisfied` and `json` (the full breakdown), for stats jobs or later steps.

## Developing

```bash
pip install -r requirements.txt pytest
python -m pytest -q
```

The code is split into:

- **`pr_risk/scoring.py`:** pure scoring with no network calls, so it can be tested with plain data;
- **`pr_risk/config.py`:** loading and validating the config;
- **`pr_risk/report.py`:** the PR comment;
- **`pr_risk/github.py`:** the REST/GraphQL client;
- **`pr_risk/main.py`:** ties them together for the Action.

## Releasing

Versions follow [semantic versioning](https://semver.org). Repos pin the major tag (`@v1`) and
get every release in it; pin a full version (`@v1.2.0`) or a commit SHA to stay on one.

- **Major (v2.0.0):** a repo has to change something: its workflows, its action inputs, or a
  config that used to load now fails.
- **Minor (v1.1.0):** new options or signals, or scoring changes that make the same PR land in a
  different tier. Existing configs keep working; say in the changelog how scores move.
- **Patch (v1.0.1):** fixes that don't change scores or tiers for a correct config.

To release:

1. On `main`, add a `## X.Y.Z` section to [`CHANGELOG.md`](CHANGELOG.md).
2. Tag that commit and push the tag:

   ```bash
   git tag vX.Y.Z && git push origin vX.Y.Z
   ```

3. The [release workflow](.github/workflows/release.yml) checks the tag is on `main` and the
   changelog has the version, runs the tests, moves `vX` to the new tag and publishes the
   GitHub release with the changelog section as its notes.
4. To list the release on the GitHub Marketplace, edit it on GitHub and tick **Publish this
   Action to the GitHub Marketplace** (there's no API for this).
