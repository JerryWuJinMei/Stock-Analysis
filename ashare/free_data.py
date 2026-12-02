"""免费行情数据源（新浪 / 腾讯），用于全市场快照与日线，节省通达信额度。"""
import json
import math
import os
import re
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import pandas as pd

UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)",
      "Referer": "https://finance.sina.com.cn"}


def http_get(url, decode="utf-8", timeout=15, retries=2):
    last = None
    for i in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode(decode, errors="ignore")
        except Exception as exc:
            last = exc
            time.sleep(0.4 * (i + 1))
    raise last


# ---------------------------------------------------------------- 全市场快照
def _sina_page(page, num=80):
    url = ("https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
           f"Market_Center.getHQNodeData?page={page}&num={num}&sort=symbol"
           "&asc=1&node=hs_a")
    txt = http_get(url)
    try:
        return json.loads(txt)
    except Exception:
        return []


def sina_universe(workers=8):
    """沪深 A 股全市场快照。nmc 单位为万元。"""
    try:
        total = int(json.loads(http_get(
            "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
            "Market_Center.getHQNodeStockCount?node=hs_a")))
    except Exception:
        total = 5600
    pages = math.ceil(total / 80) + 1
    rows = []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for batch in ex.map(_sina_page, range(1, pages + 1)):
            rows.extend(batch)
    out, seen = [], set()
    for r in rows:
        sym = r.get("symbol", "")
        if not sym.startswith(("sh", "sz")):
            continue
        code = str(r.get("code") or "")
        if not code or code in seen:
            continue
        price = _f(r.get("trade"))
        if price <= 0:
            continue
        seen.add(code)
        out.append({
            "code": code, "name": (r.get("name") or "").replace(" ", ""),
            "market": "1" if sym.startswith("sh") else "0",
            "price": price, "chg": _f(r.get("changepercent")),
            "volume": _f(r.get("volume")) / 100.0,     # 股 → 手
            "amount": _f(r.get("amount")),
            "turnover": _f(r.get("turnoverratio")),
            "mktcap": _f(r.get("mktcap")) * 1e4,        # 万元 → 元
            "nmc": _f(r.get("nmc")) * 1e4,
            "pe": _f(r.get("per")), "pb": _f(r.get("pb")),
        })
    return out


def _f(v, default=0.0):
    try:
        if v in (None, "", "--"):
            return default
        return float(v)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------- 日线
def tencent_kline(code, n=110):
    sym = ("sh" if str(code).startswith(("6", "9")) else "sz") + str(code)
    url = f"https://web.ifzq.gtimg.cn/appstock/app/kline/kline?param={sym},day,,,{n}"
    txt = http_get(url)
    d = json.loads(txt)["data"][sym]
    rows = d.get("day") or d.get("qfqday") or []
    recs = []
    for row in rows:
        # [日期, 开, 收, 高, 低, 量(手)]
        if len(row) < 6:
            continue
        close = _f(row[2])
        vol = _f(row[5])
        recs.append({"Data": str(row[0]), "Open": _f(row[1]), "Close": close,
                     "High": _f(row[3]), "Low": _f(row[4]),
                     "Volume": vol, "Amount": close * vol * 100})
    df = pd.DataFrame(recs)
    return df, {"unit": 100, "hqtime": "", "hqdate": recs[-1]["Data"].replace("-", "") if recs else ""}


# ---------------------------------------------------------------- 指数
def tencent_indices():
    syms = [("sh000001", "000001", "上证指数"), ("sz399001", "399001", "深证成指"),
            ("sz399006", "399006", "创业板指"), ("sh000688", "000688", "科创50")]
    url = "https://qt.gtimg.cn/q=" + ",".join(s for s, _, _ in syms)
    txt = http_get(url, decode="gbk")
    out = {}
    for s, code, name in syms:
        m = re.search(rf'v_{s}="([^"]+)"', txt)
        if not m:
            out[code] = {"name": name, "code": code, "chg": 0.0, "price": 0.0}
            continue
        parts = m.group(1).split("~")
        price = _f(parts[3]) if len(parts) > 4 else 0
        prev = _f(parts[4]) if len(parts) > 4 else 0
        out[code] = {"name": name, "code": code, "price": price,
                     "chg": (price / prev - 1) * 100 if prev else 0.0}
    return out


