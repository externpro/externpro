# Secrets and tokens

This document covers creation and configuration of `XPRO_TOKEN`, which is mapped by the caller workflow templates to the reusable workflows' `automation_token` secret.

## When do I need `XPRO_TOKEN`?

The caller workflow templates (`xpsync` and `xptag`) are written to provide `automation_token` from `secrets.XPRO_TOKEN`.

In general, you should provide `XPRO_TOKEN` if the automation needs to:

- push commits that modify `.github/workflows/*` in the caller repository
- create/edit/close pull requests and apply labels via the GitHub CLI (`gh`)
- push tags in ways that may need to trigger downstream workflows
- participate in release cascades: `xprelease`'s `cascade-seed` job reports published releases to the coordinator, and the coordinator uses the token for tracking issues (labels, milestones, issue status), org-project board updates, and merges made under the personal access token (PAT) — `github.token` merges emit no events, so downstream workflows would never fire

### Required vs optional (quick matrix)

| Workflow | Uses `automation_token` | When `XPRO_TOKEN` is required |
| --- | --- | --- |
| `xpsync` | Yes | Required when the sync includes changes under `.github/workflows/*` or when pushing commits to `externpro/externpro` is enabled; otherwise the workflow may fall back to `github.token` |
| `xptag` | Yes | Recommended if you rely on tags to trigger downstream workflows; `github.token` tag pushes may not trigger other workflows |
| `xprelease` | `cascade-seed` job | Optional — the job no-ops when `XPRO_TOKEN` is unset; required for the release to be reported to the cascade coordinator |
| `xpbuild` | No | Uses `github.token` for GHCR operations; may use `GHCR_TOKEN` for retry on permission errors |

## Creating a fine-grained PAT

Create a fine-grained personal access token (PAT). Repository-scoped access is recommended (least privilege), but org-wide access can be appropriate when using a shared org secret across many repositories.

If you prefer, you can use this pre-filled template link (you will still need to choose a resource owner and repository access):

https://github.com/settings/personal-access-tokens/new?name=EXTERNPRO_GITHUB_TOKEN&description=Used%20by%20externpro%20GitHub%20Actions%20for%20automation%20when%20pushing%20commits%2Ftags%20or%20creating%2Fupdating%20pull%20requests%20(may%20include%20workflow%20file%20updates).&contents=write&pull_requests=write&workflows=write&actions=write&issues=write&administration=write&organization_projects=write&target_name=externpro

1. Go to GitHub settings:

   - `Settings` -> `Developer settings` -> `Personal access tokens` -> `Fine-grained tokens`

   ![New fine-grained token](assets/pat_01_new.png)

2. Click **Generate new token**.

3. Select:

   - **Resource owner**: your user or org (the template link pre-selects the repo owner via `target_name`)
   - **Repository access**: only select the target repository (recommended; least privilege)
     - If you manage many repositories and want a single org-level token/secret that works everywhere, you can choose **All repositories**. This is more convenient but increases the blast radius if the token is compromised.

4. Set permissions:

   - **Repository permissions**:

     - **Contents**: Read and write
     - **Pull requests**: Read and write
     - **Workflows**: Read and write
     - **Actions**: Read and write — needed for `cascade` to `workflow_dispatch` `xpsync` on dependent repos
     - **Issues**: Read and write — needed for `cascade`/`catalog-wave` to comment on and close tracking issues; without it closes fail silently
     - **Administration**: Read and write — needed to set branch protection on `xpro` (`xpbuild-status` required check); without it the protect step warns and skips

   - **Organization permissions** (only when **Resource owner** is an org):

     - **Projects**: Read and write — needed for the `cascade` workflow to add tracking issues to `externpro<yy>` org projects; without it the project add is skipped with a warning

   ![PAT permissions](assets/pat_02_permissions.png)

5. Click **Generate token**.

   ![Generate token](assets/pat_03_generate-token.png)

6. Copy the token value and store it securely.

   ![Copy token](assets/pat_04_copy-token.png)

## Adding `XPRO_TOKEN` to the repository

Add the PAT as a repository secret in the caller repository.

