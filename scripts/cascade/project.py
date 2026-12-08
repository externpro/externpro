#!/usr/bin/env python3
# project: externpro<yy> board Status manipulation — the single home for
# the Projects v2 mechanics (item find-or-add + single-select update) that
# were previously inlined in cascade.yml (In Progress / Done) and sweep.py.
#   CLI:    project.py <issue-number> <status-name>   (e.g. "On Hold")
#   module: fetch_board(), ensure_item(), set_status() — imported by sweep.py
# org Projects v2 writes need a PAT — GITHUB_TOKEN can't do them; absent
# PTOKEN every path degrades to ::warning:: + exit 0 like the rest.
# env: GITHUB_REPOSITORY (owner/repo), PTOKEN (XPRO_TOKEN), GH_TOKEN (issue
# node-id lookup — the workflow token suffices).
import json, os, subprocess, sys
from datetime import datetime, timezone

REPO = os.environ.get('GITHUB_REPOSITORY') or sys.exit(
    'GITHUB_REPOSITORY unset — run e.g.\n'
    '  GITHUB_REPOSITORY=externpro/externpro python3 scripts/cascade/project.py 123 "On Hold"')
PT = os.environ.get('PTOKEN') or None
BOARD = 'externpro%s' % datetime.now(timezone.utc).strftime('%y')


def gh(args, token=None):
    env = dict(os.environ)
    if token:
        env['GH_TOKEN'] = token
    return subprocess.run(['gh'] + args, capture_output=True, text=True, env=env)


def ghj(args, token=None):
    out = gh(args, token).stdout.strip()
    try:
        return json.loads(out) if out else None
    except json.JSONDecodeError:
        return None


def issue_node_id(num):
    j = ghj(['api', 'repos/%s/issues/%s' % (REPO, num)])
    return (j or {}).get('node_id')


def fetch_board():
    """→ (PID, FID, {option-name-lower: option-id},
          {issue-node-id: (item-id, status-name-lower)}) or None.
    One query per phase: project lookup, then items + Status field."""
    pj = ghj(['api', 'graphql', '-f',
              'query=query($o:String!){organization(login:$o){projectsV2(first:20){nodes{id title}}}}',
              '-f', 'o=' + REPO.split('/')[0]], token=PT)
    pid = next((n['id'] for n in (((pj or {}).get('data') or {})
                .get('organization') or {}).get('projectsV2', {}).get('nodes') or []
                if n.get('title') == BOARD), None)
    if not pid:
        return None
    pj = ghj(['api', 'graphql', '-f', 'query=' + (
        'query($p:ID!){node(id:$p){...on ProjectV2{'
        'items(first:100){nodes{id content{...on Issue{id}} '
        'fieldValues(first:10){nodes{...on ProjectV2ItemFieldSingleSelectValue'
        '{name field{...on ProjectV2SingleSelectField{name}}}}}}}'
        ' field(name:"Status"){...on ProjectV2SingleSelectField{id options{id name}}}}}}'),
        '-f', 'p=' + pid], token=PT)
    node = ((pj or {}).get('data') or {}).get('node') or {}
    fld = node.get('field') or {}
    items = {}
    for it in (node.get('items') or {}).get('nodes') or []:
        iid = (it.get('content') or {}).get('id')
        if iid:
            cur = next((fv.get('name') or '' for fv in
                        (it.get('fieldValues') or {}).get('nodes') or []
                        if (fv.get('field') or {}).get('name') == 'Status'), '')
            items[iid] = (it['id'], cur.lower())
    return (pid, fld.get('id'),
            {o['name'].lower(): o['id'] for o in fld.get('options') or []}, items)


def ensure_item(board, iid):
    """Find the issue's board item, adding it if absent → item-id or None."""
    item = board[3].get(iid)
    if item:
        return item[0]
    j = ghj(['api', 'graphql', '-f',
             'query=mutation($p:ID!,$c:ID!){addProjectV2ItemById('
             'input:{projectId:$p,contentId:$c}){item{id}}}',
             '-f', 'p=' + board[0], '-f', 'c=' + iid], token=PT)
    item = (((j or {}).get('data') or {}).get('addProjectV2ItemById') or {}).get('item') or {}
    if item.get('id'):
        board[3][iid] = (item['id'], '')
        return item['id']
    return None


def set_status(board, iid, optname):
    """Set the issue's Status option → True on success (or already there)."""
    pid, fid, opts, items = board
    item = ensure_item(board, iid)
    oid = opts.get(optname.lower())
    if not item or not fid or not oid:
        return False
    if items[iid][1] == optname.lower():
        return True
    r = gh(['api', 'graphql', '-f',
            'query=mutation($p:ID!,$i:ID!,$f:ID!,$o:String!){updateProjectV2ItemFieldValue('
            'input:{projectId:$p,itemId:$i,fieldId:$f,value:{singleSelectOptionId:$o}}){projectV2Item{id}}}',
            '-f', 'p=' + pid, '-f', 'i=' + item, '-f', 'f=' + fid, '-f', 'o=' + oid], token=PT)
    ok = r.returncode == 0
    if ok:
        items[iid] = (item, optname.lower())
    return ok


if __name__ == '__main__':
    if len(sys.argv) < 3:
        sys.exit('usage: project.py <issue-number> <status-name>')
    if not PT:
        print('::warning::PTOKEN/XPRO_TOKEN not set — GITHUB_TOKEN cannot write org projects')
        sys.exit(0)
    num, status = sys.argv[1], sys.argv[2]
    iid = issue_node_id(num)
    board = iid and fetch_board()
    if not board:
        # degrade like the inlined version did — warning, not a failed step
        print('::warning::project %s not found/reachable (token lacks project scope?)' % BOARD)
        sys.exit(0)
    if set_status(board, iid, status):
        print('project %s: issue #%s status → %s' % (BOARD, num, status))
    else:
        print('::warning::could not set Status=%s for issue #%s' % (status, num))
