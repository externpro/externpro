# Reusable workflows (provided by externpro/externpro)

Reusable workflows live in `.github/workflows/` and are intended to be called from project repositories via `uses: externpro/externpro/.github/workflows/<workflow>.yml@<ref>`.

## Build workflows

### `build-linux.yml`

Builds the project inside buildpro-based Docker containers on Linux, and runs a build matrix across architectures and buildpro toolchains.

- **Inputs**
  - `artifact_pattern` (default: `${{ github.event.repository.name }}-*-xpro.tar.xz`)
  - `cmake_workflow_preset_suffix` (default: empty)
  - `arch_list` (default: `["amd64","arm64"]`)
  - `buildpro_images` (default: `["rocky8-gcc9","rocky9-gcc13","rocky10-gcc15"]`)
  - `enable_tmate` (default: `false`)
- **Behavior**
  - builds and (if missing) publishes per-repo build images to GHCR (hash-tagged + `latest`)
  - runs the CMake build inside those containers
  - optional interactive debugging via `tmate` if the CMake workflow step fails
  - cleanup step prunes untagged images in GHCR
- **Caller permissions**
  - `contents: read`
  - `pull-requests: write`
  - `packages: write` (for pushing build images)

### `build-macos.yml`

Builds the project on GitHub-hosted macOS runners using the shared `cmake-build` action.

- **Inputs**
  - `artifact_pattern` (default: `${{ github.event.repository.name }}-*-xpro.tar.xz`)
  - `cmake_workflow_preset_suffix` (default: empty)
- **Caller permissions**
  - `contents: read`
  - `pull-requests: write` (included by default in the `xpbuild` template)

### `build-windows.yml`

Builds the project on GitHub-hosted Windows runners (matrix of Visual Studio toolchains) using the shared `cmake-build` action.

- **Inputs**
  - `artifact_pattern` (default: `${{ github.event.repository.name }}-*-xpro.tar.xz`)
  - `cmake_workflow_preset_suffix` (default: empty)
  - `vs_compilers` (default: `["Vs2022","Vs2026"]`)
- **Caller permissions**
  - `contents: read`
  - `pull-requests: write` (included by default in the `xpbuild` template)

## Repo automation workflows

### `sync-externpro.yml`

Handles both initial externpro setup and ongoing updates, opens a pull request (PR) with the changes.

- Detects and applies patches from `patches/*.patch` (advanced feature for custom modifications).
  > **Note**: This feature is primarily used for specialized cases like the externpro/tutorial repository. Most repositories will not need patch files.
- Updates the externpro submodule pointer to a target ref (branch/tag/commit, defaults to `main`).
- Adds docker-compose links.
- Syncs CMake presets via `ensure-presets.sh` (managed `CMakePresets.json` symlink; leaves upstream-owned preset files untouched).
- Adds/syncs the `xp*.yml` caller workflows from templates.
- Ensures `.github/release-tag.json` exists.
- Adds externpro entries to `.gitignore`.
- Configures/snapshots dependency artifacts.
- Pushes a branch and creates a PR (and closes superseded `xpsync-*` PRs).

### `tag-release.yml`

Creates and pushes a tag after a PR merge when release intent is present.

- Validates `.github/release-tag.json` in the merge commit.
- If missing, comments on the PR with instructions and fails.
- Creates an annotated tag (prefer `xpv*`) at the merge commit and pushes it.

### `release-from-build.yml`

Creates a GitHub Release from build workflow artifacts.

- Downloads artifacts from a referenced workflow run (`workflow_run_url`).
- Computes SHA256 checksums.
- Generates SLSA provenance attestations (GitHub Attestations) for artifacts.
- Creates the GitHub Release for the detected tag and uploads assets.

Caller must grant permissions:

```yaml
permissions:
  contents: write
  id-token: write
  attestations: write
```

## Composite actions

Composite actions live in `.github/actions/` and are called from caller workflows via `uses: externpro/externpro/.github/actions/<name>@<ref>`. They carry decision logic inside jobs the caller still gates — the caller keeps the job shell (runner, `if:`, permissions, outputs plumbing) while the action holds the implementation. This is the second delegation mechanism alongside reusable workflows: `uses:` workflow calls for flows externpro owns end-to-end, composite actions for logic inside caller-gated jobs.

- **`sync-hook`** — resume-or-reset the `xpsync` accumulation branch, run the member's `.github/xpsync-hook.sh` if present, force-push `xpsync`, output `work` and `pr_labels` (labels the member hook requests on the sync PR)
- **`tag-resolve`** — map `pull_request closed`/`workflow_run` events to candidate PRs and decide whether a merged `release:tag` PR's head checks are green
- **`build-report`** — compute the completed `xpBuild` attempt's verdict and post the `xpbuild-status` check-run
- **`build-retry`** — detect capacity-cancelled macOS jobs and re-queue under guards
- **`cascade-seed-dispatch`** — report a published release to the cascade coordinator
- **`release-dispatch-at-tag`** — re-dispatch `xprelease.yml` on the tag ref with the run URL

See [Caller workflows](caller-workflows.md) for the `xp*.yml` jobs that call them, and [Supply chain](supply-chain.md) for the `@main` vs pinned-tag convention.

## Coordinator workflows

These run only on `externpro/externpro` itself — not reusable, not vendored to member repos.

### `cascade.yml`

The catalog-wave coordinator: resolves seeds, creates the `cascade/<anchor>` branch and tracking issue, dispatches member syncs, folds the wave back to the default branch. See [Waves and cascades](cascade.md).

### `tokencheck.yml`

Scheduled (daily) and manual probe of `XPRO_TOKEN`'s scopes via [`scripts/tokencheck.py`](../../scripts/tokencheck.py): classic personal access tokens (PATs) are verified against the `x-oauth-scopes` header; fine-grained PATs get read probes plus side-effect-free Issues/Projects write probes. Files one standing "XPRO_TOKEN needs attention" issue when scopes drift, closing it on recovery.
