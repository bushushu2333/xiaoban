# 爱乐伴小伴智能体（Ailebot XiaoBan）

[![Release](https://img.shields.io/badge/release-v1.0.0-brightgreen)](https://github.com/bushushu2333/xiaoban/releases/tag/v1.0.0)
[![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-blue)](#快速开始windows--macos--linux-通用)
[![Python](https://img.shields.io/badge/python-3.11%2B-3776AB)](#1-准备-python-环境推荐-python-311)
[![License](https://img.shields.io/badge/license-MIT-lightgrey)](LICENSE)

> 常驻个人设备或服务器的轻量级 AI 个人助理 & 多 Coding Agent 统一调度官。
>
> *Your always-on personal AI companion & coding-agent chief — unified across Feishu & WeChat, running natively on Windows, macOS, Linux, or any server.*

---

## 最新定版：v1.0.0（2026-12-31）

首个跨平台稳定定版 **[v1.0.0](https://github.com/bushushu2333/xiaoban/releases/tag/v1.0.0)** 现已发布（macOS 与 Windows 10/11 实机验收通过）：

- **6 大本地 Agent 在线探测、统一顺位路由与自动接力**：实时检测本机可用执行器，未点名时按 `harness_order`（默认 `ZCode → Codex → Antigravity → OpenMausBot → Claude Code → OpenCode`）自动派单；遇到离线、限流或启动前受阻自动冷却并无缝换下一个接力，不再自己卡死或丢单。
- **双端智能分流交付**：长文（>600 字）、`.md` 方案与各类文档附件一律稳定发往飞书，微信自动同步 3–5 行核心短摘要；支持 `09:00` 晨报与 `22:30` 日记及可选微信同步，附件校验异常时仍保留核心结论不吞正文。
- **飞书防碎片化输入与全格式办公读取**：支持 2–3.5 秒连发「附件 + 指令」自动合并、飞书合并转发（`merge_forward`）展开，以及原生 `.xls`（`xlrd`）、`.xlsx`、`pypdf` 读取与显性工作目录 `~/Documents/XiaoBan-Work/`。
- **一键扫码 + 跨平台常驻 + 完整安全护栏**：内置飞书 `PersonalAgent` 一键扫码建号、Windows 原生无窗口计划任务 / macOS LaunchAgent / Linux systemd、审批 6 小时自动过期、URL 无误杀凭据脱敏，以及受控 `git_push` 审批推送。

---

## 核心特性

- **双端合一的私聊账本**：飞书（主聊 / 长文 / 文件交付）与微信（重要提醒，窗口失效自动回落飞书）共享同一份 SQLite 上下文、待办、记忆与投递回执。
- **统一派单、自动选路与监督 6 大本地 Agent**：不只是聊天机器人，支持按在线状态与自定义顺位自动调度本机 **ZCode、Codex、Antigravity、OpenMausBot、Claude Code、OpenCode** 派发新任务、读取真实会话历史、启动前失败自动接力、中途纠偏（`control` / `revise`）、取消交付并自动验收回传产物。
- **飞书一键扫码开箱即用**：内置飞书官方 `PersonalAgent` 一键扫码注册（`manage.py bind-feishu`），扫码自动建机器人、开长连接、写配置并拉起后台常驻，无需手动去开放平台复制密钥。
- **全平台轻量单进程架构（Windows / macOS / Linux 原生支持）**：纯 Python `asyncio` + SQLite（WAL）单进程常驻，已在 **Windows 10/11（原生 Python + 无窗口计划任务自启）** 与 **macOS（LaunchAgent）** 实机验证通过，同时支持 **Linux 服务器（`systemd --user` / 前台 / Docker）**。
- **多模型线路轮转与低成本调度**：支持 OpenAI 兼容 API（如 DeepSeek 等）与 ZCode Coding Plan（BigModel / Kimi）订阅线路轮转降级；Windows/Linux 无 `pi` 时自动直连 OpenAI 兼容端点，后台日记与低打扰反思不消耗按量 API。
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
                                   ├── app/ledger.py          SQLite 账本（消息 / 跟踪单 / 记忆 / 审计 / 回执）
                                   ├── app/intake.py          同端短窗防抖合并与附件/合并转发接入
                                   ├── app/brain.py           多线路 LLM 调度（OpenAI 兼容 API / Pi 订阅包）
                                   ├── app/assistant.py       主对话循环、工具路由、并发控制与异步审批
                                   ├── app/harness_router.py  6 大本地 Agent 在线探测、顺位路由与冷却调度
                                   ├── app/workers.py         ZCode / Codex / Antigravity / OpenMausBot / Claude / OpenCode 派单与自动接力
                                   ├── app/routines.py        定时提醒、早报、每日日记、白天增量反思、GitHub 巡检
                                   └── app/kit.py             受控工具集（只读终端 / 网页 / SSH / 飞书自聊 / 外发 / 受控 git_push / 看板）
```

---

## 任务、交付和确认

- 短时间连续发来的附件和指令按通道合成一轮，原消息单独入账。转发内容只作资料，无法读取时请补发原文。审批指令独立处理。
- 未点名执行器时，按 `settings.json` 的 `harness_order` 依次选用 ZCode、Codex、Antigravity、OpenMausBot、Claude Code、OpenCode。可问「现在谁能接单」。本机检查缓存 30 秒，实际能否执行以启动回执为准。指定会话只在原会话续跑。启动失败且无已知副作用时冷却 5 分钟再换人。已经动手或状态不明时先停下核对。
- 默认工作目录在 `~/Documents/XiaoBan-Work/` 下。ZCode 后台会话可能不出现在桌面侧栏。可凭跟踪单查看进度，或打开回执里的目录。Antigravity 使用专用工作区，需独立启用自动化。OpenMausBot 未配置可用的专用机器人时跳过。
- 文件和超过 600 字的正文走飞书。微信发起的长任务在飞书拿到回执后同步短摘要。附件校验失败仍发结论和文件位置。可配置 `morning` 与 `diary`，分别默认 09:00、22:30。已绑定微信时 `weixin_summary` 控制两份简报是否同步到微信。过期时回落飞书。
- 待确认操作默认 6 小时有效（`approval_hours`）。省略编号只接受 3 分钟内同端、唯一、没有新话题打断的上一张卡。过期后请重新发起。确认只对核对过的那一版内容有效。
- 主人明确要求推送时，`git_push` 可为本人的 GitHub 仓库生成一次确认，显示目标、分支、提交和改动统计。前提为本机已登录 gh，origin 单一，当前分支已存在于远端且可快进，已跟踪文件无未提交修改。不会自动暂存、提交、推送未跟踪文件或强推。批准前后都会核对本地与远端提交。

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

### 2. 一键扫码绑定飞书（自动建机器人 + 写配置 + 启动）

无需手动去飞书开放平台填表、复制 App Secret 或配置长连接，直接运行一条命令并在飞书扫码即可全自动完成：

```bash
# macOS / Linux:
./venv/bin/python app/manage.py bind-feishu --name 小伴 --owner 主人
# Windows:
.\venv\Scripts\python.exe -X utf8 app\manage.py bind-feishu --name 小伴 --owner 主人
```

如需手动初始化或修改模型线路（如 DeepSeek / ZCode Coding Plan），可运行 `manage.py init` 后编辑 `settings.json` 与 `data/.env`。

### 3. 启动与管理服务

- **安装为系统后台常驻服务（开机自启 + 异常自动拉起）**：
  - **Windows**：自动注册无窗口任务计划程序 `AilebotXiaoBan`
  - **macOS**：自动安装 LaunchAgent `ai.ailebot.xiaoban`
  - **Linux**：自动生成并启用 `systemd --user` 服务 `xiaoban.service`

```bash
# macOS / Linux:
./venv/bin/python app/manage.py install-service
# Windows:
.\venv\Scripts\python.exe -X utf8 app\manage.py install-service
```

- **前台直接运行（适合服务器 / Docker / tmux / 调试）**：

```bash
./venv/bin/python app/manage.py run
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
| **Coding Agents 派单** | 本机安装 `zcode` / `codex` / Antigravity / OpenMausBot / `claude` / `opencode` | 自动检测在线状态并按 `harness_order` 选路接力，可用 `XIAOBAN_*_BIN` 指定路径 |
| **Antigravity 派单桥** | 在 Antigravity Automations 启用「小伴 · Antigravity 派单」 | 运行 `venv/bin/python app/agy_client.py --sidecar`，无新派单时不调模型 |
| **本地 Markdown 任务看板** | `settings.json` 设置 `task_board_path` | 读写符合 Front-Matter 结构的 Markdown 任务目录并触发本地构建 |
| **GitHub 只读巡检** | 本机安装并登录 `gh`，配置 `data/github-watch/config.json` | 定时汇总仓库提交、PR、Issue 与 CI 变化 |

---

## 运行单元测试与安全校验

```bash
# macOS / Linux:
cd app
../venv/bin/python -m unittest discover -s ../tests -p 'test*.py'
../venv/bin/python ../tests/safety.py

# Windows:
cd app
..\venv\Scripts\python.exe -X utf8 -m unittest discover -s ..\tests -p test*.py
..\venv\Scripts\python.exe -X utf8 ..\tests\safety.py
```

---

## 欢迎反馈与共建（Contributing）

欢迎提交 [Issue](https://github.com/bushushu2333/xiaoban/issues) 反馈使用体验、Bug 或新需求，也欢迎直接提 Pull Request 一起完善爱乐伴小伴智能体（新渠道适配、新 Coding Agent 支持、文档优化、小工具扩展等都非常欢迎）！

---

## 安全与免责说明

- `data/`、`logs/`、`work/`、`settings.json` 与 `.env` 均已加入 `.gitignore`，**切勿将其提交到任何公开仓库**。
- macOS 环境下只读工具与受控子进程默认使用系统 Seatbelt（`sandbox-exec`）进行读写隔离；在 Linux / 容器环境下建议结合非特权用户、`systemd` 沙箱或容器隔离运行。
- 本项目调用第三方即时通讯与编程助手 CLI，请在遵守对应平台服务条款与个人账号安全规范的前提下自托管使用。

---

## License

[MIT License](LICENSE) © 2026 Ailebot
