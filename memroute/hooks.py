# -*- coding: utf-8 -*-
"""Hook event handlers: SessionStart, UserPromptSubmit, Stop, PreCompact."""
import datetime
import hashlib
import json
import os
import re
import shutil

from .routing import parse_routing, select_project, sync_routing
from .selector import build_memory_block, select_memory_lines, split_memory_items
from .utils import (
    add_text, emit, get_field, get_prompt_text, get_session_key, get_transcript_path,
    log, read_state, read_text, write_state, write_text,
)

CODE_EXT = re.compile(
    r'\.(?:java|xml|js|jsx|mjs|cjs|ts|tsx|vue|json|md|sql|yml|yaml|properties|toml|ini|env'
    r'|ps1|py|wxml|wxss|cs|go|rs|rb|php|kt|swift|c|cc|cpp|h|hpp|sh|html|css|scss)$',
    re.I,
)


def _cut_lines(text, limit):
    if len(text) <= limit:
        return text
    cut = text[:limit]
    nl = cut.rfind('\n')
    if nl > int(limit * 0.7):
        cut = cut[:nl]
    return cut.rstrip() + '\n...(已按预算截断，完整见记忆目录文件)'


def handle_session_start(ctx, hook, raw=''):
    cfg = ctx.cfg
    session = get_session_key(hook)
    cwd = get_field(hook, ['cwd', 'workspace', 'workspaceFolder', 'project_dir'])
    ctx.init_dirs()
    state = read_state(ctx, session)
    state['startedAt'] = datetime.datetime.now().isoformat(timespec='seconds')
    if cwd:
        state['cwd'] = cwd
    write_state(ctx, session, state)

    sync_note = ''
    if cfg.get('auto_register_new_projects'):
        try:
            added, _ = sync_routing(ctx)
            if added:
                for name in added:
                    pd = os.path.join(ctx.projects_root, name)
                    from .templates_data import HANDOVER_TEMPLATE, MEMORY_TEMPLATE
                    from .utils import write_text as _wt
                    if not os.path.exists(os.path.join(pd, 'MEMORY.md')):
                        _wt(os.path.join(pd, 'MEMORY.md'), MEMORY_TEMPLATE.format(project=name, local_dir=name))
                    if not os.path.exists(os.path.join(pd, 'HANDOVER.md')):
                        _wt(os.path.join(pd, 'HANDOVER.md'), HANDOVER_TEMPLATE.format(project=name))
                sync_note = '；新登记项目：' + '、'.join(added)
                log(ctx, '路由表自动同步：' + '、'.join(added))
        except Exception as e:
            log(ctx, 'routing sync failed: %r' % (e,))

    parts = []
    global_raw = read_text(os.path.join(ctx.mem_root, 'GLOBAL.md'))
    if global_raw and global_raw.strip():
        g_items = split_memory_items(global_raw)
        g_budget = cfg['global_max_chars']
        g_lines, _ = select_memory_lines(g_items, budget=g_budget)
        if g_lines:
            g_txt = '\n'.join(g_lines)
            if len(g_lines) < len(g_items):
                g_txt += '\n\n...(已按优先级精选 %d/%d 条全局记忆，其余见 %s/GLOBAL.md)' % (len(g_lines), len(g_items), ctx.mem_rel)
            parts.append(g_txt)
        else:
            parts.append(_cut_lines(global_raw.strip(), g_budget))

    entries = parse_routing(ctx.routing_file)
    if entries:
        names = ' / '.join(e['Name'] for e in entries)
        parts.append(
            '## 本工作区项目清单\n\n%s\n\n记忆按项目隔离。若本轮对话与上述项目均无关联，说明未命中 —— 先确认要做哪个项目，不要跨项目套用结论。' % names
        )

    threshold = cfg.get('stale_log_threshold') or 0
    pending = []
    if threshold > 0:
        for e in entries:
            t = read_text(os.path.join(ctx.projects_root, e['Name'], 'LOG.md'))
            if not t:
                continue
            n = sum(1 for line in re.split(r'\r?\n', t) if re.match(r'^\s*-\s', line))
            if n >= threshold:
                pending.append('%s(%d 条)' % (e['Name'], n))
    if pending:
        parts.append(
            '## 待归纳\n\n以下项目的会话流水已积压较多：%s\n\n请先完成用户当前的问题，然后在回答末尾询问是否需要归纳这些流水。' % '、'.join(pending)
        )
    if not parts:
        return None
    context = _cut_lines('\n\n'.join(parts), cfg['session_max_chars'])
    summary = ('全局记忆 + %d 个项目路由' % len(entries)) if entries else '全局记忆'
    emit('SessionStart', context, '记忆库已就绪：%s（%d 字符）%s' % (summary, len(context), sync_note))
    log(ctx, 'SessionStart 注入 %d 字符 (session=%s)' % (len(context), session))
    return context


