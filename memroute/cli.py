# -*- coding: utf-8 -*-
"""CLI entry: hook / init / route / self-check / bridge / version."""
import argparse
import json
import os
import sys

from . import __version__
from .config import find_context
from .hooks import HANDLERS
from .routing import parse_routing, select_project
from .utils import read_hook_input


def run_hook(mode, async_mode=False, root_override=None):
    # Read all stdin FIRST (IDE writes JSON then closes stdin immediately).
    hook, raw = read_hook_input()
    detach = async_mode and mode in ('stop', 'precompact')
    if detach:
        sys.stdout.buffer.write(b'{"async":true,"asyncTimeout":30000}')
        sys.stdout.buffer.flush()

    try:
        cwd = hook.get('cwd') or hook.get('workspace') or hook.get('project_dir')
        ctx = find_context(cwd, explicit_root=root_override)
        if ctx is not None:
            HANDLERS[mode](ctx, hook, raw)
    except Exception as e:
        try:
            import datetime
            err_dir = os.path.join(os.path.expanduser('~'), '.memroute')
            os.makedirs(err_dir, exist_ok=True)
            with open(os.path.join(err_dir, 'hook-error.log'), 'a', encoding='utf-8') as f:
                f.write('%s %s: %r\n' % (datetime.datetime.now().isoformat(), mode, e))
        except Exception:
            pass
    finally:
        sys.stdout.buffer.flush()
        # Never block the host session with non-zero exit codes on internal errors.
        if detach:
            os._exit(0)


def _force_utf8_stdio():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            try:
                stream.reconfigure(encoding='utf-8', errors='replace')
            except Exception:
                pass


def main(argv=None):
    _force_utf8_stdio()
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(prog='memroute', description='Cross-IDE routed Markdown memory hooks')
    sub = parser.add_subparsers(dest='cmd')

    p_hook = sub.add_parser('hook', help='Run a hook event (reads JSON from stdin)')
    p_hook.add_argument('event', choices=list(HANDLERS.keys()))
    p_hook.add_argument('--async', dest='async_mode', action='store_true')
    p_hook.add_argument('--root', default=None)

    p_init = sub.add_parser('init', help='Initialize memory workspace and merge IDE hook configs')
    p_init.add_argument('--root', default=os.getcwd())
    p_init.add_argument('--hosts', default='claude-code,codebuddy', help='Comma-separated: claude-code,codebuddy,trae')
    p_init.add_argument('--python-exe', default=None)
    p_init.add_argument('--no-agents-md', action='store_true')

    p_route = sub.add_parser('route', help='Dry-run project routing for a prompt')
    p_route.add_argument('prompt', nargs='?', default='')
    p_route.add_argument('--cwd', default=None)
    p_route.add_argument('--root', default=None)

    sub.add_parser('self-check', help='Run isolated self-check suite (uses temp dir only)')
    sub.add_parser('bridge', help='Start the optional Hindsight MCP stdio bridge')
    sub.add_parser('version', help='Print version')

    args = parser.parse_args(argv)
    if args.cmd == 'hook':
        run_hook(args.event, args.async_mode, args.root)
        return 0
    if args.cmd == 'init':
        from .init_cmd import init_workspace
        hosts = tuple(h.strip() for h in args.hosts.split(',') if h.strip())
        info = init_workspace(args.root, hosts=hosts, python_exe=args.python_exe, agents_md=not args.no_agents_md)
        print(json.dumps(info, ensure_ascii=False, indent=2))
        print('\n初始化完成。请重启 IDE / 新开会话让 hooks 生效。')
        return 0
    if args.cmd == 'route':
        ctx = find_context(args.cwd, explicit_root=args.root)
        if not ctx:
            print('未命中任何记忆工作区（isolated / not initialized）')
            return 1
        entries = parse_routing(ctx.routing_file)
        hits = select_project(args.prompt, entries, cwd_hint=args.cwd, repo_root=ctx.repo_root, generic_triggers=ctx.cfg['generic_triggers'])
        print(', '.join(h['Name'] for h in hits) if hits else '(no project hit)')
        return 0
    if args.cmd == 'self-check':
        from .selfcheck import run_self_check
        return run_self_check()
    if args.cmd == 'bridge':
        from .bridge import main as bridge_main
        bridge_main()
        return 0
    if args.cmd == 'version':
        print(__version__)
        return 0
    parser.print_help()
    return 0
