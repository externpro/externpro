#!/usr/bin/env python3
# order-repos: flatten xpcascade's bo.json levels into GITHUB_OUTPUT
# lines — actionable=<count>, repos=<owner/repo ...> (the affected set
# the wave job drives via WAVE_REPOS)
import json

nodes = json.load(open('cmake/deps.json'))['nodes']
try:
    lv = json.load(open('bo.json'))['levels']
except Exception:
    lv = []
print(f'actionable={sum(len(l) for l in lv)}')
print('repos=' + ' '.join(nodes[p]['repo'].removeprefix('github.com/')
                        for l in lv for p in l if p in nodes))
