#!/usr/bin/env python3
"""盘中每 30 分钟自动刷新扫描结果。

交易时段内按固定时点运行 scan.py：
    09:35 / 10:05 / 10:35 / 11:05
    13:05 / 13:35 / 14:05 / 14:35 / 15:05

用法:
    python3 intraday_scheduler.py          # 常驻，自动等到下一个时点
    python3 intraday_scheduler.py --once   # 立即跑一次后退出（可配 cron）
    python3 intraday_scheduler.py --no-now # 常驻，但启动时不立即跑
"""
import argparse
import os
import re
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

BASE = os.path.dirname(os.path.abspath(__file__))
TZ = ZoneInfo("Asia/Shanghai")
SLOTS = [(9, 35), (10, 5), (10, 35), (11, 5),
         (13, 5), (13, 35), (14, 5), (14, 35), (15, 5)]
LOG_DIR = os.path.join(BASE, "logs")


def log(msg):
    os.makedirs(LOG_DIR, exist_ok=True)
    line = f"[{datetime.now(TZ):%Y-%m-%d %H:%M:%S}] {msg}"
    print(line, flush=True)
    with open(os.path.join(LOG_DIR, "intraday.log"), "a", encoding="utf-8") as f:
        f.write(line + "\n")


def is_trading_day(now):
    """用上证指数最新快照日期判断当天是否开市；失败时不阻断。"""
    try:
        req = urllib.request.Request(
            "https://qt.gtimg.cn/q=sh000001",
            headers={"User-Agent": "Mozilla/5.0"})
        txt = urllib.request.urlopen(req, timeout=8).read().decode("gbk", errors="ignore")
        m = re.search(r"~(\d{14})~", txt)
        return bool(m) and m.group(1)[:8] == now.strftime("%Y%m%d")
    except Exception:
        return True


def run_scan(reason):
    now = datetime.now(TZ)
    if not is_trading_day(now):
        log(f"跳过扫描（{reason}）：今天休市")
        return
    log(f"开始扫描（{reason}）")
    t0 = time.time()
    try:
        proc = subprocess.run(
            [sys.executable, os.path.join(BASE, "scan.py"), "--top", "25"],
            cwd=BASE, capture_output=True, text=True, timeout=300,
        )
        tail = (proc.stdout or "").strip().splitlines()
        summary = " | ".join(tail[-6:]) if tail else "(无输出)"
        log(f"完成 rc={proc.returncode} 用时={time.time()-t0:.1f}s :: {summary}")
        if proc.returncode != 0 and proc.stderr:
            log("stderr: " + proc.stderr.strip()[-500:])
    except subprocess.TimeoutExpired:
        log("扫描超时（>300s），已放弃本轮")
    except Exception as exc:
        log(f"扫描异常：{exc}")


def next_slot(now):
    """下一个交易时点；跳过周末。"""
    for d in range(0, 8):
        day = (now + timedelta(days=d)).date()
        if day.weekday() >= 5:
            continue
        for h, m in SLOTS:
            dt = datetime(day.year, day.month, day.day, h, m,
                          tzinfo=TZ)
            if dt > now + timedelta(seconds=3):
                return dt
    return None


def in_trading_window(now):
    if now.weekday() >= 5:
        return False
    minutes = now.hour * 60 + now.minute
    return (9 * 60 + 30 <= minutes <= 11 * 60 + 30) or (13 * 60 <= minutes <= 15 * 60)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true", help="立即扫描一次后退出")
    ap.add_argument("--no-now", action="store_true", help="常驻启动时不立即扫描")
    args = ap.parse_args()

    if args.once:
        run_scan("手动 --once")
        return

    log("盘中调度器启动：09:35/10:05/10:35/11:05/13:05/13:35/14:05/14:35/15:05")

    now = datetime.now(TZ)
    if not args.no_now and in_trading_window(now):
        run_scan("启动即时")

    while True:
        now = datetime.now(TZ)
        nxt = next_slot(now)
        if nxt is None:
            time.sleep(3600)
            continue
        wait = (nxt - now).total_seconds()
        log(f"下一轮 {nxt:%m-%d %H:%M}（等待 {wait/60:.0f} 分钟）")
        # 分片睡眠，便于及时响应中断与系统时间调整
        while wait > 0:
            time.sleep(min(wait, 30))
            wait = (nxt - datetime.now(TZ)).total_seconds()
        run_scan(f"定时 {nxt:%H:%M}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log("调度器已停止")
