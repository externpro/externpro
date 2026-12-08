#!/usr/bin/env python3
# affected-repos: print the REPO (org/repo) of each affected node — the
# repos to sweep for open cascade-labeled sync PRs on abort.
# usage: affected-repos.py > repos.txt  (reads bo.json from cwd)
import json, re, subprocess

bo = json.load(open('bo.json'))
affected = [n for lvl in bo['levels'] for n in lvl]
pros = subprocess.run(['git', 'show', 'origin/main:cmake/pros.cmake'],
                      capture_output=True, text=True).stdout
repos = dict(re.findall(r'set\(xp_([^\s)]+)\s+REPO\s+github\.com/([^\s)]+)', pros))
for d in affected:
    print(repos.get(d, ''))
