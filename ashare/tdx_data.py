"""通达信数据层：全市场资金、行业板块、成分股、K 线。"""
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import pandas as pd

from mcp_client import call

_DATE_RE = re.compile(r"(\d{8})")


# ---------------------------------------------------------------- 通用解析
def parse_payload(text):
    """从工具返回文本中提取最后一段 JSON。"""
    m = re.search(r"```json\s*(\{.*?\})\s*```", text, re.S)
    raw = m.group(1) if m else text[text.find("{"):]
    if not raw:
        return None
    try:
        return json.loads(raw)
    except Exception:
        return None


def pick(row, prefix):
    """列名带 <br>日期后缀，按前缀取值。"""
    for k, v in row.items():
        if k.startswith(prefix):
            return v
    return None


def to_float(v, default=0.0):
    try:
        if v is None or v == "" or v == "--":
            return default
        return float(v)
    except (TypeError, ValueError):
        return default


def screener(message, rang=None, page_size=500, page_no=1):
    args = {"message": message, "pageSize": str(page_size), "pageNo": str(page_no)}
    if rang:
        args["rang"] = rang
    return parse_payload(call("tdx_screener", args))


def screener_all(message, rang=None, max_rows=6000, page_size=500):
    rows, page = [], 1
    while len(rows) < max_rows:
        d = screener(message, rang=rang, page_size=page_size, page_no=page)
        if not d or not d.get("data"):
            break
        rows.extend(d["data"])
        total = d.get("meta", {}).get("total", 0)
        if len(rows) >= total or len(d["data"]) < page_size:
            break
        page += 1
    return rows[:max_rows]


# ---------------------------------------------------------------- 股票池
def fetch_universe():
    """全市场主力净流入股票，合并资金/换手/量比字段。"""
    base = screener_all("主力净流入且换手率大于0", max_rows=3200)
    extra = screener_all("主力净流入且量比大于0", max_rows=3200)

    stocks = {}
    for r in base:
        code = r.get("sec_code")
        if not code:
            continue
        stocks[code] = {
            "code": code,
            "name": (r.get("sec_name") or "").replace(" ", ""),
            "market": str(r.get("market", "")),
            "price": to_float(r.get("now_price")),
            "chg": to_float(r.get("chg")),
            "main_inflow": to_float(pick(r, "主力净额")),
            "turnover": to_float(pick(r, "换手率")),
            "free_turnover": to_float(pick(r, "自由换手率")),
            "free_mcap": to_float(pick(r, "自由流通市值")),
            "volume": to_float(pick(r, "成交量")),
            "listed_days": to_float(pick(r, "最新上市天数"), 9999),
            "volume_ratio": 0.0,
        }
    for r in extra:
        code = r.get("sec_code")
        if code in stocks:
            stocks[code]["volume_ratio"] = to_float(pick(r, "量比"))
            if not stocks[code]["main_inflow"]:
                stocks[code]["main_inflow"] = to_float(pick(r, "主力净额"))
    return list(stocks.values())


# ---------------------------------------------------------------- 行业板块
def fetch_industry_boards():
    """行业板块今日涨幅榜 + 主力净流入榜。"""
    chg_rows = screener_all("行业板块涨幅排名", rang="ZS", max_rows=200)
    inflow_rows = screener_all("行业板块主力净流入", rang="ZS", max_rows=200)
    inflow = {}
    for r in inflow_rows:
        inflow[str(r.get("sec_code"))] = to_float(pick(r, "主力净额"))

    boards = []
    for r in chg_rows:
        code = str(r.get("sec_code"))
        boards.append({
            "code": code,
            "name": r.get("sec_name"),
            "chg": to_float(r.get("chg")),
            "turnover": to_float(pick(r, "换手率")),
            "inflow": inflow.get(code, 0.0),
        })
    return boards


def fetch_concept_boards(limit=30):
    rows = screener_all("概念板块涨幅排名", rang="ZS", max_rows=200)
    out = []
    for r in rows[:limit]:
        out.append({"code": str(r.get("sec_code")), "name": r.get("sec_name"),
                    "chg": to_float(r.get("chg"))})
    return out


def fetch_board_kline(board):
    txt = call("tdx_kline", {"code": board["code"], "setcode": "1",
                             "period": "4", "wantNum": "100"})
    df = _kline_to_df(txt)
    return board, df, _kline_attach(txt)


def fetch_board_quote(board):
    """行业指数实时快照：涨跌、5/20/60 日动量、主力净流入、上涨家数。"""
    txt = call("tdx_quotes", {"code": board["code"], "setcode": "1", "hasCalcInfo": "1"})
    d = parse_payload(txt) or {}
    hq, pro = d.get("HQInfo", {}), d.get("ProInfo", {})
    up = to_float(hq.get("上涨家数"))
    down = to_float(hq.get("下跌家数"))
    now, prev = to_float(hq.get("Now")), to_float(hq.get("Close"))
    return {
        "code": board["code"], "name": board["name"],
        "chg": (now / prev - 1) * 100 if prev else board["chg"],
        "ret5": to_float(pro.get("5日涨幅")) / 100,
        "ret20": to_float(pro.get("20日涨幅")) / 100,
        "ret60": to_float(pro.get("60日涨幅")) / 100,
        "inflow": to_float(pro.get("主力资金净流入（元）")),
        "breadth": up / (up + down) if up + down > 0 else 0.5,
        "count": int(up + down),
        "turnover": to_float(hq.get("HSL")),
    }


