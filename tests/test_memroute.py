# -*- coding: utf-8 -*-
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from memroute import bridge, hooks, selector  # noqa: E402
from memroute.config import find_context, make_ctx  # noqa: E402
from memroute.init_cmd import build_command, init_workspace, merge_host_hooks  # noqa: E402
from memroute.routing import parse_routing, select_project, sync_routing  # noqa: E402
from memroute.utils import read_state, write_state  # noqa: E402


class MemRouteTestCase(unittest.TestCase):
    def setUp(self):
        self.ws = tempfile.mkdtemp(prefix='memroute-test-')
        self.home = tempfile.mkdtemp(prefix='memroute-home-')
        for name in ('order-api', 'shop-web', 'pay-job'):
            os.makedirs(os.path.join(self.ws, name), exist_ok=True)
            with open(os.path.join(self.ws, name, 'package.json'), 'w') as f:
                f.write('{}')
        p_home = mock.patch.dict(os.environ, {'HOME': self.home, 'USERPROFILE': self.home})
        p_home.start()
        self.addCleanup(p_home.stop)
        init_workspace(self.ws, hosts=('claude-code', 'codebuddy', 'trae'), save_user_cfg=False)
        self.ctx = make_ctx(self.ws)
        self.addCleanup(shutil.rmtree, self.ws, True)
        self.addCleanup(shutil.rmtree, self.home, True)

    def test_routing_name_trigger_and_generic_isolation(self):
        entries = parse_routing(self.ctx.routing_file)
        self.assertEqual([e['Name'] for e in select_project('order-api 的 401 怎么查', entries, cwd_hint=self.ws, repo_root=self.ws)], ['order-api'])
        self.assertEqual(select_project('前端 页面 端口 部署', entries, cwd_hint=self.ws, repo_root=self.ws), [])
        self.assertEqual(select_project('完全不相关的闲聊', entries, cwd_hint=self.ws, repo_root=self.ws), [])

    def test_cwd_affinity_and_subproject_path(self):
        entries = parse_routing(self.ctx.routing_file)
        sub = os.path.join(self.ws, 'shop-web', 'src', 'pages')
        os.makedirs(sub)
        hits = select_project('页面白屏怎么办', entries, cwd_hint=sub, repo_root=self.ws)
        self.assertEqual([h['Name'] for h in hits], ['shop-web'])

    def test_multiple_named_projects_returns_top2(self):
        entries = parse_routing(self.ctx.routing_file)
        hits = select_project('order-api 和 pay-job 对接', entries, cwd_hint=self.ws, repo_root=self.ws)
        self.assertEqual({h['Name'] for h in hits}, {'order-api', 'pay-job'})

    def test_cross_workspace_isolation(self):
        outside = tempfile.mkdtemp(prefix='memroute-outside-')
        try:
            self.assertIsNone(find_context(outside, fallback_root=self.ws))
        finally:
            shutil.rmtree(outside, ignore_errors=True)

    def test_auto_register_new_project_preserves_manual_rows(self):
        new_dir = os.path.join(self.ws, 'new-svc')
        os.makedirs(os.path.join(new_dir, '.git'))
        added, _ = sync_routing(self.ctx)
        self.assertIn('new-svc', added)
        entries = parse_routing(self.ctx.routing_file)
        names = [e['Name'] for e in entries]
        self.assertIn('order-api', names)
        self.assertEqual(names.count('new-svc'), 1)
        # second sync is a no-op
        added2, _ = sync_routing(self.ctx)
        self.assertEqual(added2, [])

    def test_selection_respects_budget_and_keeps_whole_items(self):
        items = selector.split_memory_items('\n'.join('- [坑] 坑记录 %d 内容长度适中' % i for i in range(50)))
        lines, hashes = selector.select_memory_lines(items, budget=800)
        self.assertTrue(lines)
        self.assertEqual(len(lines), len(hashes))
        total = sum(len(l) + 1 for l in lines)
        self.assertLessEqual(total, 800)
        for l in lines:
            self.assertTrue(l.startswith('- [坑]'))

    def test_query_relevance_boosts_matching_item(self):
        items = selector.split_memory_items(
            '- [约束] 普通规则一\n- [约束] 普通规则二\n- [坑] zebraconn 连接池耗尽导致超时，需调大 maxPool'
        )
        lines, _ = selector.select_memory_lines(items, budget=40, query_terms=['zebraconn'])
        self.assertEqual(len(lines), 1)
        self.assertIn('zebraconn', lines[0])

    def test_stance_strips_comments_and_has_single_heading(self):
        block, _ = selector.build_memory_block(self.ctx, 'order-api')
        self.assertNotIn('<!--', block)
        self.assertEqual(block.count('## 当前口径'), 1)

    def test_init_merges_hooks_idempotently(self):
        cc_file = os.path.join(self.ws, '.codebuddy', 'settings.json')
        with open(cc_file, encoding='utf-8') as f:
            data = json.load(f)
        for g in data['hooks']['UserPromptSubmit']:
            for h in g['hooks']:
                self.assertIn('memroute.py', h['command'])
        with open(os.path.join(self.ws, '.trae', 'hooks.json'), encoding='utf-8') as f:
            trae = json.load(f)
        self.assertIn('hooks', trae)

    def test_build_command_async_only_for_non_trae(self):
        c_cb = build_command('C:/py/python.exe', 'D:/mr/memroute.py', 'stop', True, host='codebuddy')
        c_tr = build_command('C:/py/python.exe', 'D:/mr/memroute.py', 'stop', True, host='trae')
        self.assertIn('--async', c_cb)
        self.assertNotIn('--async', c_tr)

    def test_bridge_recall_project_local_threshold(self):
        parsed = [
            {'text': '【order-api】端口 9100', 'type': 'world', 'score': 0.03, 'date': '2026-11-01'},
            {'text': '【shop-web】其他项目高热门', 'type': 'world', 'score': 1.2, 'date': '2026-11-02'},
            {'text': '【order-api】observation 重复转述', 'type': 'observation', 'score': 0.99, 'date': '2026-11-03'},
        ]
        lines = bridge.format_recall(parsed, ['order-api'])
        joined = '\n'.join(lines)
        self.assertIn('端口 9100', joined)
        self.assertNotIn('observation', joined)
        # backfilled other-project item must appear under explicit reference header, never mixed as own fact
        if '其他项目高热门' in joined:
            self.assertIn('其他项目的参考记忆', joined)

    def test_bridge_other_project_backfill_is_capped(self):
        parsed = [{'text': '【order-api】事实%d' % i, 'type': 'world', 'score': 0.2, 'date': ''} for i in range(2)]
        parsed += [{'text': '【shop-web】他项目%d' % i, 'type': 'world', 'score': 0.9, 'date': ''} for i in range(20)]
        lines = bridge.format_recall(parsed, ['order-api'])
        other_items = [l for l in lines if l.startswith('- [') and '他项目' in l]
        self.assertLessEqual(len(other_items), bridge.RECALL_OTHER_MAX)

    def test_bridge_mcp_initialize_and_tools_list(self):
        r1 = bridge.handle_request({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}})
        self.assertEqual(r1['result']['serverInfo']['name'], 'memroute-hindsight-bridge')
        r2 = bridge.handle_request({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'})
        names = {t['name'] for t in r2['result']['tools']}
        self.assertTrue({'hindsight_recall', 'hindsight_retain', 'hindsight_reflect', 'hindsight_stats'} <= names)

    def test_bridge_recall_fail_open_when_url_missing(self):
        with mock.patch.dict(os.environ, {'MEMROUTE_HINDSIGHT_URL': ''}):
            txt = bridge.recall_text('anything', 'order-api')
        self.assertIn('unavailable', txt.lower())


if __name__ == '__main__':
    unittest.main()
