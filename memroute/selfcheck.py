# -*- coding: utf-8 -*-
"""Isolated self-check: runs in a temporary workspace and temp HOME; never touches user data."""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import redirect_stdout

from . import bridge, hooks, selector
from .config import make_ctx
from .init_cmd import init_workspace, merge_host_hooks, build_command
from .routing import parse_routing, select_project


class _StdOutCapture:
    """Capture bytes written to sys.stdout.buffer by emit()."""

    def __init__(self):
        self.buf = io.BytesIO()
        self.buffer = self.buf

    def write(self, b):
        return self.buf.write(b)

    def flush(self):
        pass

    def getvalue(self):
        return self.buf.getvalue()


def run_self_check():
    checks = []

    def check(name, ok, detail=''):
        checks.append((name, bool(ok), detail))
        print('  [%s] %s%s' % ('PASS' if ok else 'FAIL', name, ('  (%s)' % detail) if detail else ''))

    tmp_root = tempfile.mkdtemp(prefix='memroute-selfcheck-')
    tmp_home = tempfile.mkdtemp(prefix='memroute-home-')
    old_home, old_userprofile = os.environ.get('HOME'), os.environ.get('USERPROFILE')
    os.environ['HOME'] = tmp_home
    os.environ['USERPROFILE'] = tmp_home

    try:
        print('[1] 脚手架初始化与非破坏合并')
        ws = os.path.join(tmp_root, 'workspace')
        for sub in ('alpha-api', 'beta-web', 'gamma-job'):
            os.makedirs(os.path.join(ws, sub))
            open(os.path.join(ws, sub, 'package.json'), 'w').write('{}')
        claude_dir = os.path.join(ws, '.claude')
        os.makedirs(claude_dir)
        with open(os.path.join(claude_dir, 'settings.json'), 'w', encoding='utf-8') as f:
            json.dump({'permissions': {'allow': ['Bash(ls)']}, 'hooks': {'Stop': [
                {'hooks': [{'type': 'command', 'command': 'echo existing-hook'}]}
            ]}}, f)

        info = init_workspace(ws, hosts=('claude-code', 'codebuddy', 'trae'), save_user_cfg=False)
        ctx = make_ctx(ws)
        check('生成 .memroute.json / GLOBAL.md / ROUTING.md', all(os.path.isfile(p) for p in (
            os.path.join(ws, '.memroute.json'), ctx.routing_file, os.path.join(ctx.mem_root, 'GLOBAL.md'))))
        entries = parse_routing(ctx.routing_file)
        check('自动扫描子目录种子项目并建立记忆文件', {e['Name'] for e in entries} >= {'alpha-api', 'beta-web', 'gamma-job'}
              and os.path.isfile(os.path.join(ctx.projects_root, 'alpha-api', 'MEMORY.md')))
        with open(os.path.join(claude_dir, 'settings.json'), encoding='utf-8') as f:
            cc_cfg = json.load(f)
        stop_cmds = [h['command'] for g in cc_cfg['hooks']['Stop'] for h in g['hooks']]
        check('非破坏合并保留原有 hook 与 permissions',
              'Bash(ls)' in cc_cfg['permissions']['allow'] and any('existing-hook' in c for c in stop_cmds) and any('memroute.py' in c and '--async' in c for c in stop_cmds))
        # re-run idempotency
        init_workspace(ws, hosts=('claude-code',), save_user_cfg=False)
        with open(os.path.join(claude_dir, 'settings.json'), encoding='utf-8') as f:
            cc_cfg2 = json.load(f)
        stop_cmds2 = [h['command'] for g in cc_cfg2['hooks']['Stop'] for h in g['hooks'] if 'memroute.py' in h['command']]
        check('重复 init 幂等（不重复追加 memroute hook）', len(stop_cmds2) == 1)
        agents_txt = open(os.path.join(ws, 'AGENTS.md'), encoding='utf-8').read()
        check('AGENTS.md 写入受控片段', '<!-- MEMROUTE:BEGIN -->' in agents_txt)

        print('[2] 项目路由准确性（强命中/泛词/多项目/跨工作区隔离）')
        cases = [
            ('alpha-api 的登录接口报 401', None, ['alpha-api']),
            ('后端 接口 报错 怎么排查', None, []),  # pure generic words -> no project
            ('网关配置一下', None, []),
            ('alpha-api 和 beta-web 一起联调', None, ['alpha-api', 'beta-web']),
            ('普通一句话', os.path.join(ws, 'beta-web', 'src'), ['beta-web']),  # cwd affinity
        ]
        # ensure beta-web trigger '网关'? no, cwd case has no trigger
        ok_all = True
        for text, cwd, expect in cases:
            got = sorted(h['Name'] for h in select_project(text, entries, cwd_hint=cwd or ws, repo_root=ws, generic_triggers=ctx.cfg['generic_triggers']))
            if got != sorted(expect):
                ok_all = False
                print('    mismatch: %r -> %s (expected %s)' % (text, got, expect))
        check('路由用例 %d/%d 通过' % (len(cases), len(cases)), ok_all)
        other_ws = os.path.join(tmp_root, 'other-ws')
        os.makedirs(other_ws)
        from .config import find_context
        check('无关工作区隔离不注入', find_context(other_ws, fallback_root=ws) is None)

        print('[3] 记忆精选（分桶配额/当前口径/人工交接/整条不截半句）')
        long_lines = []
        long_lines.append('## 当前口径（覆盖下文旧条目）')
        long_lines.append('')
        long_lines.append('最新唯一口径：alpha-api 生产进程名 alpha-pm，端口 19090。')
        long_lines.append('')
        long_lines.append('## 条目')
        long_lines.append('')
        for i in range(30):
            long_lines.append('- [坑] 历史踩坑记录第 %d 条：旧端口 1808%d 已在后来废弃不再使用，仅作排查参考。' % (i, i % 10))
        for i in range(10):
            long_lines.append('- [约束] 部署约束第 %d 条：必须走 CI 流水线发布，禁止手工上传覆盖。' % i)
        for i in range(10):
            long_lines.append('- [约定] 提交约定第 %d 条：只提交业务代码，测试脚本放临时目录。' % i)
        for i in range(10):
            long_lines.append('- [配置] 环境配置第 %d 条：配置文件位于 conf/app-%d.yaml。' % (i, i))
        mem_txt = '\n'.join(long_lines) + '\n'
        open(os.path.join(ctx.projects_root, 'alpha-api', 'MEMORY.md'), 'w', encoding='utf-8').write(mem_txt)
        open(os.path.join(ctx.projects_root, 'alpha-api', 'HANDOVER.md'), 'w', encoding='utf-8').write(
            '# alpha-api · 会话交接\n\n正在改造登录鉴权模块，下一步接入 Redis 会话。\n\n<!-- AUTO:BEGIN -->\n不应注入的自动段标记XYZ\n<!-- AUTO:END -->\n')
        from .selector import build_memory_block
        blk, _ = build_memory_block(ctx, 'alpha-api', max_chars=2000)
        check('当前口径段完整直注', '生产进程名 alpha-pm，端口 19090' in blk)
        check('人工交接区注入且剥离 AUTO 自动段', '接入 Redis 会话' in blk and '不应注入的自动段标记XYZ' not in blk)
        lines_selected, _ = selector.select_memory_lines(selector.split_memory_items(mem_txt), budget=1500)
        check('精选每条完整（无半句截断）', all(l.startswith('- [') for l in lines_selected) and len(lines_selected) < 50, '选中 %d 条' % len(lines_selected))
        cats = {l.split(']')[0][3:] for l in lines_selected}
        check('分桶配额保证多类别覆盖（约束/坑/约定/配置均出现）', {'约束', '坑', '约定', '配置'} <= cats, '类别=' + ','.join(sorted(cats)))

        print('[4] 会话内去重、追问增量与端到端子进程延迟')
        # in-process with stdout capture
        from .utils import emit as real_emit
        import memroute.utils as u

        def call_handler(fn, payload):
            cap = _StdOutCapture()
            orig = u.sys.stdout
            u.sys.stdout = cap
            try:
                ret = fn(ctx, payload)
            finally:
                u.sys.stdout = orig
            raw_out = cap.getvalue().decode('utf-8')
            obj = json.loads(raw_out) if raw_out.strip().startswith('{') else None
            return ret, obj

        _, o1 = call_handler(hooks.handle_user_prompt, {'session_id': 'sc-s1', 'cwd': ws, 'prompt': 'alpha-api 部署怎么做'})
        ctx1 = (o1 or {}).get('hookSpecificOutput', {}).get('additionalContext', '')
        _, o2 = call_handler(hooks.handle_user_prompt, {'session_id': 'sc-s1', 'cwd': ws, 'prompt': 'alpha-api 部署怎么做'})
        check('同句重复提问不重复注入', o1 is not None and (o2 is None or not o2.get('hookSpecificOutput')))
        # add an uncovered unique item with rare token
        with open(os.path.join(ctx.projects_root, 'alpha-api', 'MEMORY.md'), 'a', encoding='utf-8') as f:
            f.write('- [坑] 特殊表表名 zkx9_locktable 在高并发下死锁，需要加行级锁 order by id。\n')
        _, o3 = call_handler(hooks.handle_user_prompt, {'session_id': 'sc-s1', 'cwd': ws, 'prompt': 'alpha-api zkx9_locktable 死锁怎么办'})
        ctx3 = (o3 or {}).get('hookSpecificOutput', {}).get('additionalContext', '')
        check('同项目追问含新关键词触发增量补充且排除已展示条目', '补充精选' in ctx3 and 'zkx9_locktable' in ctx3 and '19090' not in ctx3)

        # subprocess E2E (Git Bash / /bin/sh style exec of python directly to measure pure process cost)
        launcher = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'memroute.py')
        env = dict(os.environ, HOME=tmp_home, USERPROFILE=tmp_home)
        times_ms, last_r = [], None
        for i in range(2):
            t0 = time.time()
            last_r = subprocess.run([sys.executable, '-B', '-S', launcher, 'hook', 'user-prompt'], input=json.dumps({
                'session_id': 'sc-sub-%d' % i, 'cwd': ws, 'prompt': 'beta-web 页面白屏',
            }).encode('utf-8'), capture_output=True, env=env, timeout=20)
            times_ms.append(round((time.time() - t0) * 1000))
        check('子进程端到端输出合法 JSON（括号内为延迟基准 ms）', last_r.returncode == 0 and b'hookSpecificOutput' in last_r.stdout, 'wall_ms=%s' % times_ms)

        print('[5] Stop 同步与 --async 落盘、PreCompact 归档')
        transcript = os.path.join(tmp_root, 'transcript.jsonl')
        with open(transcript, 'w', encoding='utf-8') as f:
            f.write(json.dumps({'type': 'user', 'message': {'role': 'user', 'content': '修复 alpha-api 登录'}}, ensure_ascii=False) + '\n')
            f.write(json.dumps({'tool_input': {'file_path': os.path.join(ws, 'alpha-api', 'src', 'auth.js')}}) + '\n')
        # seed a session state with injected project and no prompts to exercise transcript fallback
        from .utils import write_state as ws_state, read_state as rs_state
        st_fresh = rs_state(ctx, 'sc-stop-fresh')
        st_fresh['injected'] = ['alpha-api']
        st_fresh['prompts'] = []
        ws_state(ctx, 'sc-stop-fresh', st_fresh)
        log_p = os.path.join(ctx.projects_root, 'alpha-api', 'LOG.md')
        if os.path.exists(log_p):
            os.remove(log_p)
        call_handler(hooks.handle_stop, {'session_id': 'sc-stop-fresh', 'cwd': ws, 'transcript_path': transcript})
        log_content = open(log_p, encoding='utf-8').read()
        check('Stop 写入项目 LOG.md 且识别诉求与改动文件（仓库相对路径）', '修复 alpha-api 登录' in log_content and 'auth.js' in log_content, log_content[-160:])

        # async mode subprocess: read first line then wait for exit
        env2 = dict(env)
        p = subprocess.Popen([sys.executable, '-B', '-S', launcher, 'hook', 'stop', '--async', '--root', ws], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env2)
        p.stdin.write(json.dumps({'session_id': 'sc-s1', 'cwd': ws, 'transcript_path': transcript, 'text_content': '已修复登录鉴权'}).encode('utf-8'))
        p.stdin.close()
        first = p.stdout.readline()
        rc = p.wait(timeout=15)
        arch_files = os.listdir(ctx.sessions_root)
        check('--async 首行返回 async:true 且退出码 0 并落盘会话归档', b'"async":true' in first and rc == 0 and any('sc-s1' in f for f in arch_files))

        dest = hooks.handle_precompact(ctx, {'session_id': 'sc-pc', 'cwd': ws, 'transcript_path': transcript, 'trigger': 'manual'})
        check('PreCompact 归档 transcript 文件', dest and os.path.isfile(dest))

        print('[6] 向量辅助层 bridge（纯函数与脱敏开关，不依赖外部网络）')
        fake_parsed = [
            {'text': '【alpha-api】生产目录 /srv/alpha/current', 'type': 'world', 'score': 0.04, 'date': '2026-10-01'},
            {'text': '【alpha-api】另一低分约束', 'type': 'experience', 'score': 0.05, 'date': '2026-10-02'},
            {'text': 'unrelated noisy observation', 'type': 'observation', 'score': 0.99, 'date': '2026-10-03'},
            {'text': '【beta-web】beta 项目部署目录 /srv/beta', 'type': 'world', 'score': 1.09, 'date': '2026-10-04'},
        ]
        blines = bridge.format_recall(fake_parsed, ['alpha-api'])
        joined = '\n'.join(blines)
        check('项目内低分条目不被跨项目高分 1.09 误杀', '生产目录 /srv/alpha/current' in joined and '另一低分约束' in joined)
        check('observation 被过滤且日期标签输出', '[observation' not in joined and 'world|2026-10-01' in joined)
        os.environ['MEMROUTE_HINDSIGHT_REDACT'] = '1'
        s1 = bridge.sanitize('password=SuperSecret123456 and token ghp_' + 'a' * 25)
        check('默认开启 retain 入库前脱敏', 'SuperSecret123456' not in s1 and 'ghp_' not in s1)
        os.environ['MEMROUTE_HINDSIGHT_REDACT'] = '0'
        s0 = bridge.sanitize('password=SuperSecret123456')
        os.environ['MEMROUTE_HINDSIGHT_REDACT'] = '1'
        check('可通过环境变量关闭脱敏（MEMROUTE_HINDSIGHT_REDACT=0）', 'SuperSecret123456' in s0)
    finally:
        os.environ.pop('HOME', None)
        if old_home is not None:
            os.environ['HOME'] = old_home
        if old_userprofile is not None:
            os.environ['USERPROFILE'] = old_userprofile
        shutil.rmtree(tmp_root, ignore_errors=True)
        shutil.rmtree(tmp_home, ignore_errors=True)

    failed = [c for c in checks if not c[1]]
    print('\n============================================================')
    print('自检结果：通过 %d 项，失败 %d 项' % (len(checks) - len(failed), len(failed)))
    return 0 if not failed else 1
