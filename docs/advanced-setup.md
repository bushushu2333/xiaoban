# 进阶配置与协作共建指南（Advanced Setup & Contributing）

本文档面向已经跑通基础飞书绑定的用户和共建者，涵盖 **多线路提速与兜底**、**Antigravity 派单桥模板**、**本地 Markdown 任务看板规范**、**微信 / OpenMausBot 可选接入**，以及 **分支协作规范**。

---

## 一、模型线路与执行器顺位参考（解决单线路 429 / 超时）

如果只配了一条模型线路（例如单一智谱 Coding Plan），遇到高峰期 429 或偶发超时就会直接失败。推荐采用 **「多订阅池轮转 + 按量 API 兜底」** 组合。

以下是脱敏后的推荐 `settings.json` 结构参考（密钥统一写在 `data/.env` 或 ZCode 本机套餐配置里，**绝不写入 `settings.json`**）：

```json
{
  "assistant_name": "小伴",
  "owner_title": "主人",
  "plans": [
    "bigmodel-api",
    "bigmodel-api-2",
    "kimi"
  ],
  "api": [
    [
      "deepseek",
      "https://api.deepseek.com/v1",
      "deepseek-chat"
    ]
  ],
  "harness_order": [
    "zcode",
    "codex",
    "antigravity",
    "openmausbot",
    "claude",
    "opencode"
  ],
  "morning": "09:00",
  "diary": "22:30",
  "weixin_summary": false,
  "approval_hours": 6,
  "active_hours": [8, 22],
  "reflect_minutes": 90,
  "timezone": "Asia/Shanghai",
  "task_board_path": "",
  "glossary": {},
  "blocked_gateways": []
}
```

### 调优建议
- **解决 429 / 超时兜底**：
  - `plans` 会按顺序轮转，某一条遇到 `429` 会自动冷却 5 分钟并切下一条；
  - `api` 作为最后的按量兜底（后台定时日记与低打扰反思不会消耗按量 API，只在你实时聊天且订阅池全不可用时顶上）；
  - 在 `data/.env` 中补上 `DEEPSEEK_API_KEY=你的密钥` 即可激活上面的 `deepseek` 兜底线路。
- **按系统微调 `harness_order`**：
  - 小伴会按 `harness_order` 从前到后挑第一个在线的执行器；
  - 在 **Windows** 上，如果本机 ZCode CLI 还在调试稳定性，可以临时把 `codex` 或打通后的 `antigravity` 调到最前面，例如 `["codex", "antigravity", "zcode", "openmausbot", "claude", "opencode"]`，随时生效，重启服务或等待 30 秒缓存刷新即可。

---

## 二、Antigravity Automations 派单桥配置模板

小伴通过本地心跳文件 + Sidecar 脚本与 Antigravity 通信（**没有新派单时不调任何模型，零消耗**）。

在 Antigravity 客户端中打开 **Automations**，新建一个定时任务（建议命名：`小伴 · Antigravity 派单`）：

| 配置项 | 推荐值 |
|---|---|
| **触发方式 / 频率** | 每 **1 分钟** 触发一次（cron：`* * * * *`），并建议开启后手动点一次 `Run Now` |
| **macOS / Linux 命令** | `<你的小伴目录>/venv/bin/python <你的小伴目录>/app/agy_client.py --sidecar` |
| **Windows 命令（PowerShell / CMD）** | `C:\Users\<用户名>\.xiaoban\venv\Scripts\python.exe -X utf8 C:\Users\<用户名>\.xiaoban\app\agy_client.py --sidecar` |

### 工作原理与验证
- 脚本由 Antigravity Automations 拉起时，会自动继承 Antigravity 注入的本地连接环境，刷新 `data/agy-heartbeat`（110 秒内视为在线），并消费 `data/runs/*/antigravity.json` 中待领取的派单。
- 验证方式：在飞书里问小伴「现在谁能接单」，看到 `antigravity` 显示「已收到派单心跳」即打通。
- **Windows 已知注意事项**：`app/agy_client.py` 目前在 Windows 下默认查找 `~/.gemini/antigravity/bin/agentapi.exe`，如果本机安装生成的是 `agentapi.bat` / `agentapi.cmd`，需在 `agy_client.py` 中兼容检测（欢迎直接在 `win-dev` 分支修复并提 PR）。

---

## 三、本地 Markdown 任务看板（`task_board_path`）规范

在 `settings.json` 中设置 `"task_board_path": "/绝对路径/到你的看板目录"`（或环境变量 `XIAOBAN_TASK_BOARD_PATH`）后，小伴即可读取并安全更新你的本地任务看板。

### 1. 看板目录必须包含的 4 个实体文件/目录（不能是软链接）
```text
<task_board_path>/
├── tasks-data/        # 存放所有任务 Markdown 文件（*.md）
├── build.py           # 本地静态构建脚本（读取 tasks-data + template.html 生成 index.html）
├── template.html      # 看板页面模板
└── index.html         # 生成后的静态看板页面（需含 <script id="task-data" type="application/json">...</script>）
```

