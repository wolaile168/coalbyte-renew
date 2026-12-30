"""CoalByte 免费服务器续期（后端接口版）。

2026-12-30 核实（站点已改为全接口强制登录鉴权）：
- 所有 /api/* 现在都必须带 `Authorization: Bearer <Supabase access_token>`，
  不带或 token 过期会返回 401 {"success":false,"error":"Missing Authorization token"}
  或 {"success":false,"error":"Invalid or expired session"}；
  所以读到期、赚积分、续期之前都要先 login() 拿到会话。
- 前端续期走 POST /api/pelican/renew
  {serverId, email, serverType, turnstileToken}，需登录会话 access_token，
  扣 25 credits；面板到期读 GET /api/pelican/server?id=&email=（同样需 Bearer）。
  旧脚本直写 Supabase server_renewals_2.expires_at 写入成功但后端不认（面板到期不变），
  已废弃，不要再直写那张表。
- 登录仍走 Supabase GoTrue 密码授权（前端 bundle 里现抓 URL + anon key）：
  POST {supabase}/auth/v1/token?grant_type=password  {email, password}。

用法：
  只读核对后端到期：CB_SERVER_ID=... CB_EMAIL=... CB_PASSWORD=... python3 renew.py --check
  脚本赚积分：CB_SERVER_ID=... CB_EMAIL=... CB_PASSWORD=... python3 renew.py --earn
    （走 /api/quests/status + /api/quests/claim {action:checkin|quest|tier,id}，
     Bearer 会话鉴权，无 Turnstile。只领 status 里 claimable 的项。）
  真续期：另需 CB_TURNSTILE_TOKEN（面板过 Turnstile 后的一次性 token，
    5 分钟内单次有效、绑域名，不能复用/伪造），缺任一直接失败汇报，不假报成功。
"""

import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

BASE = "https://coalbyte.com"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:161.0) Gecko/20100101 Firefox/161.0"
SERVER_ID = os.environ.get("CB_SERVER_ID", "")
EMAIL = os.environ.get("CB_EMAIL", "")
SERVER_TYPE = os.environ.get("CB_SERVER_TYPE", "generic")
ACCESS_TOKEN = os.environ.get("CB_ACCESS_TOKEN", "")
PASSWORD = os.environ.get("CB_PASSWORD", "")
REFRESH_TOKEN = os.environ.get("CB_REFRESH_TOKEN", "")
TURNSTILE_TOKEN = os.environ.get("CB_TURNSTILE_TOKEN", "")
TG_TOKEN = os.environ.get("TG_BOT_TOKEN", "")
TG_CHAT = os.environ.get("TG_CHAT_ID", "")
BJ = timezone(timedelta(hours=8))

# 前端 bundle 抓不到时用的兜底（2026-12-30 从 /_next/static/chunks/5067-*.js 抄的公开 anon key）
SB_FALLBACK = (
    "https://qkizsksiasriyrifkimk.supabase.co",
    "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6InFraXpza3NpYXNyaXlyaWZraW1rIiwicm9sZSI6ImFub24iLCJpYXQiOjE3ODc1MDM3NjEsImV4cCI6MjEwMzA3OTc2MX0.hJSzbl1YtMiaSQr0lKc5pS-ey6eomF9nirpPfZF9qLc",
)
_SB_CACHE = None


