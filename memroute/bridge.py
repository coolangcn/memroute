# -*- coding: utf-8 -*-
"""Optional MCP stdio bridge for a Hindsight-compatible memory HTTP API.

Configured purely via environment variables (no hardcoded URLs or credentials):
  MEMROUTE_HINDSIGHT_URL       e.g. http://localhost:8888/v1/default/banks/work  (required)
  MEMROUTE_HINDSIGHT_TOKEN     optional Bearer token
  MEMROUTE_HINDSIGHT_REDACT    default "1" (redact credential-like strings on retain); "0" disables
  MEMROUTE_ROUTING_FILE        optional explicit path to ROUTING.md for query project auto-detection
  MEMROUTE_RECALL_LIMIT        default 12
  MEMROUTE_RECALL_OTHER_MAX    default 5
"""
import json
import os
import queue
import re
import sys
import threading
import time
import urllib.error
import urllib.request

SYNC_TIMEOUT = float(os.environ.get('MEMROUTE_HINDSIGHT_TIMEOUT', '15'))
REFLECT_TIMEOUT = 120.0
RETAIN_TIMEOUT = 120.0
RETAIN_RETRIES = 2

RECALL_FETCH = int(os.environ.get('MEMROUTE_RECALL_FETCH', '40'))
RECALL_LIMIT = int(os.environ.get('MEMROUTE_RECALL_LIMIT', '12'))
RECALL_OTHER_MAX = int(os.environ.get('MEMROUTE_RECALL_OTHER_MAX', '5'))
RECALL_PROJECT_MIN_MATCH = 5
RECALL_TYPES = ['world', 'experience']
RECALL_SKIP_TYPES = {'observation'}
GENERIC_PROJECT_TOKENS = {'', 'work', 'default', 'all', '*', 'general', 'global', 'work memory', 'memory', 'hindsight'}
GENERIC_PROJ_PARTS = {
    'general', 'server', 'cloud', 'plus', 'react', 'job', 'jobs', 'docker',
    'common', 'system', 'admin', 'stat', 'work', 'service', 'app', 'deploy',
}

_REDACT_PH = '<credential redacted; see local secrets store>'
_SECRET_PATTERNS = [
    (re.compile(r'(https?://[^:/\s@]+):([^@\s]+)@'), lambda m: m.group(1) + ':' + _REDACT_PH + '@'),
    (re.compile(r'\bgl(?:pat|phr|dt|soat|cbt)-[A-Za-z0-9_\-]{8,}\b'), lambda m: _REDACT_PH),
    (re.compile(r'\bgh[pousr]_[A-Za-z0-9]{20,}\b'), lambda m: _REDACT_PH),
    (re.compile(
        r'(?i)(["\']?)\b(password|passwd|pwd|uiToken|access[_-]?token|refresh[_-]?token|api[_-]?key|apikey|private[_-]?token|secret(?:[_-]?key)?|jwt[_-]?secret|Authorization)\b\1'
        r'(\s*[=:]\s*)(["\']?)([^\s"\',;，。；）)}]+)\4'
    ), lambda m: m.group(1) + m.group(2) + m.group(1) + m.group(3) + m.group(4) + _REDACT_PH + m.group(4)),
    (re.compile(r'\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\b'), lambda m: _REDACT_PH),
    (re.compile(r'\bAKIA[A-Z0-9]{16}\b|\bLTAI[A-Za-z0-9]{12,20}\b'), lambda m: _REDACT_PH),
    (re.compile(r'-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----'), lambda m: _REDACT_PH),
    (re.compile(r'(密码|口令|密钥|令牌)(?:是|为|[:：=])\s*([^\s，。；,;`\)\）"\'】\]]{6,64})'),
     lambda m: m.group(1) + '为' + _REDACT_PH if len(m.group(2)) >= 6 and not m.group(2).startswith('<') else m.group(0)),
]


