#!/usr/bin/env python3
# fold-check: refuse to fold an incomplete wavefront — every expected node
# (the anchor's seed plus all affected levels) must have a pin in pc.txt.
# usage: fold-check.py <anchor_name>
# reads bo.json and pc.txt from cwd; exits 1 listing unpinned nodes.
import json, re, sys

anchor_name = sys.argv[1]
if anchor_name.startswith('catalog-'):
    # catalog waves expect a pin for every in-org catalog node —
    # externals (other orgs' repos) are never wave members, so no
    # member report can ever pin them
    d = json.load(open('cmake/deps.json'))
    org = d['catalog'].partition('/')[0]
    expected = {k for k, v in d['nodes'].items()
                if v['repo'].removeprefix('github.com/')
                .partition('/')[0] == org}
else:
    bo = json.load(open('bo.json'))
    expected = {anchor_name} | {n for lvl in bo['levels'] for n in lvl}
pinned = set(re.findall(r'set\(xp_([^\s)]+)', open('pc.txt').read()))
missing = expected - pinned
if missing:
    print('Error: wavefront incomplete — refusing to fold; unpinned: %s'
          % ', '.join(sorted(missing)), file=sys.stderr)
    sys.exit(1)
print('wavefront complete — folding pins: %s' % ', '.join(sorted(pinned)))
