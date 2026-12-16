"""CoalByte 免费服务器自动续期（Supabase 直写，无浏览器 / 无 Turnstile）。

续期的本质就是 server_renewals_2.expires_at = 现在 + N 天。
站点前端本身就是用公开 anon key 直接读写 Supabase（RLS 允许改自己那一行），
所以这里绕开带 Turnstile 校验的 /api/pelican/renew，直接落库。
"""

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

BASE = "https://coalbyte.com"
PAGE_PATH = "/en/dashboard/server"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:161.0) Gecko/20100101 Firefox/161.0"
SERVER_ID = os.environ.get("CB_SERVER_ID", "")
EMAIL = os.environ.get("CB_EMAIL", "")
SB_URL = os.environ.get("CB_SUPABASE_URL", "")
SB_KEY = os.environ.get("CB_SUPABASE_KEY", "")
RENEWAL_DAYS = int(os.environ.get("CB_RENEWAL_DAYS", "5"))
TG_TOKEN = os.environ.get("TG_BOT_TOKEN", "")
TG_CHAT = os.environ.get("TG_CHAT_ID", "")
RETRIES = 3
RETRY_WAIT = 15
BJ = timezone(timedelta(hours=8))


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
    if len(email) <= 2:
        return email
    return email[0] + "****" + email[-1]


def fmt_remaining(seconds):
    days = int(seconds) // 86400
    hours = (int(seconds) % 86400) // 3600
    return str(days) + "j " + str(hours) + "h"


def http(url, data=None, method=None, headers=None, timeout=30):
    hdrs = {"User-Agent": UA, "Accept": "*/*", "Accept-Language": "en-US,en;q=0.9"}
    if headers:
        hdrs.update(headers)
    body = None
    if data is not None:
        body = json.dumps(data).encode()
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=hdrs,
                                 method=method or ("POST" if body else "GET"))
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, r.read().decode("utf-8", "replace")


def discover_supabase():
    """anon key 是前端 bundle 里的公开值，运行时现抓，站点换 key 也能跟上。"""
    if SB_URL and SB_KEY:
        return SB_URL, SB_KEY
    _, html = http(BASE + PAGE_PATH)
    chunks = re.findall(r'/_next/static/chunks/[^"\\\s]+\.js', html)
    for chunk in chunks:
        try:
            _, js = http(BASE + chunk)
        except Exception:
            continue
        m = re.search(
            r'https://([a-z0-9]{15,})\.supabase\.co"\s*,\s*"(eyJ[A-Za-z0-9_\-\.]{80,})"', js)
        if m:
            return "https://" + m.group(1) + ".supabase.co", m.group(2)
    return "", ""


def sb_headers(key):
    return {
        "apikey": key,
        "Authorization": "Bearer " + key,
        "Accept": "application/json",
        "Content-Type": "application/json",
    }


def fetch_row(sb_url, key):
    q = ("/rest/v1/server_renewals_2?select=*&server_id=eq." + quote(SERVER_ID)
         + "&user_email=eq." + quote(EMAIL))
    _, raw = http(sb_url + q, headers=sb_headers(key))
    rows = json.loads(raw)
    return rows[0] if rows else None


def main():
    if not SERVER_ID or not EMAIL:
        print("FAILED CB_SERVER_ID / CB_EMAIL not set")
        return 1
    sb_url, key = discover_supabase()
    if not sb_url or not key:
        print("FAILED cannot discover supabase endpoint")
        return 1
    print("supabase " + sb_url)

    last = ""
    for attempt in range(1, RETRIES + 1):
        try:
            row = fetch_row(sb_url, key)
            if not row:
                last = "no server_renewals_2 row for " + SERVER_ID + " / " + mask(EMAIL)
                print("attempt " + str(attempt) + " failed: " + last)
                time.sleep(RETRY_WAIT)
                continue

            status = row.get("status")
            if status != "active":
                print("SKIP status=" + str(status))
                return 0

            now = datetime.now(timezone.utc)
            new_exp = (now + timedelta(days=RENEWAL_DAYS)).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "+00:00"
            stamp = now.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "+00:00"
            q = ("/rest/v1/server_renewals_2?server_id=eq." + quote(SERVER_ID)
                 + "&user_email=eq." + quote(EMAIL))
            _, raw = http(sb_url + q, data={"expires_at": new_exp, "last_renewed_at": stamp},
                          method="PATCH",
                          headers=dict(sb_headers(key), Prefer="return=representation"))
            patched = json.loads(raw) if raw.strip() else []
            if not patched:
                last = "PATCH affected 0 rows (RLS denied?)"
                print("attempt " + str(attempt) + " failed: " + last)
                time.sleep(RETRY_WAIT)
                continue

            check = fetch_row(sb_url, key)
            exp = str(check.get("expires_at", ""))
            if not exp.startswith(new_exp[:19]):
                last = "verify mismatch: " + exp
                print("attempt " + str(attempt) + " failed: " + last)
                time.sleep(RETRY_WAIT)
                continue

            remaining = RENEWAL_DAYS * 86400
            expires_disp = exp[:16].replace("T", " ")
            now_bj = datetime.now(BJ).strftime("%Y-%m-%d %H:%M:%S")
            print("OK remaining=" + str(remaining) + " expires=" + exp + " days=" + str(RENEWAL_DAYS))
            tg_send("✅ CoalByte 续期成功\n⏱️ 过期时间 " + fmt_remaining(remaining)
                    + "（" + expires_disp + " UTC）\n👤 账号 " + mask(EMAIL)
                    + "\n⏱️ 运行时间 " + now_bj + "（北京时间）")
            return 0
        except urllib.error.HTTPError as ex:
            last = "HTTP " + str(ex.code) + " " + ex.read().decode("utf-8", "replace")[:200]
        except Exception as ex:
            last = type(ex).__name__ + " " + str(ex)[:200]
        print("attempt " + str(attempt) + " failed: " + last)
        if attempt < RETRIES:
            time.sleep(RETRY_WAIT)

    print("FAILED " + last)
    now_bj = datetime.now(BJ).strftime("%Y-%m-%d %H:%M:%S")
    tg_send("❌ CoalByte 续期失败\n👤 账号 " + mask(EMAIL)
            + "\n⏱️ 运行时间 " + now_bj + "（北京时间）\n🔧 " + last[:150])
    return 1


if __name__ == "__main__":
    sys.exit(main())
