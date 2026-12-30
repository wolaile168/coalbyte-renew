# coalbyte-renew

GitHub Actions 自动登录 CoalByte 账号并领取每日签到 / 任务 / 通行证积分（credits），
攒够积分后在面板里手动续期服务器（续期按钮带 Cloudflare Turnstile，无法无人值守）。

> 2026-12-30 更新：站点所有 `/api/*` 接口改为**强制登录鉴权**（`Authorization: Bearer <Supabase access_token>`），
> 旧版脚本先匿名读 `/api/pelican/server` 再登录，会直接 401 `Missing Authorization token`。
> 现在脚本先登录（Supabase 密码授权），再用同一个会话读到期、领积分、续期。

## 流程

1. `login()`：从前端 bundle 现抓 Supabase URL + anon key（抓不到用内置兜底值），
   用 `CB_EMAIL` + `CB_PASSWORD` 走 `POST {supabase}/auth/v1/token?grant_type=password` 拿 access_token。
2. 读后端到期：`GET /api/pelican/server?id=&email=`（带 Bearer）。
3. 领积分（`--earn`）：`GET /api/quests/status` → 先打印一行状态摘要
   （`status: checkin_done=true next_day=3 | quests=5 claimable=0 claimed=2 | tiers=3 claimable=1 claimed=0 xp=120/1000`）
   → 对 status 里 `claimable` 的项调 `POST /api/quests/claim {action: checkin|quest|tier, id}` → `GET /api/credits/balance`。
4. 真续期（不带 `--earn/--check`）：需要额外的 `CB_TURNSTILE_TOKEN`（浏览器过一次 Turnstile 得到的一次性 token），
   调 `POST /api/pelican/renew`，并核对后端到期是否真的变了。

## 变量填写

在仓库 `Settings → Secrets and variables → Actions → New repository secret` 添加：

| Secret 名 | 值 | 说明 |
|---|---|---|
| `CB_SERVER_ID` | 地址栏 `coalbyte.com/en/dashboard/server?id=` 后面的值 | 服务器 ID |
| `CB_EMAIL` | 注册邮箱 | 登录用 |
| `CB_PASSWORD` | 登录密码 | 登录用（Supabase 密码授权） |
| `TG_BOT_TOKEN` | Telegram Bot Token | `@BotFather` 创建机器人获取，留空不发通知 |
| `TG_CHAT_ID` | 接收通知的 Chat ID | 用户或群组的 chat id，留空不发通知 |

可选：

| Secret 名 | 说明 |
|---|---|
| `CB_ACCESS_TOKEN` | 直接给一个 Supabase access_token（约 1 小时过期；过期后若填了 `CB_PASSWORD` 会自动重新登录） |
| `CB_REFRESH_TOKEN` | Supabase refresh_token，优先于密码登录 |
| `CB_TURNSTILE_TOKEN` | 仅手动触发真续期时用，一次性、5 分钟有效 |
| `CB_SERVER_TYPE` | 续期时提交的 serverType，默认 `generic` |

`GITHUB_TOKEN` 由 Actions 自动提供，无需手动填。

## 本地运行

```bash
# 只读核对后端到期（需要能登录）
CB_SERVER_ID=xxx CB_EMAIL=xxx CB_PASSWORD=xxx python renew.py --check

# 领取今日积分
CB_SERVER_ID=xxx CB_EMAIL=xxx CB_PASSWORD=xxx python renew.py --earn
```

只依赖标准库，Python 3.9+ 即可。

## 常见问题

| 日志 | 原因 | 处理 |
|---|---|---|
| `login failed: login HTTP 400 Invalid login credentials` | 邮箱/密码错误，或账号开了 2FA | 检查 `CB_EMAIL`/`CB_PASSWORD`；开了 2FA 的账号无法用密码授权，改用 `CB_ACCESS_TOKEN`（从浏览器 localStorage 的 `sb-*-auth-token` 里取 `access_token`） |
| `backend read failed: backend server HTTP 401 ... Invalid or expired session` | token 过期且没填密码/refresh 兜底 | 填 `CB_PASSWORD`，或更新 `CB_ACCESS_TOKEN` |
| `quests/status HTTP 401 ...` | 会话失效 | 同上 |
| 每天都是 `awarded=0` | 当天已签到 / 任务还没完成 | 正常，任务积分需要完成对应动作（如绑定 Discord 等） |
| `renew accepted but backend expiry unchanged` | 续期接口返回成功但后端到期没变 | 不要直写 Supabase 表（后端不认），到面板确认 |
