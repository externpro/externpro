#!/usr/bin/env python3
# syncwave: fleet sync wave — seed=syncs on cascade.yml. Dispatches a plain
# xpsync (no inputs — works on any deployed caller version) at every catalog
# repo lacking an open sync PR, then reports the wave as a live status table
# on a tracking issue (`sync wave: catalog-<YYMMDD>`), rewritten in place on
# every run. Membership is derived: an open xpsync-* PR on the default ref IS
# a member — PRs from manual dispatches or earlier waves are adopted. Merges
# carry no release:tag, so they dead-end by construction (no tag, no build,
# no release). AUTO_MERGE merges ready/waivable PRs (--merge --delete-branch)
# under PTOKEN.
#
# states: synced | ready | waivable | in-flight | stuck | blocked |
# needs-dispatch
# waivable = only macos checks outstanding past MACOS_TIMEOUT_MIN — the
# hosted-runner capacity kill (queued ~15m then CANCELLED with zero steps);
# a cancelled macos run is re-queued once while the PR is young.
# stuck = no check runs at all past MACOS_TIMEOUT_MIN — a queued workflow
# run that never produced jobs, or nothing ever triggered; never merges.
# needs-dispatch includes repos whose last sync run failed — a retry
# resumes on the repo's xpsync branch and picks up fixes committed there.
#
# env: GITHUB_REPOSITORY (owner/repo), PTOKEN (XPRO_TOKEN — member-repo
# dispatch/merge/checks; degrades to report-only without it), AUTO_MERGE,
# DISPATCH_PACE_SECONDS (default 20), MERGE_PACE_SECONDS (default 5),
# MACOS_TIMEOUT_MIN (default 15).
# --dry-run prints the table without dispatching, merging, or writing issues.
import base64, json, os, re, subprocess, sys, time
from datetime import datetime, timezone

REPO = os.environ.get('GITHUB_REPOSITORY') or sys.exit(
    'GITHUB_REPOSITORY unset — run e.g.\n'
    '  GITHUB_REPOSITORY=externpro/externpro python3 scripts/cascade/syncwave.py --dry-run')
PT = os.environ.get('PTOKEN') or None
DRY = '--dry-run' in sys.argv
AUTO_MERGE = os.environ.get('AUTO_MERGE') == 'true'
RETRY_MACOS = os.environ.get('RETRY_MACOS') == 'true'
# inputs.* are empty strings (not unset) on non-dispatch events — `or`, not defaults
PACE = int(os.environ.get('DISPATCH_PACE_SECONDS') or '20')
MERGE_PACE = int(os.environ.get('MERGE_PACE_SECONDS') or '5')
MACOS_MIN = int(os.environ.get('MACOS_TIMEOUT_MIN') or '15')
NOW = datetime.now(timezone.utc)

GREEN = {'SUCCESS', 'SKIPPED', 'NEUTRAL'}
FAILED = {'FAILURE', 'CANCELLED', 'ERROR', 'STARTUP_FAILURE', 'TIMED_OUT',
          'ACTION_REQUIRED', 'STALE'}
STATES = ['blocked', 'stuck', 'dispatched', 'needs-dispatch', 'in-flight',
          'waivable', 'ready', 'synced']
EMOJI = {'synced': '✅', 'ready': '🟢', 'waivable': '🟡', 'in-flight': '🔵',
         'stuck': '🔴', 'blocked': '🔴', 'needs-dispatch': '⚪',
         'dispatched': '🟣'}


def gherr(args, token=None):
    env = dict(os.environ)
    if token:
        env['GH_TOKEN'] = token
    r = subprocess.run(['gh'] + args, capture_output=True, text=True, env=env)
    return r.stdout.strip(), r.stderr.strip(), r.returncode


def gh(args, token=None, check=False):
    out, err, rc = gherr(args, token)
    if check and rc != 0:
        raise RuntimeError(f"gh {' '.join(args)}: {err}")
    return out, rc


def ghj(args, token=None):
    out, _ = gh(args, token)
    try:
        return json.loads(out) if out else None
    except json.JSONDecodeError:
        return None


