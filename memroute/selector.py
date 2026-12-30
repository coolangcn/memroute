# -*- coding: utf-8 -*-
"""Deterministic memory selection: priority scoring + bucket quotas + hard budgets."""
import hashlib
import os
import re

from .utils import read_text

CAT_BASE = {
    '约束': 100, 'constraint': 100,
    '坑': 95, 'pitfall': 95,
    '安全': 90, 'security': 90,
    '约定': 75, 'convention': 75,
    '配置': 60, '环境与配置': 60, 'config': 60,
    '命令': 35, 'command': 35,
}

DEFAULT_STOPWORDS = {
    '怎么', '如何', '一下', '这个', '那个', '什么', '为什么', '帮我', '看看', '看下',
    '问题', '修改', '改一下', '需要', '可以', '是不是', '有没有', '现在', '目前', '我们', '你们',
    '项目', '代码', '文件', '接口', '功能', '逻辑', '测试', '处理', '进行', '相关', '还是',
    '部署', '发布', '页面', '菜单', '报错', '权限', '端口', '容器', '路由', '统计', '服务', '后端', '前端',
    'the', 'and', 'for', 'with', 'this', 'that', 'from', 'what', 'how', 'why',
}


def is_memory_empty(text):
    return not text or not re.search(r'^\s*-\s*\[', text, flags=re.M)


def split_memory_items(text):
    items = []
    if not text or not text.strip():
        return items
    buf, cat, in_fence = [], '', False
    for raw in re.split(r'\r?\n', text):
        line = raw.rstrip()
        t = line.strip()
        if t.startswith('```'):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        is_boundary = (not t) or t.startswith('#') or t.startswith('>') or t.startswith('<!--') or t.startswith('- ')
        if is_boundary:
            if buf:
                joined = '\n'.join(buf).strip()
                if joined:
                    items.append({'Cat': cat, 'Text': joined})
            buf, cat = [], ''
            m = re.match(r'^-\s+\[([^\]]+)\]', t)
            if m:
                buf.append(t)
                cat = m.group(1).strip()
            elif t.startswith('- '):
                buf.append(t)
            continue
        if buf:
            buf.append(line)
    if buf:
        joined = '\n'.join(buf).strip()
        if joined:
            items.append({'Cat': cat, 'Text': joined})
    return items


def get_item_priority(cat, text, pos, recency=0.0):
    boost = 0
    if re.search(r'当前口径|以此为准|定稿|已上线|已生效|authoritative|final', text, re.I):
        boost = 10
    if re.search(r'不要|禁止|必须|不能|严禁|唯一|一律|只走|never|must|do not|always', text, re.I):
        boost += 5
    base = CAT_BASE.get(cat, CAT_BASE.get(cat.lower(), 40))
    return base * 5 + recency * 2.5 + boost * 6 + pos * 0.001


def get_item_date_stamp(text):
    m = re.search(r'(20\d{2})[-./年]?(\d{2})[-./月]?(\d{2})', text)
    if m:
        try:
            return int(m.group(1) + m.group(2) + m.group(3))
        except Exception:
            pass
    return None


def extract_query_terms(query_text):
    if not query_text:
        return []
    terms = set()
    for m in re.findall(r'[A-Za-z_][A-Za-z0-9_\-\.]{2,}|\b\d{3,5}\b', query_text):
        ml = m.lower()
        if ml not in DEFAULT_STOPWORDS:
            terms.add(ml)
    for seg in re.findall(r'[一-鿿]{2,}', query_text):
        seg_clean = seg
        for sw in sorted(DEFAULT_STOPWORDS, key=len, reverse=True):
            if sw.isascii():
                continue
            seg_clean = seg_clean.replace(sw, ' ')
        for piece in seg_clean.split():
            if len(piece) <= 4:
                if piece not in DEFAULT_STOPWORDS:
                    terms.add(piece)
            else:
                for i in range(len(piece) - 1):
                    bg = piece[i:i + 2]
                    if bg not in DEFAULT_STOPWORDS:
                        terms.add(bg)
    return [t for t in terms if len(t) >= 2]