# ---------------------------------------------------------------- 行业（腾讯 + 东财映射）
def tencent_industries(level=2):
    """腾讯行业榜：今日/5/20/60 日涨幅、主力净流入、换手、量比。"""
    bt = "hy2" if level == 2 else "hy"
    url = ("https://proxy.finance.qq.com/cgi/cgi-bin/rank/pt/getRank?"
           f"board_type={bt}&sort_type=price&direct=down&offset=0&count=200")
    d = json.loads(http_get(url))
    rows = d.get("data", {}).get("rank_list", [])
    out = []
    for r in rows:
        up = down = 0
        zgb = str(r.get("zgb") or "")
        m = re.match(r"(\d+)\s*/\s*(\d+)", zgb)
        if m:
            up, down = int(m.group(1)), int(m.group(2))
        out.append({
            "code": r.get("code"), "name": r.get("name"),
            "chg": _f(r.get("zdf")),
            "ret5": _f(r.get("zdf_d5")) / 100,
            "ret20": _f(r.get("zdf_d20")) / 100,
            "ret60": _f(r.get("zdf_d60")) / 100,
            "inflow": _f(r.get("zljlr")) * 1e4,     # 万元 → 元
            "inflow5": _f(r.get("zljlr_d5")) * 1e4,
            "turnover": _f(r.get("hsl")),
            "volume_ratio": _f(r.get("lb")),
            "up": up, "down": down, "count": up + down,
        })
    return out


def _em_page(page, page_size=500):
    import urllib.parse
    flt = urllib.parse.quote('(BOARD_TYPE="行业")')
    url = ("https://datacenter-web.eastmoney.com/api/data/v1/get?"
           "reportName=RPT_F10_CORETHEME_BOARDTYPE&columns=SECURITY_CODE,"
           "BOARD_NAME,BOARD_LEVEL&"
           f"pageSize={page_size}&pageNumber={page}&filter={flt}")
    txt = http_get(url)
    d = json.loads(txt)
    res = d.get("result") or {}
    return res.get("data") or [], int(res.get("pages") or 0)


def eastmoney_industry_map(workers=8, max_age_days=7):
    """股票 → 申万二级行业（东财行业板块），按周缓存。"""
    cache_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cache")
    os.makedirs(cache_dir, exist_ok=True)
    path = os.path.join(cache_dir, "em_industry_map.json")
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            if (time.time() - data.get("ts", 0)) / 86400 < max_age_days and data.get("map"):
                return data["map"]
        except Exception:
            pass

    first, pages = _em_page(1)
    rows = list(first)
    if pages > 1:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            for batch, _ in ex.map(lambda p: _em_page(p), range(2, pages + 1)):
                rows.extend(batch)
    mapping = {}
    for r in rows:
        code = str(r.get("SECURITY_CODE") or "")
        if not code:
            continue
        level = str(r.get("BOARD_LEVEL") or "")
        name = r.get("BOARD_NAME")
        if not name:
            continue
        item = mapping.setdefault(code, {})
        if level == "2":
            item["l2"] = name
        elif level == "1":
            item["l1"] = name
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"ts": time.time(), "map": mapping}, f, ensure_ascii=False)
    return mapping


def sina_industries():
    """新浪行业列表：节点、名称、成分数、平均涨幅、成交额。"""
    txt = http_get("https://vip.stock.finance.sina.com.cn/q/view/newSinaHy.php", decode="gbk")
    m = re.search(r"=\s*(\{.*\})", txt, re.S)
    if not m:
        return []
    obj = json.loads(m.group(1))
    out = []
    for node, line in obj.items():
        parts = line.split(",")
        if len(parts) < 8:
            continue
        out.append({"node": node, "name": parts[1], "count": int(_f(parts[2])),
                    "avg_price": _f(parts[3]), "chg": _f(parts[5]),
                    "amount": _f(parts[7])})
    return out


def _sina_node_page(node, page, num=100):
    url = ("https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
           f"Market_Center.getHQNodeData?page={page}&num={num}&sort=symbol&asc=1&node={node}")
    try:
        return json.loads(http_get(url))
    except Exception:
        return []


def sina_industry_map(industries, workers=8, max_age_days=7):
    cache_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cache")
    os.makedirs(cache_dir, exist_ok=True)
    path = os.path.join(cache_dir, "sina_industry_map.json")
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            if (time.time() - data.get("ts", 0)) / 86400 < max_age_days and data.get("map"):
                return data["map"]
        except Exception:
            pass

    name_by_node = {x["node"]: x["name"] for x in industries}
    tasks = []
    for ind in industries:
        pages = max(1, math.ceil(ind["count"] / 100))
        tasks.extend((ind["node"], p) for p in range(1, pages + 1))

    def work(task):
        node, page = task
        return node, _sina_node_page(node, page)

    mapping = {}
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for node, rows in ex.map(work, tasks):
            ind_name = name_by_node.get(node, node)
            for r in rows:
                code = str(r.get("code") or "")
                if code:
                    mapping.setdefault(code, ind_name)

    with open(path, "w", encoding="utf-8") as f:
        json.dump({"ts": time.time(), "map": mapping}, f, ensure_ascii=False)
    return mapping


def sina_fund_flow(code):
    """单只股票主力净流入（元）。"""
    sym = ("sh" if str(code).startswith(("6", "9")) else "sz") + str(code)
    txt = http_get("https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
                   f"MoneyFlow.ssi_ssfx_flzjtj?daima={sym}")
    try:
        d = json.loads(txt)
    except Exception:
        return 0.0
    net = _f(d.get("netamount"))
    if net:
        return net
    return (_f(d.get("r0_in")) + _f(d.get("r1_in"))
            - _f(d.get("r0_out")) - _f(d.get("r1_out")))


