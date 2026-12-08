#!/usr/bin/env bash
# template-wave: fleet template-refresh preflight — dispatch a plain xpsync
# on every catalog repo, then merge each resulting sync PR once its checks
# are green. plain syncs carry no release:tag label, so every merge
# dead-ends (no tag → no build → no release → no listener); the fleet just
# lands the modern workflows (xpsync inputs, gated xptag, xpcascade).
#
# usage:
#   template-wave.sh repos               # list the catalog repos
#   template-wave.sh dispatch [repo]     # fire xpsync.yml (no inputs —
#                                        #   works on any caller version)
#   template-wave.sh list [repo]         # bare sync PR urls, one per line
#                                        #   (repos without a PR go to
#                                        #   stderr — pipe stdout to xargs)
#   template-wave.sh ready [repo]        # urls of sync PRs merge would take
#                                        #   now (all-green, or macos waived
#                                        #   past timeout — those also print
#                                        #   a stderr note); review → merge
#   template-wave.sh status [repo]       # repo → sync PR url → check summary
#   template-wave.sh merge [repo]        # merge every green sync PR; list
#                                        #   pending and failed for a repeat
#                                        #   pass
#
# [repo] limits the command to one repo (externpro/<name>) — pilot runs.
#
# macOS runners queue for long stretches on GitHub-hosted capacity — a
# queued macos job can sit 15m then get killed (check CANCELLED with zero
# steps). merge treats macos cancelled/pending as waivable: a cancelled run
# gets one re-queue retry while the PR is young, and once the PR is older
# than ${MACOS_TIMEOUT_MIN} (default 15) minutes with only-macos outstanding,
# it merges and reports the merge as made without a macOS build. a macos
# FAILURE is a real failure and never waives.
#
# requires: gh auth with repo + workflow scopes on the member repos
set -euo pipefail
cd "$( dirname "$0" )/../.." || exit 1

MACOS_TIMEOUT_MIN=${MACOS_TIMEOUT_MIN:-15}

repos() {
  gh api repos/externpro/externpro/contents/cmake/deps.json --jq .content \
    | base64 -d \
    | jq -r '.nodes[].repo' | sed -n 's|^github\.com/||p'
}

# one repo if given, else the whole catalog
repo_list() { [ -n "${1:-}" ] && echo "$1" || repos; }

# first open PR backed by an xpsync-<run>-<attempt> head:
# "<num> <url> <mergeable>" — mergeable is MERGEABLE|CONFLICTING|UNKNOWN
open_sync_pr() {
  gh pr list -R "$1" --state open --json headRefName,number,url,mergeable \
    --jq '.[] | select(.headRefName | startswith("xpsync-")) | "\(.number) \(.url) \(.mergeable)"' \
    2>/dev/null | head -1 || true
}

# per-check "name<TAB>state<TAB>job-url" lines
pr_checks() {
  gh pr checks "$2" -R "$1" --json name,state,link --jq '.[] | "\(.name)\t\(.state)\t\(.link)"' 2>/dev/null || true
}

# classify check lines → "green pending macos-pending macos-cancelled failed"
# macos CANCELLED counts as macos-pending-family (runner-capacity kill —
# waivable + retryable); macos FAILURE and friends are real failures
classify() {
  awk -F'\t' '{
      name=$1; s=$2
      if (s ~ /^(SUCCESS|SKIPPED|NEUTRAL)$/) p++
      else if (name ~ /^macos/ && s == "CANCELLED") mc++
      else if (s ~ /^(FAILURE|CANCELLED|ERROR|STARTUP_FAILURE|TIMED_OUT|ACTION_REQUIRED|STALE)$/) f++
      else if (name ~ /^macos/) mp++
      else q++
    }
    END { print p+0, q+0, mp+0, mc+0, f+0 }'
}

# run id of a cancelled macos check (for a capacity retry), if any
macos_cancelled_run() {
  gh pr checks "$2" -R "$1" --json name,state,link \
    --jq '.[] | select(.name | startswith("macos")) | select(.state == "CANCELLED") | .link' \
    2>/dev/null | sed -n 's|.*/runs/\([0-9]*\)/job/.*|\1|p' | head -1 || true
}

# minutes since the PR was opened (checks start at PR creation)
pr_age_min() {
  local created epoch
  created=$(gh pr view "$2" -R "$1" --json createdAt --jq .createdAt 2>/dev/null || true)
  [ -n "${created}" ] || { echo 0; return; }
  epoch=$(date -j -u -f "%Y-%m-%dT%H:%M:%SZ" "${created}" +%s 2>/dev/null || echo 0)
  [ "${epoch}" -gt 0 ] || { echo 0; return; }
  echo $(( ($(date +%s) - epoch) / 60 ))
}

cmd_dispatch() {
  local ok=0 bad=0 repo
  while read -r repo; do
    if gh workflow run xpsync.yml -R "${repo}" >/dev/null 2>&1; then
      echo "dispatched: ${repo}"
      ok=$((ok + 1))
    else
      echo "FAILED dispatch: ${repo}"
      bad=$((bad + 1))
    fi
  done < <(repo_list "${1:-}")
  echo "-- ${ok} dispatched, ${bad} failed"
}

