#!/usr/bin/env python3
# protect-xpro: require the 'xpbuild-status' check on a repo's xpro branch.
# xpbuildstatus.yml posts one stable context when each xpBuild run completes,
# so branch protection can demand green builds before merge without tracking
# per-repo platform subsets — the context is identical everywhere.
#
# usage: protect-xpro.py [--apply] <owner/repo>
#   default: audit — report the repo's current xpro protection state.
#   --apply: PUT protection requiring xpbuild-status (merges with any
#            contexts the repo already requires; enforce_admins stays off —
#            the repo owner may bypass, the tag gate is the last defense).
#            refuses when xpbuildstatus.yml isn't on xpro yet — requiring a
#            check that can't post makes the branch unmergeable.
# env: GH_TOKEN — needs Administration permission on the repo (XPRO_TOKEN).
import json, subprocess, sys

APPLY = '--apply' in sys.argv
ARGS = [a for a in sys.argv[1:] if not a.startswith('--')]
CTX = 'xpbuild-status'


def ghj(args):
    r = subprocess.run(['gh'] + args, capture_output=True, text=True)
    if r.returncode:
        return None
    try:
        return json.loads(r.stdout)
    except json.JSONDecodeError:
        return None


def gh_put(path, payload):
    p = subprocess.run(['gh', 'api', '-X', 'PUT', path, '--input', '-'],
                       input=json.dumps(payload), capture_output=True, text=True)
    return p.returncode == 0


def main():
    if len(ARGS) != 1:
        sys.exit('usage: protect-xpro.py [--apply] <owner/repo>')
    repo = ARGS[0]
    base = 'repos/%s/branches/xpro/protection' % repo
    cur = ghj(['api', base, '--silent'])
    ctxs = ((cur or {}).get('required_status_checks') or {}).get('contexts') or []
    if CTX in ctxs:
        print('%s: ok' % repo)
        return
    state = 'unprotected' if cur is None else 'protected-no-' + CTX
    if not APPLY:
        print('%s: %s' % (repo, state))
        return
    tmpl = ghj(['api', 'repos/%s/contents/.github/workflows/xpbuildstatus.yml?ref=xpro' % repo, '--silent'])
    if tmpl is None:
        print('%s: %s — xpbuildstatus.yml not on xpro, skipped' % (repo, state))
        return
    payload = {
        'required_status_checks': {'strict': False, 'contexts': sorted(set(ctxs) | {CTX})},
        'enforce_admins': False,
        'required_pull_request_reviews': None,
        'restrictions': None,
    }
    ok = gh_put(base, payload)
    print('%s: %s → %s' % (repo, state, 'protected' if ok else 'PUT FAILED'))


main()
