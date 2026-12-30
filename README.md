# 爱乐伴小伴智能体（Ailebot XiaoBan）

> 常驻个人设备或服务器的轻量级 AI 个人助理 & 多 Coding Agent 统一调度官。
>
> *Your always-on personal AI companion & coding-agent chief — unified across Feishu & WeChat, running natively on Windows, macOS, Linux, or any server.*

---

## 核心特性

- **双端合一的私聊账本**：飞书（主聊 / 长文 / 文件交付）与微信（重要提醒，窗口失效自动回落飞书）共享同一份 SQLite 上下文、待办、记忆与投递回执。
- **统一派单与监督多个 Coding Agent**：不只是聊天机器人，可直接向本机 **Codex、Claude Code、ZCode、Antigravity** 派发新任务、读取真实会话历史、中途纠偏（`control` / `revise`）、取消交付并自动验收回传产物。
- **跨平台轻量单进程架构**：纯 Python `asyncio` + SQLite（WAL）单进程常驻，支持 **Windows（原生 Python / 开机自启）、Linux 服务器（systemd / 前台 / Docker）、macOS（LaunchAgent / 前台）**，不绑定特定桌面硬件。
- **多模型线路轮转与低成本调度**：支持 OpenAI 兼容 API（如 DeepSeek 等）与 Coding Plan 订阅线路轮转降级；后台日记与低打扰反思可独立配置线路，避免无节制消耗按量 API。
- **克制、显式的安全与审批边界**：
  - 常规查询、记录待办、工作区内普通文本编辑、给本人发文件与常规编程派单免重复打扰；
  - 线上/服务器变更（`server_change`）、以本人账号对外发消息/文件（`external_send`）、破坏性覆盖/删除重要文件须经过显式异步审批（回复「批准 编号」或「拒绝 编号」），并校验内容指纹防篡改；
  - 所有只读工具与子进程内置凭据脱敏（`privacy.py`）和敏感目录隔离。
- **记忆、日记与低打扰主动思考**：
  - 每天定时沉淀结构化日记（`work/diary/YYYY-MM-DD.md`）并提取有原话佐证的长期事实；
  - 白天按事件变化做低打扰主动思考，没有实质变化时不打扰。

---

## 架构概览

```text
Feishu (长连接 + 补收) ──┐
                         ├──▶ app/service.py (单进程 asyncio)
WeChat (可选强提醒通道) ─┘         │
                                   ├── app/ledger.py      SQLite 账本（消息 / 跟踪单 / 记忆 / 审计 / 回执）
                                   ├── app/brain.py       多线路 LLM 调度（OpenAI 兼容 API / Pi 订阅包）
                                   ├── app/assistant.py   主对话循环、工具路由、并发控制与异步审批
                                   ├── app/workers.py     Codex / Claude Code / ZCode / Antigravity 派单与监督
                                   ├── app/routines.py    定时提醒、每日日记、白天增量反思、GitHub 巡检
                                   └── app/kit.py         受控工具集（只读终端 / 网页 / SSH / 飞书自聊 / 外部发送 / 看板）
```

---

## 快速开始（Windows / macOS / Linux 通用）

### 1. 准备 Python 环境（推荐 Python 3.11+）

```bash
git clone https://github.com/bushushu2333/xiaoban.git
cd xiaoban
python -m venv venv
# macOS / Linux:
./venv/bin/pip install -r requirements.txt
# Windows (PowerShell / CMD):
.\venv\Scripts\pip install -r requirements.txt
```

### 2. 初始化配置

```bash
# macOS / Linux:
./venv/bin/python app/manage.py init
# Windows:
.\venv\Scripts\python app/manage.py init
```

该命令会自动创建 `data/`、`logs/`、`work/` 目录，并生成：
- `settings.json`（从 `settings.example.json` 复制）：配置模型线路、日记时间、时区、可选看板路径等；
- `data/.env`（权限 `0600`，从 `.env.example` 复制）：填写飞书应用凭据与模型 API Key；
- `data/feishu.pin`（权限 `0600`）：绑定你的唯一飞书机器人与本人 `open_id`、私聊 `chat_id`，防止越权串话：

```json
{
  "app": "cli_your_app_id",
  "name": "小伴",
  "bot": "ou_your_bot_open_id",
  "user": "ou_your_user_open_id",
  "dm": "oc_your_dm_chat_id",
  "aliases": ["ou_your_user_open_id"]
}
```

### 3. 启动服务

- **前台直接运行（适合 Linux 服务器 / Docker / tmux / 调试）**：

```bash
./venv/bin/python app/manage.py run
```

- **安装为系统后台服务（自动识别 Windows 开机自启 / macOS LaunchAgent / Linux systemd --user）**：

```bash
./venv/bin/python app/manage.py install-service
```

- **查看运行状态与账本健康度**：

```bash
./venv/bin/python app/manage.py status
```

---

## 可选模块说明

所有扩展能力均按需启用，未配置时不阻塞主流程：

| 模块 | 配置方式 | 说明 |
|---|---|---|
| **微信强提醒通道** | `data/.env` 配置 `WEIXIN_*` | 微信窗口失效时自动回落飞书，向微信发一句消息即可刷新窗口 |
| **飞书本人自聊 / 外发** | 安装 `lark-cli` 并配置 `FEISHU_SELF_CHAT_ID` | 支持读取本人自聊与附件、搜索同事/群、经本人审批后外发消息 |
| **Coding Agents 派单** | 本机安装 `codex` / `claude` / `zcode` / Antigravity | 自动检测可执行文件，也可用 `XIAOBAN_*_BIN` 环境变量指定路径 |
| **Antigravity 派单桥** | 在 Antigravity Automations 启用「小伴 · Antigravity 派单」 | 运行 `venv/bin/python app/agy_client.py --sidecar`，无新派单时不调模型 |
| **本地 Markdown 任务看板** | `settings.json` 设置 `task_board_path` | 读写符合 Front-Matter 结构的 Markdown 任务目录并触发本地构建 |
| **GitHub 只读巡检** | 本机安装并登录 `gh`，配置 `data/github-watch/config.json` | 定时汇总仓库提交、PR、Issue 与 CI 变化 |

---

## 运行单元测试与安全校验

```bash
cd app
../venv/bin/python -m unittest discover -s ../tests -p 'test*.py'
../venv/bin/python ../tests/safety.py
```

---

## 安全与免责说明

- `data/`、`logs/`、`work/`、`settings.json` 与 `.env` 均已加入 `.gitignore`，**切勿将其提交到任何公开仓库**。
- macOS 环境下只读工具与受控子进程默认使用系统 Seatbelt（`sandbox-exec`）进行读写隔离；在 Linux / 容器环境下建议结合非特权用户、`systemd` 沙箱或容器隔离运行。
- 本项目调用第三方即时通讯与编程助手 CLI，请在遵守对应平台服务条款与个人账号安全规范的前提下自托管使用。

---

## License

[MIT License](LICENSE) © 2026 Ailebot
