# AI积分管家 / AI Credits Hub

![看板截图](docs/dashboard-20261227.png)

*看板截图（2026-12-27）：WorkBuddy / Qoder 国内版 / Trae 国内版三张每日积分卡片，为尚未记录领取、余额未录入时的界面。图中只有工具名、积分规则与调度时间，不含账号、邮箱或余额等个人信息。*

本地工具，统一管理 AI 编程工具的每日积分：看板显示今日领没领、余额、刷新时间与到期提醒，一键打开客户端，领取记录只存本地。框架 + 适配器架构，每个工具一个适配器模块。

**能力口径（2026-12-27，按实测如实写）**：

- **Qoder 国内版、Trae 国内版**：界面自动点击领取**已实测**。Trae 于 2026-12-27 首次在未领日全自动成功（需最大化、「SOLO」布局、隐藏终端面板）。
- **WorkBuddy**：自动点击 2026-12-26 实测成功并通过验证；2026-12-27 进入时已是已领态，识别为已领、未点击——当日自动点击未验证。
- **ZCode（Weekend Build，批次型）**：只识别已领批次并防重复领取，界面巡检**绝不点击**；自动点击**未真测**，需手动领取。
- **华为云码道 CodeArts、MiniMax Code、AiPy Pro 爱派 Trustoken**：**未注册的安全骨架**，不进自动领取、默认 unknown、不点击。

A local dashboard for the daily credits of AI coding tools: claimed-today status, balances, refresh times and expiry reminders, one-click client launch, claim records stored locally. Auto-claim via the client's own UI is verified for Qoder CN and Trae CN; WorkBuddy's auto-click was verified on 2026-12-26 and today was only seen in its already-claimed state; ZCode is recognize-only and never clicks.

## 支持矩阵（2026-12-27）

| 工具 | ID | 额度 / 刷新 | 自动点击领取 | 已领识别（不重复点） | 分类 |
|---|---|---|---|---|---|
| Qoder 国内版 | `qoder-cn` | 每日 100 积分，每日 10:00 刷新 | **已实测**：2026-12-25、12-26、12-27 均自动 +100，领后验证通过 | **已实测** | 已实测自动领取 |
| Trae 国内版 | `trae-cn` | 每日 50 积分，按 `default_refresh_time`（默认 00:00） | **已实测**：2026-12-27 首个未领日全自动 +50（最大化 +「SOLO」布局 + 隐藏终端面板；此前因宽度 / 布局守卫停在 unknown，未点击） | **已实测**（已领时连导航点击都不做） | 已实测自动领取 |
| WorkBuddy | `workbuddy` | 每日 100 积分，按 `default_refresh_time`（默认 00:00） | 历史**已实测**：2026-12-26 自动 +100 并验证通过；2026-12-27 进入时已领，当日自动点击**未验证** | **已实测**：2026-12-27 识别为已领、未重复点击 | 已领态识别 |
| ZCode（Weekend Build） | `zcode` | 每批 1 亿（100,000,000）GLM-5.4 tokens；周五 21:00、周六 00:00 两批（Asia/Shanghai），限量 | **未真测**：界面巡检只截图识别，任何情况下都不点击，需手动领取 | 依据客户端日志识别已领批次（按 2026-12-25 第一批领取后的真实日志建规则并离线回归）；界面巡检 2026-12-27 为 unknown | 未真测 |
| 华为云码道 CodeArts | `codearts` | 每日签到 50 / 100 / 150 积分（按套餐）；限时活动至 2026-12-31 23:59:59（UTC+8） | 不适用 | 不适用 | 未注册骨架（待登录 / 待校准） |
| MiniMax Code | `minimax-code` | 每日签到基础 400，第 4/7 天 1000（社区口径，未核实） | 不适用 | 不适用 | 未注册骨架（待登录 / 待安装 / 待校准） |
| AiPy Pro 爱派 Trustoken | `aipy` | 免费版每日 100 灵石（社区来源，未核实） | 不适用 | 不适用 | 未注册骨架（待登录 / 待校准） |

