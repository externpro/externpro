#!/usr/bin/env python3
# pin-apply: replace-or-append set(xp_<pkg> ...) pins in a cmake file.
# The last set(xp_<pkg>) in the file wins — that one is the pin to
# replace (earlier ones may be local-override templates); absent → append.
# usage: pin-apply.py <cmake-file> <pins-file>
#   pins-file: any file containing set(xp_...) lines (pin.txt, pc.txt)
import re, sys

target, pinsfile = sys.argv[1], sys.argv[2]
src = open(target).read()
for pin in re.findall(r'set\(xp_[^\s)]+\b[^)]*\)', open(pinsfile).read()):
    name = re.match(r'set\(xp_([^\s)]+)', pin).group(1)
    matches = list(re.finditer(r'set\(xp_%s\b[^)]*\)' % re.escape(name), src))
    if matches:
        m = matches[-1]
        src = src[:m.start()] + pin + src[m.end():]
    else:
        src = src.rstrip() + '\n' + pin + '\n'
open(target, 'w').write(src)
