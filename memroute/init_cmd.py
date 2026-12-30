# -*- coding: utf-8 -*-
"""Workspace scaffolding and non-destructive multi-IDE hook configuration."""
import copy
import json
import os
import shutil
import sys

from .config import DEFAULTS, load_cfg, make_ctx, save_user_config
from .routing import is_project_dir, parse_routing, sync_routing
from .templates_data import AGENTS_SNIPPET, GLOBAL_TEMPLATE, HANDOVER_TEMPLATE, MEMORY_TEMPLATE, ROUTING_TEMPLATE
from .utils import read_text, write_text

HOST_FILES = {
    'claude-code': os.path.join('.claude', 'settings.json'),
    'codebuddy': os.path.join('.codebuddy', 'settings.json'),
    'trae': os.path.join('.trae', 'hooks.json'),
}
HOST_EVENTS = {
    'claude-code': ('SessionStart', 'UserPromptSubmit', 'Stop', 'PreCompact'),
    'codebuddy': ('SessionStart', 'UserPromptSubmit', 'Stop', 'PreCompact'),
    'trae': ('SessionStart', 'UserPromptSubmit', 'Stop'),
}
EVENT_TO_MODE = {
    'SessionStart': ('session-start', False),
    'UserPromptSubmit': ('user-prompt', False),
    'Stop': ('stop', True),
    'PreCompact': ('precompact', True),
}
AGENTS_BEGIN = '<!-- MEMROUTE:BEGIN -->'
AGENTS_END = '<!-- MEMROUTE:END -->'
GITIGNORE_BEGIN = '# MEMROUTE:BEGIN'
GITIGNORE_END = '# MEMROUTE:END'


def package_launcher():
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'memroute.py')


def build_command(python_exe, launcher_path, mode, async_mode=False, host=None):
    exe = python_exe.replace('\\', '/')
    lp = launcher_path.replace('\\', '/')
    cmd = '"%s" -B -S "%s" hook %s' % (exe, lp, mode)
    if async_mode and host != 'trae':
        cmd += ' --async'
    return cmd


def _strip_memroute_entries(group):
    g = copy.deepcopy(group)
    hs = [h for h in (g.get('hooks') or []) if 'memroute.py' not in str(h.get('command', ''))]
    g['hooks'] = hs
    return g if hs else None


def merge_host_hooks(existing, events, command_builder):
    data = copy.deepcopy(existing) if isinstance(existing, dict) else {}
    hooks_root = data.setdefault('hooks', {})
    for ev in events:
        mode, default_async = EVENT_TO_MODE[ev]
        cmd = command_builder(mode, default_async)
        old_groups = hooks_root.get(ev) or []
        kept = []
        for g in old_groups:
            if isinstance(g, dict):
                cleaned = _strip_memroute_entries(g)
                if cleaned is not None:
                    kept.append(cleaned)
        kept.append({'matcher': '', 'hooks': [{'type': 'command', 'command': cmd, 'timeout': 20}]})
        hooks_root[ev] = kept
    return data


def _write_merged_json(path, data):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    if os.path.isfile(path) and not os.path.exists(path + '.memroute.bak'):
        try:
            shutil.copy2(path, path + '.memroute.bak')
        except Exception:
            pass
    with open(path, 'w', encoding='utf-8', newline='\n') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write('\n')


def ensure_project_memory(ctx, name, local_dir='-'):
    pd = os.path.join(ctx.projects_root, name)
    os.makedirs(pd, exist_ok=True)
    mem_p = os.path.join(pd, 'MEMORY.md')
    hd_p = os.path.join(pd, 'HANDOVER.md')
    if not os.path.isfile(mem_p):
        write_text(mem_p, MEMORY_TEMPLATE.format(project=name, local_dir=local_dir or '-'))
    if not os.path.isfile(hd_p):
        write_text(hd_p, HANDOVER_TEMPLATE.format(project=name))


def update_agents_md(ctx):
    agents_path = os.path.join(ctx.repo_root, 'AGENTS.md')
    snippet = AGENTS_SNIPPET.format(mem_rel=ctx.mem_rel).strip()
    block = '%s\n%s\n%s' % (AGENTS_BEGIN, snippet, AGENTS_END)
    old = read_text(agents_path) or ''
    if AGENTS_BEGIN in old and AGENTS_END in old:
        pre = old[:old.index(AGENTS_BEGIN)].rstrip()
        post = old[old.index(AGENTS_END) + len(AGENTS_END):].lstrip()
        new = (pre + '\n\n' + block + ('\n\n' + post if post else '') + '\n').lstrip('\n')
    else:
        new = (old.rstrip() + '\n\n' + block + '\n') if old.strip() else (block + '\n')
    write_text(agents_path, new)


