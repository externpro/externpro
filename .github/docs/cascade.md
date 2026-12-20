# Waves and cascades

The coordinator workflow ([`cascade.yml`](../workflows/cascade.yml), plus the [`scripts/cascade/`](../../scripts/cascade/) driver) propagates change through the catalog's member repos in dependency order — either as a **sync wave** (merges only — every repo synced to a common externpro baseline: the submodule pin plus the externpro-managed files in the repo) or a **release cascade** (merges -> tags -> builds -> releases — each member's release cascading into the next dependency level). Scope ranges from the whole catalog (`seed=all`, `seed=syncs`) down to a single repo's dependents: a release published outside an active wave, or a manual `seed=name@tag`, waves only what builds on top of it. A single run of this propagation — from seed to fold — is a **wave**.

## Why it exists

A project that incorporates externpro consumes a snapshot: a set of member releases that were built against each other. When a low-level dependency (dep) publishes a new release, every member above it in the graph is now pinned to a stale baseline. Propagating that release by hand means — per repo, in dependency order — sync externpro, wait for checks, merge, tag, build, release, update the pin (the `set(xp_<pkg> …)` entry in `pros.cmake` recording which release the dep resolves to). Across a ~60-repo catalog that is days of serial toil, and ordering mistakes produce pins that were never actually built together.

A cascade automates the propagation as one coordinated pass:

- **Topological ordering**: a repo dispatches only after all of its deps have released, so every member builds against the *new* versions of its deps and the resulting pins are genuinely self-consistent.
- **End-to-end**: sync pull request (PR) -> checks -> merge -> `xpv*` tag -> build -> release -> pin fold, all event-driven; no human steps between the seed and the fold.
- **Capacity-aware**: hosted macOS runners are the fleet bottleneck, so queue-parked work parks visibly instead of churning, and only capacity-cancelled runs get re-queued.
- **Observable**: one tracking issue is the live dashboard — every row re-derived each pass, failures surface as `blocked` cells instead of silently stuck repos.
- **Recoverable**: abort folds the completed prefix (the members whose releases already landed) and the deps check against the default branch's pins (`depsMismatchCount` in the generated deps report) names the unhealed edges; seeding the last released dep re-waves just the aborted subtree.

The payoff: after a cascade folds, `pros.cmake` carries a snapshot where every member was built and released against the released versions of its own deps — a coherent baseline a consuming project can pick up without coordinating anything itself.

## Seeds

`cascade.yml` takes one `seed` input:

- `seed=syncs` — sync wave: every catalog repo gets an `xpsync-*` PR pinning the wave's baseline externpro commit. `release_tag` is off: merges dead-end (no tag, no build, no release).
- `seed=all` — release cascade: the coordinator forks a `cascade/catalog-*` **anchor** branch — the accumulation point for member pins, folded back to the default branch at wave end — and the whole catalog syncs onto it with `release:tag`.
- `seed=name@tag` — named seed: points at an *existing published release* (e.g. `fmt@xpv12.1.0.7`). The coordinator reads that release's attested externpro pin, forks `cascade/<name>-<tag>` from it, and waves only the seed's dependents — the computed dependent set is passed to the wave job as `WAVE_REPOS`.
- `repository_dispatch` `cascade-seed` — the automatic form: a member repo's `cascade-seed` job (in `xprelease.yml`) reports each published release. If the release's externpro gitlink (the `.externpro` submodule pointer at that tag) sits on a `cascade/*` branch the release counts as a cascade member; on the default branch it becomes a new named seed.

## The tracking issue

Each wave opens one tracking issue on the coordinator repo (`sync wave: catalog-…` or `cascade: <anchor>`) — the wave is *active* while that issue is open. Its body is a table of member rows — the wave's live state, fully re-derived on every pass:

