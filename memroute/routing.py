# -*- coding: utf-8 -*-
"""ROUTING.md parsing, project scoring and cross-platform drift registration."""
import os
import re

from .config import DEFAULT_GENERIC_TRIGGERS, MEM_PROJECT_MARKERS
from .utils import read_text, write_text


def parse_routing(routing_file):
    entries = []
    text = read_text(routing_file) or ''
    idx = {'Name': 0, 'LocalDir': -1, 'Triggers': 1, 'MemDir': 2, 'Stack': 3}
    for line in re.split(r'\r?\n', text):
        t = line.strip()
        if not t.startswith('|'):
            continue
        cells = [c.strip() for c in t.strip('|').split('|')]
        if len(cells) < 3 or re.match(r'^[\-\s:]+$', cells[0]):
            continue
        if cells[0] in ('项目', 'Project', 'project', 'Name'):
            mapping = {
                '项目': 'Name', 'Project': 'Name', 'project': 'Name', 'Name': 'Name',
                '本地目录': 'LocalDir', 'LocalDir': 'LocalDir',
                '触发词': 'Triggers', 'Triggers': 'Triggers',
                '记忆目录': 'MemDir', 'MemDir': 'MemDir',
                '技术栈': 'Stack', 'Stack': 'Stack',
            }
            for i, c in enumerate(cells):
                if c in mapping:
                    idx[mapping[c]] = i
            continue

        def get(k):
            i = idx.get(k, -1)
            return cells[i] if 0 <= i < len(cells) else ''

        name = get('Name')
        if not name or name.startswith('<!--'):
            continue
        trig_raw = get('Triggers')
        triggers = []
        if trig_raw and trig_raw != '-':
            triggers = [x.strip() for x in re.split(r'[,，、/]', trig_raw) if len(x.strip()) >= 2]
        entries.append({
            'Name': name,
            'LocalDir': get('LocalDir') or '-',
            'Triggers': triggers,
            'MemDir': get('MemDir') or '',
            'Stack': get('Stack') or '',
        })
    return entries


def select_project(text, entries, cwd_hint=None, repo_root=None, generic_triggers=None):
    generic = set(generic_triggers if generic_triggers is not None else DEFAULT_GENERIC_TRIGGERS)
    if not (text and text.strip()) and not (cwd_hint and cwd_hint.strip()):
        return []
    lower = (text or '').lower()
    cwd_norm = None
    if cwd_hint:
        cwd_norm = os.path.normcase(os.path.normpath(cwd_hint)) + os.sep

    cwd_project = None
    if cwd_norm and repo_root:
        best_len = -1
        for e in entries:
            ld = e.get('LocalDir') or '-'
            if ld == '-':
                continue
            for seg in ld.split(';'):
                seg_t = seg.strip()
                if not seg_t or seg_t == '-':
                    continue
                full = seg_t if os.path.isabs(seg_t) else os.path.join(repo_root, seg_t)
                p = os.path.normcase(os.path.normpath(full)) + os.sep
                if cwd_norm.startswith(p) and len(p) > best_len:
                    best_len = len(p)
                    cwd_project = e['Name']

    scored = []
    for e in entries:
        score = 0
        strong = False
        name = e['Name'].lower()
        if lower and name in lower:
            score += 100 + len(name)
            strong = True
        for t in e['Triggers']:
            if t and lower and t.lower() in lower:
                if t in generic:
                    score += 1
                else:
                    score += len(t)
                    strong = True
        if score > 0:
            scored.append({'Entry': e, 'Score': score, 'Strong': strong})

    if not any(s['Strong'] for s in scored):
        if cwd_project:
            return [e for e in entries if e['Name'] == cwd_project]
        return []

    if cwd_project:
        for s in scored:
            if s['Entry']['Name'] == cwd_project:
                s['Score'] += 50
    name_hits = [s for s in scored if s['Score'] >= 100]
    if len(name_hits) > 1:
        name_hits.sort(key=lambda s: -s['Score'])
        return [s['Entry'] for s in name_hits[:2]]
    best = max(s['Score'] for s in scored)
    return [s['Entry'] for s in scored if s['Score'] == best]


def is_project_dir(d):
    if os.path.isdir(os.path.join(d, '.git')) or os.path.exists(os.path.join(d, '.svn')):
        return True
    return any(os.path.exists(os.path.join(d, m)) for m in MEM_PROJECT_MARKERS)


def routing_ignore_list(ctx):
    text = read_text(ctx.routing_file) or ''
    m = re.search(r'<!--\s*IGNORE\s*:(.*?)-->', text, flags=re.S)
    return [x for x in re.split(r'[,，、\s]+', m.group(1)) if x] if m else []


def routing_drift(ctx):
    entries = parse_routing(ctx.routing_file)
    ignore = set(routing_ignore_list(ctx))
    skip = set(ctx.cfg.get('skip_dirs') or []) | ignore
    current = []
    try:
        for name in sorted(os.listdir(ctx.repo_root)):
            full = os.path.join(ctx.repo_root, name)
            if not os.path.isdir(full) or name.startswith('.') or name in skip:
                continue
            if is_project_dir(full):
                current.append(name)
            else:
                try:
                    has_sub_git = any(
                        os.path.isdir(os.path.join(full, sub, '.git'))
                        for sub in os.listdir(full)
                    )
                except Exception:
                    has_sub_git = False
                if has_sub_git:
                    current.append(name)
    except Exception:
        pass

    known_dirs = set()
    for e in entries:
        ld = e.get('LocalDir') or '-'
        if ld == '-':
            continue
        for seg in ld.split(';'):
            s = seg.strip().replace('\\', '/').strip('/')
            if s and s != '-':
                known_dirs.add(s.lower())
                known_dirs.add(s.split('/')[0].lower())
    added = [c for c in current if c.lower() not in known_dirs]
    removed = []
    for e in entries:
        ld = e.get('LocalDir') or '-'
        if ld == '-':
            continue
        if not any(os.path.exists(s if os.path.isabs(s) else os.path.join(ctx.repo_root, s))
                   for s in (x.strip() for x in ld.split(';')) if s and s != '-'):
            removed.append(e['Name'])
    return added, removed


def sync_routing(ctx):
    """Append newly discovered project directories to ROUTING.md (never deletes rows)."""
    added, removed = routing_drift(ctx)
    if not added:
        return added, removed
    text = read_text(ctx.routing_file) or ''
    lines = text.split('\n')
    last_table_idx = -1
    for i, l in enumerate(lines):
        if l.strip().startswith('|'):
            last_table_idx = i
    mem_rel = ctx.mem_rel
    new_rows = [
        '| %s | %s | %s | %s/projects/%s | - |' % (name, name, name, mem_rel, name)
        for name in added
    ]
    if last_table_idx >= 0:
        lines[last_table_idx + 1:last_table_idx + 1] = new_rows
    else:
        header = [
            '| 项目 | 本地目录 | 触发词 | 记忆目录 | 技术栈 |',
            '|---|---|---|---|---|',
        ]
        lines.extend([''] + header + new_rows)
    write_text(ctx.routing_file, '\n'.join(lines).strip() + '\n')
    for name in added:
        d = os.path.join(ctx.projects_root, name)
        os.makedirs(d, exist_ok=True)
    return added, removed