def handle_user_prompt(ctx, hook, raw=''):
    cfg = ctx.cfg
    session = get_session_key(hook)
    prompt_text = get_prompt_text(hook)
    cwd = get_field(hook, ['cwd', 'workspace', 'workspaceFolder', 'project_dir'])
    if not prompt_text or not prompt_text.strip():
        return None
    ctx.init_dirs()
    entries = parse_routing(ctx.routing_file)
    if not entries:
        return None
    hits = select_project(prompt_text, entries, cwd_hint=cwd, repo_root=ctx.repo_root, generic_triggers=cfg['generic_triggers'])
    if not hits:
        return None

    state = read_state(ctx, session)
    already = [x for x in (state.get('injected') or []) if x]
    shown = state.get('shown') or {}
    phashes = [x for x in (state.get('promptHashes') or []) if x]
    ph = hashlib.sha1(prompt_text.encode('utf-8')).hexdigest()[:12]
    is_repeat_prompt = ph in phashes

    prompts = [x for x in (state.get('prompts') or []) if x]
    p = prompt_text.strip()[:200]
    if p and p not in prompts:
        prompts.append(p)
    state['prompts'] = prompts[-10:]
    if not is_repeat_prompt:
        state['promptHashes'] = (phashes + [ph])[-40:]

    new_hits = [h for h in hits if h['Name'] not in already]
    follow_hits = [] if is_repeat_prompt else [h for h in hits if h['Name'] in already]

    blocks, follow_blocks, shown_names = [], [], []
    for h in new_hits:
        b, hashes = build_memory_block(ctx, h['Name'], query_text=prompt_text)
        if b:
            blocks.append(b)
            shown[h['Name']] = list(dict.fromkeys((shown.get(h['Name']) or []) + hashes))
        else:
            loc_bits = ['记忆目录: %s/projects/%s/' % (ctx.mem_rel, h['Name'])]
            loc_bits.append('本地目录: %s' % (h.get('LocalDir') if h.get('LocalDir') and h['LocalDir'] != '-' else '(未登记，见 ROUTING.md)'))
            blocks.append('#### %s（尚无记忆条目，仅目录定位）\n%s' % (h['Name'], '\n'.join(loc_bits)))
        if h['Name'] not in already:
            already.append(h['Name'])

    rounds = state.get('followRounds') or 0
    max_rounds = cfg.get('follow_max_rounds', 4)
    for h in follow_hits:
        if rounds >= max_rounds:
            break
        prev_hashes = shown.get(h['Name']) or []
        fb, hashes = build_memory_block(
            ctx, h['Name'], max_chars=cfg.get('follow_max_chars', 2200),
            query_text=prompt_text, exclude_hashes=prev_hashes, only_relevant=True,
        )
        if fb:
            follow_blocks.append(fb)
            shown[h['Name']] = list(dict.fromkeys(prev_hashes + hashes))
            shown_names.append(h['Name'])
            rounds += 1
    state['followRounds'] = rounds
    state['injected'] = already
    state['shown'] = shown
    write_state(ctx, session, state)

    if not blocks and not follow_blocks:
        return None
    header_names = '、'.join(h['Name'] for h in new_hits) if new_hits else '、'.join(shown_names)
    context = '本次会话已命中项目：%s\n\n%s' % (header_names, '\n\n'.join(blocks + follow_blocks))
    emit('UserPromptSubmit', context, '已加载项目记忆：%s（%d 字符）' % (header_names, len(context)))
    log(ctx, '注入项目记忆：%s (new=%d, follow=%d, %d 字符)' % (header_names, len(new_hits), len(follow_blocks), len(context)))
    return context


