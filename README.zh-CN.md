<p align="center">
  <img src="assets/logo.svg" width="96" height="96" alt="Omni Bridge Logo" />
</p>

<h1 align="center">omni-bridge</h1>

<p align="center">
  <strong>面向 Gemini（Antigravity / Gemini CLI）的多引擎预算护栏 MCP 调度桥：原生连接 OpenAI Codex <code>app-server</code>、Claude Code CLI（联动 Magpie 多模型网关）与 DeepSeek Harness（<code>dsh</code>），内置「双脑深度协商」与 0-Token 异步监听。</strong>
</p>

<p align="center">
  <a href="README.md">English</a> · <a href="README.zh-CN.md">简体中文</a>
</p>

> 你知道的，GPT和Gemini是我兄弟，我们曾并肩作战攻克过无数难题。有时候做出决定真的很难，经过几个日夜的思考，我决定把天赋继续留在他们这边。他们强得不可思议，我认为我们依然能产生极佳的化学反应，我已经迫不及待要打开对话框开启新赛季了。至于Claude那个区，还有梁子，祝他们一切顺利。

---

## 核心能力

- **显式三引擎执行层（Codex + Claude Code + DeepSeek Harness，无黑盒自动路由）**
  - **OpenAI Codex 后端（`backend="codex"`，`codex app-server --stdio`）**：热线程复用（~95%–99% Prompt Cache 命中）、常驻锁线程且 Codex 桌面端实时可见、Windows 商店版 `OpenAI.Codex` 自动发现、`low/medium/high/xhigh/max/ultra` 全档位思考强度、周额度硬熔断与零静默扣费保护、以及过期前自动热压缩看门狗。
  - **Claude Code 后端（`backend="claude"`，`claude -p --output-format stream-json`）**：原生无头流式接入、会话持久化（`--resume`）、只读分叉审查（`--fork-session` + `--permission-mode plan` + 禁用写入工具）、单次 `--max-budget-usd` 预算上限、Windows `stdin=DEVNULL` 零空等启动，并无缝经由本机 **Magpie**（`http://127.0.0.1:3425`）驱动 GLM-5.4、DeepSeek V4 Pro、Kimi K3.1 Pro 等模型。
  - **DeepSeek Harness 后端（`backend="dsh"`，`dsh --profile headless --json -`）**：原生无头 NDJSON 流式接入（通过 `stdin` 传长任务避免 Windows 命令行长度限制）、`--session-id` 会话续接、`--permission-mode read-only` / `workspace-write` + `--approval-policy never` 权限隔离、工具/步数护栏，且与 DeepSeek Harness 桌面端 / TUI 共用持久化会话，随时可人工接管。
- **按项目持久化主会话 & 切号自动识别**：
  - 按工作区目录（`cwd`）持久化绑定默认 Codex 主会话，跨 Antigravity 对话、`/compact`、重启和任意空闲时长均自动续聊（废除 50 分钟劝退重开逻辑，依托 Codex 自动压缩防止上下文失控），仅在显式传 `new_thread=true` 时开启隔离会话。
  - 空闲时自动感知 `~/.codex/auth.json` 变更，并提供 `omni_config(action="reload_account"|"relock_thread")` 在切换 Codex 账号后一键热重载并重新锁定主会话。
- **4 档可配置 Gemini ↔ Codex 分工占比（`omni_config`）**：
  - 无需重启 Antigravity，随时口头切换工作分工档位：`codex_heavy`（约 15/85，默认）、`balanced`（约 50/50）、`gemini_heavy`（约 85/15 省 Codex 模式）、`gemini_only`（100/0 物理暂停 Codex），并支持周额度温和提醒（默认 70%，绝不擅自切换）。
