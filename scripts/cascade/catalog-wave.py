#!/usr/bin/env python3
# catalog-wave: the fleet wavefront driver — runs every whole-catalog
# operation on cascade.yml. seed=syncs is a sync wave (release_tag=false:
# merges dead-end at the sync PR — no tag, no build, no release);
# seed=all is a full catalog rebuild (release_tag=true: each merged sync
# PR tags + builds + releases). A named-seed cascade delegates its
# affected set to this driver too, so every trigger produces the same
# status table on its tracking issue.
#
# a run is one advance pass, not the whole wave: classify every member →
# merge all-green PRs → dispatch the dep-unblocked gaps inside a rolling
# DISPATCH_WINDOW → rewrite the status table on the tracking issue. a
# schedule: cadence re-drives the wave while its issue is open; closing
# the issue is the abort.
#
# states: synced | released | ready | in-flight | stuck | blocked |
# waiting | needs-dispatch | dispatched | deferred-macOS
# waiting = dep-gated: an in-graph dep hasn't reached the wave's
# done-state (synced under release_tag=false; released under
# release_tag=true — pin on cascade/<anchor> is additionally required
# once seed=all anchors exist).
# deferred-macOS = only macOS checks outstanding and none picked up by
# a runner — never merges until all-green and does not hold a
# dispatch-window slot. running-macOS = same but a macOS job is
# IN_PROGRESS — counts in the window (it can finish unaided).
# stuck = no check runs at all past MACOS_TIMEOUT_MIN — a queued
# workflow run that never produced jobs, or nothing ever triggered.
# needs-dispatch includes repos whose last sync run failed — a retry
# resumes on the repo's xpsync branch and picks up fixes committed there.
#
# env: GITHUB_REPOSITORY (owner/repo), PTOKEN (XPRO_TOKEN — member-repo
# dispatch/merge/checks; degrades to report-only without it),
# SEED ('syncs'|'all'|<seed> — selects RELEASE_TAG and the issue title
# prefix; '' = discovery: adopt whichever wave issue is open),
# TRACKING_ISSUE (issue number to adopt — named-seed
# delegation), WAVE_REPOS (comma-separated owner/repo row-set override),
# ISSUE_TITLE (full title override for issue creation),
# AUTO_MERGE ('false' opts out), DISPATCH_WINDOW (in-flight slots; rows
# parked on macOS capacity don't count), DISPATCH_PACE_SECONDS,
# MERGE_PACE_SECONDS, MACOS_TIMEOUT_MIN, BASELINE (externpro ref/sha
# to pin the wave to). defaults live at the top of the file.
# --dry-run prints the table without dispatching, merging, or writing.
import base64, json, os, re, subprocess, sys, time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, available_timezones

REPO = os.environ.get('GITHUB_REPOSITORY') or sys.exit(
    'GITHUB_REPOSITORY unset — run e.g.\n'
    '  GITHUB_REPOSITORY=externpro/externpro python3 scripts/cascade/catalog-wave.py --dry-run')
PT = os.environ.get('PTOKEN') or None
DRY = '--dry-run' in sys.argv
# SEED '' (schedule runs / issue discovery) → scan both issue prefixes
# and infer the mode from whichever tracking issue is found
SEED = os.environ.get('SEED') or ''
RELEASE_TAG = SEED not in ('', 'syncs')
# inputs.* are empty strings (not unset) on non-dispatch events — `or`, not defaults
AUTO_MERGE = (os.environ.get('AUTO_MERGE') or 'true') != 'false'
WINDOW = int(os.environ.get('DISPATCH_WINDOW') or '10')
PACE = int(os.environ.get('DISPATCH_PACE_SECONDS') or '20')
MERGE_PACE = int(os.environ.get('MERGE_PACE_SECONDS') or '5')
MACOS_MIN = int(os.environ.get('MACOS_TIMEOUT_MIN') or '15')
COLD_ADVANCE = int(os.environ.get('ADVANCE_COLD_SECONDS') or '300')
CHAINED = os.environ.get('CHAINED_ADVANCE') == 'true'
EVENT = os.environ.get('GITHUB_EVENT_NAME', '')
# triggers that carry no payload other runs would not re-derive — safe
# to drop when a newer run is queued behind. explicit ops (seeds,
# member cascade-seed reports, fold/abort) always run
PASSIVE = CHAINED or EVENT in ('schedule', 'pull_request') \
    or (EVENT == 'workflow_dispatch' and not SEED)
TRACKING_ISSUE = os.environ.get('TRACKING_ISSUE') or ''
WAVE_REPOS = [r for r in re.split(r'[,\s]+', os.environ.get('WAVE_REPOS') or '') if r]
# build-order's notification list — out-of-org dependents of wave
# members ({"name","repo","depends_on","level"}); not wave rows
try:
    EXTERNALS = json.loads(os.environ.get('WAVE_EXTERNAL') or '[]')
except json.JSONDecodeError:
    EXTERNALS = []
ISSUE_TITLE = os.environ.get('ISSUE_TITLE') or ''
ANCHOR = os.environ.get('ANCHOR') or ''
NOW = datetime.now(timezone.utc)
LOCAL_TZ = None  # resolved once in main() from the actor's location

GREEN = {'SUCCESS', 'SKIPPED', 'NEUTRAL'}
FAILED = {'FAILURE', 'CANCELLED', 'ERROR', 'STARTUP_FAILURE', 'TIMED_OUT',
          'ACTION_REQUIRED', 'STALE'}
STATES = ['blocked', 'stuck', 'dispatched', 'in-flight', 'running-macOS',
          'deferred-macOS', 'ready', 'synced', 'released',
          'needs-dispatch', 'waiting']
EMOJI = {'synced': '✅', 'released': '🚀', 'ready': '🟢', 'in-flight': '🔵',
         'stuck': '🔴', 'blocked': '🔴', 'needs-dispatch': '⚪',
         'dispatched': '🟣', 'waiting': '⏳', 'deferred-macOS': '🟡',
         'running-macOS': '🟠'}
# in-motion states get a hosted spinner GIF instead of an emoji —
# <img> in an issue body animates, emoji can't. 🟡 stays static for
# deferred-macOS: parked should look parked
SPIN = {'in-flight': 'blue', 'running-macOS': 'orange',
        'dispatched': 'purple'}

def icon(s):
    """state → table icon: animated ring spinner for in-motion states,
    emoji otherwise"""
    if s in SPIN:
        return (f'<img src="https://raw.githubusercontent.com/{REPO}/main'
                f'/.github/assets/spin-{SPIN[s]}.gif" width="16">')
    return EMOJI.get(s, '⚪')
# open-PR states occupy a dispatch-window slot — states that can't
# progress on their own are exempt: deferred-macOS (parked on hosted
# macOS capacity), stuck/blocked (parked on human attention)
IN_FLIGHT = {'dispatched', 'in-flight', 'running-macOS', 'ready'}

def fmt_checks(g=0, pend=0, mq=0, mr=0, f=0):
    """compact build tally for the notes column: 🟢 green, ⚪ pending,
    🟡 macOS queued/parked, 🟠 macOS on-runner, 🔴 failed —
    zero counts omitted"""
    return ' '.join(x for x in (
        f'🟢{g}' if g else '', f'⚪{pend}' if pend else '',
        f'🟡{mq}' if mq else '', f'🟠{mr}' if mr else '',
        f'🔴{f}' if f else '') if x)
# states that can still move on the next pass — parked rows (stuck,
# blocked, waiting, needs-dispatch) don't sustain the wave's
# self-chain: they wait for the sparse cron or a manual re-run
LIVE = {'dispatched', 'in-flight', 'running-macOS', 'deferred-macOS',
        'ready'}
# shorter state-column labels — internal names stay canonical; the 🟠/🟡
# icon carries the running/queued distinction
LABEL = {'deferred-macOS': 'macOS', 'running-macOS': 'macOS',
         'needs-dispatch': 'queued'}