def redact_enabled():
    return os.environ.get('MEMROUTE_HINDSIGHT_REDACT', '1') != '0'


def sanitize(text):
    if not text or not redact_enabled():
        return text
    out = text
    for pat, repl in _SECRET_PATTERNS:
        try:
            out = pat.sub(repl, out)
        except Exception:
            pass
    return out


def log(msg):
    try:
        sys.stderr.write('[memroute-bridge] %s\n' % msg)
        sys.stderr.flush()
    except Exception:
        pass


def _base_url():
    return (os.environ.get('MEMROUTE_HINDSIGHT_URL') or '').rstrip('/')


def api_post(endpoint, data, timeout=SYNC_TIMEOUT):
    base = _base_url()
    if not base:
        return {'error': 'MEMROUTE_HINDSIGHT_URL is not set'}
    headers = {'Content-Type': 'application/json'}
    token = os.environ.get('MEMROUTE_HINDSIGHT_TOKEN')
    if token:
        headers['Authorization'] = 'Bearer ' + token
    req = urllib.request.Request(base + '/' + endpoint, data=json.dumps(data).encode('utf-8'), headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        return {'error': 'HTTP %s: %s' % (e.code, e.read().decode('utf-8', 'ignore')[:300])}
    except Exception as e:
        return {'error': str(e)}


def api_get(endpoint, timeout=SYNC_TIMEOUT):
    base = _base_url()
    if not base:
        return {'error': 'MEMROUTE_HINDSIGHT_URL is not set'}
    headers = {}
    token = os.environ.get('MEMROUTE_HINDSIGHT_TOKEN')
    if token:
        headers['Authorization'] = 'Bearer ' + token
    req = urllib.request.Request(base + '/' + endpoint, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode('utf-8'))
    except Exception as e:
        return {'error': str(e)}


def _routing_path():
    rp = os.environ.get('MEMROUTE_ROUTING_FILE')
    if rp and os.path.isfile(rp):
        return rp
    root = os.environ.get('MEMROUTE_ROOT')
    if not root:
        try:
            from .config import load_user_config
            root = load_user_config().get('default_root')
        except Exception:
            root = None
    if root:
        cand = os.path.join(root, 'docs', 'memory', 'ROUTING.md')
        if os.path.isfile(cand):
            return cand
    return None


_proj_cache = {'key': None, 'aliases': []}


def _load_project_aliases():
    path = _routing_path()
    if not path:
        return []
    mtime = os.path.getmtime(path)
    if _proj_cache['key'] == (path, mtime):
        return _proj_cache['aliases']
    aliases = []
    try:
        with open(path, encoding='utf-8-sig') as f:
            for line in f:
                line = line.strip()
                if not line.startswith('|') or line.startswith('|---'):
                    continue
                cells = [c.strip() for c in line.strip('|').split('|')]
                if len(cells) < 3 or cells[0] in ('项目', 'Project'):
                    continue
                name = cells[0]
                names = {name.lower()}
                for tok in re.split(r'[;,\s]+', cells[1]):
                    if tok and tok != '-' and re.search(r'[A-Za-z]', tok):
                        names.add(tok.lower())
                for tok in cells[2].split(','):
                    tok = tok.strip().lower()
                    if len(tok) >= 3 and re.search(r'[A-Za-z]', tok) and tok not in GENERIC_PROJ_PARTS:
                        names.add(tok)
                for part in re.split(r'[-_.]', name.lower()):
                    if len(part) >= 3 and part not in GENERIC_PROJ_PARTS:
                        names.add(part)
                aliases.append((name, sorted(names, key=len, reverse=True)))
    except Exception:
        pass
    _proj_cache['key'] = (path, mtime)
    _proj_cache['aliases'] = aliases
    return aliases


def detect_projects_in_query(q):
    ql = (q or '').lower()
    if not ql:
        return []
    matched = []
    for name, aliases in _load_project_aliases():
        for a in aliases:
            if re.search(r'(?<![a-z0-9])' + re.escape(a) + r'(?![a-z0-9])', ql):
                matched.append(name)
                break
    return matched


def format_recall(parsed, projs, fetch_limit=RECALL_FETCH):
    """Pure post-processing of recall candidates. Exposed separately for unit tests."""
    typed_pool = [p for p in parsed if p['text'] and p['type'] not in RECALL_SKIP_TYPES]

    def _dedupe(pool, limit):
        kept, seen = [], set()
        for p in pool:
            key = ''.join(p['text'].split())[:100]
            if not key or key in seen:
                continue
            seen.add(key)
            kept.append(p)
            if len(kept) >= limit:
                break
        return kept

    def _fmt(p):
        tag = '%s|%s' % (p['type'], p['date']) if p.get('date') else p['type']
        return '- [%s] %s' % (tag, p['text'])

    def _norm_proj(s):
        return re.sub(r'[\s_\-\.]+', '', (s or '').lower())

    lines = []
    if projs:
        part_res_list = []
        for pr in projs:
            np_pr = _norm_proj(pr)
            parts = [pt for pt in re.split(r'[-_\s\.]+', pr.lower()) if len(pt) >= 3 and pt not in GENERIC_PROJ_PARTS]
            part_res_list.append((np_pr, [re.compile(r'(?<![a-z0-9])' + re.escape(pt) + r'(?![a-z0-9])') for pt in parts]))

        def _is_proj_hit(p):
            t, nt, tl = p['text'], _norm_proj(p['text']), p['text'].lower()
            tag_m = re.match(r'^\s*【([^】]+)】', t)
            ntag = _norm_proj(tag_m.group(1)) if tag_m else ''
            for np_pr, part_res in part_res_list:
                if tag_m and ntag and (ntag == np_pr or (len(ntag) >= 3 and ntag in np_pr) or (len(np_pr) >= 3 and np_pr in ntag)):
                    return True
                if np_pr and np_pr in nt:
                    return True
                if any(r.search(tl) for r in part_res):
                    return True
            return False

        proj_raw = sorted([p for p in typed_pool if _is_proj_hit(p)], key=lambda x: x['score'], reverse=True)
        proj_max = max((p['score'] for p in proj_raw), default=0.0)
        proj_min = max(0.02, min(0.08, proj_max * 0.05))
        proj_pool = [p for p in proj_raw if p['score'] >= proj_min] or proj_raw
        proj_hits = _dedupe(proj_pool, RECALL_LIMIT)
        lines = [_fmt(p) for p in proj_hits]

        if len(proj_hits) < RECALL_PROJECT_MIN_MATCH:
            other_raw = [p for p in typed_pool if not _is_proj_hit(p)]
            other_max = max((p['score'] for p in other_raw), default=0.0)
            other_min = max(0.12, min(0.3, other_max * 0.3))
            other_pool = [p for p in sorted(other_raw, key=lambda x: x['score'], reverse=True) if p['score'] >= other_min]
            other_hits = _dedupe(other_pool, RECALL_OTHER_MAX)
            if other_hits:
                lines.append('\n（以下为其他项目的参考记忆：本项目命中 %d 条，仅作参考，禁止直接套用其中的端口/路径/凭据）' % len(proj_hits))
                lines.extend(_fmt(p) for p in other_hits)
    else:
        max_score = max((p['score'] for p in typed_pool), default=0.0)
        adaptive_min = max(0.12, min(0.3, max_score * 0.3))
        clean_pool = [p for p in typed_pool if p['score'] >= adaptive_min] or typed_pool
        lines = [_fmt(p) for p in _dedupe(sorted(clean_pool, key=lambda x: x['score'], reverse=True), RECALL_LIMIT)]
    return lines


def recall_text(query, project=''):
    t0 = time.time()
    res = api_post('memories/recall', {
        'query': query, 'limit': RECALL_FETCH, 'types': RECALL_TYPES, 'budget': 'low',
    })
    cost = time.time() - t0
    if res.get('error'):
        return 'Memory recall unavailable: %s' % res['error']
    parsed = []
    for item in res.get('results', []):
        if isinstance(item.get('fact'), dict):
            text_val = item['fact'].get('content', '')
            type_val = item.get('fact_type', 'fact')
        else:
            text_val = item.get('text', '')
            type_val = item.get('type', 'fact')
        try:
            score = float((item.get('scores') or {}).get('final') or 0)
        except (TypeError, ValueError):
            score = 0.0
        mentioned = item.get('mentioned_at') or item.get('occurred_start') or ''
        date_str = mentioned[:10] if re.match(r'^\d{4}-\d{2}-\d{2}', mentioned or '') else ''
        parsed.append({'text': (text_val or '').strip(), 'type': type_val, 'score': score, 'date': date_str})
    typed_pool = [p for p in parsed if p['text'] and p['type'] not in RECALL_SKIP_TYPES]

    proj = (project or '').strip()
    projs = [proj] if proj and proj.lower() not in GENERIC_PROJECT_TOKENS else detect_projects_in_query(query)
    lines = format_recall(parsed, projs)
    log('recall %.2fs raw=%d typed=%d kept=%d projs=%s' % (cost, len(res.get('results', [])), len(typed_pool), len(lines), ','.join(projs) or '-'))
    if lines:
        lines.append('\n注意：以上为历史记忆，端口/目录/凭据/分支等易变口径请优先核对本地 docs/memory/projects/<项目>/MEMORY.md 的「当前口径」与实际环境。')
        return '\n'.join(lines)
    return 'No relevant memories found in memory bank.'


def _norm(s):
    return ''.join((s or '').split())


def _is_duplicate(content):
    key = _norm(content)[:80]
    if len(key) < 20:
        return False
    res = api_post('memories/recall', {'query': content, 'limit': 10, 'types': RECALL_TYPES})
    if res.get('error'):
        return False
    for item in res.get('results', []):
        t = _norm(item.get('text') or '')
        if t and (t[:80] == key or key in t or t[:80] in key):
            return True
    return False


_retain_queue = queue.Queue()


def _retain_worker():
    while True:
        item = _retain_queue.get()
        if item is None:
            return
        content, proj = item
        try:
            content = sanitize(content)
            try:
                if _is_duplicate(content):
                    log('retain skipped: duplicate')
                    continue
            except Exception:
                pass
            if proj and proj.lower() not in GENERIC_PROJECT_TOKENS and not content.startswith('【'):
                content = '【%s】%s' % (proj, content)
            for attempt in range(1, RETAIN_RETRIES + 1):
                res = api_post('memories', {'items': [{'content': content}]}, timeout=RETAIN_TIMEOUT)
                if res.get('success') or res.get('results'):
                    log('retain OK (attempt %d)' % attempt)
                    break
                log('retain failed (attempt %d): %s' % (attempt, str(res.get('error', 'unknown'))[:200]))
                time.sleep(3)
        except Exception as e:
            log('retain worker error: %r' % (e,))


threading.Thread(target=_retain_worker, daemon=True, name='memroute-retain').start()

TOOLS = [
    {
        'name': 'hindsight_recall',
        'description': 'Recall past engineering decisions, pitfalls and conventions from the semantic memory bank (optional cross-project assist; local Markdown MEMORY.md is authoritative).',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'query': {'type': 'string', 'description': 'Natural language question or search query.'},
                'project': {'type': 'string', 'description': 'Optional project name to hard-filter results. Auto-detected from query or ROUTING.md when omitted.'},
            },
            'required': ['query'],
        },
    },
    {
        'name': 'hindsight_retain',
        'description': 'Retain an important technical decision, pitfall or convention into the semantic memory bank (async background write).',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'content': {'type': 'string', 'description': 'Concise factual statement to remember.'},
                'project': {'type': 'string', 'description': 'Optional project tag prefix.'},
            },
            'required': ['content'],
        },
    },
    {
        'name': 'hindsight_reflect',
        'description': 'Synthesize multiple related memories via server-side LLM reflection (slow, low-frequency).',
        'inputSchema': {'type': 'object', 'properties': {'query': {'type': 'string'}}, 'required': ['query']},
    },
    {
        'name': 'hindsight_stats',
        'description': 'Health statistics of the configured semantic memory bank.',
        'inputSchema': {'type': 'object', 'properties': {}},
    },
]


