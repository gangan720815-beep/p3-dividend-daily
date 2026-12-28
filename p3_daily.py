# -*- coding: utf-8 -*-
"""P3 每日信号：512890 K线 -> 重放 P3 状态机 -> 今日动作。

状态机（RSI(15) 32/77，三档 + 全卖 + 池 10 日部署）：
  RSI < 32  -> 每日买 150（RSI 首次下破 32 时起，现金池分 10 天部署）
  32-77     -> 每日买 100
  RSI > 77  -> 首次上穿日卖出全部；之后每日 50 入现金池

状态完全由价格历史决定：每次运行拉全量历史从头重放，
无需状态文件（幂等、自愈）。纯 stdlib，无第三方依赖。

用法：
  python p3_daily.py            # 在线拉取东财 K 线
  python p3_daily.py --offline  # 用 kline_512890.json 缓存
部署：GitHub Actions / Windows 计划任务 / WorkBuddy 定时任务均可。
"""
import json
import os
import sys
import urllib.request
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "kline_512890.json")
URL = ("https://push2his.eastmoney.com/api/qt/stock/kline/get?"
       "secid=1.512890&fields1=f1,f2,f3&fields2=f51,f52,f53&klt=101&fqt=1"
       "&beg=0&end=20500101&lmt=3000")

BUY_TH, SELL_TH = 32, 77
AMT_BUY, AMT_MID, AMT_OVER = 150, 100, 50
REDEPLOY_DAYS = 10

sys.stdout.reconfigure(encoding="utf-8")


def _parse(raw):
    return [(s.split(",")[0], float(s.split(",")[2]))
            for s in raw["data"]["klines"]]


def fetch_rows():
    req = urllib.request.Request(URL, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
        "Referer": "https://quote.eastmoney.com/"})
    raw = json.loads(urllib.request.urlopen(req, timeout=30).read().decode())
    return _parse(raw)


def offline_rows():
    with open(CACHE, encoding="utf-8") as f:
        return _parse(json.load(f))


def rsi_wilder(closes, period=15):
    n = len(closes)
    out = [None] * n
    if n <= period:
        return out
    ag = al = 0.0
    for i in range(1, period + 1):
        ch = closes[i] - closes[i - 1]
        ag += max(ch, 0.0)
        al += max(-ch, 0.0)
    ag /= period
    al /= period

    def val(a, l):
        return 100.0 if l == 0 else 100 - 100 / (1 + a / l)

    out[period] = val(ag, al)
    for i in range(period + 1, n):
        ch = closes[i] - closes[i - 1]
        ag = (ag * (period - 1) + max(ch, 0.0)) / period
        al = (al * (period - 1) + max(-ch, 0.0)) / period
        out[i] = val(ag, al)
    return out


def replay(rows, rsi):
    """逐日重放 P3 状态机，返回（最后一天快照，逐日历史记录）。"""
    shares = cash = invested = 0.0
    in_over = False
    redeploy_left = 0
    redeploy_q = 0.0
    snap = None
    hist = []
    for i in range(len(rows)):
        r = rsi[i]
        if r is None:
            continue
        d, close = rows[i]
        over = r > SELL_TH
        under = r < BUY_TH
        first_over = over and not in_over
        first_under = under and in_over
        sold = 0.0
        if first_over:
            in_over = True
            if shares > 0:
                sold = shares * close
                cash += sold
                shares = 0.0
        if first_under:
            in_over = False
            if cash > 0:
                redeploy_q = cash / float(REDEPLOY_DAYS)
                redeploy_left = REDEPLOY_DAYS
        amt = AMT_BUY if under else (AMT_OVER if over else AMT_MID)
        invested += amt
        redeploy_v = 0.0
        if redeploy_left > 0 and redeploy_q > 0:
            redeploy_v = min(redeploy_q, cash)
            if redeploy_v > 0:
                cash -= redeploy_v
                shares += redeploy_v / close
                redeploy_left -= 1
                if redeploy_left == 0:
                    redeploy_q = 0.0
        if under or not over:
            shares += amt / close
        else:
            cash += amt
        snap = {"d": d, "close": close, "rsi": r, "over": over,
                "under": under, "first_over": first_over, "sold": sold,
                "amt": amt, "redeploy_v": redeploy_v,
                "redeploy_left": redeploy_left, "shares": shares,
                "cash": cash, "invested": invested}
        hist.append({"d": d, "c": close, "r": round(r, 1),
                     "st": 2 if over else (1 if under else 0),
                     "a": amt, "s": round(sold), "rd": round(redeploy_v),
                     "sh": round(shares), "eq": round(shares * close + cash),
                     "inv": round(invested)})
    return snap, hist


def main():
    rows = offline_rows() if "--offline" in sys.argv else fetch_rows()
    rsi = rsi_wilder([c for _, c in rows])
    s, hist = replay(rows, rsi)
    if s is None:
        print("无有效 RSI（历史不足）")
        return
    today = datetime.now(timezone(timedelta(hours=8))).date().isoformat()
    eq = s["shares"] * s["close"] + s["cash"]
    print("== P3 每日信号 · 512890 红利低波 ==")
    print(f"bar {s['d']}  收盘 {s['close']:.3f}  RSI(15) {s['rsi']:.1f}"
          + ("" if s["d"] == today
             else f"  (注意：最新 bar 非今日 {today}，周末/节假日?)"))
    zone = ("超卖 <32" if s["under"]
            else ("超买 >77" if s["over"] else "中性 32-77"))
    print(f"状态 {zone}")
    acts = []
    if s["first_over"]:
        acts.append(f"卖出全部 ≈ {s['sold']:,.0f} 元入池" if s["sold"] > 0
                    else "空仓中，无需卖出")
        acts.append("今日 50 元入池")
    elif s["over"]:
        acts.append("今日 50 元入池")
    else:
        acts.append(f"今日买入 {s['amt']:.0f} 元")
    if s["redeploy_v"] > 0:
        acts.append(f"池部署第 {REDEPLOY_DAYS - s['redeploy_left']}"
                    f"/{REDEPLOY_DAYS} 天 ≈ {s['redeploy_v']:,.0f} 元")
    print("动作 " + "；".join(acts))
    print(f"快照 持仓 {s['shares']:,.0f} 份 ≈ {s['shares'] * s['close']:,.0f} 元"
          f" | 池 {s['cash']:,.0f} 元 | 总权益 {eq:,.0f} 元")
    print(f"累计投入 {s['invested']:,.0f} 元  资金倍数 {eq / s['invested']:.3f}")
    payload = {"updated": datetime.now(timezone(timedelta(hours=8)))
               .strftime("%Y-%m-%d %H:%M"),
               "bar": s["d"], "days": hist}
    with open(os.path.join(HERE, "data.json"), "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
    print(f"JSON 已写入 data.json（{len(hist)} 个交易日）")


if __name__ == "__main__":
    main()
