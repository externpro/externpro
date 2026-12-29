# Repo conventions

## Documentation (`.github/docs/`)

- Don't hard-wrap markdown lines — one bullet or paragraph per line; let the renderer wrap.
- Refer to externpro's primary branch as **"the default branch"**, not `main` — the default may become `xpro`. Name a literal branch only where it documents a real value (e.g. an input default).
- Spell out abbreviations at first use in each doc — pull request (PR), personal access token (PAT), dependency (dep). Jargon identifiers (`depsMismatchCount`, `xpsync-*`, `release:tag`) stay verbatim.
- Define domain terms at first use: wave, active wave (open tracking issue), member repo, pin, fold, completed prefix.
- Don't pin implementation details that drift: no action versions (`actions/attest@v4`), no per-file script enumerations (link the directory instead). A one-line `# docs:` comment at the top of each `wf-templates/*.yml` points at `caller-workflows.md` — honor it when triggers/inputs change.
- Descriptive prose over internals a reader can't act on; mechanism details belong only where they explain observable behavior (e.g. the draft→publish staging in `release-flow.md` explains `release.published` timing).

## Code style

- CMake: in a multi-line call the closing `)` goes on its own line, indented to align with the call's arguments (see `pros.cmake`, `xpfunmac.cmake`).
- Don't add comments unless they're needed; keep code compact and match surrounding style.

## Git

- The maintainer reviews all changes and makes every commit/push themselves — don't run `git add`, `git commit`, or `git push` on their behalf; draft the commit message instead.
- Commit message style: one-line subject ≤ ~60 chars (never wrapped), blank line, body wrapped ~72 cols. Trailer: `issue https://github.com/externpro/externpro/issues/<n>` when relevant.
- No design-doc Q-references (Q17/§N-style) in code comments, issue/PR text, or commits — describe the concept in words.

## Issues

- Titles are terse `area: verb phrase` (e.g. `wf-templates: simplify and move to actions`) — no release-tracking metadata in the title.
- Bodies are structured documents: a `#` headline, `##` sections (Problem/Approach), evidence links to runs, issues, and commits — not flat memos.
- The `cascade` label marks issues that **are** waves (auto-generated tracking issues) — it is not a topic tag for work about cascade machinery. `enhancement`, `bug`, `add`, `update` are the working set.
- Always linkify commit hashes and issue/PR references (`[`7b9f9c2`](https://github.com/externpro/externpro/commit/7b9f9c2)`, `[#414](https://github.com/externpro/externpro/issues/414)`) — never leave bare shas or `#N` refs.

## Tracking

- **xpsync schedule is a work-detector, not a fleet sync** — the `sync` job gates on `event_name != 'schedule' || hook.outputs.work == 'true'`, so the nightly cron only reaches `sync-externpro` when the hook produced commits (or a residual `xpsync` delta exists). Hook-less repos get **no** template updates from the schedule — propagation is `workflow_dispatch`-driven (a `seed=syncs` wave or `gh workflow run xpsync.yml`), and sync PRs land on the default branch only when merged.
- **cmake-script-found packages** (observed on Darwin; `xpFindPkg` falls back to the `-config.cmake` route when no `share/cps/*.cps` exists):
  - **Threads, OpenGL** — interface wrappers around CMake Find modules. CPS-able via the libiconv pattern: `xpPrebuiltComponent(<n> TYPE interface REQUIRES <ns>::<target>)` emits a hand-written `.cps` (no export set needed) and the `-usext.cmake` hook's `find_package()` supplies the real target post-import. libiconv is the working example.
  - **azmq** — `NO_EXPORT` is required: `install(PACKAGE_INFO)` rejects link deps on `Boost::*` targets ("does not belong to the package's canonical namespace" — `Boost::container` maps to package `boost_container`, canonical `boost_container::`). Transitive blocker: needs boost shipping CPS with canonical/aliased target names first (azmq commit [`c8e52d2`](https://github.com/externpro/azmq/commit/c8e52d2) documents the error).
  - **geos** — `NO_EXPORT` is required: `install(PACKAGE_INFO)` rejects generator expressions in exported `INTERFACE_*` props (`geos_cxx_flags` has `$<...>` in `INTERFACE_COMPILE_DEFINITIONS`/`_OPTIONS`). Fixable in geos's own cmake — restructure the genexes to configure-time literals or a non-exported target — then drop `NO_EXPORT` (geos commit [`be87c6775`](https://github.com/externpro/geos/commit/be87c6775) documents the error).
  - **FFmpeg, boost, wxWidgets** — native build systems (configure/make, b2) under cmake wrapping; no export set to describe. Expected cmake-script for now.
  - **nasm, nvJPEG2000** — platform-scoped, not CPS-less: no Darwin artifacts (nasm is Windows-only; nvJPEG2000 is Windows+Linux). Should resolve via CPS on supported platforms.
  (as of Dec 2026, post-catalog-wave)
