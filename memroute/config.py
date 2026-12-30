# -*- coding: utf-8 -*-
"""Workspace discovery and configuration (.memroute.json)."""
import json
import os

DEFAULT_GENERIC_TRIGGERS = [
    '后端', '服务', '前端', '页面', '小程序', '扫码', '部署', '发布', '接口', '脚本',
    '菜单', '路由', '端口', '统计', '定时任务', '报错', '权限', '登录', '容器',
    'backend', 'frontend', 'service', 'deploy', 'api', 'port', 'bug', 'login',
]

DEFAULT_SKIP_DIRS = [
    'docs', 'tools', 'node_modules', 'vendor', 'build', 'dist', 'target',
    '.git', '.svn', '.idea', '.vscode', '__pycache__', 'generated-images',
]

MEM_PROJECT_MARKERS = (
    'pom.xml', 'build.gradle', 'package.json', 'requirements.txt',
    'pyproject.toml', 'go.mod', 'Cargo.toml', 'docker-compose.yml', 'project.config.json',
)

DEFAULTS = {
    'memory_dir': 'docs/memory',
    'project_max_chars': 6000,
    'global_max_chars': 4800,
    'session_max_chars': 5600,
    'handover_max_chars': 600,
    'follow_max_chars': 2200,
    'follow_max_rounds': 4,
    'stale_log_threshold': 5,
    'generic_triggers': DEFAULT_GENERIC_TRIGGERS,
    'skip_dirs': DEFAULT_SKIP_DIRS,
    'auto_register_new_projects': True,
    'async_timeout_ms': 30000,
}

USER_CONFIG_DIR = os.path.join(os.path.expanduser('~'), '.memroute')
USER_CONFIG_FILE = os.path.join(USER_CONFIG_DIR, 'config.json')


class MemCtx:
    def __init__(self, repo_root, cfg=None):
        self.repo_root = os.path.abspath(repo_root)
        self.cfg = dict(DEFAULTS)
        if cfg:
            self.cfg.update(cfg)
        mem_dir = self.cfg.get('memory_dir') or 'docs/memory'
        self.mem_root = mem_dir if os.path.isabs(mem_dir) else os.path.join(self.repo_root, mem_dir)
        self.projects_root = os.path.join(self.mem_root, 'projects')
        self.sessions_root = os.path.join(self.mem_root, 'sessions')
        self.state_root = os.path.join(self.mem_root, '.state')
        self.routing_file = os.path.join(self.mem_root, 'ROUTING.md')
        self.mem_rel = os.path.relpath(self.mem_root, self.repo_root).replace('\\', '/')

    def init_dirs(self):
        for p in (self.mem_root, self.projects_root, self.sessions_root, self.state_root):
            os.makedirs(p, exist_ok=True)


def load_cfg(repo_root):
    cfg = dict(DEFAULTS)
    p = os.path.join(repo_root, '.memroute.json')
    if os.path.isfile(p):
        try:
            with open(p, encoding='utf-8-sig') as f:
                data = json.load(f)
            if isinstance(data, dict):
                cfg.update(data)
        except Exception:
            pass
    return cfg


def make_ctx(repo_root):
    return MemCtx(repo_root, load_cfg(repo_root))


def load_user_config():
    try:
        with open(USER_CONFIG_FILE, encoding='utf-8-sig') as f:
            obj = json.load(f)
            return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def save_user_config(updates):
    data = load_user_config()
    data.update(updates)
    os.makedirs(USER_CONFIG_DIR, exist_ok=True)
    with open(USER_CONFIG_FILE, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    return data


def _has_marker(d, memory_dir='docs/memory'):
    return os.path.isfile(os.path.join(d, '.memroute.json')) or os.path.isfile(
        os.path.join(d, memory_dir, 'ROUTING.md')
    )


def find_context(start_dir=None, fallback_root=None, explicit_root=None):
    """Locate the workspace memory root.

    Isolation rule: when `start_dir` exists on disk but does not belong to an initialized
    memory workspace, return None (never leak memories from another workspace).
    """
    if explicit_root:
        if _has_marker(explicit_root):
            return make_ctx(explicit_root)
        return None
    uc = load_user_config()
    fb = fallback_root or os.environ.get('MEMROUTE_ROOT') or uc.get('default_root')
    if start_dir and os.path.isdir(start_dir):
        d = os.path.realpath(start_dir)
        while True:
            if _has_marker(d):
                return make_ctx(d)
            parent = os.path.dirname(d)
            if not parent or parent == d:
                break
            d = parent
        return None
    if fb and _has_marker(fb):
        return make_ctx(fb)
    return None