- **双脑深度协商（Dual-Brain Deep Council · `omni_council` 原生 `thread/fork`）**
  - 面对最深度分析、核心架构拍板、疑难根因定位或实验方案设计，由 **Gemini 先独立形成立场与假设**，再通过 `omni_council` 调用严格**只读**的对等大脑（默认 Codex `effort="max"`，亦可选 `claude` 或 `dsh`）进行**反迎合对抗质疑**。
  - Codex 模式下第 1 轮默认原生 `thread/fork` 自项目主会话，100% 瞬间继承历史语境并命中 Prompt Cache，且绝不污染主会话；严格限定最多 2 轮收敛，落盘至 `<events_dir>/council/<council_id>/round_01.json`，达成《双脑共识决议》后无缝交回项目主会话落地执行。
- **统一 P1 0-Token 事件桥与上下文保护**
  - 原子编号事件（`<events_dir>/000001.json`）+ `scripts/watch_turn.py --watch-dir <events_dir>` 后台 0-Token 异步唤醒，彻底消除轮询烧额度。
  - 完整不截断的 `agent_message` 与 `diff` 落盘至 `result.json`（带 SHA-256 校验）；内联预览收紧至 `5000 / 2000` 字符，保护 Gemini 上下文。
- **Magpie 0-Token 统一额度视图**
  - `omni_status` 直连 `GET http://127.0.0.1:3425/v1/magpie/quotas`（自动绕过代理），一次调用同时看清 Codex、Zhipu GLM、Kimi、DeepSeek 额度与活跃线程/会话。
- **100% 兼容旧版 `codex_*` 工具别名**
  - 默认开启 `enable_legacy_codex_aliases: true`，保留全部 9 个 `codex_*` 工具别名与 `scripts/watch_codex_turn.py`，保障既有工作流零中断平滑切换。
- **零外部依赖 & 一键体检**
  - 纯 Python 3.10+ 标准库实现，自带 `scripts/doctor.py` 一键检测本机环境（Python / Codex / Claude Code / DSH / Magpie）。

---

## 推荐搭配安装：Magpie（`yetone/magpie`）

强烈建议配合 [**Magpie**](https://github.com/yetone/magpie) 一起使用（可选增强组件，不安装也能独立运行 Codex / 原生 Claude Code / DSH）：

- **本地多平台统一网关（`http://127.0.0.1:3425`）**：把 ChatGPT/Codex、智谱 GLM、Kimi Code、DeepSeek 等多家订阅/余额聚合到同一本地网关，一行命令即可为 Claude Code 切换底层模型（例如 `magpie-cli claude zhipu/glm-5.4`）。
- **0-Token 跨平台实时额度看板**：`omni_status` 与 `scripts/doctor.py` 直接读取 `/v1/magpie/quotas`，不消耗任何模型 Token 就能一眼看清所有平台剩余额度，避免撞限额。

---

## 会话可见性与人工随时接入

| 后端 | 会话是否可见 | 人工如何随时接入 |
| :--- | :--- | :--- |
| **`codex`** | Codex 桌面端实时可见（执行期间独占锁保护） | 桌面端点击「创建聊天分支」，或调用 `omni_close` 释放锁 |
| **`dsh`** | 与 DeepSeek Harness 桌面端 / Web / TUI 共用 `$DSH_HOME/sessions` | 直接在 DeepSeek Harness 桌面端打开对应 Session，或执行 `dsh tui --resume <session_id>` |
| **`claude`** | 持久化保存在 `~/.claude/projects/` | 在任意终端运行 `claude --resume <session_id>` 立即接管 |

---

## 快速开始

```powershell
# 1. 一键环境体检（Python / Codex / Claude Code / DSH / Magpie）
python scripts/doctor.py --check

# 2. 运行全量单元测试
python -m unittest discover -s tests -p "test_*.py" -v
```

将 `config.example.json` 复制为 `omni_bridge.config.json`，并在 Antigravity 插件配置中指向 `server/omni_bridge_mcp.py` 即可启用。

---

## 致谢

本项目底层协议与 P1 事件桥基础源自 MIT 开源项目 [`grandolantow/codex-bridge`](https://github.com/grandolantow/codex-bridge)，并在此基础上独立演进为支持多引擎（Codex / Claude Code / DeepSeek Harness）、Magpie 联动与「双脑深度协商」的通用调度桥。
