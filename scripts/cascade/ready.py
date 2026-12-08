#!/usr/bin/env python3
# ready: print "<node> <org/repo>" for each affected node whose in-affected
# deps are all pinned on cascade/<anchor> — the dispatchable dependents.
# usage: ready.py <anchor> <anchor_name> > ready.txt
# reads bo.json from cwd (xpcascade MODE=build-order output).
import json, re, subprocess, sys

anchor, anchor_name = sys.argv[1], sys.argv[2]
bo = json.load(open('bo.json'))
affected = [n for lvl in bo['levels'] for n in lvl]
# deps come from the same FRESH build-order computation as the levels —
# the committed deps.json could disagree with the live graph
deps_of = {n: set(ds) for n, ds in bo.get('deps', {}).items()}
r = subprocess.run(['git', 'show', 'origin/cascade/%s:cmake/pros-cascade.cmake' % anchor],
                   capture_output=True, text=True)
pinned = set(re.findall(r'set\(xp_([^\s)]+)', r.stdout))
pros = subprocess.run(['git', 'show', 'origin/main:cmake/pros.cmake'],
                      capture_output=True, text=True).stdout
repos = dict(re.findall(r'set\(xp_([^\s)]+)\s+REPO\s+github\.com/([^\s)]+)', pros))
# a dependent is ready when every affected dep (incl. the seed) is pinned
sel = set(affected) | {anchor_name}
for d in affected:
    if d in pinned:
        continue
    if deps_of.get(d, set()) & sel <= pinned:
        print('%s %s' % (d, repos.get(d, '')))
