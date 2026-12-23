# Caller workflows (vendored into a project repo)

The caller workflows live in the *project* repository under `.github/workflows/` and typically come from templates in `externpro/externpro` under `.github/wf-templates/`.

They provide stable entrypoints for common operations while delegating the actual implementation to reusable workflows and composite actions hosted in `externpro/externpro`. A synced template contains only triggers, permissions, and `uses:`/`with:`/`env:` wiring — no `run:` blocks; all decision logic lives externpro-side.

## Templates

Copy these templates into the project repo:

- [`xpsync.yml`](../wf-templates/xpsync.yml)
- [`xpbuild.yml`](../wf-templates/xpbuild.yml)
- [`xpgate.yml`](../wf-templates/xpgate.yml)
- [`xprelease.yml`](../wf-templates/xprelease.yml)

## `xpSync` (`xpsync.yml`)

- **Triggers (default template)**
  - manual `workflow_dispatch`
  - push to the `xpsync` branch
  - nightly `schedule` — runs the repo's optional `.github/xpsync-hook.sh` and proceeds to a full sync only when the hook reports work; push and dispatch always sync
- **Calls**
  - [`sync-externpro.yml`](../workflows/sync-externpro.yml)
  - composite action [`sync-hook`](../actions/) (the `hook` job — the member's `.github/xpsync-hook.sh` stays member-owned; a hook may write `pr_labels=<labels>` to `$GITHUB_OUTPUT` to request space-separated labels, e.g. `release:tag`, on the sync PR)
- **Purpose**
  - Handles both initial externpro setup and ongoing updates
- **When to use**
  - **First-time externpro initialization** in a repo
  - **Ongoing updates** to externpro submodule pointer
  - **Re-initialization** when moving to a new BASE upstream tag/ref
  - Any externpro maintenance tasks

### Preconditions (before running `xpSync`)

**Required (manual)**:
1. Start a new repo or fork the upstream repo.
2. Identify a BASE tag (fork) or create `v0` at the first commit (new repo).
3. Add externpro as a submodule:

```sh
git submodule add https://github.com/externpro/externpro .externpro
```

**Then choose one of the following**:

**Automated Setup**: Run the [bootstrap script](../docs/bootstrap.md) to perform the manual steps listed below (plus additional automation like XPRO_TOKEN setup and default branch configuration).

**Manual Setup**:

4. Create branch `xpro` and set it as the default branch.
5. Commit the submodule addition.
6. Copy `.externpro/.github/wf-templates/xpsync.yml` into the repo's `.github/workflows/` and commit.
7. Push `xpro` to GitHub.

For the repo wiring and CMake integration checklist, see [How-to: adopt externpro](../../cmake/docs/how-to-adopt-externpro.md).

### What `sync-externpro` does (high level)

- Resolves the externpro submodule path (`.externpro`; a legacy `.devcontainer` externpro submodule is detected and migrated automatically).
- Creates a unique `xpsync-*` branch.
- Detects and applies patches from `patches/*.patch` via `git am` (advanced feature for custom modifications).
  > **Note**: This feature is primarily used for specialized cases like the externpro/tutorial repository. Most repositories will not need patch files.
- Updates externpro submodule to `target_ref` (branch/tag/commit, defaults to `main`).
- Adds/updates:
  - `docker-compose.sh` + `docker-compose.yml` links
  - CMake presets (managed `CMakePresets.json` symlink + `xpPresetsBase.json`)
  - `.github/workflows/xp*.yml` caller workflows
  - `.github/release-tag.json` (release intent)
  - `.gitignore` externpro entries
- Configures/snapshots dependency artifacts.
- Pushes a branch and opens a pull request (PR) (labels include `xpsync`, `dependencies`), closing superseded `xpsync-*` PRs.

### Inputs

- `target_ref` (default: `main`)
  - update externpro to a branch/tag/commit
- `release_tag` (default: `false`)
  - apply the `release:tag` label to the sync PR — on merge this chains tag -> build -> release (see [the `release_tag` contract](cascade.md#the-release_tag-contract))
- `preserve_existing_branches` (default: `false`)
  - preserve branch filters in existing caller workflows rather than taking them from templates

## `xpBuild` (`xpbuild.yml`)

- **Triggers (default template)**
  - pull request targeting `xpro`
  - tag push matching `xpv*`
  - manual `workflow_dispatch`
- **Calls**
  - [`build-linux.yml`](../workflows/build-linux.yml)
  - [`build-macos.yml`](../workflows/build-macos.yml)
  - [`build-windows.yml`](../workflows/build-windows.yml)
- **Purpose**
  - run the standard build matrix and produce artifacts for release/tag builds

## `xpGate` (`xpgate.yml`)

- **Triggers (default template)**
  - pull request `closed`
  - `workflow_run` after `xpBuild` completes
- **Jobs**
  - `report` (workflow_run only): posts one stable `xpbuild-status` check-run on the run's head sha — green iff every job in the completed attempt succeeded or was skipped. Branch protection can require it fleet-wide regardless of per-repo platform subsets.
  - `retry` (workflow_run with a non-`success` conclusion): re-queues the run (`gh run rerun --failed`) when its only non-green jobs are macOS jobs cancelled by hosted-runner capacity. Skips user cancels, runs with real failures, and runs older than `MAX_AGE_H`.
  - `resolve` (merged `release:tag` PR, or a successful PR-triggered `xpBuild` completion — the deferred path for a PR merged before its checks finished): decides whether the PR's head checks are complete and green
  - `tag`: calls [`tag-release.yml`](../workflows/tag-release.yml) when `resolve` says go — creates and pushes the tag from `.github/release-tag.json`; comments `release:tag skipped` on the PR when checks failed
- **Calls**
  - [`tag-release.yml`](../workflows/tag-release.yml)
  - composite actions [`build-report`, `build-retry`, `tag-resolve`](../actions/) — the decision logic lives there, not in the template
- **Purpose**
  - the green-verdict machinery around PR merges: report the merge-gate check, heal capacity-cancelled builds, mint the release tag only on green

## `xpRelease` (`xprelease.yml`)

- **Triggers (default template)**
  - `workflow_run` after `xpBuild` completes, filtered to `xpv*` branches — fires only for tag builds (PR/push builds don't create a run)
  - `release` `published`
  - manual `workflow_dispatch` with a `workflow_run_url`
- **Behavior**
  - `dispatch-at-tag`: automatically dispatches a release run when a successful `xpBuild` completes for an `xpv*` tag
  - `cascade-seed`: reports every published release to the externpro cascade coordinator (no-op when `secrets.XPRO_TOKEN` is unset)
- **Calls**
  - [`release-from-build.yml`](../workflows/release-from-build.yml)
  - composite actions [`cascade-seed-dispatch`, `release-dispatch-at-tag`](../actions/)
- **Purpose**
  - create a GitHub Release from a build run's artifacts (and attach provenance); report releases to the [cascade coordinator](cascade.md)