def _text_result(text):
    return {'content': [{'type': 'text', 'text': text}]}


def handle_request(req):
    method, req_id = req.get('method'), req.get('id')
    if method == 'initialize':
        return {'jsonrpc': '2.0', 'id': req_id, 'result': {
            'protocolVersion': '2024-11-05', 'capabilities': {'tools': {}},
            'serverInfo': {'name': 'memroute-hindsight-bridge', 'version': '0.1.0'},
        }}
    if method == 'notifications/initialized':
        return None
    if method == 'ping':
        return {'jsonrpc': '2.0', 'id': req_id, 'result': {}}
    if method == 'tools/list':
        return {'jsonrpc': '2.0', 'id': req_id, 'result': {'tools': TOOLS}}
    if method == 'tools/call':
        params = req.get('params', {})
        name, args = params.get('name'), params.get('arguments') or {}
        if name == 'hindsight_recall':
            return {'jsonrpc': '2.0', 'id': req_id, 'result': _text_result(recall_text(args.get('query', ''), args.get('project', '')))}
        if name == 'hindsight_retain':
            content = args.get('content', '')
            if not content:
                msg = 'Failed to retain: content cannot be empty'
            elif not _base_url():
                msg = 'Memory retained locally only (set MEMROUTE_HINDSIGHT_URL to enable semantic bank).'
            else:
                _retain_queue.put((content, (args.get('project') or '').strip()))
                msg = 'Memory queued for retention (async).'
            return {'jsonrpc': '2.0', 'id': req_id, 'result': _text_result(msg)}
        if name == 'hindsight_reflect':
            res = api_post('reflect', {'query': args.get('query', '')}, timeout=REFLECT_TIMEOUT)
            text = res.get('text', '') or ('Reflect failed: %s' % res.get('error', 'no text returned'))
            return {'jsonrpc': '2.0', 'id': req_id, 'result': _text_result(text)}
        if name == 'hindsight_stats':
            res = api_get('stats')
            if res.get('error'):
                text = 'Failed to fetch stats: %s' % res['error']
            else:
                types = res.get('nodes_by_fact_type', {})
                text = 'bank: %s\nnodes: %s (world=%s, observation=%s, experience=%s)\nlast_consolidated_at: %s' % (
                    res.get('bank_id'), res.get('total_nodes'), types.get('world', 0), types.get('observation', 0), types.get('experience', 0), res.get('last_consolidated_at'))
            return {'jsonrpc': '2.0', 'id': req_id, 'result': _text_result(text)}
        return {'jsonrpc': '2.0', 'id': req_id, 'error': {'code': -32601, 'message': 'Tool %s not found' % name}}
    return {'jsonrpc': '2.0', 'id': req_id, 'error': {'code': -32601, 'message': 'Unhandled method: %s' % method}}


def main():
    while True:
        line = sys.stdin.readline()
        if not line:
            break
        line = line.strip()
        if not line:
            continue
        try:
            resp = handle_request(json.loads(line))
            if resp is not None:
                sys.stdout.write(json.dumps(resp, ensure_ascii=False) + '\n')
                sys.stdout.flush()
        except Exception as e:
            log('handle line error: %r' % (e,))
