#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""给 quant_status_web.py 加 /api/live 单标的实时报价接口（v7.5.27）。
幂等：已打过补丁则跳过。部署：python3 patch_live_api.py && sudo -n systemctl restart quant-status-web
"""
import os
import shutil
import sys
import time

PATH = os.path.expanduser("~/ai-quant/scripts/quant_status_web.py")
src = open(PATH, encoding="utf-8").read()
if "/api/live" in src:
    print("already patched")
    sys.exit(0)

BLOCK = '''
# ---- /api/live：单标的实时报价（v7.5.27，stock_predict GUI 实时K线用）----
# 读 intraday_all.db 最新快照；超过 LIVE_FRESH_S 且市场开市 → 按该市场
# 多源链**单标的按需补拉**（写回 quotes/ticks），闭市返回旧快照+closed。
# 每标的 LIVE_REFETCH_S 内进程缓存防抖 + 全局锁防并发踩踏。
import threading as _live_th
from datetime import timezone as _live_tz

LIVE_LOCK = _live_th.Lock()
LIVE_MEM = {}                 # code -> (time.time(), payload)
LIVE_FRESH_S = 8.0            # DB 快照新鲜阈值（cron 5 分钟，盘中按需补拉）
LIVE_REFETCH_S = 3.0          # 单标的按需补拉最小间隔


def _live_split(code):
    for pre, mk in (("us:", "us"), ("hk:", "hk"),
                    ("fut:", "fut"), ("crypto:", "crypto")):
        if code.startswith(pre):
            return mk, code[len(pre):]
    return None, None


def _live_row_payload(code, market, sym, r, fresh, closed=False):
    ts = r["ts"] or ""
    try:
        age = (datetime.now() - datetime.fromisoformat(ts)).total_seconds()
    except ValueError:
        age = -1.0
    return {"code": code, "market": market, "symbol": sym,
            "ts": ts,
            "ts_utc": datetime.now(_live_tz.utc).strftime("%Y-%m-%dT%H:%M:%S"),
            "trade_date": r["trade_date"], "name": r["name"] or sym,
            "last": r["last"], "open": r["open"], "high": r["high"],
            "low": r["low"], "prev": r["prev"], "volume": r["volume"],
            "amount": r["amount"], "source": r["source"],
            "age_s": round(age, 1), "fresh": bool(fresh),
            "closed": bool(closed)}


def live_quote(code):
    if BASE_DIR not in sys.path:
        sys.path.insert(0, BASE_DIR)
    from data import intraday_multi as im
    code = (code or "").strip()
    market, sym = _live_split(code)
    if not market or not sym:
        return {"error": "code 需 us:AAPL / hk:00700 / fut:RB0 / crypto:BTC/USDT"}
    now = time.time()
    hit = LIVE_MEM.get(code)
    if hit and now - hit[0] < LIVE_REFETCH_S:
        return hit[1]
    con = im.db()
    con.row_factory = __import__("sqlite3").Row
    try:
        row = con.execute(
            "SELECT * FROM quotes WHERE market=? AND code=?",
            (market, sym)).fetchone()
    finally:
        con.close()
    if row is not None:
        try:
            age = (datetime.now()
                   - datetime.fromisoformat(row["ts"])).total_seconds()
        except ValueError:
            age = 1e9
        if age <= LIVE_FRESH_S:
            p = _live_row_payload(code, market, sym, row, True)
            LIVE_MEM[code] = (now, p)
            return p
    if not im.market_open(market):
        if row is not None:
            p = _live_row_payload(code, market, sym, row, False, closed=True)
            LIVE_MEM[code] = (now, p)
            return p
        return {"error": "market closed, no snapshot", "closed": True}
    with LIVE_LOCK:
        hit = LIVE_MEM.get(code)
        if hit and time.time() - hit[0] < LIVE_REFETCH_S:
            return hit[1]
        got, used, errs = {}, "", []
        for name, fn in (im.CHAINS.get(market) or []):
            try:
                got = fn([{"code": sym}]) or {}
            except Exception as e:            # noqa: BLE001
                errs.append(f"{name}:{str(e)[:60]}")
                continue
            q = got.get(sym)
            if q and (q.get("last") or 0) > 0:
                used = name
                break
        if not used:
            if row is not None:               # 源全挂 → 旧快照兜底
                p = _live_row_payload(code, market, sym, row, False)
                LIVE_MEM[code] = (time.time(), p)
                return p
            return {"error": "all sources failed: " + "; ".join(errs)[:200]}
        q = got[sym]
        ts = datetime.now().isoformat(timespec="seconds")
        td = im.trade_date(market)
        con = im.db()
        con.row_factory = __import__("sqlite3").Row
        try:
            con.execute(
                "INSERT OR REPLACE INTO quotes(market,code,name,ts,trade_date,"
                "last,open,high,low,prev,volume,amount,source) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (market, sym, q.get("name") or (row["name"] if row else ""),
                 ts, td, q["last"], q.get("open") or 0, q.get("high") or 0,
                 q.get("low") or 0, q.get("prev") or 0,
                 q.get("volume") or 0, q.get("amount") or 0, used))
            con.execute(
                "INSERT OR REPLACE INTO ticks(market,code,ts,last,volume) "
                "VALUES(?,?,?,?,?)",
                (market, sym, ts, q["last"], q.get("volume") or 0))
            con.commit()
            row2 = con.execute(
                "SELECT * FROM quotes WHERE market=? AND code=?",
                (market, sym)).fetchone()
        finally:
            con.close()
        p = _live_row_payload(code, market, sym, row2, True)
        LIVE_MEM[code] = (time.time(), p)
        return p


'''

anchor1 = "def intraday_snapshot():"
assert src.count(anchor1) == 1, "anchor1 not unique"
src = src.replace(anchor1, BLOCK.lstrip("\n") + anchor1, 1)

anchor2 = ('            elif path == "/api/intraday":\n'
           '                self._json(intraday_snapshot())\n')
assert src.count(anchor2) == 1, "anchor2 not unique"
src = src.replace(
    anchor2,
    anchor2 + ('            elif path == "/api/live":\n'
               '                qs = parse_qs(parsed.query)\n'
               '                self._json(live_quote(qs.get("code", [""])[0]))\n'),
    1)

bak = PATH + ".bak_live_" + time.strftime("%Y%m%d_%H%M%S")
shutil.copy2(PATH, bak)
with open(PATH, "w", encoding="utf-8") as f:
    f.write(src)
print("patched, backup:", bak)