def extract_changed_files(lines, repo_root=None, limit=40):
    seen = {}
    root_norm = os.path.normcase(os.path.normpath(repo_root)) if repo_root else None
    all_paths = []
    for line in lines:
        if not line.strip():
            continue
        norm = line.replace('\\\\', '\\')
        candidates = re.findall(r'[A-Za-z]:[\\\/][^"\'<>|?*,\r\n\t}]+', norm)
        candidates += re.findall(r'(?<![A-Za-z0-9:])/(?:[\w.\-]+/){1,}[\w.\-]+', norm)
        for p in candidates:
            p = os.path.normpath(p.rstrip('. ,;')).replace('/', os.sep)
            if not CODE_EXT.search(p):
                continue
            all_paths.append(p)
            if root_norm:
                p_norm = os.path.normcase(p)
                try:
                    common = os.path.commonpath([p_norm, root_norm])
                except ValueError:
                    continue
                if common == root_norm:
                    rel = os.path.relpath(p, repo_root)
                    seen[rel] = True
            if len(seen) >= limit:
                return list(seen.keys())[:limit]
    if seen:
        return list(seen.keys())[:limit]
    # No paths matched inside repo_root: keep bare relative paths mentioned in transcript
    for line in lines:
        for m in re.finditer(r'(?:^|[\s"\'`(])((?:[\w\-]+/)+[\w\-]+\.(?:py|js|ts|tsx|vue|java|go|md|sql|yml|yaml|json))(?=[\s"\'`)]|$)', line):
            seen[m.group(1)] = True
            if len(seen) >= limit:
                return list(seen.keys())[:limit]
    return list(seen.keys())


def extract_user_msgs(lines):
    msgs = []
    for l in lines:
        if not l.strip() or not re.search(r'"(?:role|type|sender)"\s*:\s*"(?:user|human)"', l):
            continue
        try:
            obj = json.loads(l)
            content = obj.get('message', obj).get('content') if isinstance(obj.get('message', obj), dict) else None
            if isinstance(content, str) and len(content.strip()) >= 2:
                t = re.sub(r'\s+', ' ', content.strip())[:200]
                if not t.startswith('<') and t not in msgs:
                    msgs.append(t)
                continue
            if isinstance(content, list):
                texts = [c.get('text', '') for c in content if isinstance(c, dict) and c.get('type') == 'text']
                t = re.sub(r'\s+', ' ', ' '.join(texts)).strip()[:200]
                if t and not t.startswith('<') and t not in msgs:
                    msgs.append(t)
                    continue
        except Exception:
            pass
        m = re.search(r'"(?:text|content|prompt)"\s*:\s*"((?:[^"\\]|\\.){2,300})"', l)
        if m:
            t = re.sub(r'\s+', ' ', m.group(1).replace('\\n', ' ').replace('\\"', '"')).strip()
            if len(t) >= 2 and t not in msgs and not t.startswith('<command'):
                msgs.append(t)
    return msgs


