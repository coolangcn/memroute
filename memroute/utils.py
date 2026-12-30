# -*- coding: utf-8 -*-
"""IO, state and hook payload helpers (stdlib only)."""
import datetime
import json
import os
import re
import sys


def log(ctx, msg):
    try:
        line = '[%s] %s\n' % (datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'), msg)
        os.makedirs(ctx.state_root, exist_ok=True)
        with open(os.path.join(ctx.state_root, 'hook.log'), 'a', encoding='utf-8', newline='') as f:
            f.write(line)
    except Exception:
        pass


def read_text(path):
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, 'rb') as f:
            data = f.read()
        for enc in ('utf-8-sig', 'utf-16'):
            try:
                return data.decode(enc)
            except Exception:
                continue
        return data.decode('utf-8', 'replace')
    except Exception:
        return None


def write_text(path, text):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, 'w', encoding='utf-8', newline='\n') as f:
        f.write(text)


def add_text(path, text):
    old = read_text(path)
    if not old:
        write_text(path, text + '\n')
    else:
        write_text(path, old.rstrip() + '\n' + text + '\n')


def read_hook_input(stream=None):
    stream = stream or sys.stdin.buffer
    try:
        data = stream.read()
    except Exception:
        return {}, ''
    if not data:
        return {}, ''
    nul_ratio = data.count(0) / max(1, len(data))
    encs = ['utf-16', 'utf-8', 'mbcs'] if nul_ratio * 4 > 1 else ['utf-8-sig', 'utf-16', 'mbcs']
    for enc in encs:
        try:
            text = data.decode(enc).replace('\x00', '').lstrip('﻿ \t\r\n')
        except Exception:
            continue
        if not text or text[0] not in '{[':
            continue
        try:
            obj = json.loads(text)
            if isinstance(obj, dict):
                return obj, text
        except Exception:
            continue
    return {}, ''


def get_field(obj, names):
    if not isinstance(obj, dict):
        return None
    for n in names:
        v = obj.get(n)
        if v is not None and str(v).strip():
            return str(v)
    return None


def get_prompt_text(obj):
    names = ['prompt', 'user_prompt', 'userPrompt', 'message', 'content', 'text', 'query', 'input']
    d = get_field(obj, names)
    if d:
        return d
    if isinstance(obj, dict):
        for v in obj.values():
            if isinstance(v, dict):
                n = get_field(v, names)
                if n:
                    return n
    return None


def get_session_key(obj):
    sid = get_field(obj, ['session_id', 'sessionId', 'conversation_id', 'conversationId', 'thread_id']) or 'default'
    return re.sub(r'[^\w\-]', '_', sid)[:80]


def get_transcript_path(obj):
    return get_field(obj, ['transcript_path', 'transcriptPath', 'transcript', 'session_file'])


def state_path(ctx, session):
    return os.path.join(ctx.state_root, session + '.json')


def read_state(ctx, session):
    t = read_text(state_path(ctx, session))
    if t:
        try:
            obj = json.loads(t)
            if isinstance(obj, dict):
                obj.setdefault('injected', [])
                return obj
        except Exception:
            pass
    return {'session': session, 'injected': [], 'startedAt': datetime.datetime.now().isoformat(timespec='seconds')}


def write_state(ctx, session, st):
    ctx.init_dirs()
    write_text(state_path(ctx, session), json.dumps(st, ensure_ascii=False, indent=2))


def emit(event_name, context, system_message=''):
    payload = {'continue': True, 'suppressOutput': True}
    if context and context.strip():
        payload['hookSpecificOutput'] = {
            'hookEventName': event_name,
            'additionalContext': context,
        }
    if system_message and system_message.strip():
        payload['systemMessage'] = system_message
    sys.stdout.buffer.write(json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))
    sys.stdout.buffer.flush()
