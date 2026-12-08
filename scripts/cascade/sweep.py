#!/usr/bin/env python3
# sweep: report stalled cascade tracking issues (runs in cascade.yml's
# drain job). For each open `cascade:` issue, staleness is measured on the
# wavefront — an active cascade's last pin commit, a leaf's pin-PR
# freshness — never on issue chatter (incl. this sweep's own comments).
# Stale issues get a single rolling status comment (upserted in place via
# a <!-- cascade-sweep --> marker) naming the actual blockers, and their
# externpro<yy> project Status flips to On Hold (back to In Progress when
# the wavefront moves again).
#
# env: GITHUB_REPOSITORY (owner/repo, set by Actions), PTOKEN (XPRO_TOKEN —
# optional; member-repo sync-PR checks degrade gracefully without it),
# SWEEP_STALE_HOURS (default 24). --dry-run prints reports without posting.
import base64, json, os, re, subprocess, sys
from datetime import datetime, timezone, timedelta

REPO = os.environ.get('GITHUB_REPOSITORY') or sys.exit(
    'GITHUB_REPOSITORY unset — run e.g.\n'
    '  GITHUB_REPOSITORY=externpro/externpro python3 scripts/cascade/sweep.py --dry-run')
PT = os.environ.get('PTOKEN') or None
DRY = '--dry-run' in sys.argv
NOW = datetime.now(timezone.utc)
STALE = timedelta(hours=int(os.environ.get('SWEEP_STALE_HOURS', '24')))
MARK = '<!-- cascade-sweep -->'


def gh(args, token=None):
    env = dict(os.environ)
    if token:
        env['GH_TOKEN'] = token
    r = subprocess.run(['gh'] + args, capture_output=True, text=True, env=env)
    return r.stdout.strip(), r.returncode


def ghj(args, token=None):
    out, _ = gh(args, token)
    try:
        return json.loads(out) if out else None
    except json.JSONDecodeError:
        return None


def ts(s):
    return datetime.fromisoformat(s.replace('Z', '+00:00'))


def gh_content(path, ref='main'):
    j = ghj(['api', 'repos/%s/contents/%s?ref=%s' % (REPO, path, ref)])
    if not isinstance(j, dict) or not j.get('content'):  # 404 → missing file
        return ''
    return base64.b64decode(j['content']).decode('utf-8', errors='replace')


