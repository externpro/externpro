#!/usr/bin/env python3
# wavefront: render the tracking-issue body — per-level node status
# (pinned / dispatched / pending), external report-only nodes, and a fold
# hint when the wavefront is complete.
# usage: wavefront.py <anchor> <seed> > wavefront.md
# reads bo.json and ready.txt (dispatched nodes) from cwd.
import json, re, subprocess, sys

anchor, seed = sys.argv[1], sys.argv[2]
bo = json.load(open('bo.json'))
r = subprocess.run(['git', 'show', 'origin/cascade/%s:cmake/pros-cascade.cmake' % anchor],
                   capture_output=True, text=True)
pinned = set(re.findall(r'set\(xp_([^\s)]+)', r.stdout))
dispatched = set(l.split()[0] for l in open('ready.txt') if l.split())
out = ['Tracking issue for the cascade seeded by `%s` — branch `cascade/%s`.' % (seed, anchor),
       '', '### wavefront']
done = True
for lvl in bo['levels']:
    for n in lvl:
        if n in pinned:
            st, icon = 'pinned', '✅'
        elif n in dispatched:
            st, icon, done = 'dispatched', '🚀', False
        else:
            st, icon, done = 'pending', '⏳', False
        out.append('- %s `%s` — %s' % (icon, n, st))
ext = bo.get('external') or []
if ext:
    out += ['', '### external (report-only)']
    out += ['- `%s` — %s' % (e['name'], e.get('repo', '')) for e in ext]
if done:
    out += ['', '**wavefront complete** — fold to main via `gh workflow run cascade.yml -f fold=%s`' % anchor]
print('\n'.join(out))