cmd_list() {
  local repo pr
  while read -r repo; do
    pr=$(open_sync_pr "${repo}")
    if [ -n "${pr}" ]; then
      echo "${pr}" | awk '{print $2}'
    else
      echo "${repo}: no open sync PR" >&2
    fi
  done < <(repo_list "${1:-}")
}

cmd_status() {
  local repo pr prnum prurl mstate
  while read -r repo; do
    pr=$(open_sync_pr "${repo}")
    if [ -z "${pr}" ]; then
      echo "${repo}: no open sync PR"
      continue
    fi
    prnum=${pr%% *} prurl=$(echo "${pr}" | awk '{print $2}') mstate=${pr##* }
    [ "${mstate}" = MERGEABLE ] && mstate= || mstate=" — ${mstate}"
    read -r p q mp mc f <<<"$(pr_checks "${repo}" "${prnum}" | classify)"
    echo "${repo}: ${prurl} — ${p} green, ${q} pending, ${mp} macos-pending, ${mc} macos-cancelled, ${f} failed ($(pr_age_min "${repo}" "${prnum}")m old)${mstate}"
  done < <(repo_list "${1:-}")
}

cmd_ready() {
  local repo pr prnum prurl mstate age
  while read -r repo; do
    pr=$(open_sync_pr "${repo}")
    [ -n "${pr}" ] || continue
    prnum=${pr%% *} prurl=$(echo "${pr}" | awk '{print $2}') mstate=${pr##* }
    if [ "${mstate}" = CONFLICTING ]; then
      echo "${repo}: ${prurl} — CONFLICTING (merge conflicts), needs a re-sync or manual rebase" >&2
      continue
    fi
    read -r p q mp mc f <<<"$(pr_checks "${repo}" "${prnum}" | classify)"
    { [ "${f}" -gt 0 ] || [ "${q}" -gt 0 ]; } && continue
    if [ "${mp}" -gt 0 ] || [ "${mc}" -gt 0 ]; then
      age=$(pr_age_min "${repo}" "${prnum}")
      if [ "${age}" -ge "${MACOS_TIMEOUT_MIN}" ]; then
        echo "${prurl}"
        echo "${repo}: ready via waiver — macos checks never green after ${age}m" >&2
      fi
      continue
    fi
    echo "${prurl}"
  done < <(repo_list "${1:-}")
}

cmd_merge() {
  local repo pr prnum prurl mstate age rerun
  while read -r repo; do
    pr=$(open_sync_pr "${repo}")
    [ -n "${pr}" ] || continue
    prnum=${pr%% *} prurl=$(echo "${pr}" | awk '{print $2}') mstate=${pr##* }
    if [ "${mstate}" = CONFLICTING ]; then
      echo "${repo}: ${prurl} — CONFLICTING (merge conflicts), not merging — needs a re-sync or manual rebase"
      continue
    fi
    read -r p q mp mc f <<<"$(pr_checks "${repo}" "${prnum}" | classify)"
    if [ "${f}" -gt 0 ]; then
      echo "${repo}: ${prurl} — ${f} check(s) FAILED, not merging"
      continue
    fi
    if [ "${q}" -gt 0 ]; then
      echo "${repo}: ${prurl} — ${q} check(s) pending, skipping"
      continue
    fi
    if [ "${mp}" -gt 0 ] || [ "${mc}" -gt 0 ]; then
      age=$(pr_age_min "${repo}" "${prnum}")
      if [ "${age}" -ge "${MACOS_TIMEOUT_MIN}" ]; then
        if gh pr merge "${prnum}" -R "${repo}" --merge --delete-branch >/dev/null 2>&1; then
          echo "${repo}: merged ${prurl} — WITHOUT macos build (macos checks never green after ${age}m)"
        else
          echo "${repo}: ${prurl} — merge failed (conflict or perms)"
        fi
        continue
      fi
      rerun=$(macos_cancelled_run "${repo}" "${prnum}")
      if [ -n "${rerun}" ]; then
        gh run rerun "${rerun}" -R "${repo}" --failed >/dev/null 2>&1 \
          && echo "${repo}: ${prurl} — macos cancelled (runner capacity?), re-queued run ${rerun}; merging next pass or waiving at ${MACOS_TIMEOUT_MIN}m" \
          || echo "${repo}: ${prurl} — macos cancelled, rerun of ${rerun} failed; will waive at ${MACOS_TIMEOUT_MIN}m"
      else
        echo "${repo}: ${prurl} — only macos pending (${age}m < ${MACOS_TIMEOUT_MIN}m), skipping"
      fi
      continue
    fi
    if gh pr merge "${prnum}" -R "${repo}" --merge --delete-branch >/dev/null 2>&1; then
      echo "${repo}: merged ${prurl}"
    else
      echo "${repo}: ${prurl} — merge failed (conflict or perms)"
    fi
  done < <(repo_list "${1:-}")
}

case "${1:-}" in
  repos) repos ;;
  dispatch) cmd_dispatch "${2:-}" ;;
  list) cmd_list "${2:-}" ;;
  ready) cmd_ready "${2:-}" ;;
  status) cmd_status "${2:-}" ;;
  merge) cmd_merge "${2:-}" ;;
  *) echo "usage: $0 {repos|dispatch|list|ready|status|merge} [repo]" >&2; exit 1 ;;
esac