ACTED = 0  # merges + dispatches + closes + re-queues made this pass
PREV_NOTES = {}  # repo → last pass's table row, parsed from the issue body


def gherr(args, token=None):
    env = dict(os.environ)
    if token:
        env['GH_TOKEN'] = token
    r = subprocess.run(['gh'] + args, capture_output=True, text=True,
                       env=env, encoding='utf-8', errors='replace')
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


def ghs(args, token=None):
    """gh api --jq scalar (sha/status strings aren't JSON — json.loads
    on a bare 'ahead' or sha raises, so ghj can't read them)"""
    out, _ = gh(args, token)
    return out or None


def catalog():
    """deps.json on main → ({pkg: owner/repo}, edges, external pkgs)
    — external = catalog nodes whose repo org isn't the catalog's
    (build-order's notification list; the wave can't drive them)"""
    raw, _ = gh(['api', f'repos/{REPO}/contents/cmake/deps.json', '--jq', '.content'])
    if not raw:
        sys.exit('could not fetch deps.json')
    d = json.loads(base64.b64decode(raw))
    repos = {k: v['repo'].removeprefix('github.com/') for k, v in d['nodes'].items()}
    org = d.get('catalog', '/').partition('/')[0]
    ext = {k for k, v in repos.items() if v.partition('/')[0] != org}
    return repos, d['edges'], ext


def graph(pkgs, edges, rowset):
    """→ (deps, level): in-graph dep pkg-names per pkg + dep-depth, both
    restricted to rowset (pkg names present in this wave). For the whole
    catalog level is absolute dep-depth; scoped to an affected set it is
    depth-from-seed. Cycle-safe (visited set short-circuits)"""
    deps = {k: set() for k in rowset}
    for e in edges:
        if e['dependent'] in rowset and e['dependency'] in rowset:
            deps[e['dependent']].add(e['dependency'])
    lvl = {}

    def depth(k, seen):
        if k in lvl:
            return lvl[k]
        if k in seen:
            return 0
        lvl[k] = 0 if not deps[k] else \
            1 + max(depth(d, seen | {k}) for d in deps[k])
        return lvl[k]

    for k in deps:
        depth(k, set())
    return deps, lvl


