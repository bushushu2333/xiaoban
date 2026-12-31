# 爱乐伴小伴智能体（Ailebot XiaoBan）

[![Release](https://img.shields.io/badge/版本-v1.0.0-brightgreen)](https://github.com/bushushu2333/xiaoban/releases/tag/v1.0.0)
[![Platform](https://img.shields.io/badge/支持系统-Windows%20%7C%20macOS%20%7C%20Linux-blue)](#三步上手飞书扫码即用)
[![License](https://img.shields.io/badge/开源协议-MIT-lightgrey)](LICENSE)

> **一个住进你飞书和微信里、真能替你干活的 24 小时私人 AI 助理。**
>
> 不只是陪你聊天——它能记住你的待办和习惯，帮你看文档、做表格、写日报，更能在你离开电脑时，自动指挥你电脑里的多个 AI 工具替你把活干完、验收好，再把成品直接发回你的手机。

---

## 为什么做「小伴」？

用过各种 AI 工具的人，大概都有过这些烦恼：
- 电脑上装了 ZCode、Codex、Claude Code、Antigravity 等一堆强力工具，但**人一离开工位就没法用**；
- 手机上的聊天机器人**只能嘴上给建议**，发给它两张 Excel 让它整理，它往往干不了或者干一半卡住；
- 飞书和微信消息割裂，重要提醒淹没在群聊里，长文档发到微信又打不开；
- 担心 AI 权限太大乱发消息、乱改文件，但什么都要反复确认又烦得要死。

**小伴就是为了解决这些问题而生的。** 你可以把它当成你的「数字助理 + AI 团队大管家」：轻活它自己几秒办完，重活它自动找你电脑上在线的 AI 帮手去干，干完核对好再交给你。

---

## 小伴能帮你做什么？（真实使用场景）

### 1. 手机发句话，指挥电脑里的 AI 帮手干活（不卡死、不丢单）
- 你在地铁上或开会间隙，把两张表格、一份 PDF 或一段需求发到飞书，说一句「帮我按清单筛出来，整理成新表发我」。
- 小伴会**自动检查你电脑上现在哪些 AI 工具在线**（支持 ZCode、Codex、Antigravity、OpenMausBot、Claude Code、OpenCode），按你喜欢的顺序派单出去干活。
- **就算第一个工具正好断网或额度用完，它也会自动无缝换下一个在线工具接手**，全程盯到出成品、把做好的文件发回你飞书，绝不会卡在半路把任务丢下不管。

### 2. 飞书看方案，微信收提醒，两边聊的都是同一件事
- **记忆互通**：上午在飞书交代的事，下午在微信顺口问一句进度，它完全接得上。
- **各司其职**：长报告、方案文档（`.md`）、Excel 表格等所有文件一律发到**飞书**，点开即看；真正重要或需要你拍板的事，才在**微信**发 3–5 行精简短提醒，绝不拿长篇大论刷屏。
- **懂你连续发消息的习惯**：你在飞书里一口气甩过去两个文件 + 一句要求，或者把群里的聊天记录合并转发给它，它会自动合并成同一件事来理解，不会傻傻地逐条反问「你要我干嘛」。

### 3. 越用越懂你的每日节奏
- **早上工作提醒（默认 09:00）**：帮你盘点今天最该推进的事、卡在哪里、等谁回复。
- **白天低打扰汇报**：只在有实质进展或真快错过节点时提醒你，没事绝不打扰。
- **晚上专属日记（默认 22:30）**：把你今天推进的事情整理成一段有温度的小日记，顺手记住你的习惯和常用项目名称。

### 4. 该省心时免打扰，该谨慎时绝不越界
- **日常小事直接办**：查资料、记待办、看文档、给自己发文件、派常规任务，**不用一遍遍点确认**。
- **高风险动作必须你拍板**：如果是**以你的名义给同事发飞书消息**、**修改线上服务器**、**删除/覆盖重要文件**或**推送代码到 GitHub**，小伴一定会先把完整内容展示给你看，**等你回复「批准」才会执行**；超过 6 小时没确认自动作废，防止误操作。
- **数据完全留在你自己手里**：程序跑在你自己的电脑（Windows / Mac 都可以）或个人服务器上，聊天记录、文件和账号密码都在本地，绝不上传第三方中转平台。

---

## 最新定版：v1.0.0（2026-12-31）

首个跨平台稳定版 **[v1.0.0](https://github.com/bushushu2333/xiaoban/releases/tag/v1.0.0)** 已完成 **Windows 10/11** 与 **macOS** 真机验收：
- 支持 **6 大本地 AI 工具自动探活与接力派单**，遇到限流/离线自动换人继续干；
- 支持 **飞书一键扫码绑定**，3 分钟完成建机器人与开机自启，告别繁琐后台配置；
- 支持 **飞书/微信智能分流交付**、每日早报与晚间日记，手机阅读体验大幅提升；
- 支持 **连续发多份附件自动合并理解**、**飞书合并转发读取**，以及新老版 Excel（`.xls` / `.xlsx`）与 PDF 文档读取；
- 所有生成的文件默认保存在你桌面/文稿里一眼能找到的 `文档/XiaoBan-Work` 文件夹中，不再藏在隐藏目录里。

---

## 三步上手（飞书扫码即用）

> 支持 **Windows 10/11**、**macOS** 和 **Linux**，只需电脑上装好 Python 3.11+。

### 第 1 步：下载并安装依赖

```bash
git clone https://github.com/bushushu2333/xiaoban.git
cd xiaoban
python -m venv venv

# macOS / Linux 运行：
./venv/bin/pip install -r requirements.txt

# Windows 运行：
.\venv\Scripts\pip install -r requirements.txt
```

### 第 2 步：飞书扫个码，自动建好你的专属助理

不用去飞书开放平台填表、也不用复制各种密钥，运行下面这一行命令，用手机飞书扫一下弹出的二维码即可全自动配置完成（名字和称呼都可以改成你喜欢的）：

```bash
# macOS / Linux 运行：
./venv/bin/python app/manage.py bind-feishu --name 小伴 --owner 主人

# Windows 运行：
.\venv\Scripts\python.exe -X utf8 app\manage.py bind-feishu --name 小伴 --owner 主人
```

### 第 3 步：设为开机后台常驻

运行后小伴就会默默在后台 24 小时在线，重启电脑也会自动恢复（不会弹黑框打扰你）：

```bash
# macOS / Linux 运行：
./venv/bin/python app/manage.py install-service

# Windows 运行：
.\venv\Scripts\python.exe -X utf8 app\manage.py install-service
```

想随时看小伴是不是正常运行，只需跑一句：

```bash
./venv/bin/python app/manage.py status   # Windows 把 ./venv/bin/python 换成 .\venv\Scripts\python.exe
```

---

## 常见问题（FAQ）

**Q：必须全天候开着电脑吗？**  
不需要。你可以装在日常用的 Mac / Windows 电脑上（开机即用，合盖休眠后恢复也会自动补收漏掉的消息），也可以部署在自己的轻量云服务器上 24 小时在线。

**Q：我不懂代码，能只把它当飞书私人助理用吗？**  
完全可以。哪怕电脑上没装任何编程工具，你也可以直接用它记待办、查文档/表格、收早晚简报和写日记；如果电脑上装了 ZCode、Codex 等 AI 工具，它会自动识别并解锁「替你干重活」能力。

**Q：微信提醒怎么开？不开微信能用吗？**  
微信是**可选功能**，只用飞书就已经 100% 完整可用。需要微信强提醒时再单独开启即可。

**Q：怎么控制它优先找哪个 AI 工具干活？**  
在配置文件 `settings.json` 里改一下 `harness_order` 的先后顺序就行，随时可以问它「现在谁能接单」查看当前哪些工具在线。

---

## 欢迎反馈与一起共建

如果你觉得小伴好用、遇到了卡点，或者希望它新增什么贴心功能（比如支持新的聊天软件、新的 AI 工具、新的办公场景），非常欢迎：
- 直接提一个 [Issue](https://github.com/bushushu2333/xiaoban/issues) 聊想法或报 Bug；
- 或者提交 Pull Request 一起把它打磨得更好用！
- 更多进阶配置（多线路兜底参考、Antigravity 派单桥模板、本地任务看板规范、微信/OpenMausBot 接入与分支协作规范），请查看 **[进阶配置与协作共建指南](docs/advanced-setup.md)**。

---

<details>
<summary><strong>开发者与进阶技术说明（点击展开：系统架构、详细规则、可选模块与测试命令）</strong></summary>

### 系统架构概览

纯 Python `asyncio` + SQLite（WAL）轻量单进程常驻，支持 Windows（无窗口计划任务 `AilebotXiaoBan`）、macOS（LaunchAgent `ai.ailebot.xiaoban`）与 Linux（`systemd --user` / Docker）。

```text
Feishu (长连接 + 断线补收) ──┐
                             ├──▶ app/service.py (单进程 asyncio)
WeChat (可选强提醒通道) ─────┘         │
                                       ├── app/ledger.py          SQLite 账本（消息 / 跟踪单 / 记忆 / 审计 / 回执）
                                       ├── app/intake.py          同端短窗防抖合并与附件 / 合并转发接入
                                       ├── app/brain.py           多线路 LLM 调度（OpenAI 兼容 API / 订阅包轮转）
                                       ├── app/assistant.py       主对话循环、工具路由、并发控制与异步审批
                                       ├── app/harness_router.py  6 大本地 Agent 在线探测、顺位路由与冷却调度
                                       ├── app/workers.py         ZCode / Codex / Antigravity / OpenMausBot / Claude / OpenCode 派单与自动接力
                                       ├── app/routines.py        定时提醒、早报、每日日记、白天增量反思、GitHub 巡检
                                       └── app/kit.py             受控工具集（只读终端 / 网页 / SSH / 飞书自聊 / 外发 / 受控 git_push / 看板）
```

### 详细调度与交付规则

- **输入聚合**：短时间连续发来的附件和指令按通道合成一轮（原消息单独入账）；合并转发内容仅作资料；审批指令独立直通不参与合并。
- **自动选路与冷却接力**：未点名执行器时，按 `settings.json` 中的 `harness_order`（默认 `zcode → codex → antigravity → openmausbot → claude → opencode`）依次挑选在线执行器；探测结果缓存 30 秒，启动失败且无已知副作用时冷却 5 分钟并自动顺延下一个；已产生实质写入或状态不明时停止重跑并报主人核对。
- **工作目录与桌面可见性**：默认工作目录位于 `~/Documents/XiaoBan-Work/`；ZCode 后台 CLI 会话可能不出现在桌面侧栏，可通过跟踪单查进度或直接打开回执目录；Antigravity 使用专用工作区且需启用自动化；OpenMausBot 需在配置中指定已授权的专用 `openmausbot_id`。
- **双端投递与定时简报**：文件及超过 600 字正文走飞书，微信发起的长任务在飞书送达后同步短摘要；附件校验失败仍返回正文结论与路径原因；`morning`（默认 `09:00`）与 `diary`（默认 `22:30`）可通过 `weixin_summary` 控制是否同步微信。
- **审批与受控推送**：待确认项默认 6 小时过期（`approval_hours`），省略编号仅匹配 3 分钟内同端、唯一、未被打断的上一张卡；`git_push` 仅允许本人已登录 `gh` 的名下仓库、单一 `origin`、已提交快进变更且禁用 hooks，批准前后均核对远端提交 SHA。

### 可选扩展模块

| 模块 | 配置方式 | 说明 |
|---|---|---|
| **多模型线路** | 运行 `manage.py init` 后编辑 `settings.json` 与 `data/.env` | 支持 DeepSeek 等 OpenAI 兼容 API 及 BigModel / Kimi 订阅包轮转 |
| **微信强提醒通道** | `data/.env` 配置 `WEIXIN_*` | 微信窗口过期时自动回落飞书，微信发任意消息即可刷新 |
| **飞书本人自聊 / 外发** | 安装 `lark-cli` 并配置 `FEISHU_SELF_CHAT_ID` | 支持读取本人自聊与附件、搜索同事/群、经本人审批后外发 |
| **本地 AI 工具派单** | 本机安装 `zcode` / `codex` / Antigravity / OpenMausBot / `claude` / `opencode` | 自动检测可执行文件，也可用 `XIAOBAN_*_BIN` 指定路径 |
| **Antigravity 派单桥** | 在 Automations 启用「小伴 · Antigravity 派单」 | 运行 `venv/bin/python app/agy_client.py --sidecar`，无新派单时不调模型 |
| **本地 Markdown 任务看板** | `settings.json` 设置 `task_board_path` | 读写 Front-Matter 结构 Markdown 任务目录并触发构建 |
| **GitHub 只读巡检** | 本机登录 `gh`，配置 `data/github-watch/config.json` | 定时汇总仓库提交、PR、Issue 与 CI 变化 |

### 前台调试与自动化测试

```bash
# 前台直接运行（适合服务器 / Docker / 调试）：
./venv/bin/python app/manage.py run

# macOS / Linux 单元测试与安全校验：
cd app
../venv/bin/python -m unittest discover -s ../tests -p 'test*.py'
../venv/bin/python ../tests/safety.py

# Windows 单元测试与安全校验：
cd app
..\venv\Scripts\python.exe -X utf8 -m unittest discover -s ..\tests -p test*.py
..\venv\Scripts\python.exe -X utf8 ..\tests\safety.py
```

### 安全隔离说明

- `data/`、`logs/`、`work/`、`settings.json` 与 `.env` 均已加入 `.gitignore`，切勿提交到任何公开仓库。
- macOS 只读工具与受控子进程默认使用 Seatbelt（`sandbox-exec`）读写隔离；Linux/容器环境建议结合非特权用户或容器隔离运行。
- 所有只读输出与附件校验均内置凭据脱敏（`app/privacy.py`）。

</details>

---

## License

[MIT License](LICENSE) © 2026 Ailebot