### 2. 单条任务 Markdown 文件规范（`tasks-data/<id>.md`）
- 文件名必须与 Front-Matter 里的 `id` 完全一致，仅允许小写字母、数字和短横线（如 `win-adapter.md`），不能命名为 `servers.md`；
- `status` 仅允许 5 种值：`progress`（进行中）、`waiting-user`（等你拍板）、`blocked`（技术阻塞）、`waiting-external`（等外部确认）、`done`（已完成）；
- `priority` 为整数 `0` / `1` / `2`（0 最高）；
- 当 `status` 为 `waiting-user` 时，「当前卡点」必须以 `【等拍板】` 开头；
- 正文必须包含以下 5 个一级/二级标题小节（顺序不限，不可缺失或重复）：

```markdown
---
id: win-adapter
title: 完善 Windows 端 Antigravity 与 ZCode 适配
priority: 1
status: progress
status_label: 进行中
brief: 兼容 agentapi.bat 并排查 Windows ZCode 派单失败原因
date: 2026-12-31
updated: 2026-12-31
---

# 概要

- 兼容 agentapi.bat 并排查 Windows ZCode 派单失败原因

## 当前卡点

- 暂无

## 下一步

- 在 win-dev 分支修改 agy_client.py 并跑通单测

## 事件日志（追加式，勿改旧条目）

- 2026-12-31 建档并定位到 Windows 下为 agentapi.bat

## 策略与决策

- 仅修改通用代码，不提交个人配置
```

> 每次小伴修改任务前会自动在 `<task_board_path>/.sync-backups/` 留一份原文件备份，并在本地重新运行 `build.py` 核对渲染结果；若构建失败会自动回滚原文件。

---

## 四、可选模块：微信强提醒 & OpenMausBot 接入

### 1. 微信强提醒通道（可选，不配不影响飞书全功能）
在 `data/.env` 中补齐以下字段后重启服务即可启用（支持 `WEIXIN_TOKEN` 与白名单本人私聊）：

```ini
WEIXIN_BASE_URL=https://ilinkai.weixin.qq.com
WEIXIN_ACCOUNT_ID=<你的微信接入账号ID>
WEIXIN_TOKEN=<你的微信访问Token>
WEIXIN_HOME_CHANNEL=<你的个人微信OpenID>
WEIXIN_ALLOWED_USERS=<你的个人微信OpenID>
WEIXIN_DM_POLICY=allowlist
WEIXIN_GROUP_POLICY=disabled
WEIXIN_ALLOW_ALL_USERS=false
```

- 在 `settings.json` 中将 `"weixin_summary": true` 后，每日早报（`morning`）与晚间日记（`diary`）会同步发送精简版到微信；
- 若微信推送窗口超时失效，小伴会自动回落发到飞书，你只需在微信里给小伴发任意一个字即可刷新窗口。

### 2. OpenMausBot 专用机器人接入（可选）
1. 先在本机安装 OpenMausBot 桌面端，并在桌面端完成官方 `login` 登录授权（确认是本机个人工作区，非匿名会话）；
2. 在 OpenMausBot 中创建一个专用机器人，并配置好主力模型；
3. 在 `settings.json` 中新增字段：
   ```json
   "openmausbot_id": "你的专用机器人ID"
   ```
4. 如安装路径非默认位置，可在 `data/.env` 中指定 `XIAOBAN_MAUSBOT_BIN=/路径/openmausbot.js`。未配置时小伴会自动将其标为离线并无缝跳过，不影响其他执行器。

---

## 五、协作与分支开发规范（Windows 共建）

为了保证 `main` 分支长期稳定、多人并行迭代不撞车，推荐采用以下极简协作流程：

1. **分支分工**：
   - `main`：稳定发版主干，**不直接强推**，所有功能与修复通过 Pull Request 合并；
   - `win-dev`：Windows 专项适配与体验优化开发分支，可在该分支自由调试、提交与实机验证；阶段性稳定后向 `main` 提 PR 合并。
2. **隐私红线（公开仓库铁律）**：
   - 只提交通用代码、测试与脱敏文档；
   - 严禁取消 `.gitignore` 或把本机的 `SOUL.md` 个性化人设、`settings.json`、`data/`、`logs/`、`work/`、真实姓名/内网 IP/Token 传到任何公开分支。
3. **提 PR 前必跑验收**：
   ```bash
   # macOS / Linux
   cd app && ../venv/bin/python -m unittest discover -s ../tests -p 'test*.py' && ../venv/bin/python ../tests/safety.py

   # Windows
   cd app && ..\venv\Scripts\python.exe -X utf8 -m unittest discover -s ..\tests -p test*.py && ..\venv\Scripts\python.exe -X utf8 ..\tests\safety.py
   ```