- 「已实测自动领取」= 真实未领日由工具完成「识别未领 → 点击一次 → 验证变为已领」；「已领态识别」= 当日只验证了「识别已领且不重复点」，自动点击靠历史记录；「未真测」= 点击路径没有真实样本，代码层面禁用点击；「未注册骨架」= 模块存在但不进注册表，`claim()` 恒返回 unknown。
- 第二批来源说明：华为云码道 CodeArts 的数值为华为云官方文档口径（[文档](https://support.huaweicloud.com/offers-codeartsagent/codeartsagent_offers_0004.html)，更新 2026-11-27），已官方核实但未在客户端实测，且属限时活动（2026-12-31 23:59:59 UTC+8 截止，结束后入口可能失效）；MiniMax Code 的规则为社区 / 汇总口径（基础 400、第 4/7 天 1000、周累计 4000——只有在「第 4/7 天的 1000 为当日总额」时才自洽，歧义待官方核实，骨架按周累计 4000 建表）；AiPy Pro 爱派为社区来源（GitHub ai-checkin 2026-10），官方未核到。三家均**未注册**：在 `config.json` 里写 `tools.<id>.enabled=true` 只会得到「没有对应的适配器，已被忽略」的配置提示。

## 看板截图（2026-12-28，示例数据）

由 `python3 scripts/browser_check.py --shots docs/screenshots` 对本地真实服务拍摄。数据是脚本生成的**虚构示例**（假路径、假余额、「示例数据」开头的提示文案），不含任何账号、邮箱、密钥或真实余额；页脚里的配置 / 数据 / 日志路径是拍摄时的临时目录。余额一律是手动录入的示例值，卡片上标「未核验」，未录入的显示「未知」。

![看板桌面宽度（1280px，示例数据）](docs/screenshots/dashboard-desktop-1280.png)

*桌面宽度：顶部为各平台余额卡片（积分 / tokens、手动录入 · 未核验、未知），其下是筛选 / 排序工具栏与工具卡片（临期标签、未核验标签、需处理提示），再往下是调度与提醒、临期清单、领取统计、领取调度计划三个面板。*

![看板窄屏（500px，示例数据）](docs/screenshots/dashboard-narrow-500.png)

*窄屏（无头 Chromium 的窗口最窄为 500px；390px 的布局只做了自动检查，没有截图）：各网格收为单列，没有横向溢出。*

## 实测记录

### 2026-12-27（最新）

10:10 的每日领取批次被**云电脑免费版冷却**挡住，没有执行；12:12 调度补发到点提醒，12:15 补跑成功（本地领取记录的入账时间为 12:40）。`python3 -m app claim --all` 结果：

| 工具 | 结果 | 说明 |
|---|---|---|
| Qoder 国内版 | `success` +100，验证已领 | 自动点击一次，领后截图验证为已领 |
| Trae 国内版 | `success` +50 | **首个未领日全自动成功**：窗口最大化（实测 1811 宽，在 ±2% 容差内）、客户端处于「SOLO」布局、终端面板已隐藏；宽度守卫与布局守卫均放行，2 步导航 → 点击前复核 → 点击一次 → 验证通过 |
| WorkBuddy | `already_claimed`，未点击 | 进入时界面已是已领态，识别为已领并记录（`source=auto`），没有重复点击；当日自动点击未验证 |
| ZCode | `unknown`，未点击 | 界面巡检时客户端停在启动闪屏，无法可靠识别领取状态；按规则停下、不点击、不重试，看板记为「需处理」。本周末批次是否已领需本人在客户端确认并手动领取 |

- 三端到账，**无手动补领**。
- `claim --all` 退出码为 **1**：ZCode 的 unknown 属于「需人工处理」，因此整体不算全成功；三端本身都是 ok（退出码语义见「自动领取命令」）。
- 今天之前 Trae 的自动点击从未成功过：2026-12-25 窗口 1045 宽触发宽度守卫、2026-12-26 下午处于「IDE」布局触发布局守卫，均在任何点击之前停止；2026-12-26 用真实未领 / 已领样本离线校准后，才在今天首次跑通。

### 2026-12-25 / 12-26（历史）

- 2026-12-25：WorkBuddy 自动点击实际领取成功，但旧验证规则把轮播切走的下一张卡片误判为可领 → `verify_failed`（已修复并离线回归）；Trae 自动 `unknown` 未点击，随后手动 +50；Qoder 自动领取成功 +100；ZCode 第一批（周五 21:00）于 21:04:35 **手动**领取。
- 2026-12-26 10:10 批次：WorkBuddy / Qoder 自动 `success` 各 +100；Trae 触发宽度守卫 `unknown` 未点击，随后手动 +50。当天下午的 dry-run 中 Trae 窗口已最大化，但客户端处于「IDE」布局，导航点落在标题栏 / 编辑器 → `unknown`、未点击。当晚用这些真实样本完成 Trae 校准、ZCode 适配器重写与循环加固（只做代码、离线测试与文档，未操作任何客户端界面）。

## 安装 / Install

**运行环境**：Linux + X11 桌面。Python 标准库，零第三方 Python 依赖（实测环境 Python 3.13）。自动领取额外需要本机系统工具：

- 必需：`xdotool`、`scrot`（Debian / Ubuntu：`sudo apt install xdotool scrot`）；
- 可选：`tesseract`（有则优先 OCR 文本识别，建议带 `eng` 与 `chi_sim` 语言包；缺失时自动回退到按钮区域的像素 / 颜色识别）。
- 看板 / 手动标记 / 提醒不依赖 X11 工具，但本项目只在 Linux X11 上做过实测（Wayland、macOS、Windows 未实测）；这些环境下自动领取不可用，会返回 `error` 或 `unknown`，不会乱点。

```bash
# 1) 获取代码后进入项目目录（本文以 ~/projects/ai-credits-hub 为例）
cd ~/projects/ai-credits-hub

# 2) 生成本地配置（从 config.example.json 复制；已有则不会覆盖）
python3 -m app init            # 等价于 cp config.example.json config.json

# 3) 编辑 config.json：把 tools.<id>.launch_command 改成本机客户端的可执行文件路径

# 4) 启动看板
python3 -m app serve           # http://127.0.0.1:8765/   （Ctrl+C 退出）
```

自动领取复用客户端自身的登录态：**请先在各客户端内由本人完成登录**（含短信 / 扫码 / 验证码），本工具不保存账号密码，也不会代为登录或绕过验证码。

## 使用 / Usage

```bash
python3 -m app serve                              # 看板（默认命令）；--no-browser 不自动开浏览器，--no-scheduler 不启动内置调度
python3 -m app status                             # 各工具本轮状态（--json 输出 JSON）
python3 -m app list                               # 已注册的适配器（自动领取列：已验证 / 未验证 / 不支持）
python3 -m app list --capabilities                # 全部适配器（含未注册骨架）的自动领取能力与验证情况
python3 -m app steps qoder-cn                     # 领取入口步骤
python3 -m app mark workbuddy                     # 手动标记已领
python3 -m app mark --undo workbuddy              # 撤销本轮标记，同时清空本轮点击台账
python3 -m app balance workbuddy 1234.5           # 手动录入余额（工具不会自动核验余额）
python3 -m app open qoder-cn                      # 一键打开客户端（需配置 launch_command / launch_url）
python3 -m app schedule                           # 查看提醒计划；--run 立即执行一次到期提醒（供 cron 调用）；--preview 领取调度计划
python3 -m app plan                               # 领取调度计划：下次运行、错过窗口补跑判定、进程冲突；--json；--dry-run 只识别
python3 -m app stats                              # 领取历史统计：按工具 / 按天、成功率、失败原因；--days 7 --json
python3 -m app export --format csv --out history.csv   # 导出领取 / 运行记录（脱敏；--format csv|json，--days N）
python3 -m app expiry                             # 临期 / 已到期积分清单；--hours 48 覆盖阈值；--json
python3 -m app wizard                             # 配置向导：逐项提问生成 config.json（不询问密码 / token）
python3 -m app wizard --check                     # 只读校验现有配置：错误 / 警告 / 提示清单（输出已脱敏）
python3 -m app wizard --example                   # 输出配置示例
python3 run.py <子命令>                           # 与 python3 -m app 等价，可在任意工作目录运行
```

### 自动领取命令 / Auto-claim CLI

```bash
python3 -m app claim workbuddy --dry-run --json   # 只导航 + 识别 + 截图，不点击、不写记录
python3 -m app claim workbuddy                    # 识别已领不重复点；未领才点一次并验证
python3 -m app claim --all                        # 依次处理 config 中 enabled 的工具（含 zcode）
python3 -m app claim workbuddy --retry-click      # 本轮已自动点击过且未验证成功时，允许再点一次
```

- **建议先 dry-run**：确认输出 `would_claim` / `already_claimed` 且 `clicked=false`，再执行真实领取。
- `--json` 输出 `{"dry_run": ..., "exit_code": ..., "results": [...]}`，每项含 `tool_id`、`status`、`message`、`detail`（`screenshots`、`method`、`recognized`、`actions`、`clicked`、`attempts` 等）。
- 退出码：`0` = 全部成功 / 识别为已领（含 dry-run 的 `would_claim`、批次型的 `not_open`）；`1` = 存在 `need_login` / `need_captcha` / `unknown` / `error` / `verify_failed`（其余工具照常处理）；`2` = 参数 / 配置 / 未知工具等用法错误。
- 单个工具的意外异常只记为该工具的 `error`，不中断 `--all` 里的其余工具。
- 证据截图保存在 `data/screenshots/<tool>-<时间戳>-<pre|state|recheck|after>.png`（`data/` 已在 `.gitignore` 中；截图可能含账号界面，不要提交或外传）。
- 识别结果写入本地记录 / 看板：`already_claimed` / `success` 记为 `source="auto"` 的领取记录；`need_login` / `need_captcha` / `unknown` / `error` 写入「需处理」并给出原因（名额用完 / 活动结束分别记为 `sold_out` / `unavailable`），不会重试。
- 结构化错误分类：每个非成功结果带 `detail.error = {code, category, retryable, label}`（如 `need_login`、`navigation_guard`、`rate_limited`、`lock_busy`、`timeout`、`window_changed`）；文本输出在状态行下方给出 `错误码：<code>（<label>，可稍后重试|需人工处理）` 与 `汇总：正常 / 需处理 / 未开放`，`--json` 另有 `by_code` 计数。「可重试」只用于点击之前的失败；领取点击本身**从不重试**。
- 进程锁：同一时间只允许一个领取进程（`data/claim.lock`）。被占用时按 `claim.lock_wait_seconds`（默认 `0` = 立即返回 `lock_busy`，不写入「需处理」）做有限的退避等待，拿到锁后重新确认是否已领。
- 时间预算：`claim.budget_seconds`（默认 120 秒；可用 `tools.<id>.ui_profile.budget_seconds` 覆盖）。导航点击与领取点击之前都会检查，超时即停（`reason_code=timeout`），不会在预算耗尽后才开始点击。
- 限流：截图识别到「请求过于频繁 / 操作过于频繁 / too many requests / rate limit / HTTP 429」等文案时判为 `rate_limited`，不点击。
- 外部命令超时：窗口 / 点击 / 截图 / OCR 命令分别有超时，环境变量 `AICH_COMMAND_TIMEOUT`（默认 10 秒）、`AICH_SCREENSHOT_TIMEOUT`（15 秒）、`AICH_OCR_TIMEOUT`（20 秒）可调；超时或无法启动都归为可重试错误。
- 退避重试（指数退避 + 抖动）只用于**幂等操作**：等锁、通知命令投递（`schedule.notify_retry`：`attempts` / `base_delay` / `max_delay` / `factor` / `jitter` / `budget`）。
- 脱敏：日志、`--json` 输出、通知载荷统一经过同一套脱敏（Bearer / Basic、JWT、常见厂商密钥前缀、`key=value` 形式的密钥、邮箱、手机号、16–19 位长数字、本机 home 路径）。
- 失败通知（默认关闭）：`schedule.notify_failure=true` 且配置了 `notify_command` 时，自动领取出现失败 / 需处理项会调用通知命令，每个失败工具一条，载荷以 JSON 写入标准输入（`event` / `tool` / `status` / `code` / `message` / `at`，已脱敏），`{event_id}` 形如 `failure:<工具>:<运行时刻>` 可用于去重。通知失败只记 warning，不影响领取结果。
- 定时：内置调度**只提醒不领取**。需要每天自动领取时用系统定时器调用一次性命令，例如（机器时区为 Asia/Shanghai 时；UTC 机器请换算，如 `10 2 * * *`）：

```cron
10 10 * * * cd ~/projects/ai-credits-hub && python3 run.py claim --all --json >> data/claim-cron.log 2>&1
```

## 配置 / Configuration

`config.json` 由 `config.example.json` 复制（`python3 -m app init`）；以 `_` 开头的键只是说明，程序忽略。示例（**全部为占位符，请改成自己机器上的路径**）：

```json
{
  "server": {"host": "127.0.0.1", "port": 8765, "open_browser": true},
  "default_refresh_time": "00:00",
  "schedule": {"enabled": true, "remind_at": "10:05", "catch_up": true, "open_dashboard": true, "open_clients": false},
  "tools": {
    "workbuddy": {"enabled": true, "launch_command": "/path/to/workbuddy", "expiry_days": null},
    "qoder-cn":  {"enabled": true, "launch_command": "/path/to/Qoder-CN/qoder-cn"},
    "trae-cn":  {"enabled": true, "launch_command": "/path/to/trae-cn/trae-cn"},
    "zcode":    {"enabled": true, "launch_command": "/path/to/zcode", "ui_profile": {}}
  }
}
```

- 顶层键：`data_file`、`log_file`、`server`（`host` / `port` / `open_browser`）、`default_refresh_time`、`adapter_modules`、`schedule`（`enabled`、`remind_at`、`remind_per_tool`、`catch_up`、`grace_minutes`、`tick_seconds`、`open_dashboard`、`open_clients`、`notify_command`、`dashboard_url`、`expiry_remind_hours`、`notify_failure`、`claim_at`、`claim_per_tool`、`claim_jitter_seconds`、`claim_catch_up`、`claim_grace_minutes`、`batch_offset_minutes`）、`claim`（`lock_wait_seconds`、`budget_seconds`）、`tools`。
- `tools.<id>`：`enabled`（`false` 时看板不显示、`--all` 不处理）、`launch_command`、`launch_args`、`launch_url`（http/https 时在浏览器打开）、`expiry_days`（正数 = 积分有效天数，用于到期提醒；`null` = 未知）、`expiry_remind_hours`（覆盖全局临期阈值，小时；`null` = 用 `schedule.expiry_remind_hours`）、`ui_profile`（对象，深合并覆盖适配器内置的相对比例 / 锚定像素 profile，换窗口尺寸或客户端版本后可微调坐标 / 阈值而无需改代码）。
- 路径相对项目目录解析，支持 `~` 与环境变量；`AICH_CONFIG` / `AICH_DATA_FILE` / `AICH_LOG_FILE` 可覆盖配置 / 数据 / 日志路径，`AI_CREDITS_TZ` 指定看板时区（默认 `Asia/Shanghai`）。
- `launch_command` 留空时看板只提示如何配置，不会报错。ZCode 的客户端日志目录可在 `tools.zcode.ui_profile.evidence` 关闭（`enabled=false`）或改指（`log_dir`）。
- 第二批三家（`codearts`、`minimax-code`、`aipy`）是未注册骨架，配置里写 `enabled=true` 不生效。
- 领取调度计划（`plan` 命令，只计算不执行）：`schedule.claim_at`（每日领取时刻，默认 `10:10`；空字符串 = 不为每日型工具排计划）、`claim_per_tool`（按工具覆盖，如 `{"trae-cn": "00:10"}`）、`claim_jitter_seconds`（下次运行再加 [0, N] 秒抖动，按「日期 + 工具」播种，同一天多次预览结果一致）、`claim_catch_up`（默认 `true`；设为 `false` 时，计划时刻之后运行过却仍未领的工具不再建议重跑，从未运行过的仍提示到点）、`claim_grace_minutes`（默认 `0` = 不设宽限期；`> 0` 时超过计划时刻这么多分钟就不再建议补跑）、`batch_offset_minutes`（批次型：批次开始后多少分钟，默认 5）。

## 功能 / Features

- 本地网页看板：今日状态、余额手动录入、刷新 / 下次可领、到期提醒、入口步骤；批次型活动显示「额度 / 下次批次」，不在可领取时段时显示「未开放」。第二轮加入：临期清单 / 领取统计 / 领取调度计划三个面板（只读接口 `/api/insights`），工具卡片按名称或 ID 搜索、按状态筛选、按默认顺序 / 状态 / 名称 / 到期时间排序，临期与已到期的卡片高亮并带文字标签；基础无障碍（跳转链接、表头 `scope`、输入与筛选控件的标签、键盘焦点样式）。
- 一键打开客户端：按 `config.json` 的 launch 命令；未配置时只提示。
- 标记已领 / 撤销，记录保存在本地 `data/`（JSON），不上传。
- 每日定时调度：到点提醒并打开看板 / 客户端（**只提醒不领取**）；批次型活动在每个批次开始时提醒一次；也可配合 cron / 任务计划调用 CLI。
- UI 自动领取（X11）：复用各客户端自身已登录状态，按窗口类 / 标题查找窗口、激活并最大化、按相对窗口比例导航、截图取证、识别状态、仅未领时点击一次并尝试验证。不保存密码、不读取 / 复制 cookie / token。
- 登录失效 / 验证码：立即停止并报告 `need_login` / `need_captcha`，不重试、绝不绕过验证码。
- 可靠性：结构化错误分类、领取进程锁与有限等待、单工具时间预算、限流终态、本地记录原子写入 + 损坏自动恢复（`.bak` 备份）、日志 / 输出 / 通知统一脱敏。
- 领取调度计划（`plan`）：下次运行时刻（跨天 / 跨月 / 跨年）、错过窗口的补跑判定、领取进程冲突检测、抖动；只计算与预览，不执行领取。
- 历史统计与导出（`stats` / `export`）：按工具 / 按天的次数、成功率、失败原因分布、连续领取天数；CSV（带 BOM、防公式注入）或 JSON，导出前脱敏。
- 临期清单（`expiry` 与看板面板）：按工具阈值列出即将 / 已到期的积分，按到期时间从近到远，分级为紧急（24 小时内）/ 临近（3 天内）/ 3 天以上，并显示本轮的到期提醒是否已发；看板面板的剩余时间每秒刷新，已到期的显示「已到期」。到期时间按「最近一次领取时刻 + 有效天数」估算，日切后不会消失。
- 各平台余额卡片：工具卡片上方一行显示每个平台的余额与单位、更新时间、来源；没有数据时显示「未知」。

## 自动领取实现说明 / Auto-claim implementation

### 状态识别（可插拔）

`app/automation.py` 把识别抽象为两层：

1. **OCR（有 tesseract 时优先）**：对按钮区域（或 profile 指定的 `extra_ocr_regions`）做 OCR，`classify_text()` 按关键词优先级分类：验证码 > 登录 > 已领取 > 名额用完 > 活动结束 > 可领取。「标题始终有 Claim 100 credits daily、按钮显示 Claimed today」时判为已领取。OCR 读到「可领」同样要过 `claimable_requirements`，否则 unknown。
2. **像素 / 颜色回退（无 OCR 或 OCR 未命中）**：`pixel_stats()` 用纯标准库解码 scrot 的 PNG，统计按钮区域 `mean_saturation`、`mean_luminance`、`luminance_std`、`color_ratio`、`green_ratio`、`dark_ratio`、`bright_ratio` 等。`classify_pixel()` 按 `claimed` / `claimable` 阈值逐项全部命中才返回对应状态，否则 `None`（`unknown`）。
   - 实测：WorkBuddy「Claim Now」、Qoder「Claim」、Trae「Check in」的未领按钮都是**黑底白字**，已领按钮都是**浅色底灰字**；三端均按真实样本的像素分布校准。
   - **正向锚点（必要条件）**：`button.claimable_requirements` 与 `button.claimed_requirements` 列出「目标界面确实打开着」的证据区域（WorkBuddy 卡片内绿色「100」、Trae 签到卡片头图）。像素规则（以及 OCR 的「可领」）只有在锚点全部命中时才生效，否则降级 `unknown`，杜绝把关闭状态下的相似底色当成按钮。
   - **正向已领证据**：`button.claimed_evidence` 在像素回退时先于主按钮区域检查，命中即判 `claimed`（WorkBuddy 领后卡片标题处的绿色 Claimed 徽标）。
   - WorkBuddy 2026-12-25 根因与修复：点击 Claim Now 实际领取成功，但卡片轮播自动切到下一张 Invite 卡片（黑色 Refer Now），原按钮区域统计仍命中旧 claimable 阈值 → `verify_failed`。现以绿色 Claimed 徽标为正向 `claimed_evidence`（bottom-left `[105,-168,175,-140]`：green=0.470 / color=0.496 / sat=0.467 / lum=0.735；其余样本 green=0.000），并以卡片内绿色「100」作为 `claimable_requirements`（bottom-left `[56,-146,98,-126]`：green=0.148 / color=0.174；Invite 卡片 0.000）。无徽标、无绿色「100」一律 `unknown`。
   - **终态**：`sold_out`（名额已用完）/ `unavailable`（活动已结束或暂不可领取）来自 OCR 文本（ZCode 客户端字符串表），一律不点击，看板「需处理」原因为此。
- 登录 / 验证码预检：只有登录 / 验证码区域**恰好**读到登录 / 验证码文案才停下（旧实现用真值判断，任何可分类文本都会误停，已修复并回归）。

**安全规则**：`unknown` 绝不点击；识别为已领不点击；`dry_run` 不点击领取；单次尝试（最多点击 1 次、验证 1 次，失败不重试、不重复点击）；领取后重新截图验证按钮变为已领，验证失败如实返回 `error` / `verify_failed`。

### 防重复领取与循环加固

自动领取循环（`claim --all` / 定时运行）在此之上增加多层兜底，全部有离线回归（`tests/test_loop_hardening.py`、`tests/test_automation.py`）：

- **本轮已领短路**：本地记录里当前领取周期已有记录 → 直接返回 `already_claimed`，不启动、不操作 GUI。
- **已领前置识别**（Trae 开启，`pre_recognize_claimed`）：激活后的第一张截图已显示 Claimed 且卡片打开锚点命中 → 连导航点击都不做（零点击）。
- **导航前守卫**：`navigation_guard`（窗口宽度偏离校准值）与 `layout_guard`（布局标识区域不符）都在**执行任何导航点击之前**返回 unknown。
- **点击前复核**：识别为可领后、点击前重新截图识别，仍是 claimable 才点击（防止轮播切卡 / 卡片关闭时点到别的按钮）；并核对窗口几何与激活时一致，窗口被移动、缩放或关闭即停止。
- **点击台账**（`clicks`）：每次真实领取点击都记录。同一领取周期内点击过且没有得到 success / already_claimed，再次 claim 只做「导航 + 识别」不再点击；界面仍显示可领时记为需处理（`repeat_click_blocked`），提示人工确认。确认未到账用 `claim <tool> --retry-click` 再点一次；`mark --undo <tool>` 撤销标记时一并清空台账。进入新周期后旧点击不再生效。
- **进程锁**：真实 claim 期间持有 `data/claim.lock`（`fcntl.flock`），另一个 claim 进程在运行时直接返回 error、不并发操作 GUI；dry-run 不加锁。
- **单工具异常隔离**：`claim --all` 中某个工具抛异常只记为该工具的 error，其余工具照常处理。
- **禁用点击开关**：`ui_profile.allow_claim_click=false` 的适配器识别为可领也只报告、不点击（ZCode 使用）。
- **看板与命令行同步**：看板进程常驻时，`claim` / `mark` 等命令行是另一个进程写同一个数据文件；每次读写前先比对磁盘内容，被其他进程改过就重新加载，看板无需重启即可显示命令行写入的领取记录，也不会用旧数据覆盖它。读取与写入之间的极小窗口内两个进程同时写仍是后写覆盖先写（未加跨进程文件锁）。

### 每适配器 profile（相对比例与锚定像素区域）

每个适配器类上带 `ui_profile`（见 `app/adapters/workbuddy.py`、`qoder_cn.py`、`trae_cn.py`、`zcode.py`）：窗口类 / 标题、导航步骤 `steps`、登录 / 验证码区域、按钮区域、OCR 语言与像素阈值。坐标支持两种形式：

- **相对窗口比例**（列表 `[x1, y1, x2, y2]` / 点击 `x,y`）：运行时按窗口宽高换算；导航步骤用这种形式（按最大化后的 1812 宽布局校准）。
- **锚定像素盒子**：`{"anchor": "bottom-left|top-center|top-right|top-left|...", "box": [x1, y1, x2, y2]}`，`box` 是相对锚点的像素偏移。用于固定像素布局（WorkBuddy 卡片贴左下、Qoder 弹窗按钮相对窗口水平居中、Trae 卡片贴右上），窗口宽度变化时仍能命中同一按钮区域；未写 `center` 时点击中心自动由解析后的区域中心计算。

可在 `config.json` 的 `tools.<id>.ui_profile` 做深合并覆盖（例如换窗口尺寸或客户端版本后微调坐标 / 阈值）。

**最大化几何等待**：`screen.activate_and_maximize()` 调 `xdotool windowsize` 后会轮询到宽度达到屏幕宽度且几何稳定（最多 2s）再返回，避免 xdotool 异步 resize 造成旧宽度坐标 / 截图错位。

**导航宽度守卫**：`automation.navigation_width_guard()` 检查 `profile.navigation_guard` 的 `calibrated_width` 与容差，窗口宽度明显偏离时返回 `unknown`（`method=navigation_guard`、`actions=[]`、`clicked=false`），不执行任何点击。Trae 配置 `calibrated_width=1812`、`max_width_deviation=0.02`：1045x727 现场布局并非 1812 的等比缩放（实测头像约在 `(535,143)`，菜单坐标未校准），因此守卫在导航前直接停止。

**布局守卫**：`automation.layout_guard_check()` 检查 `profile.layout_guard` 指定的布局标识区域（Trae：左上角 SOLO/IDE 切换控件的 SOLO 段，`top-left [10,9,50,31]`）。SOLO 布局下该段是绿色胶囊（green=0.211 / color=0.216 / sat=0.245），IDE 布局下 green=0.000 / color=0.000；不符即在导航前返回 `unknown`（`method=layout_guard`）。这解决了 2026-12-26 下午「宽度已到 1812 但客户端处于 IDE 布局、导航点落在编辑器」的问题。

### 实地校准记录（DISPLAY=:1，离线像素对比与回归）

| 工具 | 锚定按钮区域（实测像素盒） | 已领实测（lum / std / sat / dark / bright） | 未领实测（lum / std / sat / dark / bright） | 校准后像素规则要点 |
|---|---|---|---|---|
| WorkBuddy | `bottom-left` `[160,-96,256,-64]`（679 高 → x160..256, y583..615） | 0.930 / 0.065 / 0.000 / 0.000 / 0.923（浅灰底灰字） | 0.506 / 0.432 / 0.000 / 0.530 / 0.416（黑底白字 Claim Now） | claimed：lum 0.85..0.98 + std 0.02..0.12 + sat≤0.10 + color≤0.05 + dark≤0.01；claimable：lum 0.35..0.62 + std≥0.15 + dark≥0.35 + sat≤0.10，且必须命中绿色「100」锚点 |
| WorkBuddy（2026-12-25 领后） | 主按钮区（轮播已切 Invite 卡片 Refer Now） | 主按钮区 0.578 / 0.383 / 0.000 / 0.504 / 0.439（像可领，需正向证据）；标题区绿色 Claimed 徽标 green=0.470 / color=0.496 / sat=0.467 / lum=0.735 | 未领 / 已领 Buddy Station 同标题区 green=0.000 / color=0.000；绿色「100」区 green=0.148 / color=0.174，Invite 卡片 0.000 / 0.000 | `claimed_evidence` 绿色徽标 region `bottom-left [105,-168,175,-140]`：green≥0.25 + color≥0.25 + sat 0.25..0.80 + lum 0.55..0.90；`claimable_requirements` 绿色「100」region `bottom-left [56,-146,98,-126]`：green≥0.08 + color≥0.10 |
| Qoder CN | `top-center` `[163,380,243,410]`（1045 宽 → x686..766；1812 宽 → x1069..1149） | 0.690 / 0.184 / 0.010 / 0.000 / 0.265（灰色 Claimed） | 0.481 / 0.403 / 0.045 / 0.588 / 0.367（黑底白字 Claim） | claimed：lum 0.60..0.78 + std 0.05..0.30 + sat≤0.10 + color≤0.05 + dark≤0.02；claimable：lum 0.35..0.58 + std 0.20..0.50 + dark≥0.35 + sat≤0.10 |
| Trae CN | `top-right` `[-126,304,-16,335]`（1812 宽 → x1686..1796；1045 宽 → x919..1029） | 0.833 / 0.058 / 0.044 / 0.000 / 0.119（灰色 Claimed；2026-12-24 与 2026-12-26 样本逐项一致） | **0.335 / 0.251 / 0.098 / 0.823 / 0.136**（黑底白字 Check in，2026-12-26 真实样本） | claimed：lum 0.78..0.88 + std 0.02..0.12 + sat 0.02..0.10 + dark≤0.01 + color≤0.05；claimable：lum 0.24..0.44 + std 0.16..0.34 + sat≤0.16 + color≤0.05 + dark≥0.65 + bright 0.08..0.25；两者都必须命中卡片打开锚点 |

Trae 卡片打开锚点（卡片头图，`top-right [-238,54,-18,148]`）：卡片打开时（未领 1 张 + 已领 10 张，共 11 张不同现场图）lum=0.086 / std=0.153 / sat=0.729 / color=0.790 / dark=0.935 / bright=0.003 完全一致；卡片未打开的全部负样本 dark≤0.046、color≤0.001。规则：dark≥0.80 + color≥0.60 + bright≤0.05，同时作为 `claimed_requirements` 与 `claimable_requirements`。

Trae 负样本（全部判 `unknown`，且真实 claim 流程零领取点击）：导航未打开卡片时同区域探测到的右栏 / 编辑器灰底 `0.951/0.163/0.006/dark=0.028`、打开「Stop the running task?」对话框时 `0.723/0.124/0.006/dark=0.048`、旧 1045 宽误判样本 `0.928/0.046/0.004/dark=0.000`、2026-12-25 未领现场 pre / state 图 `0.951/0.163/…/0.028` 与 `0.951/0.051/…/0.000`、2026-12-26 06:54 IDE 布局 pre / state 图 `0.928/0.209/0.000/dark=0.057`（原始现场图实测；发布版样本该区域已打码为面板底色）。合成负样本同样 unknown：黑色按钮但卡片未打开、灰色 Claimed 像素但卡片未打开。

导航坐标（最大化 1812 宽）：WorkBuddy 左下头像 `(46,647)` → Buddy Station `(95,309)` → 第 1 个轮播点 `(32,605)`；Qoder 左栏头像 `(24,427)` → Rewards center `(150,360)`（弹窗等待 4s）；Trae 头像 `(613,17)` → Daily Check-in `(500,143)`（「SOLO」布局；领取按钮中心 `(1741,320)`）。Trae 的 `steps` 不含 `Escape`：客户端有运行中任务时 Escape 会弹出「Stop the running task?」确认框。

历史记录：2026-12-23 首次校准（WorkBuddy 1812x679；Qoder 1045x727 经浏览器已有登录态登录后校准；Trae 1812x727；当日三端均为已领状态）；2026-12-24 第一次未领日实测推翻了「可领 = 彩色」的推断；2026-12-25 WorkBuddy 领后验证误判修复、Trae 导航宽度守卫；2026-12-26 Trae 真实未领样本校准 + 布局守卫；2026-12-27 Trae 首次活体自动领取成功。

### ZCode Weekend Build（批次型适配器）

**时间窗**（Asia/Shanghai）：周五 21:00、周六 00:00 两批，每批 1 亿 GLM-5.4 tokens，限量。「当前批次」= 最近一次批次开始到下一次批次开始之间；可领取时段按第一批计划的 `ends_at` 推定为该周末之后的周一 09:00。不在时段内时 `claim zcode` 返回 `not_open`（不启动 GUI、不写记录、不算错误），看板显示「未开放」，调度在每个批次开始时提醒一次（可用 `schedule.remind_per_tool` 覆盖提醒时刻）。

**已领识别（权威信号）**：ZCode 桌面端自己的纯文本日志 `~/.zcode/v2/logs/YYYY-MM-DD.log` 会在每次账户余额查询后写一行 `billing/balance 请求完成 {…}`，其中 `payload.data.plans` 列出账户的计划。领取 Weekend Build 后这里出现名称为 `ZCODE WEEKEND BUILD` 的计划（第一批实测：`status=active`、`grant_units=100000000`、`period=one_time`、`starts_at=1798203875` 即 2026-12-25 21:04:35、`ends_at=1798419600` = 2026-12-28 01:00 UTC = 周一 09:00 Asia/Shanghai）。适配器据此判断当前批次是否已领：

- 一个计划归属哪个批次，取两个信号的并集：`plan_id` 的日期段（`zcode-v3-start-plan-1225-…`，周五日期 → 周五 21:00 批、周六日期 → 周六 00:00 批）与 `starts_at` 落在哪个批次区间；任一命中当前批次即视为已领（宁可多判已领，也不重复领取）。已领第一批不代表第二批已领。
- 以最近 10 天日志里最新的一条记录为准；目录不存在或没有记录时视为「无证据」，继续做界面巡检。
- 读取范围严格限定为该目录下文件名形如 `YYYY-MM-DD.log` 的日志，且只解析带 `billing/balance 请求完成` 标志的行；**不读取** `credentials.json`、`credential-secret`、`tasks-index.sqlite` 等任何凭据 / 数据库文件，不调用客户端的领取接口（`/api/v1/zcode-plan/billing/claim`，需要客户端凭据），输出里只保留计划名称 / 状态 / 时间戳 / 额度。

**活动卡片入口**（来自已安装客户端的界面字符串表 `manualClaimPlan.*`，只读核对，未新增任何 GUI 操作）：左下角横幅——aria「可领取的体验套餐 / Claimable trial plan」、标签「限时可领取 / Limited-time offer」、副标题「{model} 一次性额度 / {model} one-time bonus」、按钮「领取 / Claim」、「关闭活动 / Close offer」。点击「领取」先弹出确认票券（「开始时间 / Starts」「有效期至 / Valid until」），再点「开始体验 / Start using」才真正领取——**真实领取是两步点击**。结果文案：「{plan} 领取成功 / You now have access to {plan}」「该套餐已经领取过 / You have already claimed this plan」「今日领取名额已用完 / Today's claim quota has been exhausted」「活动已结束或套餐暂不可领取 / This offer has ended or is unavailable」「验证码校验失败，请重试 / Captcha verification failed」「请先登录后再领取 / Sign in before claiming this plan」。

**校准状态（如实说明）**：

- 已校准：窗口身份（`WM_CLASS="zcode","zcode"`、标题 `ZCode`，X 只读查询）；批次时间窗；客户端日志已领证据；上述界面文案作为 OCR 关键词（claimed / sold_out / unavailable / claimable / 登录 / 验证码）。
- **未校准、因此不编造**：活动卡片与确认弹窗的像素位置没有真实截图样本，`button.region` 保持 `None`、`pixel` 为空。`allow_claim_click=false`，且界面巡检始终以只识别模式运行：**任何情况下都不点击**。识别为可领时 dry-run 返回 `would_claim`、真实调用返回 `unknown` 并提示「请在 ZCode 左下角活动卡片手动领取本批次」。
- 2026-12-27 巡检结果为 `unknown`（客户端停在启动闪屏）：未点击、不重试，看板记为需处理。无 OCR（未安装 tesseract）时已领识别完全依赖日志证据。
- 需要真实样本时，在可领取时段运行 `python3 -m app claim zcode --dry-run`：会激活并最大化 ZCode 窗口、把 pre / state 截图留存在 `data/screenshots/`，供以后校准两个按钮盒。

**防重复领取**：① Hub 当前批次已有领取记录 → 直接 `already_claimed`；② 不在时段 → `not_open`；③ 日志显示当前批次已有计划 → `already_claimed`（记为 `source=auto` 并清除需处理）；④ 界面巡检永不点击，识别到已领 / 名额用完 / 活动结束 / 登录 / 验证码一律停下。真实点击台账同样适用于本适配器。

### 调度计划（`plan`，只计算与预览）

`python3 -m app plan`（别名 `preview`；`schedule --preview` 等价）对每个启用的工具给出：类型（每日 / 批次）、本轮计划时刻、状态与下次运行时刻。时间为看板时区（`AI_CREDITS_TZ`，默认 `Asia/Shanghai`）。状态含义：

| 状态 | 含义 | 是否列入「现在可运行」 |
|---|---|---|
| `claimed` 本轮已领 | 当前周期 / 批次内已有领取记录 | 否 |
| `scheduled` 未到点 | 早于计划时刻；下次运行 = 计划时刻 + 抖动 | 否 |
| `due` 到点待运行 | 已到计划时刻，且这个工具从没有运行记录 | 是 |
| `missed` 错过窗口，建议补跑 | 上次运行早于计划时刻；或计划时刻之后运行过但仍未领（没跑完，或上次是限流、锁被占用这类可重试错误） | 是 |
| `attention` 需人工处理 | 上次是需要人工处理的错误（登录 / 验证码 / 未校准等），或 `claim_catch_up=false` 下已运行过仍未领 | 否 |
| `expired` 已超过宽限期 | 晚于计划时刻超过 `claim_grace_minutes` | 否 |
| `not_open` 未开放 | 批次型活动不在可领取时段 | 否 |
| `unknown` 无法判断 | 每日型工具未设置计划时刻（`claim_at` 为空且无按工具覆盖） | 否 |

- **补跑判定**只依据本地 `runs` 记录（`claim` 的运行摘要：工具 / 状态 / 错误码，不含截图路径与 OCR 文本；dry-run 与全部未开放的运行不记录）。
- **冲突检测**用非阻塞试锁：`data/claim.lock` 被占用时显示「冲突」，提示不应再启动一次 `claim`。
- **`plan --dry-run`** 只对「现在可运行」的工具调用 `claim --dry-run`（导航 + 识别 + 截图，不点击、不落盘）；`plan` 本身从不启动客户端、不写记录。
- `plan` 不会自动触发领取：到点执行仍靠 cron 等外部定时器（见上文 cron 示例），计划里的「建议命令」只是提示。

### 第二批骨架（未注册）

| 平台 | 模块 | 来源等级 | 骨架内已有的纯函数 / 守卫 |
|---|---|---|---|
| 华为云码道 CodeArts | `app/adapters/codearts.py` | 官方已核实（华为云文档，更新 2026-11-27）；用户未登录、本机未装客户端、入口未实测 | `reward_for_plan()`、`activity_status()`（UTC+8 时间窗 upcoming / active / ended）、`claim_valid_until()`（当日 23:59:59）、`plan_action()`（登录 / 验证码 / 未校准停下；活动未开始 / 已结束、套餐不满足时即使识别为可领也不点击） |
| MiniMax Code | `app/adapters/minimax_code.py` | 社区 / 汇总一致，官方未直接核实；用户未登录、本机未发现 CLI、入口未实测；国内 / 国际版差异未核实 | `reward_for_streak_day()` / `cycle_rewards()`（按周累计 4000 建表）、`claim_valid_until()`（+30 天）、`plan_action()`（登录 / 验证码 / 未校准停下；国内 / 国际版未确认时即使已校准且识别为可领也不点击） |
| AiPy Pro 爱派 Trustoken | `app/adapters/aipy.py` | 社区来源，官方未核到；用户未登录、本机未装客户端、Linux 通用版未确认 | `checkin_window_status()` / `checkin_window_open()`（[08:00, 22:00)）、`quota_to_lingstones()`、`entry_reported_on()`（仅 Windows 有社区实测入口）、`plan_action()`（登录 / 验证码 / 未校准停下；时段未开放、当前平台入口未确认时即使识别为可领也不点击） |

三个模块都**故意不注册**，`claim()` 恒返回 `unknown`（不启动 GUI / CLI、不打开网页、不点击、不重试），源码里不出现任何读取本地数据或启动子进程的调用。AiPy Pro 爱派明确**禁止离线读取客户端 SQLite 提取 token** 的做法，本项目只走界面识别（`aipy.TOKEN_EXTRACTION_PROHIBITED`）。待本人登录、拿到真实未领 / 已领样本并校准后再注册启用（见「适配器开发」）。

自动领取能力如实标注（`python3 -m app list --capabilities`）：**已验证** = 在真实客户端上自动领取成功过（`workbuddy`、`qoder-cn`、`trae-cn`）；**未验证** = 有点击路径但没有真实成功样本（目前没有）；**不支持** = 不点击，只能手动领取后标记（`zcode` 设计上只识别不点击，以及这三个骨架）。每项都带一句话的验证情况（日期与结果），新适配器默认落为「未验证」，真实成功过才允许标「已验证」。第二批的现状、接入前验证清单与 TODO 见 [docs/batch2.md](docs/batch2.md)（该文件在本轮之前不存在，本轮按代码实际情况新建）。

## 已知限制与后续清单（2026-12-27，两轮迭代后）

- **看板做过无头浏览器的自动实测，但没有人工在真实设备上看过**。`python3 scripts/browser_check.py` 用本机 Chromium 无头执行看板页面的脚本（一套虚构的示例数据），在 1280px 与 390px 宽度下各 20 项全部通过：搜索（按 ID / 名称）、状态筛选、无匹配时的空状态、四种排序与还原、三个附加面板、余额卡片（含「未知」）、临期分级与提醒状态、每秒刷新的倒计时与「已到期」文案；两种宽度都没有横向溢出，390px 下各网格收为单列。截图由同一脚本对真实的本地 HTTP 服务（带 CSP 响应头）拍摄，并确认脚本在 CSP 下确实执行。**没有验证的**：读屏器、真实手机 / 平板、用工具量化的对比度、Tab 键的实际顺序；鼠标键盘之外的人工观感也只看过截图。不启用 JavaScript 时全部工具按默认顺序显示，筛选与排序不可用。
- **配置向导只用脚本化的假输入测试过**，没有在真实交互式终端里人工走一遍。`wizard` 逐项提问（每个工具：是否启用、启动命令、启动参数、积分有效天数；然后是领取时刻、提醒时刻、通知命令），直接回车沿用已有值；通知命令可能是含令牌的 webhook，所以已有的值不回显（回车 = 保留），输入看起来含密钥时只给提示。预览经脱敏，本模块不写日志。已有的 `config.json` 默认不覆盖（写到 `config.new.json`，`--force` 才覆盖），写入前需要确认（`--yes` 跳过）。非交互环境用 `--check` / `--example`，或 `--print` 只打印不写。
- **余额只能手动录入，工具从不核验**：没有任何适配器能自动读取余额；看板的余额卡片因此一律标「未核验」，未录入的显示「未知」，不会估算或伪造。`balance` 命令可带 `--unit`（默认取适配器声明：积分为「积分」，ZCode 为「tokens」）。
- **调度计划只计算与预览**（命令行 `plan` 与看板面板相同）：没有内置「到点自动执行领取」，也不会自动补跑；到点执行仍靠 cron / 任务计划调用 `claim --all`；`plan` 的输出还不能直接生成 cron / systemd 示例文本。
- **统计依赖本地记录**：`runs` 只保留最近 200 次运行，更早的无法统计；「成功」= 按钮区域变为已领取并通过验证，不核验余额。
- **到期时间是估算**（最近一次领取时刻 + 有效天数），不是客户端的真实到期时间；余额只能手动录入。
- **失败通知依赖外部命令**（如 `notify-send`），项目不内置通知渠道；只有 mock 测试，没有在真实桌面环境验证过投递。
- **可靠性功能只做过单元测试**：超时、限流、锁等待、损坏恢复等都有离线用例，但没有在真实客户端上刻意制造这些故障来验证。
- **第二批三家仍是未注册骨架**，不能自动领取；`scripts/` 目录不存在。接入前须完成 [docs/batch2.md](docs/batch2.md) 的验证清单。
- 下一轮建议：① 在真实浏览器里验证看板的新面板、筛选排序与无障碍（窄屏、键盘、读屏器），再补移动端细节；② 配置向导 + `plan` 输出转 cron / systemd 示例文本；③ 第二批接入（先确认 CodeArts 限时活动是否仍有效）。

## 边界与失败模式

- **仅支持 Linux X11**（依赖 `xdotool` / `scrot`）；Wayland、macOS、Windows 不可用，会返回 `error`（缺少工具）或 `unknown`。进程锁在非 POSIX 平台退化为无锁。
- **复用客户端已有登录态**；登录失效 / 验证码检测：Qoder 有像素 + OCR 登录预检；WorkBuddy / Trae / ZCode 的登录文本预检仅在 OCR 可用时生效，无 OCR 且登录失效时通常会落到 `unknown`（仍不会盲点），需人工处理。
- **验证码**：只在 OCR 可读出 captcha / 验证码等文本时识别；无 OCR 时若出现验证码会因无法识别而停在 `unknown`，不会尝试绕过或重试。
- **可领按钮像素阈值**：WorkBuddy、Qoder、Trae 的未领按钮均已由真实未领日截图实测校准（均为黑底白字）；Trae 的 claimable 只有 1 张未领样本 + 2026-12-27 一次活体成功，阈值取以实测值为中心的窄带，客户端改版 / 换主题 / 非预期 DPI 下可能落到 `unknown`（不盲点）。无 OCR 时只靠像素；可安装 tesseract 走 OCR 或调整 `ui_profile.button.pixel`。
- **验证范围**：领取后只验证按钮区域 / 正向证据变为 Claimed / 已领取（OCR 或像素）；**不做余额变化自动核验**（余额仍由看板手动录入）。「到账」以客户端界面为准，请不时自行核对余额。视觉 / 文案变化导致无法匹配时返回验证失败并保留前后截图；此时点击台账会阻止同一周期内再次自动点击。
- **窗口布局**：导航坐标按最大化后 1812 宽布局校准（WorkBuddy 1812x679，Qoder / Trae 1812x727；实测 1811 宽亦在容差内），按钮用锚定像素区域适配不同窗口宽度。Trae 额外要求客户端处于「SOLO」布局：宽度守卫与布局守卫都会在导航前返回 unknown 且零点击；2026-12-27 的首次全自动成功条件是**最大化 +「SOLO」布局 + 隐藏终端面板**（终端面板的具体影响未做对照实验，按实测成功条件写）。若 WM 无法最大化到目标宽度或客户端版本升级导致入口移动，需重新校准并更新 `ui_profile`（可用 `tools.<id>.ui_profile` 覆盖无需改代码）。
- **Qoder 边界**：若 pre 截图已打开 Rewards 弹窗，`Escape` 会先关闭弹窗，随后导航偶发未重开弹窗 → `unknown`（未点击）；从主界面再次 dry-run 可正常识别。
- **ZCode 边界**：已领识别依赖客户端日志——日志目录不存在、被清理或格式变化时视为无证据，适配器会做界面巡检并返回 `unknown`（不点击）；客户端未进入主界面（如停在启动闪屏）时同样 unknown；领取入口的实际关闭时刻与第二批的截止时刻未实测，按第一批 `ends_at` 推定；`claim zcode` 会激活并最大化 ZCode 窗口截图。
- **单次尝试**：每次 `claim` 每个工具最多点击一次领取并验证一次，任何失败都不重试；同一周期内再次运行默认只识别不点击（见点击台账）。
- **多进程写同一数据文件**：看板与命令行会互相同步磁盘内容，但读取与写入之间的极小窗口内两个进程同时写仍是后写覆盖先写（未加跨进程文件锁）；领取本身另有 `claim.lock` 进程锁，不会并发操作 GUI。

## FAQ

**为什么结果是 `unknown` / `claim --all` 退出码是 1？**
`unknown` 表示「无法可靠识别领取状态」，工具会**立即停下、绝不盲点**，并留存 `data/screenshots/` 的现场截图。`--all` 里只要有一个工具是 `need_login` / `need_captcha` / `unknown` / `error` / `verify_failed`，整体退出码就是 1，但其余工具照常处理——2026-12-27 就是三端 ok、ZCode unknown 导致退出码 1。处理方式：看截图与 `--json` 里的 `detail.method` / `detail.message`，排除下面的布局问题后重新 dry-run；确认未到账再手动领取或 `mark`。

**Trae 一直 unknown 怎么办？**
依次确认：① 窗口已最大化（宽度约 1812，`navigation_guard` 容差 ±2%）；② 客户端处于「SOLO」布局（左上角 SOLO/IDE 切换控件的 SOLO 段为绿色）；③ 终端面板已隐藏。2026-12-27 的首次全自动成功就是在这三个条件下；宽度不足或处于「IDE」布局时，守卫会在任何点击之前返回 unknown（`method=navigation_guard` / `layout_guard`）。客户端有运行中任务时不要手动按 Escape（会弹出「Stop the running task?」）。

**时间按哪个时区算？**
看板与批次计算默认按 **Asia/Shanghai**（`AI_CREDITS_TZ` 可改），与机器系统时区无关——云电脑 / 服务器常是 UTC，但「每日 10:00 刷新」、WorkBuddy / Trae 的 00:00 日切、ZCode 的周五 21:00 / 周六 00:00 都按上海时间。用 cron 定时领取时请按机器时区换算（UTC 机器上 10:10 上海 = 02:10）。

**会自动登录或帮我过验证码吗？**
不会。登录（含短信 / 扫码 / 验证码）必须由本人在客户端内完成；工具复用客户端已有登录态，遇到登录失效或验证码会立即停止并报告 `need_login` / `need_captcha`，不重试、不绕过，也不读取 / 复制 cookie / token / 凭据文件。

**余额会自动更新吗？领取后怎么确认到账？**
不会。余额只能手动录入（看板输入框或 `python3 -m app balance <tool> <数额>`）；自动领取只验证按钮区域变为「已领取」，**不核验余额变化**。请在客户端里自行核对，以客户端显示为准。

**会不会重复领取？**
多层防护：本轮已有领取记录直接短路；识别为已领不点；已领前置识别连导航都不做；点击前复核；单次尝试不重试；点击台账保证同一周期内不会自动点第二次（需 `--retry-click` 或 `mark --undo` 才会）。2026-12-27 WorkBuddy 进入时已领，工具识别后没有重复点击。

**看板一直开着，命令行领取后看板会更新吗？**
会。看板进程每次读写前都会比对磁盘上的数据文件，命令行（`claim` / `mark` / `balance`）写入后无需重启看板即可看到（2026-12-27 修复；此前看板会一直显示旧状态，且之后的写入会覆盖命令行写入的领取记录）。

**截图和数据存在哪里？会上传吗？**
全部在本地 `data/`（`credits.json` 领取记录 / 点击台账、`app.log`、`screenshots/` 证据截图），已被 `.gitignore` 排除；工具不上传任何数据。证据截图可能含账号界面，请勿提交或外传。随仓库发布的 `tests/samples/` 样本与 `docs/` 看板截图都已做隐私处理（见「测试」）。

**不想要自动点击，只要提醒可以吗？**
可以。内置调度本来就只提醒不领取；只要不运行 `claim` 即可。也可把某工具设为 `tools.<id>.enabled=false`，或给适配器配 `ui_profile.allow_claim_click=false`。

**第二批三家（CodeArts / MiniMax Code / AiPy Pro）怎么启用？**
目前是未注册骨架：配置里写 `enabled=true` 不生效，`claim()` 恒为 unknown。需要本人登录并安装客户端、留存真实未领 / 已领截图样本、按「适配器开发」校准并补测试后再注册；在此之前不会进入自动领取。

## 适配器开发 / Writing an adapter

在 `app/adapters/` 下新增模块，实现基类协议（或继承 `UiClaimAdapter` 并提供 `ui_profile`），在模块末尾 `register()` 即被自动发现，并补单元测试。没有真实样本不要编造像素阈值；未校准的骨架保持 unknown 且不注册，直到验证通过（见 `codearts.py` / `minimax_code.py` / `aipy.py` 的平台守卫与 `tests/test_batch2_skeletons.py` 的穷举检查）。批次型活动可覆盖 `claim_period(now)` / `window_open(now)` 以及 `amount_label` / `remind_at_period_start` / `claim_reminder_text` 类属性，替代每日周期语义（见 `zcode.py`）。外部适配器：在任意可导入模块中调用 `register()`，再把模块名加入 `config.json` 的 `adapter_modules` 或环境变量 `AICH_ADAPTER_MODULES`。

Add a module under app/adapters/, implement the base protocol (or UiClaimAdapter with a ui_profile), register it, and add unit tests. Do not invent pixel thresholds without real samples; keep uncalibrated skeletons at unknown and unregistered until verified.

## 测试 / Tests

```bash
python3 -m unittest discover -s tests        # 系统 python3 即可（标准库 unittest）
.venv/bin/python -m pytest -q               # 可选；项目内 .venv 带 pytest 9.2.0（.venv/ 已在 .gitignore）
```

2026-12-28 全量测试（第三轮迭代进行中）：**438 个用例全部通过**——`python3 -m unittest discover -s tests` → `Ran 438 tests ... OK`（约 25s）；`.venv/bin/python -m pytest -q` → `438 passed, 622 subtests passed`。全部离线：不启动 GUI、不调用 xdotool / scrot、不执行真实领取、不读取客户端凭据。

| 测试模块 | 用例数 | 覆盖 |
|---|---|---|
| `test_ui_calibration.py` | 43 | 截图样本离线回归（见下）+ 发布版样本隐私打码回归 |
| `test_automation.py` | 46 | 文本 / 像素分类与优先级、坐标换算、已领不点、登录 / 验证码停止、dry-run、单次不重试、unknown 不盲点、profile 合并；循环加固：终态不点击、OCR 可领必要条件、`claimed_requirements`、已领前置识别、布局守卫、点击前复核、几何核对、`allow_claim_click`、登录 / 验证码预检不误停 |
| `test_loop_hardening.py` | 20 | 点击台账（同周期再 claim 只识别、`--retry-click`、撤销清空、跨周期失效）、进程锁（互斥、dry-run 不加锁、异常收敛）、`--all` 单工具异常隔离、`not_open` 退出码 |
| `test_zcode.py` | 43 | 批次时间窗边界、日志证据解析（只读日期命名日志、只认 billing/balance 行、最新记录为准、回看窗口、不输出敏感字段）、字符串表文案分类、状态机穷举、巡检永不点击（含强行校准按钮盒）、Hub 批次型周期 / 提醒 / 短路与 CLI |
| `test_store.py` | 19 | 存储、原子写入、损坏恢复；多进程同步（命令行写入看板可见、看板写入不覆盖命令行领取记录、真实跨进程、运行期间损坏不隔离） |
| `test_reliability.py` | 52 | 退避重试（抖动、预算、不可重试异常、成功后清除错误）、错误分类、进程锁有限等待、时间预算与外部命令失败、限流终态与部分成功、本地记录损坏恢复、脱敏、通知命令（argv 构建、占位符脱敏、重试、命令不存在不重试） |
| `test_planning.py` | 16 | 调度计划：周期边界（刷新时刻 10:00 的工具）、到点 / 未到点、跨天 / 跨月 / 跨年、按工具覆盖与空 `claim_at`、批次偏移、补跑判定（可重试 / 需人工处理 / 关闭补跑 / 宽限期）、播种抖动、进程冲突、全部停用；CLI `plan` / `schedule --preview` 与 `plan --dry-run` 不落盘 |
| `test_stats.py` | 12 | 历史统计（空记录、成功率、连续天数、时间窗口、损坏记录跳过）、CSV / JSON 导出与防公式注入、新配置键校验、`expiry` 清单与按工具阈值（并驱动到期提醒）、失败通知默认关闭 / dry-run 与成功不通知 / 载荷脱敏 / 通知失败隔离 |
| `test_wizard.py` | 11 | 配置向导：回答生成合法配置、不询问密码、通知命令含密钥时只提示且终端不回显、已有的通知命令保留但不回显、只读校验的结果与脱敏、默认不覆盖已有配置、非法回答不写文件、非交互环境退出码 |
| `test_page_insights.py` | 7 | 余额卡片（单位 / 来源 / 未核验 / 未知，不伪造）、临期分级与提醒状态、每秒刷新的倒计时；看板附加面板：`/api/insights` 接口、三个面板与卡片临期高亮、空 / 已到期 / 进程冲突 / 读取失败状态（页面不 500）、全部停用；筛选排序工具栏与无障碍属性的静态检查（JS 只断言关键语句存在，**没有在浏览器里执行**） |
| `test_capabilities.py` | 4 | 自动领取能力标注（已验证只属于三个真实成功过的工具）、未注册骨架零副作用、推断规则、`list` / `list --capabilities` 输出 |
| `test_adapters.py` / `test_hub.py` / `test_cli.py` / `test_server.py` / `test_scheduler.py` / `test_core.py` / `test_config.py` | 22 / 17 / 24 / 23 / 22 / 20 / 14 | 注册表与元数据、用例层、CLI 输出与退出码、看板 API / 页面、调度提醒、领域核心、配置校验（含「配置示例不含本机真实路径 / 凭据」） |
| `test_batch2_skeletons.py` | 23 | 第二批三家骨架不进注册表、`claim()` 恒 unknown 零副作用、`plan_action` 穷举、各平台纯函数 |

`tests/test_ui_calibration.py` 的样本保存在 `tests/samples/`，是 `data/screenshots/` 现场原图的**打码副本**（命名规则 `<tool>-<日期>-<状态>[-<阶段>].png`）：发布前已遮盖账号头像、账号名（客户端打码的手机号）、积分余额与 Trae 对话正文（本地路径、聊天内容），填充为周边底色；识别所用的像素区域（按钮盒、卡片锚点、SOLO 胶囊等）一律未改动，因此 sha256 与本机原图不再一致，`SamplePrivacyRedactionTests` 保证打码框保持纯色且不与识别区域相交：

- `workbuddy-20261224-unclaimed.png` / `workbuddy-20261225-unclaimed.png`（2026-12-25 10:10 自动点击前的未领现场）/ `qoder-cn-20261224-unclaimed.png` / `trae-cn-20261226-unclaimed.png` → 必须识别为 `claimable`；
- `workbuddy-20261224-claimed.png` / `qoder-cn-20261224-claimed.png` / `trae-cn-20261224-claimed.png` / `trae-cn-20261226-claimed.png` → 必须识别为 `claimed`；WorkBuddy `workbuddy-20261225-claimed-after.png`（领后轮播切到 Invite 卡片 + 绿色 Claimed 徽标）→ `claimed`，移除徽标的合成负样本 → `unknown`；
- Trae 漏导航 / IDE 布局负样本 `trae-cn-20261224-missed-nav.png`、`trae-cn-20261225-missed-nav-pre.png`、`trae-cn-20261225-missed-nav.png`、`trae-cn-20261226-ide-layout-pre.png`、`trae-cn-20261226-ide-layout.png` → 必须 `unknown`，走真实 claim 流程零领取点击；
- 回归断言：阈值来源与实测像素一致；卡片打开锚点在所有打开样本上一致、在所有关闭样本上一致；黑色按钮但卡片未打开 / 灰色 Claimed 像素但卡片未打开 → unknown；真实未领样本完整流程 `success`（2 步导航 + 仅 1 次领取点击，落点 `(1741,320)`，点击前复核截图留证）；dry-run → `would_claim` 无领取点击；已领 → `already_claimed` 零点击；IDE 布局 → `layout_guard` 零点击；点击前卡片被关闭 → unknown 未点击；窗口几何变化 / 关闭 → error 零点击。
- 本机留存 `data/screenshots/` 时，另有 23 张 Trae 现场原图逐张参与回归（该目录不入库），其中包括 2026-12-27 活体成功的 pre / state / recheck / after 四张（离线识别结果与当日真实流程一致）。

## 目录 / Layout

`app/` 框架与看板（`hub.py` 用例层含防重复领取与进程锁、`core.py` 领域核心含批次型周期、`cli.py` / `server.py` / `page.py` / `store.py` / `scheduler.py` / `launcher.py` / `config.py`；`reliability.py` 错误分类与退避重试、`redact.py` 脱敏、`notify.py` 通知命令投递、`planning.py` 领取调度计划、`stats.py` 历史统计与导出），`app/automation.py` + `app/screen.py` 自动领取 / 截图识别层，`app/adapters/` 四个已实装适配器 `workbuddy.py` / `qoder_cn.py` / `trae_cn.py` / `zcode.py` + 第二批未注册安全骨架 `codearts.py`、`minimax_code.py`、`aipy.py`；`tests/` 测试（`tests/samples/` 打码后的离线校准样本）；`docs/` 看板截图（`screenshots/`）、`dashboard-20261227.png` 与 `batch2.md`（第二批现状与接入清单）；`scripts/browser_check.py` 看板的真实浏览器检查与截图工具（开发用，不在测试套件里，需要本机装有 Chromium）；`config.example.json` 配置示例；`run.py` 入口；`data/` 本地运行数据与证据截图（`credits.json` 领取记录 / 点击台账、`app.log`、`screenshots/`、`claim.lock`；已在 `.gitignore`，不入库）。

## 安全 / Security

不要把账号密码写进代码或 config；`config.json` 与 `data/` 已在 `.gitignore` 中。自动领取只通过客户端自身界面操作、复用客户端自身登录态，不读取 / 复制 cookie / token / 凭据文件，不绑卡 / 升级会员 / 搭代理，不绕过验证码；遇到登录失效 / 验证码立即停下，不重试；识别不确定（unknown）绝不点击；同一领取周期内不重复自动点击。ZCode 适配器只读取客户端自己的纯文本运行日志中的余额查询行来判断是否已领，不读取任何凭据 / 数据库文件，也不调用客户端的领取接口。AiPy Pro 爱派明确禁止离线读取客户端 SQLite 等本地数据提取 token / 凭证的做法，本项目只走界面识别；第二批三家骨架不执行任何 CLI 命令、不启动客户端。随仓库发布的截图（`docs/`、`tests/samples/`）已去除账号名 / 头像 / 余额等个人信息。Never put credentials in code or config.

## License

MIT, see LICENSE.