def age_str(dt):
    h = int((NOW - dt).total_seconds() // 3600)
    return ('%dh' % h) if h < 48 else ('%dd' % (h // 24))


def upsert(num, body):
    comments = ghj(['api', 'repos/%s/issues/%s/comments' % (REPO, num)]) or []
    mine = [c['id'] for c in comments if MARK in (c.get('body') or '')]
    if mine:  # one rolling status comment per issue, updated in place
        gh(['api', '-X', 'PATCH', 'repos/%s/issues/comments/%s' % (REPO, mine[-1]), '-f', 'body=' + body])
    else:
        gh(['api', '-X', 'POST', 'repos/%s/issues/%s/comments' % (REPO, num), '-f', 'body=' + body])


issues = ghj(['issue', 'list', '-R', REPO, '--state', 'open',
              '--search', 'cascade: in:title', '--limit', '30',
              '--json', 'number,title,id']) or []
refs = ghj(['api', 'repos/%s/git/matching-refs/heads/cascade' % REPO]) or []
active = {r['ref'].split('refs/heads/cascade/')[-1] for r in refs}
repos = dict(re.findall(r'set\(xp_([^\s)]+)\s+REPO\s+github\.com/([^\s)]+)',
                        gh_content('cmake/pros.cmake')))

# project externpro<yy>: Status flips to On Hold when an issue stalls and
# back to In Progress on recovery — project.py owns the board mechanics
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import project
PROJ = project.fetch_board() if PT else None
if PT and not PROJ:
    print('::warning::project %s not found/reachable — Status flips skipped '
          '(token lacks project scope?)' % project.BOARD)


def set_status(iid, optname):
    item = (PROJ or ({}, {}, {}, {}))[3].get(iid)
    if not item or item[1] == optname.lower():
        return  # not on the board or already there
    if DRY:
        print('  would set project status → %s' % optname)
        return
    print('  project status → %s%s'
          % (optname, '' if project.set_status(PROJ, iid, optname) else ' (failed)'))


def unhold(iid):
    if PROJ and (PROJ[3].get(iid) or ('', ''))[1] == 'on hold':
        set_status(iid, 'in progress')


for it in issues:
    num, title, iid = it['number'], it['title'], it.get('id')
    a = title.split('cascade: ', 1)[-1].strip()
    if ' ' in a:
        continue  # feature issues share the prefix ("cascade: coordinator");
                  # tracking-issue seeds are always name-tag — no spaces
    an = a.rsplit('-xpv', 1)[0] if '-xpv' in a else ''
    if a in active:
        cmts = ghj(['api', 'repos/%s/commits?sha=cascade/%s&per_page=1' % (REPO, a)]) or []
        if not cmts:
            continue
        if NOW - ts(cmts[0]['commit']['committer']['date']) < STALE:
            unhold(iid)   # wavefront moved — clear any On Hold we set
            continue
        last = ts(cmts[0]['commit']['committer']['date'])
        lines = []
        if an:
            bo = subprocess.run(['cmake', '-P', 'cmake/xpcascade.cmake', '-DFRESH=ON', '-DSEED=' + an],
                                capture_output=True, text=True)
            try:
                boj = json.loads(bo.stdout)
            except json.JSONDecodeError:
                boj = {}
            affected = [n for lvl in boj.get('levels', []) for n in lvl]
            pinned = set(re.findall(r'set\(xp_([^\s)]+)',
                                    gh_content('cmake/pros-cascade.cmake', 'cascade/%s' % a)))
            waiting = [n for n in affected if n not in pinned]
            if not waiting:
                lines.append('all affected nodes pinned — awaiting [`pros: fold %s` dispatch](https://github.com/%s/actions/workflows/cascade.yml)' % (a, REPO))
            for n in waiting:
                repo = repos.get(n, '')
                prs = (ghj(['pr', 'list', '-R', repo, '--head', 'xpsyncWorkflow',
                            '--state', 'open', '--json', 'number,url'], token=PT) or []
                       ) if repo and PT else []
                if prs:
                    lines.append('- `%s` — [sync PR open](%s)' % (n, prs[0]['url']))
                elif repo and PT:
                    lines.append('- `%s` — no open sync PR in [%s](https://github.com/%s/actions/workflows/xpsync.yml) (awaiting dispatch or release)' % (n, repo, repo))
                elif repo:
                    lines.append('- `%s` — [%s](https://github.com/%s) (XPRO_TOKEN unset — cannot check open PRs)' % (n, repo, repo))
                else:
                    lines.append('- `%s` — no catalog REPO entry' % n)
        else:
            lines.append('- could not parse seed name for blocker detail')
        body = '%s\n**sweep** — [`cascade/%s`](https://github.com/%s/tree/cascade/%s) last pin activity **%s ago**; waiting on:\n\n%s' \
            % (MARK, a, REPO, a, age_str(last), '\n'.join(lines))
    else:
        prs = (ghj(['pr', 'list', '--head', 'pin/' + an, '--state', 'open',
                    '--json', 'number,url,updatedAt']) or []) if an else []
        if not prs:
            continue  # queued seed (drain's concern) or unparseable title
        last = ts(prs[0]['updatedAt'])
        if NOW - last < STALE:
            unhold(iid)
            continue
        body = ('%s\n**sweep** — [`pin/%s` PR #%s](%s) has been open **%s** — auto-merge may not have engaged'
                % (MARK, an, prs[0]['number'], prs[0]['url'], age_str(last)))
    if DRY:
        print('=== issue #%s (%s) ===\n%s\n' % (num, title, body))
        set_status(iid, 'on hold')   # prints "would set"
    else:
        upsert(num, body)
        set_status(iid, 'on hold')
        print('sweep: reported on issue #%s (%s)' % (num, title))