- **Row states**: `queued` -> `dispatched` -> `in-flight` -> `ready` -> `synced` (sync waves) -> `released` (tag waves). Parked states: `waiting` (dependency-gated), `deferred-macOS` / `running-macOS` (only macOS work outstanding — sync-PR checks *or* a merged repo's tag build, queued vs on-runner), `stuck` (no checks ever appeared), `blocked` (real failure, merge conflict, or a dispatch that failed two passes running — still retried each pass, so fixing the cause self-recovers). In-motion states render as animated spinner icons; parked states stay static.
- **Columns**: `repo | level | state | sync PR | release | notes`. The notes cell leads with a compact build tally — `🟢N` green, `⚪N` pending, `🟡N` macOS queued, `🟠N` macOS on-runner, `🔴N` failed — for whichever build is live (sync-PR checks until merge, then the tag build; a `—` release cell means it's the sync PR). The sync-PR and release cells carry the PR link / tag-build status plus a macOS re-queue count (`reQxN`) when runs had to be re-queued for capacity.
- **Dispatch window**: only states that can reach merge unaided count toward it — parked rows stay visible atop the table without holding slots.
- **Advance**: each pass ends by self-chaining the next while live rows remain; a scheduled run picks up any open wave, so the chain survives lost dispatches. When every live row is parked on the hosted-macOS queue — which the wave can't hurry — polling drops to a slower cold cadence — nothing can change until a runner frees up, and skipping the API calls in the meantime saves rate limit and runner minutes.
- **Completion**: when every row reaches the done-state the wavefront driver comments "wave complete" and closes the issue, then a fold PR — the *fold*: merging the anchor's `pros-cascade.cmake` — its accumulated member pins — into `pros.cmake` on the default branch — auto-merged under the personal access token (PAT) so the `pull_request` event fires the `folded` job, which deletes the anchor branch, closes the tracking issue (board Status + issue status → Done), dispatches buildpro's deps regen, and runs the seeds that queued behind the wave. Closing the issue manually cancels the wave.
- **Board/status**: at create, the tracking issue is labeled `cascade`, set to `In progress` on the repo's issue-status field and the `externpro<yy>` org board, and given the current milestone.
- **Externals**: dependents of wave members whose repos sit outside the catalog's org scope (build-order's notification list) aren't wave rows — the wave can't drive them, and they unblock only at the fold (their builds resolve `pros.cmake` on the default branch). The driver maintains an *Outside the wave* comment on the tracking issue listing each one, its level, and the members it waits on; the fold PR repeats the list as a post-merge checklist, splitting externals whose deps didn't fold into a *still waiting* section (an abort fold promotes only the completed prefix).

## Branch conventions

- `xpsync` — per-repo accumulation branch; a sync resumes it when it carries changes not yet merged (skipped when it has none, or when its baseline is already behind the wave's).
- `xpsync-<run>-<n>` — throwaway PR branches; the driver closes them and re-dispatches if their `.externpro` gitlink predates the wave's baseline (staleness guard).
- `cascade/<anchor>` — coordinator-side anchor branch. `pros-cascade.cmake` on it records the externpro commit the seed release was built against; a repo counts as a wave member when its gitlink is an ancestor-or-equal of the anchor tip but not an ancestor of the default branch. Folded back to the default branch by the fold PR at wave end.

## The `release_tag` contract

A sync PR carrying the `release:tag` label drives the full per-repo pipeline on merge:

1. `xpTag` resolves the merged labeled PR (head checks must be green) and pushes an `xpv*` tag at the merge commit.
2. The tag push runs `xpBuild` for the tag.
3. `xprelease` (`dispatch-at-tag` + `release-from-build`) publishes the release from the tag build's artifacts.
4. The new `cascade-seed` job reports the release to the coordinator, which marks the row `released` and unblocks dependents.
5. Post-merge, `xpbuild-status` protection is asserted on `xpro` (the stable check-run posted by `xpbuildstatus.yml`).

Under `seed=all`/named seeds the wave additionally requires the member's pin on `cascade/<anchor>` before dependents dispatch.

## Self-healing

- **macOS capacity cancels**: GitHub kills hosted-runner jobs it can't acquire — `xpbuildstatus.yml`'s `retry` job re-queues recent runs whose only non-green jobs are cancelled macOS jobs (real failures and user cancels are left alone). The wave driver independently re-queues the same condition while a wave is watching.
- **Stale/conflicting PRs**: closed and re-dispatched under a fresh branch.
- **Disabled Actions**: Actions can be off on a member repo with no audit-log event — a dispatch that fails with "Actions has been disabled" gets the repo re-enabled (`XPRO_TOKEN`'s Administration scope) and retried once.
- **Failed tag builds**: a tag build that completes `failure` can never release — the wave driver re-runs its failed jobs once (this heals cancel-propagation scars: a cancelled macOS leg stamps `needs`-dependent jobs failed without running them), then parks the row `blocked` if it fails again.
- **Leftover drafts**: a member whose publish step didn't finish gets its draft published by the coordinator.
- **Abort**: `gh workflow run cascade.yml -f abort=true -f seed=name-tag` folds the *completed prefix*: the `abort-pins` step keeps only pins whose releases already exist, opens an `abort`-titled fold PR, and closes the wave's open member sync PRs. Merging runs the normal `folded` lifecycle; unfinished edges surface as `depsMismatchCount` in the deps report for the default branch's pins until a later release heals them. Recovery: seed the last released dep (`-f seed=libzmq@xpvN`) to re-wave just the aborted subtree.
- **Late events**: `cascade-seed` dispatches that race the wave's close (queued member releases) hit the closed-issue guard — the `coordinate` job refuses to resurrect a completed anchor (no issue, no pin push).

## Files

- [`.github/workflows/cascade.yml`](../workflows/cascade.yml) — coordinator (seed resolution, anchor, issue, dispatch)
- [`scripts/cascade/`](../../scripts/cascade/) — the wavefront driver and its helpers
- [`.github/wf-templates/xpsync.yml`](../wf-templates/xpsync.yml) — member-side sync (`release_tag` input)
- [`.github/wf-templates/xpbuildstatus.yml`](../wf-templates/xpbuildstatus.yml) — `xpbuild-status` check + `retry` self-heal
- [`.github/wf-templates/xprelease.yml`](../wf-templates/xprelease.yml) — release dispatch + `cascade-seed` reporter