def handle_stop(ctx, hook, raw=''):
    session = get_session_key(hook)
    transcript = get_transcript_path(hook)
    ctx.init_dirs()

    state = read_state(ctx, session)
    projects = [x for x in (state.get('injected') or []) if x]
    now = datetime.datetime.now()
    stamp = now.strftime('%Y-%m-%d %H:%M')

    changed, user_msgs = [], []
    t_lines = None
    if transcript and os.path.isfile(transcript):
        try:
            with open(transcript, 'r', encoding='utf-8', errors='replace') as f:
                t_lines = f.read().splitlines()
        except Exception:
            t_lines = None
    if t_lines is not None:
        try:
            changed = extract_changed_files(t_lines, repo_root=ctx.repo_root)
        except Exception:
            changed = []

    user_msgs = [x for x in (state.get('prompts') or []) if x]
    if not user_msgs and t_lines is not None:
        user_msgs = extract_user_msgs(t_lines)

    last_user = user_msgs[-1] if user_msgs else None
    trail = [x[:60] + '…' if len(x) > 60 else x for x in user_msgs[:min(max(0, len(user_msgs) - 1), 5)]]
    files_line = ', '.join(changed) if changed else '（未识别到文件改动）'
    ask_line = last_user[:80] if last_user else '（未取到诉求）'

    answer_text = get_field(hook, ['text_content', 'textContent', 'response', 'output'])
    answer_line = ''
    if answer_text and answer_text.strip():
        plain = re.sub(r'\s+', ' ', answer_text).strip()
        summary = plain[:240] + '…' if len(plain) > 240 else plain
        answer_line = ' | 结论: ' + summary
        project_tag = ', '.join(projects) if projects else '（未命中项目）'
        arch_path = os.path.join(ctx.sessions_root, '%s-%s.md' % (now.strftime('%Y-%m-%d'), session))
        write_text(arch_path, '# 会话记录 %s\n\n- session: %s\n- 项目: %s\n- 诉求: %s\n\n---\n\n%s\n' % (stamp, session, project_tag, ask_line, answer_text))

    entry = '- %s | session=%s | 诉求: %s%s%s | 文件: %s' % (stamp, session, ask_line, (' | 脉络: ' + ' → '.join(trail)) if trail else '', answer_line, files_line)
    add_text(os.path.join(ctx.mem_root, 'SESSION_LOG.md'), entry)
    for p in projects:
        pdir = os.path.join(ctx.projects_root, p)
        os.makedirs(pdir, exist_ok=True)
        add_text(os.path.join(pdir, 'LOG.md'), entry)

    for p in projects:
        hand_path = os.path.join(ctx.projects_root, p, 'HANDOVER.md')
        manual = ''
        old = read_text(hand_path)
        if old:
            idx = old.find('<!-- AUTO:BEGIN -->')
            manual = old[:idx].strip() if idx > 0 else old.strip()
        if not manual:
            manual = '（待补充当前任务与下一步）'
        auto = [
            '<!-- AUTO:BEGIN -->', '### 自动段（每次会话结束由 hook 覆盖）', '',
            '- 上次会话: %s（session=%s）' % (stamp, session),
        ]
        if last_user:
            auto.append('- 最后诉求: %s' % last_user)
        if trail:
            auto.append('- 本次脉络: %s' % ' → '.join(trail))
        auto.append('- 改动文件: ' + (', '.join(changed) if changed else '（未识别到）'))
        if transcript:
            auto.append('- 会话记录: %s' % transcript)
        auto.append('<!-- AUTO:END -->')
        write_text(hand_path, '# %s · 会话交接\n\n%s\n\n%s\n' % (p, manual, '\n'.join(auto)))
    log(ctx, 'Stop 已落盘 (session=%s, projects=%s, files=%d)' % (session, ','.join(projects), len(changed)))
    return True


def handle_precompact(ctx, hook, raw=''):
    session = get_session_key(hook)
    transcript = get_transcript_path(hook)
    trigger = get_field(hook, ['trigger', 'reason']) or ''
    ctx.init_dirs()
    if not transcript or not os.path.isfile(transcript):
        return None
    ext = os.path.splitext(transcript)[1] or '.jsonl'
    dest = os.path.join(ctx.sessions_root, '%s-%s%s' % (datetime.datetime.now().strftime('%Y-%m-%d'), session, ext))
    if not os.path.exists(dest):
        try:
            shutil.copy2(transcript, dest)
        except Exception:
            shutil.copyfile(transcript, dest)
    add_text(
        os.path.join(ctx.mem_root, 'SESSION_LOG.md'),
        '- %s | 归档会话记录(%s) -> %s' % (datetime.datetime.now().strftime('%Y-%m-%d %H:%M'), trigger, os.path.basename(dest)),
    )
    log(ctx, '已归档: %s' % dest)
    return dest


HANDLERS = {
    'session-start': handle_session_start,
    'user-prompt': handle_user_prompt,
    'stop': handle_stop,
    'precompact': handle_precompact,
}