def update_gitignore(ctx):
    """Keep runtime session state out of version control while MEMORY.md stays shareable."""
    gi_path = os.path.join(ctx.repo_root, '.gitignore')
    mem_rel = ctx.mem_rel
    block = '%s\n%s/.state/\n%s/sessions/\n%s/SESSION_LOG.md\n%s/LOG.md\n%s/projects/*/LOG.md\n%s' % (
        GITIGNORE_BEGIN, mem_rel, mem_rel, mem_rel, mem_rel, mem_rel, GITIGNORE_END)
    old = read_text(gi_path) or ''
    if GITIGNORE_BEGIN in old and GITIGNORE_END in old:
        pre = old[:old.index(GITIGNORE_BEGIN)].rstrip()
        post = old[old.index(GITIGNORE_END) + len(GITIGNORE_END):].lstrip()
        new = (pre + '\n\n' + block + ('\n\n' + post if post else '') + '\n').lstrip('\n')
    else:
        new = (old.rstrip() + '\n\n' + block + '\n') if old.strip() else (block + '\n')
    write_text(gi_path, new)


def init_workspace(root, hosts=('claude-code', 'codebuddy'), python_exe=None, launcher_path=None, agents_md=True, save_user_cfg=True):
    root = os.path.abspath(root)
    os.makedirs(root, exist_ok=True)
    cfg = load_cfg(root)
    mem_dir = cfg['memory_dir']
    ctx = make_ctx(root)
    ctx.init_dirs()
    python_exe = python_exe or sys.executable
    launcher_path = launcher_path or package_launcher()

    routing_path = ctx.routing_file
    if not os.path.isfile(routing_path):
        # Seed ROUTING.md from immediate project-like subdirectories (excluding memory dir)
        skip = set(cfg['skip_dirs']) | {mem_dir.split('/')[0], '.memroute', '.claude', '.codebuddy', '.trae'}
        rows = []
        try:
            for name in sorted(os.listdir(root)):
                full = os.path.join(root, name)
                if name in skip or name.startswith('.') or not os.path.isdir(full):
                    continue
                if is_project_dir(full):
                    rows.append('| %s | %s | %s | %s/projects/%s | - |' % (name, name, name, ctx.mem_rel, name))
        except Exception:
            rows = []
        write_text(routing_path, ROUTING_TEMPLATE.format(rows='\n'.join(rows) if rows else '| (待添加) | - | | | - |'))
        # Drop placeholder row if no projects found yet
        if not rows:
            write_text(routing_path, ROUTING_TEMPLATE.format(rows=''))

    cfg_path = os.path.join(root, '.memroute.json')
    if not os.path.isfile(cfg_path):
        sample = {k: DEFAULTS[k] for k in ('memory_dir', 'project_max_chars', 'global_max_chars', 'auto_register_new_projects')}
        write_text(cfg_path, json.dumps(sample, ensure_ascii=False, indent=2) + '\n')

    global_path = os.path.join(ctx.mem_root, 'GLOBAL.md')
    if not os.path.isfile(global_path):
        write_text(global_path, GLOBAL_TEMPLATE)

    sync_routing(ctx)
    entries = parse_routing(routing_path)
    for e in entries:
        ld = e['LocalDir'] if e['LocalDir'] != '-' else '-'
        # Only scaffold real named entries (skip template placeholders)
        if ld != '-' or e['Triggers']:
            ensure_project_memory(ctx, e['Name'], ld)

    written_hooks = {}
    for host in hosts:
        rel = HOST_FILES.get(host)
        if not rel:
            raise ValueError('Unsupported host: %s (choose from %s)' % (host, ', '.join(HOST_FILES)))
        full = os.path.join(root, rel)
        existing = {}
        if os.path.isfile(full):
            try:
                with open(full, encoding='utf-8-sig') as f:
                    existing = json.load(f)
            except Exception:
                existing = {}
        events = HOST_EVENTS[host]

        def builder(mode, default_async, _host=host):
            return build_command(python_exe, launcher_path, mode, default_async and (mode in ('stop', 'precompact')), host=_host)

        merged = merge_host_hooks(existing, events, builder)
        _write_merged_json(full, merged)
        written_hooks[host] = full

    if agents_md:
        update_agents_md(ctx)
    update_gitignore(ctx)

    if save_user_cfg:
        save_user_config({
            'default_root': root,
            'launcher_path': launcher_path,
            'python_exe': python_exe,
        })
    return {'root': root, 'mem_root': ctx.mem_root, 'hook_files': written_hooks, 'projects': [e['Name'] for e in entries]}