def age_min(iso):
    try:
        created = datetime.fromisoformat(iso.replace('Z', '+00:00'))
        return int((NOW - created).total_seconds() // 60)
    except (TypeError, ValueError):
        return 0


def run_md(repo, run_id):
    return f'[run {run_id}](https://github.com/{repo}/actions/runs/{run_id})'


def run_attempts(repo, run_id):
    """→ attempt count for a workflow run; re-queues = attempts - 1"""
    a = ghs(['api', f'repos/{repo}/actions/runs/{run_id}',
             '--jq', '.run_attempt'], token=PT) if run_id else ''
    return int(a) if str(a).isdigit() else 1


def pr_checks(repo, sha):
    """latest check run per name on the head sha — `gh pr checks` only
    sees check suites GitHub linked to the PR (pull_request/push events);
    a dispatch-triggered rebuild still covers the commit, and the wave
    only cares that the sha has CI coverage. xpbuild-status is skipped:
    it's a mirror of the run's own jobs, not independent evidence — a
    stale failure post from a cancelled attempt would misreport as
    'blocked' while the re-queued run is still pending"""
    crs = (ghj(['api', f'repos/{repo}/commits/{sha}/check-runs'
                '?filter=latest&per_page=100'], token=PT) or {}) \
        .get('check_runs', [])
    return [{'name': c['name'],
             'state': ((c['conclusion'] or '') if c['status'] == 'completed'
                       else c['status'] or 'queued').upper(),
             'link': c.get('html_url') or ''}
            for c in crs if c['name'] != 'xpbuild-status']


def classify(repo, pr):
    """open sync PR → (state, checks-summary, note, prq); may re-queue a
    cancelled macOS run as a side effect (deferred-macOS recovery).
    prq = the PR run's re-queue count (attempts - 1)"""
    global ACTED
    if pr.get('mergeable') == 'CONFLICTING':
        return 'blocked', '—', 'CONFLICTING — needs a re-sync or manual rebase', 0
    checks = pr_checks(repo, pr['headRefOid'])
    p = q = mp = mr = mc = f = 0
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
        elif name.startswith('macos') and state == 'IN_PROGRESS':
            mr += 1
        elif name.startswith('macos'):
            mp += 1
        else:
            q += 1
    total = p + q + mp + mr + mc + f
    summary = fmt_checks(p, q, mp + mc, mr, f) if total else ''
    age = age_min(pr.get('createdAt'))
    if not checks:
        if age < MACOS_MIN:
            return 'in-flight', summary, 'no checks yet', 0
        # zombie — a queued workflow run that never produced jobs, or
        # nothing ever triggered; must NOT merge (no CI coverage)
        wr = (ghj(['api', f'repos/{repo}/actions/runs'
                   f'?head_sha={pr["headRefOid"]}&per_page=5'], token=PT) or {}) \
            .get('workflow_runs', [])
        if wr:
            # a run with jobs means check runs exist — the empty list
            # above was a transient API miss (rate limit), not a
            # zombie; don't park as stuck on it
            njobs = ghs(['api',
                         f'repos/{repo}/actions/runs/{wr[0]["id"]}/jobs'
                         '?per_page=1', '--jq', '.total_count'], token=PT)
            if njobs and int(njobs) > 0:
                return 'in-flight', summary, \
                    'check-runs listing empty but ' \
                    f'{run_md(repo, wr[0]["id"])} has {njobs} job(s)' \
                    ' — transient API miss', 0
        # GitHub force-disables Actions on forks (upstream scheduled CI) —
        # the run records queued but never schedules; rest lies (enabled:
        # true) so hint at the probable cause instead of asserting it
        fork = ' — repo is a fork; Actions may be disabled' if ghj(
            ['api', f'repos/{repo}', '--jq', '.fork'], token=PT) else ''
        note = (f'[run {wr[0]["id"]}]({wr[0]["html_url"]}) {wr[0]["status"]} '
                f'{age_min(wr[0]["created_at"])}m — no jobs{fork}'
                if wr else f'no workflow runs triggered{fork}')
        return 'stuck', summary, note, 0
    if f:
        return 'blocked', summary, f'{f} check(s) failed', 0
    if q:
        return 'in-flight', summary, '', 0
    if mp + mr + mc:
        # only macOS outstanding — running on a hosted runner, queued
        # behind capacity, or cancelled-for-capacity; only the queued/
        # cancelled forms park outside the dispatch window
        macos_run = cancelled_run or next(
            (m.group(1) for c in checks if c['name'].startswith('macos')
             for m in [re.search(r'/runs/(\d+)/job/', c.get('link') or '')]
             if m), None)
        prq = max(run_attempts(repo, macos_run) - 1, 0)
        if mr:
            return 'running-macOS', summary, '', prq
        if mp:
            return 'deferred-macOS', summary, '', prq
        if mc and cancelled_run:
            if PT and not DRY:
                _, rc = gh(['run', 'rerun', cancelled_run, '-R', repo, '--failed'],
                           token=PT)
                if rc == 0:
                    ACTED += 1
                    return 'deferred-macOS', summary, \
                        're-queued cancelled macOS ' \
                        + run_md(repo, cancelled_run), prq
                return 'deferred-macOS', summary, \
                    'macOS re-queue failed on ' + run_md(repo, cancelled_run), prq
            return 'deferred-macOS', summary, \
                f'would re-queue {run_md(repo, cancelled_run)}', prq
        return 'deferred-macOS', summary, \
            'macOS cancelled — no run id to re-queue', prq
    return 'ready', summary, '', 0


def resolve_anchor(issue_title, issue_body):
    """wave anchor name for RELEASE_TAG waves — ANCHOR env, then the
    wave-anchor: marker in the issue body, then the issue title suffix"""
    if ANCHOR:
        return ANCHOR
    m = re.search(r'wave-anchor:(\S+)', issue_body or '')
    if m:
        return m.group(1)
    m = re.match(r'cascade: (\S+)', issue_title or '')
    return m.group(1) if m else ''


def anchor_pins(anchor):
    """xp_<pkg> names pinned in pros-cascade.cmake on cascade/<anchor>"""
    raw, _ = gh(['api', f'repos/{REPO}/contents/cmake/pros-cascade.cmake'
                 f'?ref=cascade/{anchor}', '--jq', '.content'], token=PT)
    if not raw:
        return set()
    return set(re.findall(r'set\(xp_(\S+)', base64.b64decode(raw).decode()))


def release_probe(repo):
    """tag-mode 'released' check → (released?, release url, mergedAt):
    the newest merged xpsync-* PR's merge timestamp vs the repo's
    latest release"""
    prs = ghj(['pr', 'list', '-R', repo, '--state', 'merged', '--limit', '5',
               '--json', 'url,headRefName,mergedAt'], token=PT) or []
    pr = next((p for p in prs if p['headRefName'].startswith('xpsync-')), None)
    # gh release list has no url field — tagName → a well-known URL
    rel = ghj(['release', 'list', '-R', repo, '--limit', '1',
               '--json', 'tagName,publishedAt'], token=PT) or []
    rel = rel[0] if rel else {}
    rel_url = (f'https://github.com/{repo}/releases/tag/{rel["tagName"]}'
               if rel.get('tagName') else '')
    if pr and rel.get('publishedAt', '') > (pr.get('mergedAt') or ''):
        return True, rel_url, pr['mergedAt']
    # a draft release built after the sync merge is a member held back by
    # repo settings, not a check — publish it so the release event fires
    # (the coordinator's drafts step does this for named seeds but is
    # skipped on catalog anchors where xpcascade can't compute an order)
    if pr and not DRY:
        drafts = ghj(['release', 'list', '-R', repo, '--limit', '5',
                      '--json', 'tagName,isDraft,createdAt'], token=PT) or []
        d = next((x for x in drafts
                  if x['isDraft'] and x['createdAt'] > pr['mergedAt']), None)
        if d:
            _, err, rc = gherr(['release', 'edit', d['tagName'], '-R', repo,
                                '--draft=false'], token=PT)
            if rc == 0:
                print(f'{repo}: published draft release {d["tagName"]}',
                      flush=True)
                return True, (f'https://github.com/{repo}/releases/tag/'
                              f'{d["tagName"]}'), pr['mergedAt']
    return False, rel_url, (pr or {}).get('mergedAt', '')


def tag_build(repo, merged_at):
    """→ (tag, url, attempts, park, tally, concl, scar) for the tag
    build following a sync merge: the newest xpBuild run on an xpv*
    ref that postdates the merge — head_branch IS the tag name. park
    is 'deferred-macOS' when every unfinished job is queued on hosted
    macOS, 'running-macOS' once a macOS job is picked up — the same
    taxonomy as sync-PR checks, so a parked tag build parks the row
    (and the wave's cold skip) identically. concl is the run's
    conclusion (uppercase) once completed. scar marks a 'failure'
    that's pure needs-propagation — a cancelled sibling stamped its
    zero-step dependents failed — which re-runs heal for free; only a
    job that ran steps and still failed spends the caller's one-shot
    budget. None while the tag isn't minted or the build hasn't
    started"""
    runs = (ghj(['api', f'repos/{repo}/actions/workflows/xpbuild.yml'
                     '/runs?per_page=10'], token=PT) or {}) \
        .get('workflow_runs', [])
    run = next((r for r in runs
                if r['head_branch'].startswith('xpv')
                and r['created_at'] > (merged_at or '')), None)
    if not run:
        return None
    park = None
    tally = ''
    scar = False
    concl = (run.get('conclusion') or '').upper()
    if run.get('status') != 'completed' or concl in FAILED:
        jobs = (ghj(['api',
                     f'repos/{repo}/actions/runs/{run["id"]}/jobs'
                     '?per_page=100'], token=PT) or {}).get('jobs', [])
        g = f = q = mq = mr = 0
        for j in jobs:
            name, jc = j.get('name', ''), (j.get('conclusion') or '').upper()
            if jc in GREEN:
                g += 1
            elif name.startswith('macos') and jc == 'CANCELLED':
                mq += 1  # parked pending the cancel-requeue self-heal
            elif jc in FAILED:
                f += 1
            elif name.startswith('macos'):
                mq += 1 if j.get('status') != 'in_progress' else 0
                mr += 1 if j.get('status') == 'in_progress' else 0
            else:
                q += 1
        tally = fmt_checks(g, q, mq, mr, f)
        open_jobs = [j for j in jobs if j.get('status') != 'completed']
        if open_jobs and all(j.get('name', '').startswith('macos')
                             for j in open_jobs):
            park = ('running-macOS'
                    if any(j.get('status') == 'in_progress'
                           for j in open_jobs) else 'deferred-macOS')
        # every failed job ran zero steps — nothing could have failed
        # on its own: all are needs-propagation scars (a cancelled
        # sibling's stamp, which outlives the cancelled leg across
        # attempts). re-runs are the heal and stay free
        scar = bool(f) and all(
            not j.get('steps') for j in jobs
            if (j.get('conclusion') or '').upper() in FAILED)
    return (run['head_branch'], run['html_url'],
            max((run.get('run_attempt') or 1) - 1, 0), park, tally, concl,
            scar)


def repo_state(pkg, repo, target_sha):
    """→ row dict; synced = .externpro at or past this wave's baseline,
    not latest main (the wave's target is pinned at creation — externpro
    moving again doesn't re-orphan merged repos)"""
    global ACTED
    row = {'repo': repo, 'pkg': pkg, 'state': '', 'url': '', 'release': '—',
           'rel_label': 'release', 'prq': 0, 'relq': 0,
           'checks': '—', 'note': '', 'num': 0}
    prs = ghj(['pr', 'list', '-R', repo, '--state', 'open', '--limit', '5',
               '--json', 'number,url,headRefName,headRefOid,mergeable,createdAt'], token=PT) or []
    pr = next((p for p in prs if p['headRefName'].startswith('xpsync-')), None)
    if pr:
        # an open PR can be green yet STALE — built against an externpro
        # delta that predates this wave's baseline; merging it ships
        # stale content under a fresh-looking green build. freshness =
        # the PR head's .externpro gitlink meets the same membership
        # test as a synced repo's: syncs waves require it at or past
        # the pinned baseline; tag waves require it on the anchor,
        # not reachable from main ('diverged' once main advances —
        # still on the anchor, still fresh)
        gl = ghs(['api', f'repos/{repo}/contents/.externpro'
                  f'?ref={pr["headRefOid"]}', '--jq', '.sha'], token=PT)
        fresh = None  # undetermined → don't close on a transient API miss
        if gl:
            rel = ghs(['api', f'repos/{REPO}/compare/{gl}...{target_sha}',
                       '--jq', '.status'], token=PT)
            if RELEASE_TAG:
                rel_main = ghs(
                    ['api', f'repos/{REPO}/compare/main...{gl}',
                     '--jq', '.status'], token=PT)
                if rel and rel_main:
                    fresh = (rel in ('ahead', 'identical')
                             and rel_main in ('ahead', 'diverged'))
            elif rel:
                fresh = rel in ('behind', 'identical')
        if fresh is False:
            rel_note = (f'{rel} vs anchor, {rel_main} vs main'
                        if RELEASE_TAG else f'{rel} vs baseline')
            note = (f'sync PR #{pr["number"]} predates wave baseline '
                    f'{target_sha[:10]} (gitlink {gl[:10]}: {rel_note})')
            if PT and not DRY:
                gh(['pr', 'close', str(pr['number']), '-R', repo,
                    '--delete-branch',
                    '-c', 'closing — .externpro delta predates this '
                          "wave's baseline; a fresh sync PR is being "
                          'dispatched'], token=PT)
                note += ' — closed'
                ACTED += 1
            else:
                note += ' — would close'
            row.update(state='needs-dispatch', url=pr['url'],
                       note=note, num=pr['number'])
            return row
        state, summary, note, prq = classify(repo, pr)
        row.update(state=state, url=pr['url'], checks=summary, note=note,
                   num=pr['number'], prq=prq)
        return row
    gitlink = ghs(['api', f'repos/{repo}/contents/.externpro', '--jq', '.sha'], token=PT)
    if RELEASE_TAG:
        # membership test, same as the coordinator's: synced means the
        # .externpro gitlink sits on the cascade branch — ancestor-or-equal
        # of the anchor tip AND NOT an ancestor of main (a gitlink on main
        # means the repo never synced onto the anchor)
        on_anchor = gitlink and ghs(
            ['api', f'repos/{REPO}/compare/{gitlink}...{target_sha}',
             '--jq', '.status'], token=PT) in ('ahead', 'identical')
        ahead_main = gitlink and ghs(
            ['api', f'repos/{REPO}/compare/main...{gitlink}',
             '--jq', '.status'], token=PT) in ('ahead', 'diverged')
        row['state'] = 'synced' if (on_anchor and ahead_main) else 'needs-dispatch'
    elif gitlink and gitlink != target_sha:
        # is the repo's pinned sha at-or-past the wave baseline? compare
        # inside externpro: 'behind'/'identical' → at-or-past → synced;
        # 'ahead' (baseline ahead of pin) or 'diverged' → needs-dispatch
        rel = ghs(['api', f'repos/{REPO}/compare/{gitlink}...{target_sha}',
                   '--jq', '.status'], token=PT)
        row['state'] = 'synced' if rel in ('behind', 'identical') else 'needs-dispatch'
    elif gitlink == target_sha:
        row['state'] = 'synced'
    else:
        row['state'] = 'needs-dispatch'
        row['note'] = 'legacy .devcontainer layout' if not gitlink else ''
    if row['state'] != 'synced':
        # only unsynced repos care about xpsync activity — a member's
        # scheduled/manual sync run must not shadow a synced member's
        # released state (nor hold a dispatch-window slot)
        run = ghj(['run', 'list', '-R', repo, '--workflow', 'xpsync.yml',
                   '--limit', '1', '--json', 'status,conclusion,url'],
                  token=PT)
        run = run[0] if run else {}
        if run.get('status') in ('queued', 'in_progress'):
            row.update(state='in-flight',
                       note=f'[sync running]({run["url"]})')
            return row
        if run.get('conclusion') == 'failure':
            # a failed sync run retries like a never-synced repo: its
            # only retry path is another dispatch, and xpsync resumes on
            # the repo's xpsync branch so a fix committed there is picked
            # up; a failing sync-PR build re-triggers itself on push, so
            # it stays blocked pending that fix — no dispatch needed
            row.update(state='needs-dispatch',
                       note=f'last [sync failed]({run["url"]})')
            return row
    if row['state'] == 'synced' and RELEASE_TAG:
        # under release_tag the wave's done-state is a published release:
        # synced means the sync PR merged — now watch the tag→build→
        # release pipeline until a release post-dates the merge. the
        # release cell tracks that pipeline: the tag build's run while
        # it builds ([<tag> build] + its re-queue count), then the
        # release itself labelled by tag once published
        done, rel_url, merged_at = release_probe(repo)
        row['state'] = 'released' if done else 'in-flight'
        tb = tag_build(repo, merged_at)
        if tb:
            row['relq'] = tb[2]
            if tb[4]:
                row['checks'] = tb[4]
            if not done and tb[3]:
                row['state'] = tb[3]
            if not done and tb[5] in FAILED:
                # a completed failed tag build never releases — re-run
                # failed jobs to heal. scars (every 'failure' is a
                # zero-step needs-propagation stamp from a cancelled
                # sibling) re-run for free — they can recur on every
                # attempt macOS loses to capacity; real failures get
                # one shot, then park blocked
                if not tb[6] \
                        and 'tag build re-run' in PREV_NOTES.get(repo, ''):
                    row['state'] = 'blocked'
                    row['note'] = 'tag build failed again after re-run'
                elif PT and not DRY:
                    _, rc = gh(['run', 'rerun', tb[1].rsplit('/', 1)[-1],
                                '-R', repo, '--failed'], token=PT)
                    ACTED += rc == 0
                    if rc != 0:
                        row['note'] = f'tag build re-run failed (rc={rc})'
                    elif not tb[6]:
                        # the one-shot marker — parsed back from the
                        # previous table; scars re-run unnoted
                        row['note'] = 'tag build re-run dispatched'
                else:
                    row['note'] = 'tag build failed — would re-run'
        if done and rel_url:
            row['release'], row['rel_label'] = rel_url, \
                rel_url.rsplit('/', 1)[-1]
        elif tb:
            row['release'], row['rel_label'] = tb[1], f'{tb[0]} build'
        else:
            row['release'] = rel_url or '—'
        row['note'] = row['note'] or (
            '' if done or (tb and tb[3]) else 'tag/release pending')
    if not row['url'] and (row['state'] == 'synced'
                           or (RELEASE_TAG and row['state']
                               in ('released', 'in-flight',
                                   'deferred-macOS', 'running-macOS'))):
        # a repo detected synced on a later pass keeps the merged sync
        # PR's link and final check summary — same columns a row merged
        # this pass carries forward from classify()
        mpr = next((p for p in (ghj(['pr', 'list', '-R', repo,
                                     '--state', 'merged', '--limit', '5',
                                     '--json',
                                     'number,url,headRefName,headRefOid'],
                                    token=PT) or [])
                    if p['headRefName'].startswith('xpsync-')), None)
        if mpr:
            row['url'], row['num'] = mpr['url'], mpr['number']
            g = sum(1 for c in pr_checks(repo, mpr['headRefOid'])
                    if c['state'] in GREEN)
            # backfill only — a live tag build's own tally already set
            if g and row['checks'] in ('', '—'):
                row['checks'] = fmt_checks(g)
            # how many re-queues did the merged PR's run take — the run's
            # attempt count survives the merge (rerun --failed replays in
            # place), so attempts - 1 ≈ macOS capacity re-queues
            wr = (ghj(['api', f'repos/{repo}/actions/runs'
                       f'?head_sha={mpr["headRefOid"]}&per_page=10'],
                      token=PT) or {}).get('workflow_runs', [])
            att = max((r.get('run_attempt') or 1 for r in wr), default=1)
            row['prq'] = att - 1
    return row


def seed_row(anchor, pkgs):
    """named-seed cascade → a table row for the seeder itself: the
    merged sync PR and the release that spawned the wave. None for
    sync waves (no anchor) and whole-catalog anchors (no seed)"""
    name, sep, tag = anchor.rpartition('-xpv')
    repo = pkgs.get(name) if sep and tag else None
    if not repo:
        return None
    row = {'repo': repo, 'pkg': name, 'state': 'released', 'url': '',
           'release': f'https://github.com/{repo}/releases/tag/xpv{tag}',
           'rel_label': f'xpv{tag}', 'prq': 0, 'relq': 0,
           'checks': '—', 'note': 'wave seed', 'num': 0}
    mpr = next((p for p in (ghj(['pr', 'list', '-R', repo,
                                 '--state', 'merged', '--limit', '5',
                                 '--json',
                                 'number,url,headRefName,headRefOid,mergedAt'],
                                token=PT) or [])
                if p['headRefName'].startswith('xpsync-')), None)
    if mpr:
        row['url'], row['num'] = mpr['url'], mpr['number']
        g = sum(1 for c in pr_checks(repo, mpr['headRefOid'])
                if c['state'] in GREEN)
        if g:
            row['checks'] = fmt_checks(g)
        wr = (ghj(['api', f'repos/{repo}/actions/runs'
                   f'?head_sha={mpr["headRefOid"]}&per_page=10'],
                  token=PT) or {}).get('workflow_runs', [])
        row['prq'] = max((r.get('run_attempt') or 1 for r in wr),
                         default=1) - 1
        tb = tag_build(repo, mpr['mergedAt'])
        if tb:
            row['relq'] = tb[2]
    return row


def dep_gate(rows, deps, pins):
    """needs-dispatch → waiting when an in-graph dep hasn't reached the
    wave's done-state (merged under release_tag=false; released AND its
    pin present on cascade/<anchor> under release_tag=true). re-entrant:
    also lifts waiting rows back to needs-dispatch once deps finish"""
    if RELEASE_TAG:
        done = {r['pkg'] for r in rows
                if r['state'] == 'released' and r['pkg'] in pins}
    else:
        done = {r['pkg'] for r in rows
                if r['state'] in ('synced', 'released')}
    for r in rows:
        if r['state'] not in ('needs-dispatch', 'waiting'):
            continue
        base = r.get('base_note', r['note'])
        r['base_note'] = base
        hold = sorted(d for d in deps.get(r['pkg'], ()) if d not in done)
        if hold:
            r['state'] = 'waiting'
            r['note'] = 'waiting on ' + ', '.join(hold) \
                + (f' — {base}' if base else '')
        elif r['state'] == 'waiting':
            r['state'] = 'needs-dispatch'
            r['note'] = base


def issue_prefixes():
    """→ (search prefixes, title for issue creation). SEED '' is
    discovery mode — a scheduled run adopts whichever wave is open"""
    if ISSUE_TITLE:
        return [ISSUE_TITLE], ISSUE_TITLE
    if SEED == 'syncs':
        return ['sync wave:'], f'sync wave: catalog-{NOW:%y%m%d}'
    if SEED == 'all':
        # the drop-anchor job creates the anchor and tracking issue
        return ['cascade: catalog-'], ''
    if SEED:
        return [f'cascade: {SEED}'], f'cascade: {SEED}'
    return ['sync wave:', 'cascade:'], f'sync wave: catalog-{NOW:%y%m%d}'


def find_issue(prefixes):
    """→ (issue url, prefix that matched, issue title, createdAt) —
    all empty when no wave open"""
    if TRACKING_ISSUE:
        res = ghj(['issue', 'view', TRACKING_ISSUE, '-R', REPO,
                   '--json', 'url,state,title,createdAt'])
        if res and res.get('state') == 'OPEN':
            return res['url'], '', res.get('title', ''), res.get('createdAt', '')
        return '', '', '', ''
    for p in prefixes:
        res = ghj(['issue', 'list', '-R', REPO, '--state', 'open', '--search',
                   f'"{p}" in:title', '--limit', '10',
                   '--json', 'url,title,createdAt']) or []
        for it in res:
            # wave issues carry a one-token name ('cascade: fmt-xpv…') —
            # multi-word 'cascade:' titles are feature issues, not waves,
            # and must not shadow a real wave in discovery
            if p == 'cascade:' \
                    and not re.fullmatch(r'cascade: \S+', it['title']):
                continue
            return it['url'], p, it['title'], it.get('createdAt', '')
    return '', '', '', ''


# majority IANA zone per US state/abbr — split states take the
# populous side (indiana → Eastern, texas → Central, …)
_US_TZ = {
    'America/New_York': ('ct de dc fl ga in ky me md ma mi nh nj ny nc oh '
                         'pa ri sc vt va wv connecticut delaware florida '
                         'georgia indiana kentucky maine maryland '
                         'massachusetts michigan hampshire jersey carolina '
                         'ohio island vermont virginia'),
    'America/Chicago': ('al ar ia il ks la mn ms mo nd ne ok sd tn tx wi '
                        'alabama arkansas iowa illinois kansas louisiana '
                        'minnesota mississippi missouri dakota nebraska '
                        'oklahoma tennessee texas wisconsin'),
    'America/Denver': ('co id mt nm ut wy colorado idaho montana mexico '
                       'utah wyoming'),
    'America/Los_Angeles': 'ca nv or wa california nevada oregon washington',
    'America/Phoenix': 'az arizona',
    'America/Anchorage': 'ak alaska',
    'Pacific/Honolulu': 'hi hawaii',
}


def actor_tz():
    """display zone for the updated-stamp: first resolvable profile
    location wins — triggering actor, dispatch sender, local user, then
    the most recent pusher to main (self-chained and scheduled runs
    trigger as github-actions[bot], which has no location). IANA city
    names, then US state names — None (UTC-only) when nothing maps"""
    cands = [os.environ.get('GITHUB_TRIGGERING_ACTOR'),
             os.environ.get('GITHUB_ACTOR')]
    evpath = os.environ.get('GITHUB_EVENT_PATH')
    if evpath:
        try:
            ev = json.load(open(evpath))
            cands.append((ev.get('sender') or {}).get('login'))
        except (OSError, json.JSONDecodeError):
            pass
    cands += [ghs(['api', 'user', '--jq', '.login'], token=PT),
              ghs(['api', f'repos/{REPO}/commits/main',
                   '--jq', '.committer.login'], token=PT)]
    for actor in cands:
        if not actor or actor.endswith('[bot]'):
            continue
        loc = (ghs(['api', f'users/{actor}', '--jq', '.location'], token=PT)
               or '').lower()
        if not loc:
            continue
        for z in sorted(available_timezones()):
            city = z.rsplit('/', 1)[-1].replace('_', ' ').lower()
            if len(city) > 3 and city in loc:
                return ZoneInfo(z)
        words = set(re.findall(r'[a-z]+', loc))
        for z, names in _US_TZ.items():
            if words & set(names.split()):
                return ZoneInfo(z)
    return None


def render(rows, target_sha, lvl, opened=''):
    """opened = issue createdAt iso — the wave's age prints under the
    updated-stamp"""
    mode = ('the wave\'s sync PRs carry `release:tag` — each merge tags, '
            'builds, and publishes a release' if RELEASE_TAG else
            'merging without `release:tag` — merges dead-end (no tag, no '
            'build, no release)')
    age = ''
    if opened:
        try:
            d = NOW - datetime.fromisoformat(opened.replace('Z', '+00:00'))
            age = (f'{d.days}d {d.seconds // 3600}h' if d.days
                   else f'{d.seconds // 3600}h {d.seconds % 3600 // 60}m'
                   if d.seconds >= 3600 else f'{d.seconds // 60}m')
        except ValueError:
            pass
    lines = [f'<!-- wave-target:{target_sha} -->',
             f'<!-- wave-pass:{int(NOW.timestamp())} -->',
             '<!-- wave-live:'
             + ','.join(sorted({r['state'] for r in rows
                                if r['state'] in LIVE})) + ' -->',
             '',
             'A catalog wave: member repos syncing to externpro '
             f'`{target_sha[:10]}` (the wave\'s pinned baseline — externpro '
             f'`main` moving again does not churn members), {mode}. State '
             're-derives on each advance; closing this issue cancels the '
             'wave.', '',
             '_updated ' + NOW.strftime('%Y-%m-%d %H:%M') + ' UTC'
             + (f' · {NOW.astimezone(LOCAL_TZ):%H:%M %Z}'
                if LOCAL_TZ else '') + '_',
             (f'_wave open {age}_' if age else ''), '',
             '| repo | level | state | sync PR | release | notes |',
             '|---|---|---|---|---|---|']
    for s in STATES:
        for r in rows:
            if r['state'] != s:
                continue
            pr = f"[#{r['num']}]({r['url']})" if r['url'] else '—'
            if r['url'] and r.get('prq'):
                pr += f" reQx{r['prq']}"
            rel = (f"[{r.get('rel_label', 'release')}]({r['release']})"
                   if r['release'] != '—' else '—')
            if rel != '—' and r.get('relq'):
                rel += f" reQx{r['relq']}"
            notes = (r['checks']
                     + (f' · {r["note"]}' if r['note'] else '')
                     if r['checks'] not in ('', '—')
                     else r['note'])
            lines.append(f"| [{r['repo']}](https://github.com/{r['repo']}) "
                         f"| {lvl.get(r['pkg'], '—')} | {icon(r['state'])} "
                         f"| {pr} | {rel} | {notes} |")
    counts = {s: sum(1 for r in rows if r['state'] == s) for s in STATES}
    lines += ['', ' · '.join(f'{icon(s)} {LABEL.get(s, s)}: {counts[s]}'
                            for s in STATES if counts[s]), '',
              '_re-run: `gh workflow run cascade.yml` advances the wave '
              'now; closing the issue cancels it_']
    return '\n'.join(lines)


def dependents(seed_pkg, edges, pkgs):
    """transitive dependents of seed_pkg across deps.json edges — the
    named-seed rowset when coordinate doesn't pass WAVE_REPOS
    (scheduled discovery doesn't run the coordinator)"""
    out = set()
    frontier = {seed_pkg}
    while frontier:
        nxt = {e['dependent'] for e in edges
               if e['dependency'] in frontier and e['dependent'] in pkgs}
        nxt -= out | {seed_pkg}
        out |= nxt
        frontier = nxt
    return out


def queued_wave_runs():
    """count of queued runs that would execute the wave job — the group
    is FIFO so queued == newer, and every pass fully re-derives the
    table. pull_request runs only execute the merge-cleanup job — the
    wave job's `if` excludes them — so they can neither supersede a
    pass nor continue the chain"""
    ref = os.environ.get('GITHUB_WORKFLOW_REF', '')
    wf = ref.split('@')[0].rsplit('/', 1)[-1] or 'cascade.yml'
    runs = ghj(['api', f'repos/{REPO}/actions/workflows/{wf}/runs'
                    '?per_page=15']) or {}
    return sum(1 for r in runs.get('workflow_runs', [])
               if r.get('status') in ('queued', 'waiting', 'pending',
                                      'requested')
               and r.get('event') != 'pull_request')


def main():
    global LOCAL_TZ, ACTED
    # stale-pass skip: a passive run is superseded when TWO OR MORE
    # wave-capable runs are already queued — the deepest re-derives the
    # same table. a lone queued run does NOT suppress a pass: the runs
    # API has reported phantoms (wave #411 stalled 8h on one), and a
    # lone sibling may be a duplicate chain's link. skipping also
    # suppresses our advance: emitting it anyway lets duplicate chains
    # self-perpetuate by mutually skipping (frozen table, churning
    # chain — observed on #411); with 2+ wave-capable runs queued the
    # chain continues through them — the tail run sees <2 queued and
    # takes the pass. non-link skips must never spawn a chain anyway
    if PASSIVE and queued_wave_runs() >= 2:
        print('stale pass — 2+ wave runs queued; the newest re-derives '
              'the same table and the queue itself keeps the chain '
              'alive (also collapses duplicate chains)')
        sys.exit(0)
    LOCAL_TZ = actor_tz()
    prefixes, default_title = issue_prefixes()
    url, used_prefix, issue_title, opened = find_issue(prefixes)
    if not url and SEED != 'syncs' and not ISSUE_TITLE:
        # only a syncs seed creates its own tracking issue — discovery
        # (schedule) runs and named/all seeds just advance existing ones;
        # an idle schedule tick exits quietly, an explicit seed is a failure
        print('no open wave tracking issue — nothing to advance')
        # a member report for a completed wave is benign — coordinate
        # already declined to resurrect it (empty tracking issue);
        # only a report claiming a live issue is a failure
        sys.exit(1 if os.environ.get('TRACKING_ISSUE') else 0)
    global RELEASE_TAG
    # discovery runs infer the mode from the issue adopted
    RELEASE_TAG = RELEASE_TAG or used_prefix.startswith('cascade:') \
        or issue_title.startswith('cascade:')

    # tag-mode waves ride a cascade/<anchor> branch: the baseline is the
    # anchor tip (moving as pins accumulate), membership = gitlink on the
    # branch, and done additionally requires the dep's pin landed there
    body, _ = gh(['issue', 'view', url.rsplit('/', 1)[-1], '-R', REPO,
                  '--json', 'body', '--jq', '.body']) if url else ('', 0)
    # the issue body is the only state that survives between passes —
    # row notes flag repeats for escalation (dispatch failures, tag
    # build re-runs)
    PREV_NOTES.clear()
    for _line in (body or '').splitlines():
        _m = re.search(r'\(https://github\.com/([^)]+)\)', _line)
        if _m:
            PREV_NOTES[_m.group(1)] = _line
    # cold skip — chain links only: if the last rendered pass parked
    # every live row on macOS capacity, nothing can move until GitHub
    # hands out a runner, so the full per-repo derivation re-runs at
    # the cold cadence instead of every ~25s chain link (each skipped
    # pass is this one issue read). manual/scheduled/seed runs always
    # take the full pass; a missing marker means an older body → pass
    if CHAINED:
        m_pass = re.search(r'<!-- wave-pass:(\d+) -->', body)
        m_live = re.search(r'<!-- wave-live:([-\w,]*) -->', body)
        if m_pass and m_live \
                and set(m_live.group(1).split(',')) == {'deferred-macOS'}:
            due = int(m_pass.group(1)) + COLD_ADVANCE - NOW.timestamp()
            if due > 0:
                print('cold skip — live rows parked on macOS capacity; '
                      f'next full pass in {due}s', flush=True)
                out_path = os.environ.get('GITHUB_OUTPUT')
                if out_path:
                    with open(out_path, 'a') as fh:
                        fh.write('progress=0\nlive=1\nadvance=1\n')
                sys.exit(0)
    anchor = ''
    if RELEASE_TAG:
        anchor = resolve_anchor(issue_title, body)
        if not anchor:
            sys.exit('RELEASE_TAG wave but no anchor found '
                     '(issue title/marker or -f ANCHOR)')

    # row set: WAVE_REPOS when the coordinator delegates its affected set,
    # else the anchor's dependents (named seeds), else the whole catalog
    pkgs, edges, externals = catalog()
    repo_of = dict(pkgs)
    if WAVE_REPOS:
        pkg_of = {v: k for k, v in pkgs.items()}
        rowset = {pkg_of[r] for r in WAVE_REPOS if r in pkg_of}
        unknown = [r for r in WAVE_REPOS if r not in pkg_of]
        if unknown:
            print(f'::warning::WAVE_REPOS entries not in catalog: {unknown}',
                  file=sys.stderr)
    elif anchor and not anchor.startswith('catalog-'):
        rowset = dependents(anchor.partition('-xpv')[0], edges, pkgs)
    else:
        rowset = set(pkgs)
    # externals (out-of-org dependents) are never wave rows — a pass
    # whose rowset fell back to all catalog nodes would try dispatching
    # on repos the token can't reach (and flicker the row in/out as
    # WAVE_REPOS comes and goes)
    rowset -= externals
    deps, lvl = graph(pkgs, edges, rowset)

    # wave baseline: tag waves use the anchor tip (advancing as member
    # pins accumulate — every synced gitlink stays an ancestor); syncs
    # waves reuse the sha pinned in the tracking issue, else recover it
    # from an in-flight sync PR, else pin main now
    target_sha = None
    if RELEASE_TAG:
        target_sha, rc = gh(['api', f'repos/{REPO}/commits/cascade/{anchor}',
                             '--jq', '.sha'])
        if rc != 0 or not target_sha:
            # feature issues ('cascade: coordinator'), aborted waves —
            # discovery adopts them but there's no anchor to drive
            print(f'no cascade/{anchor} branch — nothing to advance')
            sys.exit(0)
    elif os.environ.get('BASELINE'):
        # explicit -f baseline: resolve the ref/sha and re-pin the wave
        target_sha, rc = gh(['api', f'repos/{REPO}/commits/{os.environ["BASELINE"]}',
                             '--jq', '.sha'])
        if rc != 0 or not target_sha:
            sys.exit(f"could not resolve baseline '{os.environ['BASELINE']}'")
    if url and not target_sha and not RELEASE_TAG:
        body = body or gh(['issue', 'view', url.rsplit('/', 1)[-1], '-R', REPO,
                           '--json', 'body', '--jq', '.body'])[0]
        m = re.search(r'(?:wave|syncwave)-target:([0-9a-f]{40})', body or '')
        target_sha = m.group(1) if m else None
    if not target_sha and url:
        # resuming a wave whose issue lacks the target marker: an
        # already-dispatched sync PR's .externpro gitlink records what
        # the wave actually synced to — pinning current main instead
        # would mark every merged member behind the baseline if main
        # moved between dispatching and this run. a FRESH wave (no
        # tracking issue yet) must pin main below — adopting here
        # would let any coincidental open sync PR shrink the wave's
        # payload to that PR's stale delta
        for pkg in rowset:
            r = repo_of[pkg]
            prs = ghj(['pr', 'list', '-R', r, '--state', 'open', '--limit', '5',
                       '--json', 'headRefName'], token=PT) or []
            br = next((p['headRefName'] for p in prs
                       if p['headRefName'].startswith('xpsync-')), None)
            if not br:
                continue
            target_sha = ghs(['api', f'repos/{r}/contents/.externpro?ref={br}',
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
    for pkg in sorted(rowset, key=lambda k: (lvl[k], pkgs[k])):
        row = repo_state(pkg, repo_of[pkg], target_sha)
        print(f'{row["repo"]}: {row["state"]}', flush=True)
        rows.append(row)
    if RELEASE_TAG:
        srow = seed_row(anchor, pkgs)
        if srow:
            lvl[srow['pkg']] = 'seed'
            rows.insert(0, srow)
    pins = anchor_pins(anchor) if RELEASE_TAG else set()
    dep_gate(rows, deps, pins)

    # released but unpinned — a member report's coordinate run can die
    # before pin-apply: the report is a one-shot, nothing re-fires it,
    # and the member's dependents wait on the pin forever. re-dispatch
    # the report once — pin-apply is idempotent — then park blocked
    # for a human if it still doesn't land
    for r in rows:
        if not (RELEASE_TAG and r['state'] == 'released'
                and r['pkg'] not in pins):
            continue
        if 'pin re-report' in PREV_NOTES.get(r['repo'], ''):
            r['state'] = 'blocked'
            r['note'] = 'released but pin never landed'
        elif PT and not DRY:
            _, err, rc = gherr(['api', f'repos/{REPO}/dispatches',
                '-f', 'event_type=cascade-seed',
                '-f', f'client_payload[node]={r["pkg"]}',
                '-f', f'client_payload[tag]={r["rel_label"]}'], token=PT)
            ACTED += rc == 0
            r['note'] = ('pin re-report dispatched' if rc == 0 else
                         'pin re-report failed: '
                         + (err.splitlines()[0] if err else f'rc={rc}'))

    # log the status table before the paced merge/dispatch loops so a run
    # doesn't sit silent; re-rendered below for the issue PATCH
    table = render(rows, target_sha, lvl, opened)
    print(table)

    # merge the all-green set first — every merge frees a window slot for
    # the dispatches below. merge is part of every advance pass
    # (AUTO_MERGE=false opts out), gently paced against
    # GitHub secondary rate limits
    if AUTO_MERGE and PT and not DRY:
        for r in rows:
            if r['state'] != 'ready':
                continue
            out, err, rc = gherr(['pr', 'merge', str(r['num']), '-R', r['repo'],
                                  '--merge', '--delete-branch'], token=PT)
            if rc == 0:
                r['state'] = 'synced'
                r['note'] = 'merged'
                ACTED += 1
                # a merged sync PR may have just landed xpgate.yml
                # on xpro — require its check before any later merge
                # (protect-xpro audits first; no-op once required)
                protect = os.path.join(os.path.dirname(__file__), '..', 'protect-xpro.py')
                subprocess.run(['python3', protect, '--apply', r['repo']],
                               env={**os.environ, 'GH_TOKEN': PT})
            else:
                r['note'] = 'merge failed: ' \
                    + (err.splitlines()[0] if err else (out or f'rc={rc}'))
            print(f'{"merged" if rc == 0 else "merge failed"} '
                  f'{r["repo"]}#{r["num"]}', flush=True)
            if MERGE_PACE:
                time.sleep(MERGE_PACE)
    elif not AUTO_MERGE:
        print('auto_merge disabled — reporting only', flush=True)
    elif not PT:
        print('::warning::no PTOKEN — report only', file=sys.stderr)

    # re-gate after merges — deps that just merged unblock their
    # dependents in this same pass
    dep_gate(rows, deps, pins)

    # dispatch the dep-unblocked gaps inside the rolling window — each
    # in-flight open PR holds a slot (deferred-macOS rows don't — a repo
    # parked on hosted macOS capacity isn't occupying real work).
    # order: dep level first, then most in-wave dependents — a repo that
    # unblocks level-1 deps lands ahead of leaf repos nothing waits on
    dependers = {k: sum(1 for d in deps.values() if k in d) for k in rowset}
    open_prs = sum(1 for r in rows if r['state'] in IN_FLIGHT)
    # repos whose last pass recorded a dispatch failure
    prev_fails = {r for r, n in PREV_NOTES.items()
                  if 'dispatch FAILED' in n}
    if PT and not DRY:
        for r in sorted(rows, key=lambda r: (lvl[r['pkg']]
                                             if isinstance(lvl[r['pkg']], int)
                                             else -1,
                                             -dependers.get(r['pkg'], 0),
                                             r['repo'])):
            prior = r['note']
            if open_prs >= WINDOW:
                continue
            # dispatch-eligible: needs-dispatch, plus rows parked on a
            # dispatch failure — flagged for attention but still retried
            # each pass so a fixed cause self-recovers
            if r['state'] != 'needs-dispatch' \
               and not (r['state'] == 'blocked'
                        and r['repo'] in prev_fails):
                continue
            args = ['workflow', 'run', 'xpsync.yml', '-R', r['repo']]
            if RELEASE_TAG:
                # members sync to the anchor branch — the .externpro
                # gitlink landing on cascade/<anchor> is the membership
                # proof (and what makes dep pins reachable to the build)
                args += ['-f', f'target_ref=cascade/{anchor}',
                         '-f', 'release_tag=true']
            _, err, rc = gherr(args, token=PT)
            reen = ''
            if rc != 0 and 'Actions has been disabled' in err:
                # Actions can be off with no audit-log event — the cause
                # isn't surfaced; Administration scope flips it back
                # and the same dispatch retries once
                _, perr, prc = gherr(['api', '-X', 'PUT',
                    f'repos/{r["repo"]}/actions/permissions',
                    '-F', 'enabled=true'], token=PT)
                if prc == 0:
                    # enablement takes a few seconds to propagate —
                    # an immediate retry can still 422 on the stale flag
                    time.sleep(5)
                    _, err, rc = gherr(args, token=PT)
                    if rc == 0:
                        reen = ' — Actions re-enabled'
                    elif 'Actions has been disabled' in err:
                        # the PUT is accepted but can't clear a fork's
                        # Actions gate — only the repo's Actions-tab
                        # banner can
                        reen = ' — API re-enable no-op; enable via Actions tab'
                elif perr:
                    reen = f' — re-enable failed: {perr.splitlines()[0]}'
            if rc == 0:
                r['state'] = 'dispatched'
                r['note'] = 'xpsync dispatched' + reen
                open_prs += 1
                ACTED += 1
            else:
                # stays needs-dispatch (retryable) — surface why
                r['note'] = 'dispatch FAILED — ' \
                    + (err.splitlines()[0] if err else f'rc={rc}') \
                    + reen
                if r['repo'] in prev_fails:
                    # failed last pass too — flag blocked for a human;
                    # the row stays dispatch-eligible, so a fixed cause
                    # (e.g. re-enabling Actions) self-recovers on a
                    # later pass
                    r['state'] = 'blocked'
            if prior:
                r['note'] += f' — {prior}'
            print(f'{"dispatched" if rc == 0 else "dispatch failed"} '
                  f'{r["repo"]}', flush=True)
            if PACE:
                time.sleep(PACE)
        gap = sum(1 for r in rows if r['state'] == 'needs-dispatch')
        if gap:
            print(f'{gap} repo(s) held — dispatch window full '
                  f'({open_prs}/{WINDOW} in flight)', flush=True)
    else:
        for r in rows:
            if r['state'] == 'needs-dispatch':
                r['note'] = ('no XPRO_TOKEN — dispatch manually'
                             if not DRY else 'would dispatch xpsync') \
                    + (f' — {r["note"]}' if r['note'] else '')

    # sweep: delete the persistent xpsync branch once all its commits are
    # in the default branch — the per-run branch auto-deletes on merge
    # but xpsync lingers; covers the auto-merges above and manual merges
    if PT and not DRY:
        for r in rows:
            if r['state'] != 'synced':
                continue
            rel = ghs(['api', f'repos/{r["repo"]}/compare/xpro...xpsync',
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

    # merge/dispatch/sweep notes landed after the printed table —
    # re-render so the issue PATCH carries the final state
    table = render(rows, target_sha, lvl, opened)

    # done-state is synced under release_tag=false, released under
    # release_tag=true — a wave whose rows all reached it is complete
    done = 'released' if RELEASE_TAG else 'synced'
    # a tag wave isn't complete until releases are pinned too — the pin
    # can lag the release (its report lands moments after this pass's
    # anchor fetch); closing early strands the fold, which requires pins
    complete = bool(rows) and all(
        r['state'] == done and (not RELEASE_TAG or r['pkg'] in pins)
        for r in rows)

    # tracking issue: reuse the open wave issue, else create (unless
    # there's nothing left to track)
    if DRY or (complete and not url):
        return
    if not url:
        opened = NOW.isoformat()
        url, rc = gh(['issue', 'create', '-R', REPO, '--title', default_title,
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
    ms = ghj(['api', f'repos/{REPO}/milestones?state=open'])
    # an api error body parses as a dict, not a list — cosmetic dressing
    # must skip on a transient, not sink the pass
    titles = [m['title'] for m in (ms if isinstance(ms, list) else [])
              if re.fullmatch(r'\d+\.\d+', m['title'])]
    if titles:
        subprocess.run(['gh', 'issue', 'edit', num, '-R', REPO, '--milestone',
                        min(titles, key=lambda t: tuple(map(int, t.split('.'))))],
                       capture_output=True)
    subprocess.run([sys.executable, 'scripts/cascade/project.py', num,
                    'In Progress'])
    with open('/tmp/catalog-wave.md', 'w') as fh:
        fh.write(table)
    subprocess.run(['gh', 'issue', 'edit', num, '-R', REPO,
                    '--body-file', '/tmp/catalog-wave.md'], check=True)

    # external dependents (out-of-org; build-order's notification list)
    # aren't wave rows — a marker comment is the reminder that the wave
    # leaves them behind. find-or-create; PATCH on drift
    if EXTERNALS:
        cbody = ('<!-- cascade-externals -->\n'
                 '**Outside the wave** — dependents of wave members whose '
                 "repos sit outside the catalog's org scope. Not driven "
                 "or tracked here — they unblock when the wave's pins fold "
                 'to the default branch, then propagate on their own machinery:\n\n'
                 + '\n'.join(
                     f"- [{e['name']}](https://{e['repo'].removeprefix('https://')})"
                     f" — level {e.get('level', '?')}, waits on "
                     + ', '.join(f'`{d}`' for d in e.get('depends_on') or [])
                     for e in sorted(EXTERNALS,
                                     key=lambda x: (x.get('level') or 0,
                                                    x.get('name') or ''))))
        prev = next((c for c in (ghj(['api', f'repos/{REPO}/issues/{num}'
                                      '/comments?per_page=100'], token=PT) or [])
                     if '<!-- cascade-externals -->' in (c.get('body') or '')),
                    None)
        if prev and prev['body'] != cbody:
            _, rc = gh(['api', f'repos/{REPO}/issues/comments/{prev["id"]}',
                        '-X', 'PATCH', '-f', f'body={cbody}'], token=PT)
        elif not prev:
            _, rc = gh(['issue', 'comment', num, '-R', REPO,
                        '--body', cbody], token=PT)
        else:
            rc = 0
        if rc != 0:
            print('could not maintain externals comment', flush=True)

    summary_path = os.environ.get('GITHUB_STEP_SUMMARY')
    if summary_path:
        with open(summary_path, 'a') as fh:
            fh.write(table + '\n')

    # fold on drain: every row released → the wave is complete; open the
    # fold PR (its merge stays human and is the wave's completion signal)
    if RELEASE_TAG and anchor and not DRY \
            and all(r['state'] == 'released' and r['pkg'] in pins
                    for r in rows):
        existing = ghs(['pr', 'list', '-R', REPO, '--state', 'all', '--head',
                        f'cascade/{anchor}', '--limit', '1', '--json',
                        'url,state', '--jq', '.[0].url // empty'])
        if existing:
            print(f'fold PR exists: {existing}')
        else:
            _, err, rc = gherr(['workflow', 'run', 'cascade.yml',
                                '-f', f'fold={anchor}'])
            print(f'{"dispatched" if rc == 0 else "failed to dispatch"} '
                  f'fold for cascade/{anchor}'
                  + (f' — {err.splitlines()[0]}' if err else ''), flush=True)

    # a complete wave posts its terminal comment once — the marker
    # dedupes repeat passes while the fold is pending. tag waves stay
    # OPEN until the fold merges — the folded job closes them with the
    # 'folded to main' audit comment; closing at completion would
    # strand a stalled fold with no open tracking surface. syncs waves
    # have no fold — for them the close is terminal
    if complete:
        body = f'wave complete — all {len(rows)} members {done}'
        if RELEASE_TAG and anchor:
            body += (f' — next: the fold PR on `cascade/{anchor}` '
                     'merges the pins into pros.cmake; its merge '
                     'closes this issue')
        posted = any('<!-- wave-complete -->' in (c.get('body') or '')
                     for c in (ghj(['api', f'repos/{REPO}/issues/{num}'
                                    '/comments?per_page=100'], token=PT) or []))
        if not posted:
            gh(['issue', 'comment', num, '-R', REPO, '--body',
                f'<!-- wave-complete -->\n{body}'], token=PT)
        if RELEASE_TAG and anchor:
            print(f'wave complete — fold pending on cascade/{anchor}; '
                  'issue closes at merge', flush=True)
        else:
            _, rc = gh(['issue', 'close', num, '-R', REPO], token=PT)
            print('wave complete — ' +
                  (f'closed tracking issue {url}' if rc == 0 else
                   f'FAILED to close {url} (PTOKEN lacks issues scope?)'),
                  flush=True)

    # wave self-chain: the workflow re-dispatches itself while the wave
    # can still move (this pass acted, or live rows remain); a parked
    # wave waits for the sparse cron or a manual re-run
    out_path = os.environ.get('GITHUB_OUTPUT')
    if out_path:
        live = sum(1 for r in rows if r['state'] in LIVE)
        with open(out_path, 'a') as fh:
            fh.write(f'progress={ACTED}\nlive={live}\n'
                     f'advance={1 if (ACTED or live) and not complete else 0}\n')


if __name__ == '__main__':
    main()
