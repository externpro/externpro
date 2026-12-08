#!/usr/bin/env python3
# abort-pins: abort folds the completed prefix — filter pc.txt pins in
# place to those whose releases still exist (404 = gone, drop the pin; any
# other error keeps it). usage: abort-pins.py  (rewrites pc.txt)
# env: GH_TOKEN (for gh api release lookups).
import re, subprocess, sys

out = []
for line in open('pc.txt'):
    m = re.match(r'set\(xp_(\S+) REPO (?:github\.com/)?(\S+) TAG ([^)\s]+)', line)
    if not m:
        out.append(line); continue
    name, repo, tag = m.groups()
    r = subprocess.run(['gh', 'api', 'repos/%s/releases/tags/%s' % (repo, tag)],
                       capture_output=True, text=True)
    if r.returncode != 0 and '404' in r.stderr:
        print('::warning::%s@%s release is gone — dropping its pin' % (name, tag))
    else:
        out.append(line)
kept = ''.join(out)
npins = sum(1 for l in out if l.startswith('set('))
if npins == 0:
    print('Error: no pins with existing releases — nothing to fold', file=sys.stderr)
    sys.exit(1)
open('pc.txt', 'w').write(kept)
print('abort: folding %d completed pin(s)' % npins)