def batch_fund_flow(codes, workers=10):
    out = {}
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for code, val in zip(codes, ex.map(sina_fund_flow, codes)):
            out[code] = val
    return out


# ---------------------------------------------------------------- 基本面
_EM_FIELDS = "f12,f14,f9,f23,f37,f41,f46,f49,f20,f21"


def _em_secid(code):
    return ("1." if str(code).startswith(("6", "9")) else "0.") + str(code)


def _em_ulist(secids):
    url = ("https://push2.eastmoney.com/api/qt/ulist.np/get?fltt=2&invt=2"
           "&ut=fa5fd1943c7b386f172d6893dbfba10b"
           f"&fields={_EM_FIELDS}&secids={','.join(secids)}")
    d = json.loads(http_get(url, timeout=20, retries=3))
    return (d.get("data") or {}).get("diff") or []


def _parse_fund_row(r):
    return {
        "pe": _num(r.get("f9")),
        "pb": _num(r.get("f23")),
        "roe": _num(r.get("f37")),
        "rev_yoy": _num(r.get("f41")),
        "profit_yoy": _num(r.get("f46")),
        "gross_margin": _num(r.get("f49")),
        "mktcap": _num(r.get("f20")),
        "float_mcap": _num(r.get("f21")),
    }


def eastmoney_fundamentals(codes, workers=4):
    """指定股票的基本面快照：PE(动)/PB/ROE/营收同比/净利同比/毛利率/市值。
    用批量行情接口，按日缓存并增量补齐，不抓全市场。"""
    cache_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cache")
    os.makedirs(cache_dir, exist_ok=True)
    path = os.path.join(cache_dir, "em_fundamentals.json")
    today = date.today().strftime("%Y-%m-%d")
    cached = {}
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            if data.get("date") == today:
                cached = data.get("map") or {}
        except Exception:
            pass

    codes = [str(c) for c in dict.fromkeys(codes)]
    need = [c for c in codes if c not in cached]
    if need:
        chunks = [need[i:i + 50] for i in range(0, len(need), 50)]

        def fetch(chunk):
            try:
                return _em_ulist([_em_secid(c) for c in chunk])
            except Exception:
                return []

        with ThreadPoolExecutor(max_workers=workers) as ex:
            for diff in ex.map(fetch, chunks):
                for r in diff:
                    code = str(r.get("f12") or "")
                    if code:
                        cached[code] = _parse_fund_row(r)
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"date": today, "map": cached}, f, ensure_ascii=False)

    return {c: cached.get(c) for c in codes}


def _num(v):
    """保留 None，区分「无数据」与 0。"""
    try:
        if v in (None, "", "-", "--"):
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- 龙虎榜
def eastmoney_dragon_tiger(max_back=7):
    """最近一个有数据的交易日龙虎榜，返回 (日期, {code: 明细})。"""
    for offset in range(max_back):
        ds = (date.today() - timedelta(days=offset)).strftime("%Y-%m-%d")
        flt = urllib.parse.quote(f"(TRADE_DATE='{ds}')")
        url = ("https://datacenter-web.eastmoney.com/api/data/v1/get?"
               "reportName=RPT_DAILYBILLBOARD_DETAILSNEW&columns=ALL"
               f"&pageNumber=1&pageSize=500&sortColumns=BILLBOARD_NET_AMT"
               f"&sortTypes=-1&source=WEB&client=WEB&filter={flt}")
        try:
            d = json.loads(http_get(url, timeout=20, retries=2))
        except Exception:
            continue
        rows = (d.get("result") or {}).get("data") or []
        if not rows:
            continue

        out = {}
        for r in rows:
            code = str(r.get("SECURITY_CODE") or "")
            if not code:
                continue
            net = _num(r.get("BILLBOARD_NET_AMT")) or 0.0
            item = out.get(code)
            if item is None:
                item = out[code] = {
                    "code": code,
                    "name": str(r.get("SECURITY_NAME_ABBR") or ""),
                    "net_buy": net,
                    "buy": _num(r.get("BILLBOARD_BUY_AMT")) or 0.0,
                    "sell": _num(r.get("BILLBOARD_SELL_AMT")) or 0.0,
                    "chg": _num(r.get("CHANGE_RATE")) or 0.0,
                    "turnover": _num(r.get("TURNOVER_RATE")) or 0.0,
                    "reason": "",
                    "reasons": set(),
                }
            if abs(net) > abs(item["net_buy"]):
                item["net_buy"] = net
                item["buy"] = _num(r.get("BILLBOARD_BUY_AMT")) or item["buy"]
                item["sell"] = _num(r.get("BILLBOARD_SELL_AMT")) or item["sell"]
            reason = str(r.get("EXPLANATION") or "").strip()
            if reason:
                item["reasons"].add(reason)
        for item in out.values():
            item["reason"] = "；".join(sorted(item["reasons"]))
            item.pop("reasons", None)
        return ds, out
    return "", {}
