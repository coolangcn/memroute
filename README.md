# memroute · 跨 IDE 的项目记忆路由与精准注入系统

> 本地 Markdown 权威层 + Hook 自动项目路由 + 确定性分桶精选 + 可选向量语义辅助层。
> 纯 Python 标准库、零第三方依赖、零常驻后台服务、不烧额外 LLM token。

[![CI](https://github.com/coolangcn/memroute/actions/workflows/ci.yml/badge.svg)](https://github.com/coolangcn/memroute/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-%3E%3D3.9-blue)](https://www.python.org/)
[![License](https://img.shields.io/badge/license-MIT-green)](LICENSE)

English overview: [README.en.md](README.en.md)

---

## 一句话定位

当你在一个总工作区下同时维护十几个独立项目，并且在 **Claude Code、CodeBuddy、Trae** 等不同 IDE 之间来回切换时，`memroute` 保证：**每次开口提问，AI 自动拿到「当前这个项目」最关键、最新口径的约束与踩坑记录——不串项目、不截半句、不靠模型想起来去调搜索工具、不需要常驻服务。**

---

## 为什么做这套设计（真实痛点）

在多项目工作区里用 AI 编程助手，常见方案都有各自的硬伤口：

1. **原生记忆静默截断或越攒越乱**：Claude Code 原生 Auto Memory 的 `MEMORY.md` 存在约 200 行 / 25KB 的加载上限，超出的条目悄悄丢失；手动维护 `CLAUDE.md` 则容易长成几百行大杂烩，每次全量塞入上下文。
2. **跨项目串台**：总工作区 `workspace/` 下并排放着 `order-api`、`shop-web`、`pay-job`。一句“帮我改下登录接口”很容易把兄弟项目的端口、目录、进程名错误套用过来。
3. **MCP 工具依赖模型“自觉”**：官方 memory MCP、Basic Memory、mem0 类方案主要是暴露工具给模型，模型得**主动决定**去 `search_memory`。忙起来它经常不调，或者拉回一堆跨项目混合的低相关条目。
4. **重型自动记忆方案成本高**：以 `claude-mem` 为代表的方案记录工具事件、起本地 worker、用另一个 LLM 做压缩摘要、再入 SQLite/Chroma。功能强，但引入常驻进程、后台模型开销和数据库黑盒。
5. **换 IDE 就失忆**：Claude Code 的记忆存在自己的目录，Trae / CodeBuddy 读不到；规则文件格式也各不相同。

`memroute` 的取舍很明确：**把“注入什么、注入哪个项目的、注入多少字”做成确定性的本地算法，把“哪些事实值得记”留给人和主模型。** 存储层就是普通 Markdown 文件，人和 AI 都能直接改、能用 Git diff 审计。

---

## 架构

```mermaid
flowchart TB
    subgraph IDE[Claude Code / CodeBuddy / Trae]
        S[SessionStart]
        U[UserPromptSubmit]
        T[Stop / PreCompact]
    end

    subgraph Core[memroute 纯 Python 引擎（零第三方依赖）]
        R[ROUTING.md 项目路由<br/>项目名/触发词/cwd 归属/泛词抑制]
        SEL[分桶精选器<br/>HANDOVER 人工区 → 当前口径段 → MEMORY 条目配额精选]
        ST[会话状态 .state<br/>同句去重 / 已展示 hash / 追问增量]
        W[会话落盘<br/>LOG.md + HANDOVER 自动段 + PreCompact 归档]
    end

    subgraph Files[本地 Markdown 权威层 docs/memory/]
        G[GLOBAL.md 全局通用记忆]
        M[projects/项目A/MEMORY.md<br/>projects/项目B/MEMORY.md]
        H[HANDOVER.md 交接]
    end

    subgraph Opt[可选：向量语义辅助层（独立解耦）]
        BR[memroute bridge<br/>MCP stdio 适配器]
        HS[(Hindsight 服务)]
    end

    S --> SEL
    U --> R --> SEL --> ST
    T --> W --> H
    SEL --> G & M & H
    BR --> HS
    IDE -. 模型按需调用 MCP 工具 .-> BR
```

- **权威层是本地 Markdown**：`GLOBAL.md` + `projects/<项目>/MEMORY.md`（含 `## 当前口径` 段）+ `HANDOVER.md`（人工区）。**不依赖向量库在线**，向量服务挂了，核心记忆照常注入。
- **辅助层是向量语义检索**：可选接入 Hindsight，由模型按需调用 `hindsight_recall` 检索非结构化的历史经验，并在输出里标注项目归属与日期。

---

## 和现有开源项目比，有完全一样的吗？

**结论：有很多“部分相似”的优秀项目，但没有发现与这套组合（多项目路由 + 确定性分桶直注 + 跨 IDE 同一份 Markdown + 零常驻服务 + 可选向量辅助层）完全同构的开源成品。**

以下信息基于 2026-12 公开资料整理（各项目演进很快，以官方仓库为准）：

| 方案 | 存储与形态 | 记忆如何进入上下文 | 多项目工作区路由隔离 | 跨 IDE 能力 | 额外运行时 / LLM 成本 |
|---|---|---|---|---|---|
| **Claude Code Auto Memory / CLAUDE.md** | Markdown 文件 | SessionStart 自动读索引 + 模型按需 Read；有行数/字节上限 | 按仓库目录隔离，跨仓库弱 | 主要面向 Claude 系生态 | 原生内置；相关性筛选可能调用侧模型 |
| **claude-mem**（Apache-2.0） | SQLite + 可选 Chroma，JSONL 会话 | Hook 捕获工具事件 → 本地 worker 调 observer LLM 压缩 → 注入最近索引（约 50 条标题） | 有 project 维度，偏单项目工作目录 | 已支持 Claude Code、Codex、Gemini 等十余种宿主 | **需 Bun worker（本地端口服务）+ observer LLM token** |
| **Basic Memory**（AGPL-3.0） | Markdown 文件 + SQLite 索引 + 知识图谱 + 向量 | **MCP 工具为主**（模型主动 search/read/write）；Claude Code 插件提供部分 briefing hook | 支持 project 参数/URI 前缀，工具调用不带 project 时需先指定 | 任何 MCP 客户端均可连接 | 本地 embedding 模型（向量语义开启时）/ MCP 进程 |
| **Mem0 / OpenMemory** | 云端平台或本地 Docker 栈（向量库+API+UI） | MCP 工具 + 部分 hook 触发 | 支持 user/app 维度过滤 | 跨 MCP 客户端 | 云 API 或 Docker 多容器、LLM/embedding key |
| **Cline Memory Bank** | 6 个 Markdown 文件 + 提示词规则 | 提示词要求模型每次开始任务先读全部文件（靠模型自觉） | 单项目目录 | 方法论通用，但无强制 hook 保证 | 每次全量读取文件（随文件增长膨胀） |
| **projectmem / jevmem** | 本地类型化事件文本日志 / 仓库内 Markdown | MCP 工具 + hook（如编辑文件前提示教训 / 提交前 guard 拦截） | 按仓库目录/单文件 | 支持 Claude Code、Cursor、Codex 等（各项目覆盖不一） | projectmem 纯本地；jevmem 规则判断调外部 API |
| **memroute（本项目）** | **纯 Markdown 权威层**（可选向量辅助层） | **Hook 确定性直注**：当前口径全量 + 分类配额精选 + 提问关键词加权 + 追问增量，不依赖模型主动调工具 | **核心设计**：`ROUTING.md` 多项目总目录路由、19+ 泛词抑制、强命中隔离、cwd 倾向、无关工作区零注入 | **Claude Code / CodeBuddy / Trae** 同一引擎、同一 Markdown 源 | **纯标准库、零常驻服务、零额外 LLM/embedding 调用** |

更细节的差异点：

- **对“防截断”的处理**：不是简单按字节砍 `MEMORY.md`，而是**整条入选**（绝不在半句话中间切断），并在预算允许时保证「约束 / 坑 / 约定 / 配置」各桶都有名额。我们实测过纯优先级排序会让 6 条「约束」被 40 条「坑」挤没；改配额后 14 条关键口径直接可见率从 **9/14 提升到 14/14**，半句硬截断从 **6/7 降到 0/7**。
- **对“当前口径”的处理**：很多记忆库只按时间叠加新事实，新旧端口/路径混着召回（例如旧记忆写 8080，新记忆写 8090）。`memroute` 在 `MEMORY.md` 顶部设 `## 当前口径` 段，**每次都完整直注并显式声明“覆盖下文旧条目”**。

---

## 快速开始（3 分钟接入）

要求：Python ≥ 3.9（无需 `pip install` 任何依赖）。

```bash
git clone https://github.com/coolangcn/memroute.git
cd memroute

# 1. 在你的多项目总工作区（或单项目根目录）执行 init
#    --hosts 可选 claude-code,codebuddy,trae（逗号分隔）
python memroute.py init --root /path/to/your-workspace --hosts claude-code,codebuddy,trae
```

`init` 会做什么（全部非破坏）：

1. 创建 `docs/memory/`（`GLOBAL.md`、`ROUTING.md`、`projects/`），并**扫描工作区下带 `.git` 或 `package.json` 等标记的子目录自动登记到 `ROUTING.md`**，生成对应的 `MEMORY.md` / `HANDOVER.md`。
2. 向目标 IDE 的配置文件（`.claude/settings.json`、`.codebuddy/settings.json`、`.trae/hooks.json`）**合并** hooks 配置：
   - 不覆盖你已有的其他 hooks、permissions 等配置；
   - 首次修改前备份为 `*.memroute.bak`；
   - 重复执行幂等，不会重复追加 memroute 条目；
   - Windows 下使用带引号的正斜杠绝对路径与 `-B -S` 参数，兼容 IDE 经 Git Bash 启动 Python 的行为。
3. 在 `AGENTS.md` 写入一段受控标记（`<!-- MEMROUTE:BEGIN -->`）的维护规则，告诉模型**怎么按格式写记忆、何时更新「当前口径」**。
4. 把默认工作区记入用户级 `~/.memroute/config.json`（可用 `--root` 或环境变量 `MEMROUTE_ROOT` 覆盖）。

然后**重启 IDE / 新开会话**即可生效。打开一个项目，随便提一句带项目名（或触发词）的问题，就能看到自动注入的记忆。

也可以以包形式安装使用 CLI：

```bash
pip install -e .
memroute init --root /path/to/workspace --hosts codebuddy
```

### 手动添加一条项目记忆

编辑 `docs/memory/projects/order-api/MEMORY.md`：

```markdown
## 当前口径（覆盖下文旧条目）

- 生产进程名 order-pm，端口 19090，目录 /srv/order/current（2026-12-30 起以此为准）

## 条目

- [约束] 必须走 CI 流水线发布，禁止手工 scp 覆盖生产目录。
- [坑] 旧版表不带 tenant_id，JOIN 时必须显式过滤租户字段，否则全表扫描超时（2026-12-18）。
- [配置] 测试环境入口 http://10.0.0.12:19090，健康检查路径 /api/health。
```

下次提问立刻生效——不需要建索引、不需要重启任何服务。

### 自检与测试

自检在**临时目录和临时 HOME** 中运行，绝不触碰你真实的记忆文件：

```bash
python -B -S memroute.py self-check     # 21 项端到端与规则自检（含 --async 落盘与延迟测量）
python -B -m unittest discover -s tests -v   # 标准单元测试
python memroute.py route "order-api 发布失败" --root /path/to/workspace   # 干跑路由测试
```

---

## 核心机制详解

### 1. 项目路由（`ROUTING.md`）

路由表是一张三列表起步的 Markdown 表格（`项目 | 本地目录 | 触发词 | 记忆目录 | 技术栈`），可直接手工编辑，自动同步只会**追加**新发现的目录、绝不删行；`<!-- IGNORE: dir1, dir2 -->` 可排除不想纳管的目录。

打分规则：

- 项目名命中：`+100 + len(name)`，视为**强命中**；
- 触发词命中：非泛词 `+len(t)`（强命中）；泛词（如「部署」「端口」「报错」「前端」「backend」）只 `+1` 且**不算强命中**；
- cwd 位于某项目的「本地目录」内：该候选额外 `+50`（并支持多别名目录、子目录向上归属）；
- **没有任何强命中时**：只返回 cwd 归属的项目（没有归属则不注入任何项目记忆，防止泛词污染）；
- 用户明确点名多个项目名（如“`order-api` 和 `pay-job` 对接”）：最多返回前 2 个；
- `cwd` 落在工作区之外（如 `C:\Users\xxx`、别的临时目录）：**完全不注入**，实现跨工作区硬隔离。

### 2. 三段式精选注入（预算控制）

项目命中后，注入块按以下顺序组装（默认总预算 6000 字符，可配）：

1. **HANDOVER.md 人工区**（≤600 字，自动剥掉 `AUTO:BEGIN..END` 段与 HTML 注释）——“上次做到哪、下一步干什么”；
2. **MEMORY.md 的 `## 当前口径` 段**——完整注入，作为最高优先级事实（HTML 注释会被清理，空模板不注入）；
3. **MEMORY.md 普通条目分桶精选**：
   - 优先级 = `类别基础分×5 + 近期度×2.5 + 规则词加权（必须/禁止/唯一等） + 本次提问相关性加权`；
   - 分桶配额：**约束 20% / 坑 22% / 约定·安全 20% / 配置 22% / 命令·其他 8%**，剩余预算按高分回填，最终按原文顺序输出；
   - 支持中英文类别名：`约束/constraint`、`坑/pitfall`、`约定/convention`、`配置/config`、`命令/command`、`安全/security`；
   - 类别名后日期（如 `2026-12-18`）参与近期度计算，无日期条目给基线分避免误伤。

### 3. 会话内状态：去重 + 追问增量

- 同一句话在同一项目重复提交（hash 匹配）：不重复注入，省 token；
- 后续追问同一个项目且带了新的具体关键词（标识符、表名、端口号、中文特征词）：触发一次**增量补充精选**（默认 ≤2200 字、每会话最多 4 轮）——只选之前没展示过、且与本次问题相关的条目，**不重复注入 HANDOVER 和当前口径**；
- 追加新事实到 MEMORY.md 后，同一会话下一轮提问也能马上被增量带出来。

### 4. 落盘与异步（`Stop` / `PreCompact`）

- `Stop`：结合本会话 `user-prompt` 记录的诉求（或从 transcript 提取）和改动文件，写全局 `SESSION_LOG.md`、各已注入项目的 `LOG.md`，并**只刷新 `HANDOVER.md` 的 `AUTO` 自动段，绝不动人工区**；若宿主传了 `text_content`（如 Trae），额外归档全文摘要到 `sessions/`。
- CodeBuddy / Claude Code 下 `Stop` 和 `PreCompact` 默认带 `--async`：读完 stdin 后立即输出 `{"async":true}` 让 IDE 解除阻塞，同一进程后台完成文件落盘（已实测落盘完整）；Trae 侧保持同步落盘（约 0.3s）。
- 异常 fail-open：任何内部异常都吞掉并写 `~/.memroute/hook-error.log`，绝不抛非零退出码卡住用户的对话。

---

## 可选：接入 Hindsight 向量语义辅助层

如果你已经把历史经验沉淀在一个 Hindsight 兼容服务里，可以用内置 MCP stdio bridge 把它接给任何支持 MCP 的 IDE：

```bash
export MEMROUTE_HINDSIGHT_URL="http://localhost:8888/v1/default/banks/work"   # 必填
export MEMROUTE_HINDSIGHT_TOKEN="your-token"                                   # 可选（Bearer）
export MEMROUTE_HINDSIGHT_REDACT="1"                                           # 默认 1：入库前脱敏凭据；设 0 关闭
export MEMROUTE_ROOT="/path/to/workspace"                                      # 可选：用于从 ROUTING.md 自动识别 query 中的项目
python memroute.py bridge
```

MCP 客户端配置示例：

```json
{
  "mcpServers": {
    "memroute-hindsight": {
      "command": "python",
      "args": ["-B", "-S", "/abs/path/to/memroute/memroute.py", "bridge"],
      "env": {
        "MEMROUTE_HINDSIGHT_URL": "http://localhost:8888/v1/default/banks/work",
        "MEMROUTE_HINDSIGHT_REDACT": "1"
      }
    }
  }
}
```

这个 bridge 做了这些降噪优化（源于实测踩坑）：

- 请求直接带 `types: ["world", "experience"]` + `budget: "low"`，服务端过滤掉重复转述的 `observation` 类型，不让它占满候选名额；
- **先按项目过滤，再算项目内分数门槛**（`max(0.02, min(0.08, proj_max*0.05))`）。向量服务的跨项目热门条目分可达 1.0+，若用全池 `0.3` 阈值会把本项目 0.05~0.3 分的高价值条目全部误杀；
- 未显式传 `project` 时，解析 `ROUTING.md` 的英文项目名/别名自动识别 query 指向的项目；
- 本项目命中不足 5 条时，才补「其他项目的参考记忆」并显式隔离标注，**最多补 5 条**（不会用其他项目的部署细节填满结果）；
- 每条输出带 `[type|YYYY-MM-DD]` 日期标签，帮助模型辨别新旧矛盾口径；
- `retain` 后台线程队列异步写入 + 写前查重（查重失败 fail-open 照写）+ 默认凭据正则脱敏。

---

## 我们的优势（论述）

1. **「确定送达」优于「模型自觉检索」**：模型在专注改代码时常常忘记调 `memory_search`，导致记忆库形同虚设。`memroute` 把核心约束、当前口径放在 hook 必经路径上强制、精准送达，MCP 只作为补充，把“必须知道的事”和“可查可不查的事”分开。
2. **多项目总目录下的抗串台能力**：面向国内常见的“一个总目录管十几个业务仓库（小程序、后端、任务 job、发布台）”的形态做了专门路由——泛词不误伤、兄弟项目隔离、无关目录零注入。这比“每个 repo 各自一个记忆文件、跨目录全混在一起召回”更贴合多仓工作流。
3. **高信息密度 + 可预期性**：分桶配额保证关键约束不被某类吐槽淹没；整条入选不截断 JSON/命令/路径；固定预算封顶 token 上限。实测对比：14 条关键口径覆盖 9/14 → 14/14，半句截断 6/7 → 0/7。
4. **极轻、极快、零运维**：纯 Python 标准库，不需要 Bun、不需要 Docker、不需要本地向量模型、不需要后台 worker 端口。在 Windows 下替代 PowerShell hook（冷启动实测 4s、IDE 内 6.3s），用 `python -B -S` 后：
   - Python 进程直接执行约 0.2~0.6s；
   - 经 CodeBuddy 真实 Git Bash `-c` 链路端到端约 **0.64~0.85s**（多数落在 1s 告警线以内，而注入逻辑本身仅占其中约 0.2s）。
5. **跨 IDE 一份事实源，不分裂**：Claude Code、CodeBuddy、Trae 读写同一个 `MEMORY.md`，你在 Trae 里踩的坑，切到 Claude Code 里同项目直接生效。配置一键非破坏合并，无需为每个 IDE 维护一份规则副本。
6. **人对记忆有完全掌控权**：没有不可见的向量库黑盒。改 Markdown 就是改记忆，删一行就是忘一件事，Git commit 就是团队共享或历史回滚。向量层与主流程解耦，可拔插、可替换。

---

## 能解决什么问题

- **新开会话失忆**：每次开新对话都要重新解释“测试环境端口是多少、生产 PM2 进程叫什么、分支推哪个远端”。接入后首轮提问自动带上。
- **上下文压缩（`/compact`）后口径丢失**：压缩摘要常有损，而 PreCompact 归档 + SessionStart/后续提问重新注入当前口径，让关键约束不被压缩掉。
- **多项目串台事故**：A 项目的发布命令、数据库实例、Redis db 编号被错误套到 B 项目。通过路由隔离 + 「当前口径覆盖旧条目」显著降低。
- **AI 反复犯同一个已经踩过的坑**：`- [坑]` 条目按高优先级与相关性权重优先注入（例如“MySQL 5.7 下 `ON DUPLICATE KEY UPDATE` 的 affectedRows 不能当幂等判断”这类具体教训）。
- **跨 IDE 切换体验割裂**：同一开发者上午用 CodeBuddy、下午用 Trae/Claude Code，不再需要维护多套 rules 或重新口头交代背景。

---

## 边界与诚实声明（什么时候它不适合你）

我们刻意把边界写清楚，避免把它当成银弹：

1. **它不自动替你“总结长期事实”**（与 `claude-mem` 最大的取舍差异）。
   - `Stop` hook 只负责把本次会话的诉求脉络、改动文件、可选结论写进 `LOG.md` / `SESSION_LOG.md` / `HANDOVER.md` 自动段——**它不会自动把新经验提炼成 `MEMORY.md` 的 `- [坑]` 条目**，因为纯本地无 LLM 的正则无法可靠判断哪句话是结论。
   - 长期条目的写入依赖两条路：① 主模型在对话中按 `AGENTS.md` 的规则主动追加（需要你在规则或对话中要求它这么做）；② 人工直接编辑 Markdown。如果你希望“完全零干预、后台 LLM 自动提炼一切”，`claude-mem` 更省事。
2. **它是“精选与路由”引擎，不是“大规模知识图谱/全文检索”引擎**。本地层适合几十到几百条高价值工程口径（几百到几千条以内体验最佳）。如果你有上万篇文档要做语义关联与图谱遍历，请用 Basic Memory / mem0 作为主力。
3. **向量辅助层有其固有物理边界**：
   - 向量检索对**纯数字端口、短 ID、精确字符串**不敏感（实测用 `8095` 做语义查询，高分位常被其他 8080/8090/8046 的相似上下文挤占）——这就是为什么精确端口目录必须写进本地「当前口径」直注，而不能只丢进向量库；
   - 只存在于本地 Markdown、从未 retain 进向量库的事实，MCP 语义检索自然搜不到；
   - 向量库共库时仍可能出现语义相近的新旧矛盾，所以 bridge 加了日期标签，但最终仍应以本地「当前口径」为准。
4. **跨设备/多人共享靠 Git，不是实时云同步**。`docs/memory` 可以提交到仓库实现团队共享，但 `LOG.md` / `HANDOVER.md` 频繁变动可能带来合并冲突——建议团队约定只把 `MEMORY.md`、`GLOBAL.md`、`ROUTING.md` 入库，把 `LOG.md`、`sessions/`、`.state/` 加进 `.gitignore`。
5. **Hook 协议与宿主平台差异**：
   - 本项目目前直接适配 **Claude Code、CodeBuddy、Trae**（三者都支持在 `UserPromptSubmit` 注入 `additionalContext`）。**Cursor 的 `beforeSubmitPrompt` 只能放行/拦截、不能注入上下文**，因此暂未提供 Cursor hook 自动注入（Cursor 仍可手动读取 Markdown 或连可选 MCP bridge）；
   - Windows 下 CodeBuddy 非 PowerShell 命令会经 Git Bash 包装执行，比直接 `python` 多约 0.3~0.4s 的 shell 启动开销；
   - IDE 若修改 hook 配置格式（非 `{"hooks":{...}}` 标准结构），请以宿主文档为准。
6. **关键词路由不是深度语义理解**：用户全程只用“这个项目”“那里”等指代且不在项目目录内时，路由无法猜到指的是谁（会安全地选择不注入或仅按 cwd 归属注入）。触发词表建议在 `ROUTING.md` 里按团队日常黑话维护好（比如项目代号、仓库远端名）。

---

## License

MIT