def query_relevance_bonus(text_lower, terms):
    if not terms:
        return 0.0
    bonus = 0.0
    for t in terms:
        if t in text_lower:
            bonus += 150.0 if re.match(r'^[a-z0-9_\-\.]+$', t) else 90.0
    return min(bonus, 900.0)


def item_hash(text):
    return hashlib.md5(text.encode('utf-8')).hexdigest()[:10]


def _cat_of(c):
    lc = c.lower()
    if c in ('约束', 'constraint') or lc == 'constraint':
        return 'constraint'
    if c in ('坑', 'pitfall') or lc == 'pitfall':
        return 'pitfall'
    if c in ('约定', '安全', 'convention', 'security') or lc in ('convention', 'security'):
        return 'convention'
    if c in ('配置', '环境与配置', 'config') or lc == 'config':
        return 'config'
    return 'other'


BUCKETS = [
    (0.20, lambda g: g == 'constraint'),
    (0.22, lambda g: g == 'pitfall'),
    (0.20, lambda g: g == 'convention'),
    (0.22, lambda g: g == 'config'),
    (0.08, lambda g: g == 'other'),
]


def select_memory_lines(items, budget=4200, query_terms=None, exclude_hashes=None, only_relevant=False):
    items = [it for it in items if it is not None]
    n = len(items)
    if n == 0:
        return [], []

    dated = [(i, get_item_date_stamp(items[i]['Text'])) for i in range(n)]
    valid = sorted([(st, pos) for pos, st in dated if st is not None], key=lambda x: (x[0], x[1]))
    rank_map = {pos: k for k, (_, pos) in enumerate(valid)}
    max_k = max(1, len(valid) - 1)

    indexed = []
    ql = [t.lower() for t in (query_terms or [])]
    for i in range(n):
        it = items[i]
        if it['Cat'] in ('当前口径', 'Current Stance'):
            continue
        if i in rank_map:
            recency = (rank_map[i] * 70.0 / max_k) + (i * 30.0 / max(1, n - 1))
        else:
            recency = max(55.0, i * 100.0 / max(1, n - 1))
        prio = get_item_priority(it['Cat'], it['Text'], i, recency)
        q_bonus = query_relevance_bonus(it['Text'].lower(), ql) if ql else 0.0
        if only_relevant and q_bonus <= 0:
            continue
        prio += q_bonus
        ih = item_hash(it['Text'])
        if exclude_hashes and ih in exclude_hashes:
            continue
        indexed.append({'Pos': i, 'Item': it, 'Prio': prio, 'Hash': ih, 'Group': _cat_of(it['Cat'])})

    picked_pos, used = set(), 0
    if only_relevant:
        for o in sorted(indexed, key=lambda o: -o['Prio']):
            length = len(o['Item']['Text']) + 1
            if used + length <= budget:
                picked_pos.add(o['Pos'])
                used += length
    else:
        for share, pred in BUCKETS:
            cap = int(budget * share)
            b_used = 0
            for o in sorted([o for o in indexed if pred(o['Group'])], key=lambda o: -o['Prio']):
                length = len(o['Item']['Text']) + 1
                if b_used + length <= cap and used + length <= budget:
                    picked_pos.add(o['Pos'])
                    b_used += length
                    used += length
        for o in sorted(indexed, key=lambda o: -o['Prio']):
            if o['Pos'] in picked_pos:
                continue
            length = len(o['Item']['Text']) + 1
            if used + length <= budget:
                picked_pos.add(o['Pos'])
                used += length

    pos_to_hash = {o['Pos']: o['Hash'] for o in indexed}
    ordered_pos = sorted(picked_pos)
    return (
        [items[i]['Text'] for i in ordered_pos],
        [pos_to_hash[i] for i in ordered_pos if i in pos_to_hash],
    )


def get_current_stance_section(text):
    if not text or not text.strip():
        return None
    m = re.search(r'^##[ \t]+[^\r\n]*(?:当前口径|Current Stance)[^\r\n]*\r?\n.*?(?=^##[ \t]|\Z)', text, flags=re.S | re.M | re.I)
    if not m:
        return None
    sec = m.group(0).strip()
    sec = re.sub(r'<!--[\s\S]*?-->', '', sec)
    sec = re.sub(r'\n{3,}', '\n\n', sec).strip()
    if not re.search(r'^[-*]\s+|[^\s>#\-\*]', sec, flags=re.M):
        return None
    return sec[:4000] + '\n...(当前口径段过长已截断)' if len(sec) > 4000 else sec