def tg_send(text):
    if not TG_TOKEN or not TG_CHAT:
        return
    body = json.dumps({"chat_id": TG_CHAT, "text": text}).encode()
    req = urllib.request.Request(
        "https://api.telegram.org/bot" + TG_TOKEN + "/sendMessage",
        data=body, method="POST", headers={"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=15).read()
    except Exception as ex:
        print("TG notify failed: " + str(ex))


def mask(email):
    return email[0] + "****" + email[-1] if len(email) > 2 else email


def http(url, data=None, headers=None, timeout=30):
    hdrs = {"User-Agent": UA, "Accept": "application/json",
            "Accept-Language": "en-US,en;q=0.9", "X-CoalByte-Lang": "en"}
    if headers:
        hdrs.update(headers)
    body = None
    if data is not None:
        body = json.dumps(data).encode()
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=hdrs,
                                 method="POST" if body else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as ex:
        return ex.code, ex.read().decode("utf-8", "replace")


def supabase_config():
    """从前端 bundle 现抓 Supabase URL + anon key（不落盘、不打印），失败用兜底值。"""
    global _SB_CACHE
    if _SB_CACHE:
        return _SB_CACHE
    import re
    try:
        code, html = http(BASE + "/en/dashboard")
        chunks = re.findall(r"/_next/static/chunks/[^\"']+\.js", html)
        for ch in chunks:
            try:
                _, js = http(BASE + ch)
            except Exception:
                continue
            m = re.search(r"https://[a-z0-9]+\.supabase\.co", js)
            k = re.search(r"eyJ[A-Za-z0-9_.-]{50,}", js)
            if m and k:
                _SB_CACHE = (m.group(0), k.group(0))
                return _SB_CACHE
    except Exception as ex:
        print("supabase_config scrape failed: " + str(ex)[:120])
    print("supabase_config using built-in fallback")
    _SB_CACHE = SB_FALLBACK
    return _SB_CACHE


def login(force=False):
    """返回 access_token：优先现成 token，其次 refresh，最后密码登录。"""
    if ACCESS_TOKEN and not force:
        return ACCESS_TOKEN
    if not REFRESH_TOKEN and not PASSWORD:
        raise RuntimeError("missing CB_ACCESS_TOKEN/CB_REFRESH_TOKEN/CB_PASSWORD")
    sb, anon = supabase_config()
    grant = "refresh_token" if REFRESH_TOKEN else "password"
    payload = ({"refresh_token": REFRESH_TOKEN} if REFRESH_TOKEN
               else {"email": EMAIL, "password": PASSWORD})
    code, raw = http(sb + "/auth/v1/token?grant_type=" + grant, data=payload,
                     headers={"apikey": anon, "Authorization": "Bearer " + anon})
    try:
        resp = json.loads(raw) if raw.strip() else {}
    except Exception:
        resp = {}
    tok = resp.get("access_token") or ""
    if code != 200 or not tok:
        raise RuntimeError("login HTTP " + str(code) + " "
                           + str(resp.get("error_description")
                                 or resp.get("msg") or resp.get("error")
                                 or raw[:160]))
    return tok


def api(path, token, data=None):
    code, raw = http(BASE + path, data=data,
                     headers={"Authorization": "Bearer " + token})
    try:
        resp = json.loads(raw) if raw.strip() else {}
    except Exception:
        resp = {}
    return code, resp, raw


def status_summary(st):
    """一行状态摘要：签到 / 任务 / 通行证各有多少可领，方便看日志判断是不是真的没得领。"""
    parts = []
    ck = st.get("checkin") if isinstance(st.get("checkin"), dict) else {}
    if ck:
        seg = "checkin_done=" + str(bool(ck.get("checked_in_today"))).lower()
        if ck.get("next_day") is not None:
            seg += " next_day=" + str(ck.get("next_day"))
        if ck.get("streak") is not None:
            seg += " streak=" + str(ck.get("streak"))
        parts.append(seg)
    qs = [q for q in (st.get("quests") or []) if isinstance(q, dict)]
    if qs or "quests" in st:
        q_claim = sum(1 for q in qs if q.get("claimable") and not q.get("claimed"))
        q_done = sum(1 for q in qs if q.get("claimed"))
        parts.append("quests=" + str(len(qs)) + " claimable=" + str(q_claim)
                     + " claimed=" + str(q_done))
    bp = st.get("battlepass") if isinstance(st.get("battlepass"), dict) else {}
    if bp:
        tiers = [t for t in (bp.get("tiers") or []) if isinstance(t, dict)]
        t_claim = sum(1 for t in tiers if t.get("claimable") and not t.get("claimed"))
        t_done = sum(1 for t in tiers if t.get("claimed"))
        seg = "tiers=" + str(len(tiers)) + " claimable=" + str(t_claim) \
              + " claimed=" + str(t_done)
        if bp.get("xp") is not None:
            seg += " xp=" + str(bp.get("xp")) + "/" + str(bp.get("max_xp"))
        parts.append(seg)
    return "status: " + (" | ".join(parts) if parts else "(empty)")


def earn(token):
    """领所有 claimable 积分，返回 (balance, awarded_total)。"""
    code, st, raw = api("/api/quests/status", token)
    if code != 200 or not st.get("success"):
        raise RuntimeError("quests/status HTTP " + str(code) + " "
                           + str(st.get("error") or raw[:160]))
    print(status_summary(st))
    jobs = []
    checkin = st.get("checkin") or {}
    if isinstance(checkin, dict) and not checkin.get("checked_in_today"):
        jobs.append(("checkin", None))
    for q in st.get("quests") or []:
        if isinstance(q, dict) and q.get("claimable") and not q.get("claimed"):
            jobs.append(("quest", q.get("id")))
    for tr in (st.get("battlepass") or {}).get("tiers") or []:
        if isinstance(tr, dict) and tr.get("claimable") and not tr.get("claimed"):
            jobs.append(("tier", str(tr.get("tier"))))
    awarded = 0
    for action, qid in jobs:
        payload = {"action": action}
        if qid is not None:
            payload["id"] = qid
        code, resp, raw = api("/api/quests/claim", token, data=payload)
        got = int(resp.get("credits_awarded") or 0)
        print("claim " + action + ":" + str(qid) + " HTTP " + str(code)
              + " awarded=" + str(got)
              + ("" if resp.get("success")
                 else " err=" + str(resp.get("error") or raw[:120])))
        awarded += got
    code, bal, raw = api("/api/credits/balance", token)
    balance = bal.get("balance")
    print("balance=" + str(balance) + " awarded_total=" + str(awarded))
    return balance, awarded


def backend_renewal(token=None):
    """只读：后端认的到期（面板同源）。现在必须带登录会话 Bearer。"""
    url = (BASE + "/api/pelican/server?id=" + quote(SERVER_ID)
           + "&email=" + quote(EMAIL))
    headers = {"Authorization": "Bearer " + token} if token else None
    code, raw = http(url, headers=headers)
    if code != 200:
        raise RuntimeError("backend server HTTP " + str(code) + " " + raw[:200])
    server = (json.loads(raw) or {}).get("server") or {}
    return server, server.get("renewal") or {}


def main():
    if not SERVER_ID or not EMAIL:
        print("FAILED CB_SERVER_ID / CB_EMAIL not set")
        return 1
    now_bj = datetime.now(BJ).strftime("%Y-%m-%d %H:%M:%S")

    # 先登录：现在所有 /api/* 都要 Bearer，没有会话连到期都读不到
    token = ""
    login_err = ""
    try:
        token = login()
    except Exception as ex:
        login_err = str(ex)[:200]
        print("login failed: " + login_err)

    server, renewal, read_err = {}, {}, ""
    if token:
        try:
            server, renewal = backend_renewal(token)
        except Exception as ex:
            read_err = str(ex)[:300]
            # 现成的 CB_ACCESS_TOKEN 过期时，用密码 / refresh 重新登录一次再读
            if ACCESS_TOKEN and (PASSWORD or REFRESH_TOKEN):
                try:
                    token = login(force=True)
                    server, renewal = backend_renewal(token)
                    read_err = ""
                except Exception as ex2:
                    read_err = str(ex2)[:300]
            if read_err:
                print("backend read failed: " + read_err)
    else:
        read_err = login_err or "no session"

    exp_before = renewal.get("expiresAt") or renewal.get("expires_at") or ""
    exp_show = exp_before or "unknown"
    if server:
        print("backend status=" + str(server.get("status"))
              + " renewal_status=" + str(renewal.get("status"))
              + " canRenew=" + str(renewal.get("canRenew"))
              + " expiresAt=" + str(exp_before)
              + " remainingSeconds=" + str(renewal.get("remainingSeconds")))
    else:
        print("backend status unknown (read failed: " + read_err + ")")

    if "--check" in sys.argv:
        if not server:
            print("FAILED backend read: " + read_err)
            return 1
        print("CHECK ONLY no renewal submitted")
        return 0

    if "--earn" in sys.argv:
        if not token:
            err = "login failed: " + (login_err or "no token")
            print("FAILED earn: " + err[:300])
            tg_send("❌ CoalByte 赚积分失败\n👤 账号 " + mask(EMAIL)
                    + "\n⏱️ 后端到期 " + exp_show
                    + "\n⏱️ 运行时间 " + now_bj + "（北京时间）\n🔧 "
                    + err[:150])
            return 1
        try:
            balance, awarded = earn(token)
        except Exception as ex:
            print("FAILED earn: " + str(ex)[:300])
            tg_send("❌ CoalByte 赚积分失败\n👤 账号 " + mask(EMAIL)
                    + "\n⏱️ 后端到期 " + exp_show
                    + "\n⏱️ 运行时间 " + now_bj + "（北京时间）\n🔧 "
                    + str(ex)[:150])
            return 1
        print("EARN ONLY no renewal submitted")
        tg_send("🪙 CoalByte 赚积分\n💰 余额 " + str(balance)
                + " credits（本轮 +" + str(awarded) + "）\n⏱️ 后端到期 "
                + exp_show + "\n👤 账号 " + mask(EMAIL)
                + "\n⏱️ 运行时间 " + now_bj + "（北京时间）")
        return 0

    if not token or not TURNSTILE_TOKEN:
        last = ("missing login/CB_TURNSTILE_TOKEN; "
                "backend expiry unchanged " + exp_show)
        print("FAILED " + last)
        tg_send("❌ CoalByte 续期失败\n👤 账号 " + mask(EMAIL)
                + "\n⏱️ 运行时间 " + now_bj + "（北京时间）\n🔧 " + last[:150])
        return 1

    code, raw = http(BASE + "/api/pelican/renew",
                     data={"serverId": SERVER_ID, "email": EMAIL,
                           "serverType": SERVER_TYPE,
                           "turnstileToken": TURNSTILE_TOKEN},
                     headers={"Authorization": "Bearer " + token})
    try:
        resp = json.loads(raw) if raw.strip() else {}
    except Exception:
        resp = {}
    if code != 200 or not resp.get("success"):
        last = "renew HTTP " + str(code) + " " + str(
            resp.get("error_en") or resp.get("error") or raw[:200])
        print("FAILED " + last)
        tg_send("❌ CoalByte 续期失败\n👤 账号 " + mask(EMAIL)
                + "\n⏱️ 运行时间 " + now_bj + "（北京时间）\n🔧 " + last[:150])
        return 1

    _, renewal_after = backend_renewal(token)
    exp_after = renewal_after.get("expiresAt") or renewal_after.get("expires_at") or ""
    if not exp_after or exp_after <= exp_before:
        last = "renew accepted but backend expiry unchanged " + str(exp_after)
        print("FAILED " + last)
        tg_send("❌ CoalByte 续期失败\n👤 账号 " + mask(EMAIL)
                + "\n⏱️ 运行时间 " + now_bj + "（北京时间）\n🔧 " + last[:150])
        return 1

    print("OK expires=" + exp_after
          + " remainingSeconds=" + str(renewal_after.get("remainingSeconds"))
          + " balance=" + str(resp.get("new_balance")))
    tg_send("✅ CoalByte 续期成功\n⏱️ 后端到期 " + exp_after
            + "\n👤 账号 " + mask(EMAIL)
            + "\n⏱️ 运行时间 " + now_bj + "（北京时间）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
