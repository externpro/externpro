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