def load_industry_map(boards, workers=8, max_age_days=7):
    """股票 → 通达信行业板块。成分股映射变化很慢，按周缓存。"""
    cache_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cache")
    os.makedirs(cache_dir, exist_ok=True)
    path = os.path.join(cache_dir, "industry_map.json")
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            age = (time.time() - data.get("ts", 0)) / 86400
            if age < max_age_days and data.get("map"):
                return data["map"]
        except Exception:
            pass

    results = run_batch(boards, fetch_constituents, workers, "行业成分映射")
    mapping = {}
    for board, rows in results:
        for r in rows:
            mapping.setdefault(r["code"], r["board_code"])
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"ts": time.time(), "map": mapping}, f, ensure_ascii=False)
    return mapping


def fetch_constituents(board):
    """返回该行业全部成分股的实时快照（含所属行业名）。"""
    rows = screener_all(f"{board['code']} 成分股", max_rows=800)
    out = []
    for r in rows:
        code = str(r.get("sec_code") or "")
        if not code:
            continue
        out.append({
            "code": code,
            "name": (r.get("sec_name") or "").replace(" ", ""),
            "market": str(r.get("market", "")),
            "price": to_float(r.get("now_price")),
            "chg": to_float(pick(r, "chg")),
            "industry": (pick(r, "所属通达信行业") or "").strip("@"),
            "board_code": str(pick(r, "index_code") or board["code"]),
        })
    return board, out


# ---------------------------------------------------------------- K 线
def _kline_to_df(txt):
    payload = parse_payload(txt)
    rows = (payload or {}).get("Rows") or []
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows)
    for col in ("Open", "High", "Low", "Close", "Volume", "Amount"):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    if "Data" in df.columns:
        df["Data"] = df["Data"].astype(str)
    return df.dropna(subset=["Close"]).reset_index(drop=True)


def _kline_attach(txt):
    payload = parse_payload(txt)
    att = (payload or {}).get("AttachInfo") or {}
    return {
        "name": att.get("Name"),
        "hqtime": str(att.get("HqTime") or "").zfill(6),
        "hqdate": str(att.get("HqDate") or ""),
        "now": to_float(att.get("Now")),
        "turnover": to_float(att.get("fHSL")),
        "unit": to_float(att.get("Unit"), 100),
    }


def setcode_of(code):
    code = str(code)
    if code.startswith(("6", "68", "9")):
        return "1"
    if code.startswith(("0", "3")):
        return "0"
    if code.startswith(("4", "8")):
        return "2"
    return "0"


def fetch_stock_kline(stock):
    txt = call("tdx_kline", {"code": stock["code"],
                             "setcode": setcode_of(stock["code"]),
                             "period": "4", "wantNum": "100"})
    return stock, _kline_to_df(txt), _kline_attach(txt)


# ---------------------------------------------------------------- 并发
def run_batch(items, fn, workers=8, desc=""):
    """并发执行，返回成功结果列表。"""
    results = []
    if not items:
        return results
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futures = {ex.submit(fn, it): it for it in items}
        for fut in as_completed(futures):
            try:
                results.append(fut.result())
            except Exception as exc:  # 单只失败不影响整体
                it = futures[fut]
                label = it.get("code") if isinstance(it, dict) else it
                if desc:
                    print(f"  [warn] {desc} {label}: {exc}")
    if desc:
        print(f"  {desc}: {len(results)}/{len(items)} 完成，耗时 {time.time()-t0:.1f}s")
    return results


def session_fraction(hqtime, now=None):
    """当前时点占全天 240 分钟的比例，用于把当日部分成交量折算成量比。"""
    hqtime = (hqtime or "").zfill(6)
    if len(hqtime) == 4:
        hqtime += "00"
    try:
        hh, mm = int(hqtime[:2]), int(hqtime[2:4])
    except ValueError:
        hh, mm = (now.hour, now.minute) if now else (15, 0)
    mins = hh * 60 + mm
    open_am, close_am = 9 * 60 + 30, 11 * 60 + 30
    open_pm, close_pm = 13 * 60, 15 * 60
    if mins <= open_am:
        elapsed = 1
    elif mins <= close_am:
        elapsed = mins - open_am
    elif mins < open_pm:
        elapsed = 120
    elif mins <= close_pm:
        elapsed = 120 + (mins - open_pm)
    else:
        elapsed = 240
    return max(elapsed, 1) / 240.0
