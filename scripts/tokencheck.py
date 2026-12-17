#!/usr/bin/env python3
# tokencheck: verify XPRO_TOKEN health. The PAT gates every cross-repo hop
# (listener dispatches, dependent syncs, project updates) and every use
# degrades to ::warning:: + exit 0 — a dead token fails silently green.
# Classic PATs expose x-oauth-scopes (assert 'repo' — member repos are
# private); fine-grained PATs don't, so read probes stand in. A member-repo
# probe runs either way — it also catches SAML-SSO-not-authorized (user
# endpoint fine, org repos 404). Issues/Projects writes get side-effect-
# free probes; the rest stay "assumed".
# Problems are reported via GITHUB_TOKEN — a dead PAT can't announce its
# own death — as one standing "XPRO_TOKEN needs attention" issue
# (<!-- tokencheck --> marker) that closes itself when the token recovers.
# env: GITHUB_REPOSITORY (owner/repo), PTOKEN (XPRO_TOKEN — probed, never
# used to report), GH_TOKEN (reporting). --dry-run prints without posting.
import base64, json, os, re, subprocess, sys
from datetime import datetime, timezone

REPO = os.environ.get('GITHUB_REPOSITORY') or sys.exit(
    'GITHUB_REPOSITORY unset — run e.g.\n'
    '  GITHUB_REPOSITORY=externpro/externpro python3 scripts/tokencheck.py --dry-run')
PT = os.environ.get('PTOKEN') or None
DRY = '--dry-run' in sys.argv
MARK = '<!-- tokencheck -->'
TITLE = 'XPRO_TOKEN needs attention'


def gh(args, token=None):
    env = dict(os.environ)
    if token:
        env['GH_TOKEN'] = token
    return subprocess.run(['gh'] + args, capture_output=True, text=True, env=env)


def ghj(args, token=None):
    out = gh(args, token).stdout.strip()
    try:
        return json.loads(out) if out else None
    except json.JSONDecodeError:
        return None


def gh_content(path, ref='main'):
    j = ghj(['api', 'repos/%s/contents/%s?ref=%s' % (REPO, path, ref)])
    if not isinstance(j, dict) or not j.get('content'):  # 404 → missing file
        return ''
    return base64.b64decode(j['content']).decode('utf-8', errors='replace')


def status_of(path, token):
    r = gh(['api', '-i', path], token=token)
    m = re.search(r'HTTP/\S+ (\d+)', r.stdout + r.stderr)
    return (int(m.group(1)) if m else 0), r.stdout


problems, notes = [], []
if not PT:
    problems.append('the `XPRO_TOKEN` secret is **not set** on this repository')
