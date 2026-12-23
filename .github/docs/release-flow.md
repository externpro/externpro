# Release flow (tag -> build -> release)

This page documents the default externpro release flow when using the `xp*.yml` caller workflows.

## Overview

1. A pull request is opened against `xpro`.
2. `xpBuild` runs on the pull request (PR) (Linux/macOS/Windows).
3. If a maintainer adds the `release:tag` label and merges the PR, `xpGate` tags the merge commit.
4. The tag push triggers `xpBuild` again for the tag.
5. After the tagged `xpBuild` completes successfully, `xpRelease` creates a GitHub Release from those artifacts.

## `xpGate` -> `tag-release.yml`

- **Trigger**
  - `pull_request` `closed`
- **Condition**
  - PR merged into `xpro`
  - PR has label `release:tag`
- **What happens**
  - `xpGate` calls `tag-release.yml`.
  - `tag-release.yml` reads `.github/release-tag.json` in the merge commit.
  - If the intent file is missing or invalid, the workflow comments on the PR with instructions and fails.
  - Otherwise it creates an **annotated tag** (prefer `xpv*`) at the merge commit and pushes it.

## Tag push -> `xpBuild`

The default `xpbuild.yml` template triggers on tag pushes matching `xpv*`.

## `xpRelease` -> `release-from-build.yml`

- **Trigger**
  - `workflow_run` on `xpBuild` completion
- **Condition**
  - build succeeded
  - the build was for a tag ref starting with `xpv`
- **What happens**
  - `xpRelease` dispatches itself at the tag and passes the originating build run URL.
  - The dispatched run calls `release-from-build.yml`.
  - `release-from-build.yml`:
    - downloads artifacts from the referenced run
    - computes SHA256 checksums
    - generates build provenance attestations
    - creates the GitHub Release — staged as a draft while assets upload, then published in the same run, so `release.published` listeners only ever see the complete release (fails if it already exists)
    - uploads artifacts (and a manifest if present) as release assets
    - release assets are tracked and kept as part of the GitHub Release (not just as ephemeral workflow artifacts)

## Release published -> cascade

`xprelease.yml` also triggers on `release` `published`: its `cascade-seed` job reports the release to the externpro cascade coordinator. That report is what connects the single-repo flow above to the catalog:

- A release made outside an active wave **seeds a new cascade** — the coordinator walks the dependency graph and drives each dependent through this same flow (sync PR -> merge -> tag -> build -> release), so your release propagates to everything built on top of it with no manual coordination.
- A release reported while its repo is a member of an active wave marks that row `released` and unblocks the next dependency level.

Which case applies is decided by the release's externpro gitlink (the `.externpro` submodule pointer at that tag): a pointer that tracks externpro's default branch starts a new wave; a pointer on a `cascade/*` branch means the release belongs to the wave in flight.

See [Waves and cascades](cascade.md).

## Notes

- Tag pushes created using `github.token` may not trigger downstream workflows; see [Secrets and tokens](secrets-and-tokens.md).