def catalog():
    """deps.json nodes on main → [owner/repo, ...]"""
    raw, _ = gh(['api', f'repos/{REPO}/contents/cmake/deps.json', '--jq', '.content'])
    if not raw:
        sys.exit('could not fetch deps.json')
    nodes = json.loads(base64.b64decode(raw))['nodes']
    return [n['repo'].removeprefix('github.com/') for n in nodes.values()]


def age_min(iso):
    try:
        created = datetime.fromisoformat(iso.replace('Z', '+00:00'))
        return int((NOW - created).total_seconds() // 60)
    except (TypeError, ValueError):
        return 0


def run_md(repo, run_id):
    return f'[run {run_id}](https://github.com/{repo}/actions/runs/{run_id})'


def pr_checks(repo, sha):
    """latest check run per name on the head sha — `gh pr checks` only
    sees check suites GitHub linked to the PR (pull_request/push events);
    a dispatch-triggered rebuild still covers the commit, and the wave
    only cares that the sha has CI coverage"""
    crs = (ghj(['api', f'repos/{repo}/commits/{sha}/check-runs'
                '?filter=latest&per_page=100'], token=PT) or {}) \
        .get('check_runs', [])
    return [{'name': c['name'],
             'state': ((c['conclusion'] or '') if c['status'] == 'completed'
                       else c['status'] or 'queued').upper(),
             'link': c.get('html_url') or ''}
            for c in crs]


def classify(repo, pr):
    """open sync PR → (state, checks-summary, note)"""
    if pr.get('mergeable') == 'CONFLICTING':
        return 'blocked', '—', 'CONFLICTING — needs a re-sync or manual rebase'
    checks = pr_checks(repo, pr['headRefOid'])
    p = q = mp = mc = f = 0
    cancelled_run = None
    for c in checks:
        name, state = c['name'], c['state']
        if state in GREEN:
            p += 1
        elif name.startswith('macos') and state == 'CANCELLED':
            mc += 1
            if not cancelled_run:
                m = re.search(r'/runs/(\d+)/job/', c.get('link') or '')
                cancelled_run = m.group(1) if m else None
        elif state in FAILED:
            f += 1
        elif name.startswith('macos'):
            mp += 1
        else:
            q += 1
    total = p + q + mp + mc + f
    summary = f'{p} green' \
        + (f', {q} pending' if q else '') \
        + (f', {mp + mc} macos' if mp + mc else '') \
        + (f', {f} failed' if f else '') if total else 'no checks'
    age = age_min(pr.get('createdAt'))
    url = pr['url']
    if not checks:
        if age < MACOS_MIN:
            return 'in-flight', summary, 'no checks yet'
        # zombie — a queued workflow run that never produced jobs, or
        # nothing ever triggered; must NOT merge (no CI coverage)
        wr = (ghj(['api', f'repos/{repo}/actions/runs'
                   f'?head_sha={pr["headRefOid"]}&per_page=5'], token=PT) or {}) \
            .get('workflow_runs', [])
        # GitHub force-disables Actions on forks (upstream scheduled CI) —
        # the run records queued but never schedules; rest lies (enabled:
        # true) so hint at the probable cause instead of asserting it
        fork = ' — repo is a fork; Actions may be disabled' if ghj(
            ['api', f'repos/{repo}', '--jq', '.fork'], token=PT) else ''
        note = (f'[run {wr[0]["id"]}]({wr[0]["html_url"]}) {wr[0]["status"]} '
                f'{age_min(wr[0]["created_at"])}m — no jobs{fork}'
                if wr else f'no workflow runs triggered{fork}')
        return 'stuck', summary, note
    if f:
        return 'blocked', summary, f'{f} check(s) failed'
    if q:
        return 'in-flight', summary, ''
    if mp + mc:
        if age >= MACOS_MIN:
            # -f retry_macos: re-run failed jobs on the cancelled macos run
            # (same as the UI button) instead of waiving — paced like
            # dispatches so a fleet of retries isn't a fresh burst
            if mc and cancelled_run and RETRY_MACOS:
                if not DRY and PT:
                    _, rc = gh(['run', 'rerun', cancelled_run, '-R', repo, '--failed'],
                               token=PT)
                    if rc == 0:
                        time.sleep(PACE)
                        return 'in-flight', summary, \
                            're-queued cancelled macos ' + run_md(repo, cancelled_run)
                    return 'waivable', summary, 'macos re-queue failed — still waivable'
                return 'waivable', summary, \
                    f'would re-queue macos {run_md(repo, cancelled_run)} (retry_macos)'
            return 'waivable', summary, f'macos checks never green after {age}m'
        if mc and cancelled_run and PT and not DRY:
            _, rc = gh(['run', 'rerun', cancelled_run, '-R', repo, '--failed'], token=PT)
            note = f'macos cancelled — re-queued {run_md(repo, cancelled_run)}' \
                if rc == 0 else 'macos cancelled — rerun failed; waives at timeout'
            return 'in-flight', summary, note
        return 'in-flight', summary, f'only macos outstanding ({age}m < {MACOS_MIN}m)'
    return 'ready', summary, ''


def repo_state(repo, target_sha):
    """→ dict(repo, state, url, checks, note); synced = .externpro at or
    past this wave's baseline, not latest main (the wave's target is pinned
    at creation — externpro moving again doesn't re-orphan merged repos)"""
    prs = ghj(['pr', 'list', '-R', repo, '--state', 'open', '--limit', '5',
               '--json', 'number,url,headRefName,headRefOid,mergeable,createdAt'], token=PT) or []
    pr = next((p for p in prs if p['headRefName'].startswith('xpsync-')), None)
    if pr:
        state, summary, note = classify(repo, pr)
        return {'repo': repo, 'state': state, 'url': pr['url'], 'checks': summary,
                'note': note, 'num': pr['number']}
    run = ghj(['run', 'list', '-R', repo, '--workflow', 'xpsync.yml', '--limit', '1',
               '--json', 'status,conclusion,url'], token=PT)
    run = run[0] if run else {}
    if run.get('status') in ('queued', 'in_progress'):
        return {'repo': repo, 'state': 'in-flight', 'url': '', 'checks': '—',
                'note': f'[sync running]({run["url"]})'}
    if run.get('conclusion') == 'failure':
        # a failed sync run retries like a never-synced repo: its only
        # retry path is another dispatch, and xpsync resumes on the
        # repo's xpsync branch so a fix committed there is picked up;
        # a failing sync-PR build re-triggers itself on push, so it
        # stays blocked pending that fix — no dispatch needed
        return {'repo': repo, 'state': 'needs-dispatch', 'url': '', 'checks': '—',
                'note': f'last [sync failed]({run["url"]})'}
    gitlink = ghj(['api', f'repos/{repo}/contents/.externpro', '--jq', '.sha'], token=PT)
    if gitlink and gitlink != target_sha:
        # is the repo's pinned sha at-or-past the wave baseline? compare
        # inside externpro: 'behind'/'identical' → at-or-past → synced;
        # 'ahead' (baseline ahead of pin) or 'diverged' → needs-dispatch
        rel = ghj(['api', f'repos/{REPO}/compare/{gitlink}...{target_sha}',
                   '--jq', '.status'], token=PT)
        if rel in ('behind', 'identical'):
            return {'repo': repo, 'state': 'synced', 'url': '', 'checks': '—', 'note': ''}
        return {'repo': repo, 'state': 'needs-dispatch', 'url': '', 'checks': '—', 'note': ''}
    if gitlink == target_sha:
        return {'repo': repo, 'state': 'synced', 'url': '', 'checks': '—', 'note': ''}
    return {'repo': repo, 'state': 'needs-dispatch', 'url': '', 'checks': '—',
            'note': 'legacy .devcontainer layout' if not gitlink else ''}


def render(rows, target_sha):
    lines = [f'<!-- syncwave-target:{target_sha} -->', '',
             'A fleet `xpsync` wave: every catalog repo syncing to externpro '
             f'`{target_sha[:10]}` (the wave\'s pinned baseline — externpro '
             '`main` moving again does not churn members), merging without '
             '`release:tag` — merges dead-end (no tag, no build, no '
             'release). State re-derives on each `cascade.yml` run with '
             '`-f seed=syncs`.', '',
             f'_updated {NOW:%Y-%m-%d %H:%M} UTC_', '',
             '| repo | state | sync PR | checks | notes |',
             '|---|---|---|---|---|']
    for s in STATES:
        for r in rows:
            if r['state'] != s:
                continue
            pr = f"[#{r['num']}]({r['url']})" if r['url'] else '—'
            lines.append(f"| [{r['repo']}](https://github.com/{r['repo']}) "
                         f"| {EMOJI[r['state']]} {r['state']} "
                         f"| {pr} | {r['checks']} | {r['note']} |")
    counts = {s: sum(1 for r in rows if r['state'] == s) for s in STATES}
    lines += ['', ' · '.join(f'{EMOJI[s]} {s}: {counts[s]}' for s in STATES), '',
              '_re-run: comment `/syncs` on this issue — re-queues '
              'cancelled macos builds; `/syncs merge` also merges '
              'ready + waivable PRs_']
    return '\n'.join(lines)


def main():
    # wave baseline: reuse the sha pinned in the tracking issue (a wave
    # syncs to one externpro commit — later main commits don't re-orphan
    # merged members), else recover it from an in-flight sync PR, else
    # pin main now
    url, _ = gh(['issue', 'list', '-R', REPO, '--state', 'open', '--search',
                 '"sync wave:" in:title', '--json', 'url',
                 '--jq', '.[0].url // empty'])
    target_sha = None
    if os.environ.get('BASELINE'):
        # explicit -f baseline: resolve the ref/sha and re-pin the wave
        target_sha, rc = gh(['api', f'repos/{REPO}/commits/{os.environ["BASELINE"]}',
                             '--jq', '.sha'])
        if rc != 0 or not target_sha:
            sys.exit(f"could not resolve baseline '{os.environ['BASELINE']}'")
    if url and not target_sha:
        body, _ = gh(['issue', 'view', url.rsplit('/', 1)[-1], '-R', REPO,
                      '--json', 'body', '--jq', '.body'])
        m = re.search(r'syncwave-target:([0-9a-f]{40})', body)
        target_sha = m.group(1) if m else None
    if not target_sha:
        # an already-dispatched sync PR's .externpro gitlink records what the
        # wave actually synced to — pinning current main instead would mark
        # every merged member behind the baseline if main moved between
        # dispatching and this run
        for r in catalog():
            prs = ghj(['pr', 'list', '-R', r, '--state', 'open', '--limit', '5',
                       '--json', 'headRefName'], token=PT) or []
            br = next((p['headRefName'] for p in prs
                       if p['headRefName'].startswith('xpsync-')), None)
            if not br:
                continue
            target_sha = ghj(['api', f'repos/{r}/contents/.externpro?ref={br}',
                              '--jq', '.sha'], token=PT)
            if target_sha:
                print(f'wave baseline {target_sha[:10]} adopted from '
                      f'{r} {br}', flush=True)
                break
    if not target_sha:
        # no syncs in flight — pin main; the dispatches below run after the
        # pin so every member lands at-or-past it
        target_sha, _ = gh(['api', f'repos/{REPO}/commits/main', '--jq', '.sha'])
    rows = []
    for r in catalog():
        row = repo_state(r, target_sha)
        print(f'{row["repo"]}: {row["state"]}', flush=True)
        rows.append(row)

    # log the status table before the paced dispatch/merge loops so a run
    # doesn't sit silent for ~25 min; re-rendered below for the issue PATCH
    table = render(rows, target_sha)
    print(table)

    # dispatch the gaps (plain xpsync — any caller version), paced
    dispatched = []
    if PT and not DRY:
        for r in rows:
            if r['state'] != 'needs-dispatch':
                continue
            prior = r['note']
            _, err, rc = gherr(['workflow', 'run', 'xpsync.yml', '-R', r['repo']],
                               token=PT)
            if rc == 0:
                r['state'] = 'dispatched'
                r['note'] = 'xpsync dispatched'
            else:
                # stays needs-dispatch (retryable) — surface why
                r['note'] = 'dispatch FAILED — ' \
                    + (err.splitlines()[0] if err else f'rc={rc}')
            if prior:
                r['note'] += f' — {prior}'
            print(f'{"dispatched" if rc == 0 else "dispatch failed"} '
                  f'{r["repo"]}', flush=True)
            dispatched.append(r['repo'])
            if PACE:
                time.sleep(PACE)
    else:
        for r in rows:
            if r['state'] == 'needs-dispatch':
                r['note'] = ('no XPRO_TOKEN — dispatch manually'
                             if not DRY else 'would dispatch xpsync') \
                    + (f' — {r["note"]}' if r['note'] else '')

    # merge the ready set under auto_merge — gently paced (MERGE_PACE_SECONDS):
    # wave merges fire no tag/build pipeline, but a rapid burst of mutating
    # REST calls can trip GitHub secondary rate limits
    if AUTO_MERGE and PT and not DRY:
        for r in rows:
            if r['state'] not in ('ready', 'waivable'):
                continue
            waived = r['state'] == 'waivable'
            out, rc = gh(['pr', 'merge', str(r['num']), '-R', r['repo'],
                          '--merge', '--delete-branch'], token=PT)
            if rc == 0:
                r['state'] = 'synced'
                r['note'] = (f'merged WITHOUT macos build — {r["note"]}'
                             if waived else 'merged')
            else:
                r['note'] = f'merge failed: {out or rc}'
            print(f'{"merged" if rc == 0 else "merge failed"} '
                  f'{r["repo"]}#{r["num"]}', flush=True)
            if MERGE_PACE:
                time.sleep(MERGE_PACE)
    elif AUTO_MERGE:
        print('::warning::auto_merge requested but no PTOKEN — report only',
              file=sys.stderr)

    # sweep: delete the persistent xpsync branch once all its commits are
    # in xpro — the per-run branch auto-deletes on merge but xpsync
    # lingers; covers the auto-merges above and manual merges alike
    if PT and not DRY:
        for r in rows:
            if r['state'] != 'synced':
                continue
            rel = ghj(['api', f'repos/{r["repo"]}/compare/xpro...xpsync',
                       '--jq', '.status'], token=PT)
            if rel not in ('behind', 'identical'):
                continue
            _, rc = gh(['api', f'repos/{r["repo"]}/git/refs/heads/xpsync',
                        '-X', 'DELETE'], token=PT)
            if rc == 0:
                r['note'] = (r['note'] + ' · ' if r['note'] else '') \
                    + 'xpsync branch deleted'
            print(f'{"dropped" if rc == 0 else "could not drop"} '
                  f'{r["repo"]} xpsync branch', flush=True)

    # merge/branch-drop notes landed after the printed table — re-render
    # so the issue PATCH carries the final state
    table = render(rows, target_sha)

    # tracking issue: reuse the open 'sync wave:' issue, else create
    if DRY:
        return
    if not url:
        title = f'sync wave: catalog-{NOW:%y%m%d}'
        url, rc = gh(['issue', 'create', '-R', REPO, '--title', title,
                      '--body', table], check=False)
        if rc != 0:
            sys.exit(f'could not create tracking issue: {url}')
        print(f'created tracking issue {url}')
    else:
        print(f'updating tracking issue {url}')
    num = url.rsplit('/', 1)[-1]
    # same dressing as cascade tracking issues: label, milestone (lowest
    # open NN.NN), externpro<yy> project + Status=In Progress
    subprocess.run(['gh', 'issue', 'edit', num, '-R', REPO,
                    '--add-label', 'cascade'], capture_output=True)
    titles = [m['title'] for m in (ghj(['api', f'repos/{REPO}/milestones?state=open']) or [])
              if re.fullmatch(r'\d+\.\d+', m['title'])]
    if titles:
        subprocess.run(['gh', 'issue', 'edit', num, '-R', REPO, '--milestone',
                        min(titles, key=lambda t: tuple(map(int, t.split('.'))))],
                       capture_output=True)
    subprocess.run([sys.executable, 'scripts/cascade/project.py', num,
                    'In Progress'], capture_output=True)
    with open('/tmp/syncwave.md', 'w') as fh:
        fh.write(table)
    subprocess.run(['gh', 'issue', 'edit', num, '-R', REPO,
                    '--body-file', '/tmp/syncwave.md'], check=True)
    summary_path = os.environ.get('GITHUB_STEP_SUMMARY')
    if summary_path:
        with open(summary_path, 'a') as fh:
            fh.write(table + '\n')


if __name__ == '__main__':
    main()