def get_handover_manual_text(text):
    if not text or not text.strip():
        return ''
    t = re.sub(r'<!--\s*AUTO:BEGIN\s*-->.*?<!--\s*AUTO:END\s*-->', '\n', text, flags=re.S)
    idx = t.find('<!-- AUTO:BEGIN -->')
    if idx >= 0:
        t = t[:idx]
    t = '\n'.join(l for l in re.split(r'\r?\n', t) if not re.search(r'^\s*<!--', l))
    lines = [l for l in re.split(r'\r?\n', t) if not re.search(r'^#\s*.*(?:交接|HANDOVER)\s*$', l, re.I)]
    return '\n'.join(lines).strip()


def build_memory_block(ctx, project, max_chars=None, query_text=None, exclude_hashes=None, only_relevant=False):
    cfg = ctx.cfg
    max_chars = max_chars or cfg['project_max_chars']
    collected_hashes = list(exclude_hashes or [])
    d = os.path.join(ctx.projects_root, project)
    if not os.path.isdir(d):
        return None, collected_hashes
    parts, fixed_chars = [], 0

    # 追问增量模式（only_relevant）：只补充首轮未展示的相关条目，不重复注入 HANDOVER / 当前口径
    hand_changed = False
    if not only_relevant:
        hand_limit = cfg['handover_max_chars']
        hand_manual = get_handover_manual_text(read_text(os.path.join(d, 'HANDOVER.md')))
        if hand_manual and len(hand_manual) > hand_limit:
            orig_h, sb = hand_manual, ''
            for l in hand_manual.split('\n'):
                if not l.strip():
                    continue
                if len(sb) + len(l) + 1 > hand_limit:
                    break
                sb += l + '\n'
            hand_manual = sb.rstrip()
            hand_changed = hand_manual != orig_h
        if hand_manual:
            h_block = '#### %s/HANDOVER.md（人工交接区）\n%s' % (project, hand_manual)
            parts.append(h_block)
            fixed_chars += len(h_block)

    mem_raw = read_text(os.path.join(d, 'MEMORY.md'))
    if not only_relevant:
        stance = get_current_stance_section(mem_raw)
        if stance:
            s_block = stance if stance.startswith('##') else ('## 当前口径（覆盖下文旧条目）\n' + stance)
            parts.append(s_block)
            fixed_chars += len(s_block)

    q_terms = extract_query_terms(query_text) if query_text else None
    if only_relevant and not q_terms:
        return None, collected_hashes
    if not is_memory_empty(mem_raw) and fixed_chars < max_chars - 200:
        items = split_memory_items(mem_raw)
        budget = max(800, max_chars - fixed_chars - 80)
        lines, hashes = select_memory_lines(
            items, budget=budget, query_terms=q_terms,
            exclude_hashes=collected_hashes, only_relevant=only_relevant,
        )
        collected_hashes.extend(hashes)
        if lines:
            tag = '补充精选' if only_relevant else '精选'
            parts.append('#### %s/MEMORY.md（%s %d/%d 条）\n%s' % (project, tag, len(lines), len(items), '\n'.join(lines)))
        if only_relevant and not lines:
            return None, collected_hashes
        omitted = len(items) - len(lines)
        if not only_relevant and (omitted > 0 or hand_changed):
            parts.append('...（已按优先级精选 %d/%d 条；完整历史请按需 Read %s/projects/%s/MEMORY.md）' % (
                len(lines), len(items), ctx.mem_rel, project))
    if only_relevant and not any('MEMORY.md' in p for p in parts):
        return None, collected_hashes
    if not parts:
        return None, collected_hashes
    block = '\n\n'.join(parts)
    if len(block) > max_chars + 1500:
        block = block[:max_chars] + '\n...(已截断，完整内容见 %s/projects/%s/)' % (ctx.mem_rel, project)
    return block, collected_hashes
