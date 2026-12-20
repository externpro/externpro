#!/usr/bin/env python3
# order-repos: flatten xpcascade's bo.json into GITHUB_OUTPUT lines —
# actionable=<count>, repos=<owner/repo ...> (the affected set the wave
# job drives via WAVE_REPOS), external=<json> (bo.json's notification
# list — out-of-org dependents the wave doesn't drive; the wave job
# surfaces it as a tracking-issue comment)
# --external-md [bo.json path] [pc.txt]: print that list as markdown
# instead — the fold job appends it to the fold PR body. externals
# unblock at fold, when the pins reach the default branch — and only
# if every dep in their depends_on actually folded: pc.txt (already
# filtered by abort-pins.py on abort folds) is the folded set;
# externals still missing a dep get a 'still waiting' section instead
# of a checklist
import json
import re
import sys


def externals(path):
    try:
        return json.load(open(path)).get('external') or []
    except Exception:
        return []


if '--external-md' in sys.argv:
    i = sys.argv.index('--external-md')
    path = sys.argv[i + 1] if i + 1 < len(sys.argv) else 'bo.json'
    pins_path = sys.argv[i + 2] if i + 2 < len(sys.argv) else None
    folded = set()
    if pins_path:
        try:
            folded = set(re.findall(r'set\(xp_([^ ]+)',
                                    open(pins_path).read()))
        except OSError:
            pass
    ready, waiting = [], []
    for e in sorted(externals(path),
                    key=lambda x: (x.get('level') or 0, x.get('name') or '')):
        wants = e.get('depends_on') or []
        missing = [d for d in wants if folded and d not in folded]
        line = (f"- [{e['name']}](https://{e['repo'].removeprefix('https://')})"
                f" — level {e.get('level', '?')}, waits on "
                + ', '.join(f'`{d}`' for d in wants)
                + (f" (missing: {', '.join(f'`{d}`' for d in missing)})"
                   if missing else ''))
        (waiting if missing else ready).append(line)
    if ready:
        print("**Post-fold externals** — dependents outside the catalog's "
              'org scope that unblock once this lands on the default '
              'branch; they propagate on their own machinery:\n')
        print('\n'.join(ready))
    if waiting:
        if ready:
            print()
        print('**Still waiting** — their pins were not in this fold '
              '(aborted prefix); they unblock when a future wave lands '
              'them:\n')
        print('\n'.join(waiting))
    sys.exit()

nodes = json.load(open('cmake/deps.json'))['nodes']
try:
    bo = json.load(open('bo.json'))
    lv, ext = bo['levels'], bo.get('external', [])
except Exception:
    lv, ext = [], []
print(f'actionable={sum(len(l) for l in lv)}')
print('repos=' + ' '.join(nodes[p]['repo'].removeprefix('github.com/')
                        for l in lv for p in l if p in nodes))
print('external=' + json.dumps(ext, separators=(',', ':')))