else:
    code, out = status_of('user', PT)
    if code in (401, 403):
        problems.append('`gh api user` → HTTP %d — token is expired, revoked, or invalid' % code)
    elif code != 200:
        problems.append('`gh api user` → HTTP %d' % code)
    else:
        m = re.search(r'(?im)^x-oauth-scopes:\s*(.+?)\s*$', out)
        if m:  # classic PAT: scopes in the response header — verify them
            scopes = {s.strip() for s in m.group(1).split(',')}
            notes.append('classic PAT — scopes `%s`' % ', '.join(sorted(scopes)))
            if 'repo' in scopes:
                notes.append('write scopes verified via `x-oauth-scopes` header')
            else:
                problems.append('no `repo` scope — required for dispatch + PR management '
                                'on (private) member repos')
        else:  # fine-grained PAT: no scope header — read probes only
            notes.append('fine-grained PAT — no `x-oauth-scopes` header; read probes only')
        # member-repo read probe runs either way: it also catches
        # SAML-SSO-not-authorized (user fine, org repos 404)
        member = (re.findall(r'REPO\s+github\.com/([^\s)]+)',
                             gh_content('cmake/pros.cmake')) or [None])[0]
        probes = [('this repository', 'repos/' + REPO),
                  ('the Actions API', 'repos/%s/actions/workflows?per_page=1' % REPO)]
        if member:
            probes.append(('member repo `%s`' % member, 'repos/' + member))
        for desc, path in probes:
            c, _ = status_of(path, PT)
            if c != 200:
                problems.append('read probe failed on %s (`gh api %s` → HTTP %d)' % (desc, path, c))
        # Issues write: tracking-issue comment/close runs under the PAT.
        # PATCH an existing issue with no fields — zero side effects;
        # fine-grained PATs check permission first, so 403 = scope missing.
        # (issue CREATE can't probe it — filing issues is permission-free)
        inum = (ghj(['issue', 'list', '-R', REPO, '--state', 'all',
                     '--limit', '1', '--json', 'number']) or [{}])[0].get('number')
        if inum:
            r = gh(['api', '-i', '-X', 'PATCH',
                    'repos/%s/issues/%s' % (REPO, inum)], token=PT)
            blob = r.stdout + r.stderr
            m2 = re.search(r'HTTP/\S+ (\d+)', blob)
            code = m2.group(1) if m2 else '0'
            if code == '403':
                problems.append('no Issues permission — tracking-issue '
                                'comment/close under the PAT degrades silently')
            else:
                notes.append('issues write probe → HTTP %s' % code)
        else:
            notes.append('issues write probe skipped — repo has no issues')
        # Projects v2 needs `project` scope — GITHUB_TOKEN can't write org
        # projects and every board update degrades to a warning without it
        r = gh(['api', 'graphql', '-f',
                'query=query($o:String!){organization(login:$o){projectsV2(first:1){nodes{id}}}}',
                '-f', 'o=' + REPO.split('/')[0]], token=PT)
        if r.returncode != 0 or 'INSUFFICIENT_SCOPES' in r.stderr + r.stdout:
            problems.append('Projects v2 probe failed — token lacks `project` scope '
                            '(board Status updates degrade to warnings)')
        # ...and a write-shaped probe: the read passes on public boards
        # without scope, so a bogus-ids mutation distinguishes missing
        # scope (INSUFFICIENT_SCOPES/FORBIDDEN) from present (NOT_FOUND)
        r = gh(['api', 'graphql', '-f',
                'query=mutation{updateProjectV2ItemFieldValue(input:'
                '{projectId:"a",itemId:"a",fieldId:"a",value:{text:"x"}})'
                '{clientMutationId}}'], token=PT)
        blob = r.stdout + r.stderr
        if 'INSUFFICIENT_SCOPES' in blob or 'FORBIDDEN' in blob:
            problems.append('Projects v2 write probe failed — token lacks '
                            'org-projects write (board Status updates '
                            'degrade to warnings)')
        elif 'NOT_FOUND' in blob:
            notes.append('projects write probe → scope present')
        else:
            notes.append('projects write probe inconclusive')
        # Administration scope gates the xpro branch-protection rollout —
        # GET protection is admin-readable: 403 means the scope is missing
        # (200 = protected, 404 = branch unprotected — both fine)
        if member:
            c, _ = status_of('repos/%s/branches/xpro/protection' % member, PT)
            if c == 403:
                problems.append('no Administration permission on `%s` — required '
                                'for the xpbuild-status protection rollout' % member)
            else:
                notes.append('administration probe on `%s` → HTTP %d' % (member, c))
        if not m:
            notes.append('write scopes (workflow dispatch, PR management) cannot be '
                         'verified without exercising them — assumed')

now = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%MZ')
iss = ghj(['issue', 'list', '-R', REPO, '--state', 'open',
           '--search', '"%s" in:title' % TITLE, '--json', 'number', '--limit', '5']) or []
if problems:
    body = '%s\n**XPRO_TOKEN health check — %s**\n\n%s' % (
        MARK, now, '\n'.join('- %s' % p for p in problems))
    if notes:
        body += '\n\n' + '\n'.join('_%s_' % n for n in notes)
    if DRY:
        print('=== problems (would upsert standing issue) ===\n%s' % body)
    elif iss:
        gh(['api', '-X', 'PATCH', 'repos/%s/issues/%s' % (REPO, iss[0]['number']),
            '-f', 'body=' + body])
        print('tokencheck: updated issue #%s' % iss[0]['number'])
    else:
        gh(['issue', 'create', '-R', REPO, '--title', TITLE, '--body', body])
        print('tokencheck: opened standing issue')
else:
    msg = 'XPRO_TOKEN healthy — %s (%s)' % (now, '; '.join(notes) or 'all checks passed')
    if DRY:
        print(msg)
    elif iss:
        gh(['issue', 'close', str(iss[0]['number']), '-R', REPO,
            '--comment', '%s\n%s' % (MARK, msg)])
        print('tokencheck: token recovered — closed issue #%s' % iss[0]['number'])
    else:
        print(msg)