1. Go to the repository settings:

   - `Settings` -> `Secrets and variables` -> `Actions`

   ![Repo Actions secrets](assets/repo_01_actions-secrets.png)

2. Click **New repository secret**.

   ![New secret](assets/repo_02_new-secret.png)

3. Create the secret:

   - **Name**: `XPRO_TOKEN`
   - **Secret**: paste the PAT value

4. Save and confirm it shows up in the list.

   ![Secrets populated](assets/repo_03_secrets-populated.png)

## Adding `XPRO_TOKEN` to the organization

If you manage many repositories, you can add `XPRO_TOKEN` once at the organization level and share it to selected repositories.

1. Go to the organization settings:

   - `Organization` -> `Settings` -> `Secrets and variables` -> `Actions`

   ![Org Actions secrets](assets/org_01_actions-secrets.png)

2. Click **New organization secret**.

   ![New organization secret](assets/org_02_new-secret.png)

3. Create the secret:

   - **Name**: `XPRO_TOKEN`
   - **Secret**: paste the PAT value
   - **Repository access**: choose which repositories should receive the secret

4. Save and confirm it shows up in the list.

   ![Org secrets populated](assets/org_03_secrets-populated.png)

## Verifying `XPRO_TOKEN`

`externpro/externpro` runs [`tokencheck.yml`](../workflows/tokencheck.yml) — [`scripts/tokencheck.py`](../../scripts/tokencheck.py) — daily and on demand to prove the token can actually do what the workflows need: classic PATs are verified against the `x-oauth-scopes` response header; fine-grained PATs get read probes plus side-effect-free Issues/Projects write probes. When scopes drift it files one standing "XPRO_TOKEN needs attention" issue on the coordinator repo — and closes that issue itself once the probes pass again.

When adding or rotating the token, you can run it manually instead of waiting for the schedule:

```sh
gh workflow run tokencheck.yml -R externpro/externpro
```

## GHCR authentication and retry mechanism

The `xpbuild.yml` caller workflow specifies `secrets.GHCR_TOKEN` for the Linux build job to enable a retry mechanism when pushing Docker images to GitHub Container Registry (GHCR).

### When is GHCR_TOKEN needed?

`GHCR_TOKEN` is optional and only used in specific edge cases:

- **Normal operation**: The workflow uses `github.token` which has `packages: write` permission from the workflow permissions
- **Retry scenarios**: When a Docker push fails with `permission_denied: write_package` error, typically due to orphaned packages after repository deletion/refork

### Creating a classic PAT for GHCR

**Important**: GHCR authentication requires a **classic personal access token** (not fine-grained) with the following scopes:

- `read:packages` - Download packages from GHCR
- `write:packages` - Upload packages to GHCR

If you prefer, you can use this pre-filled template link (you will still need to choose an expiration period):

https://github.com/settings/tokens/new?description=GHCR_TOKEN%20-%20externpro%20GitHub%20Actions%20GHCR%20push%20retry&scopes=read:packages,write:packages

1. Go to GitHub settings:
   - `Settings` -> `Developer settings` -> `Personal access tokens` -> **Tokens (classic)**

2. Click **Generate new token**.

3. Set:
   - **Note**: `GHCR_TOKEN` (or descriptive name)
   - **Expiration**: Choose appropriate expiration period
   - **Scopes**: Check `read:packages` and `write:packages`

4. Click **Generate token** and copy the value immediately.

### Adding GHCR_TOKEN to repository or organization

**Repository level:**
1. Go to repository settings: `Settings` -> `Secrets and variables` -> `Actions`
2. Click **New repository secret**
3. **Name**: `GHCR_TOKEN`
4. **Secret**: paste the classic PAT value

**Organization level:**
1. Go to organization settings: `Organization` -> `Settings` -> `Secrets and variables` -> `Actions`
2. Click **New organization secret**
3. **Name**: `GHCR_TOKEN`
4. **Secret**: paste the classic PAT value
5. **Repository access**: choose which repositories should receive the secret

### How the retry mechanism works

