#!/usr/bin/env python3
# order-repos: flatten xpcascade's bo.json into GITHUB_OUTPUT lines —
# actionable=<count>, repos=<owner/repo ...> (the affected set the wave
# job drives via WAVE_REPOS), external=<json> (bo.json's notification
# list — out-of-org dependents the wave doesn't drive; the wave job
# surfaces it as a tracking-issue comment)
import json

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