1. **Initial push**: Uses `github.token` with workflow `packages: write` permission
2. **On failure**: If `docker push` fails with `permission_denied: write_package`, the action checks if `automation_token` (GHCR_TOKEN) is provided
3. **Retry attempt**: If GHCR_TOKEN is available, it authenticates with the classic PAT and retries the push
4. **Success/failure**: If retry succeeds, workflow continues; if not, provides error message with manual resolution options

## Deleting GHCR packages in a fork

The `build-linux` reusable workflow pushes build images to `ghcr.io/<owner>/<repo>/bldimg-<arch>-<image>`. In a fork these packages accumulate under the fork owner's account — for a user, `https://github.com/<user>?tab=packages`; for an org, `https://github.com/orgs/<org>/packages`.

This matters most when you delete the fork and re-fork to start over: the deleted repo's packages are orphaned but keep their `<repo>/bldimg-*` names, which blocks image pushes in the new fork (`permission_denied: write_package` — the retry mechanism described above). Deleting the orphaned packages lets the re-forked repo own them cleanly.

`.externpro/scripts/delete-ghcr-packages.sh` deletes them. It defaults to a dry run listing the matching packages; pass `--yes` to delete. The script is standalone (needs only `gh` and a token) and does not have to run inside the repo — useful when the repo has already been deleted:

```
# inside a clone of the repo (repo name is read from the origin remote):
.externpro/scripts/delete-ghcr-packages.sh      # dry-run: list matches
.externpro/scripts/delete-ghcr-packages.sh -y   # delete them

# after the repo is gone, run it from anywhere with an explicit repo name:
./delete-ghcr-packages.sh --repo <repo> -y
```

Deleting packages requires a **classic PAT** (fine-grained PATs cannot delete packages) with `read:packages` and `delete:packages` scopes:

https://github.com/settings/tokens/new?description=GHCR_TOKEN&scopes=read:packages,delete:packages

Provide it via a `.env` file (gitignored):

```
GHCR_TOKEN=<classic PAT>
```

or export `GHCR_TOKEN` in the environment, or refresh the `gh` CLI token with `gh auth refresh -s read:packages,delete:packages`.

## Troubleshooting

### XPRO_TOKEN issues
- If you see errors mentioning `automation_token` or inability to push updates under `.github/workflows/*`, confirm the PAT has **Workflows: Read and write**.
- If git pushes or file updates fail, confirm the PAT has repository access and **Contents: Read and write**.
- If pull request (PR) operations fail (create/edit/close PRs, add labels), confirm the PAT has **Pull requests: Read and write**.
  - If **Pull requests** permissions are not available when creating a fine-grained PAT, verify the **resource owner** and check organization policies/restrictions for fine-grained PAT permissions.

### GHCR_TOKEN issues
- If Docker push fails with `permission_denied: write_package` and you don't have `GHCR_TOKEN` configured, create a classic PAT with `read:packages` and `write:packages` scopes.
- If you encounter "The token provided does not match expected scopes" error, ensure you're using a **classic PAT** (not fine-grained) with the correct package scopes.
- If `delete-ghcr-packages.sh` fails with `Resource not accessible by personal access token` (HTTP 403), the token is likely a **fine-grained** PAT — package APIs require a classic PAT.
- If the retry mechanism still fails, run `.externpro/scripts/delete-ghcr-packages.sh` to delete the orphaned packages (see "Deleting GHCR packages in a fork" above) — the next push will recreate them owned by the new repo. Alternatives: delete the packages manually in the GitHub UI (`https://github.com/<user>?tab=packages` for a user, `https://github.com/orgs/<org>/packages` for an org), or contact externpro support.

### Token comparison

| Token | Type | Required for | Permissions | When needed |
| --- | --- | --- | --- | --- |
| `XPRO_TOKEN` | Fine-grained PAT | Workflow automation (commits, PRs, tags) | Contents, Pull requests, Workflows, Actions; org Projects when resource owner is an org | `xpsync`, `xptag` workflows; `cascade` dispatches + org-project adds |
| `GHCR_TOKEN` | Classic PAT | GHCR push retry on permission errors | `read:packages`, `write:packages` | Optional: orphaned package scenarios |
| `github.token` | Built-in | Default GHCR authentication | From workflow permissions | Normal GHCR operations |
