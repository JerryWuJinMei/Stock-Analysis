#!/usr/bin/env python3
"""A 股全市场四维扫描：行业景气 × 资金 × 位置 × 启动。

用法:
    python scan.py                 # 盘中/盘后扫描，输出 HTML + CSV
    python scan.py --top 30        # 指定榜单数量
    python scan.py --workers 10    # 提高并发
"""
import argparse
import csv
import html
import json
import math
import os
import re
import sys
import time
from datetime import datetime

from config import CONFIG
import factors
import free_data as fd
import tdx_data as td

INDEX_LIST = [
    ("000001", "1", "上证指数"),
    ("399001", "0", "深证成指"),
    ("399006", "0", "创业板指"),
    ("000688", "1", "科创50"),
]


# ---------------------------------------------------------------- 数据准备
def basic_filter(stocks, cfg, require_vr=True):
    u = cfg["universe"]
    kept = []
    for s in stocks:
        code, name = s["code"], s["name"]
        if s["market"] in u["exclude_markets"]:
            continue
        if any(k in name for k in ("ST", "退")):
            continue
        if name.startswith(("N", "C")):
            continue
        if s["price"] < u["min_price"] or s["free_mcap"] < u["min_free_mcap"]:
            continue
        if not (u["min_turnover"] <= s["turnover"] <= u["max_turnover"]):
            continue
        if s["listed_days"] < u["min_listed_days"]:
            continue
        if require_vr and s["volume_ratio"] < u["min_volume_ratio"]:
            continue
        max_chg = u["max_chg_gem"] if code.startswith(("30", "68")) else u["max_chg_main"]
        if s["chg"] < u["min_chg"] or s["chg"] > max_chg:
            continue
        limit_up = u["limit_up_gem"] if code.startswith(("30", "68")) else u["limit_up_main"]
        if s["chg"] >= limit_up:
            continue
        kept.append(s)
    return kept


def free_universe(market_rows, cfg, workers):
    """通达信额度不可用时的回退：新浪全市场 + 新浪资金流。"""
    u = cfg["universe"]
    pool = []
    for r in market_rows:
        code, name = r["code"], r["name"]
        if "ST" in name or "退" in name or name.startswith(("N", "C")):
            continue
        if r["price"] < u["min_price"] or r["nmc"] < u["min_free_mcap"]:
            continue
        if not (u["min_turnover"] <= r["turnover"] <= u["max_turnover"]):
            continue
        max_chg = u["max_chg_gem"] if code.startswith(("30", "68")) else u["max_chg_main"]
        if r["chg"] < u["min_chg"] or r["chg"] > max_chg:
            continue
        pool.append(r)
    pool.sort(key=lambda r: r["chg"] * 2 + r["turnover"] * 0.3 +
              math.log10(max(r["amount"], 1)), reverse=True)
    pool = pool[:400]
    print(f"  新浪候选 {len(pool)} 只，拉取资金流 ...")
    flows = fd.batch_fund_flow([r["code"] for r in pool], workers)
    out = []
    for r in pool:
        inflow = flows.get(r["code"], 0.0)
        if inflow <= 0:
            continue
        out.append({
            "code": r["code"], "name": r["name"], "market": r["market"],
            "price": r["price"], "chg": r["chg"], "main_inflow": inflow,
            "turnover": r["turnover"], "free_turnover": r["turnover"],
            "free_mcap": r["nmc"], "volume": r["volume"],
            "listed_days": 9999, "volume_ratio": 0.0,
        })
    print(f"  主力净流入 {len(out)} 只（新浪回退）")
    return out


def build_industry_stats(industries, market_rows, ind_map, universe):
    """行业景气 = 今日平均涨幅 + 成分股上涨占比 + 正流入个股资金合计。"""
    updown, cap = {}, {}
    for r in market_rows:
        ind = ind_map.get(r["code"])
        if not ind:
            continue
        up, tot = updown.get(ind, (0, 0))
        updown[ind] = (up + (1 if r["chg"] > 0 else 0), tot + 1)
    for s in universe:
        ind = ind_map.get(s["code"])
        if ind and s["main_inflow"] > 0:
            cap[ind] = cap.get(ind, 0.0) + s["main_inflow"]

    rows = []
    for ind in industries:
        up, tot = updown.get(ind["name"], (0, 0))
        rows.append({
            "code": ind["node"], "name": ind["name"], "chg": ind["chg"],
            "ret5": 0.0, "ret20": 0.0,
            "inflow": cap.get(ind["name"], 0.0),
            "breadth": up / tot if tot else 0.5, "count": tot,
        })
    stats = factors.build_industry_stats(rows)
    return {v["name"]: v for v in stats.values()}


def build_industry_stats_qq(industries, market_rows, key_of):
    """腾讯行业榜（含 5/20 日动量与主力净流入）+ 自算上涨占比。"""
    updown = {}
    for r in market_rows:
        key = key_of(r["code"])
        if not key:
            continue
        up, tot = updown.get(key, (0, 0))
        updown[key] = (up + (1 if r["chg"] > 0 else 0), tot + 1)
    rows = []
    for ind in industries:
        up, tot = updown.get(ind["name"], (0, 0))
        row = dict(ind)
        row["breadth"] = up / tot if tot else 0.5
        row["count"] = tot
        rows.append(row)
    stats = factors.build_industry_stats(rows)
    return {v["name"]: v for v in stats.values()}


def prefilter(stocks, cfg):
    p = cfg["prefilter"]
    for s in stocks:
        s["intensity"] = s["main_inflow"] / s["free_mcap"] if s["free_mcap"] > 0 else 0

    def top(key, n):
        return [x["code"] for x in sorted(stocks, key=lambda x: x[key], reverse=True)[:n]]

    codes = set(top("intensity", p["top_by_intensity"]))
    codes |= set(top("main_inflow", p["top_by_inflow"]))
    codes |= set(top("volume_ratio", p["top_by_volume_ratio"]))
    picked = [s for s in stocks if s["code"] in codes]
    picked.sort(key=lambda x: x["intensity"], reverse=True)
    return picked


def kline_item(stock):
    df, attach = fd.tencent_kline(stock["code"], 110)
    return stock, df, attach


# ---------------------------------------------------------------- 主流程
def run(args):
    t_start = time.time()
    cfg = CONFIG
    now = datetime.now()
    workers = args.workers or cfg["workers"]

    print("=" * 62)
    print(f"A股四维扫描  {now:%Y-%m-%d %H:%M:%S}")
    print("=" * 62)

    print("[1/6] 全市场快照与指数（免费源）...")
    market_rows = fd.sina_universe(workers)
    breadth = (sum(1 for r in market_rows if r["chg"] > 0) / len(market_rows)
               if market_rows else 0.5)
    indices = fd.tencent_indices()
    print(f"  沪深A股 {len(market_rows)} 只，上涨占比 {breadth*100:.0f}%")

    print("[2/6] 主力资金 ...")
    tdx_ok, tdx_rows = False, []
    try:
        tdx_rows = td.fetch_universe()
        tdx_ok = len(tdx_rows) >= 800
        print(f"  通达信主力净流入 {len(tdx_rows)} 只")
    except Exception as exc:
        print(f"  通达信不可用：{exc}")
    universe = tdx_rows if tdx_ok else free_universe(market_rows, cfg, workers)
    if not universe:
        print("未获取到主力资金数据，请检查网络或接口额度。")
        return 1

    filtered = basic_filter(universe, cfg, require_vr=tdx_ok)
    print(f"  通过基础过滤 {len(filtered)} 只")
    candidates = prefilter(filtered, cfg)
    print(f"  进入 K 线精算 {len(candidates)} 只")

    print("[3/6] 行业景气与成分映射 ...")
    concepts = []
    try:
        industries = fd.tencent_industries(2)
        em_map = fd.eastmoney_industry_map(workers)

        def industry_key_of(code):
            e = em_map.get(code) or {}
            return e.get("l2") or e.get("l1")

        industry_stats = build_industry_stats_qq(industries, market_rows, industry_key_of)
        covered = sum(1 for r in market_rows if industry_key_of(r["code"]))
        print(f"  行业 {len(industry_stats)} 个（腾讯申万二级），映射覆盖 {covered} 只")
    except Exception as exc:
        print(f"  腾讯/东财行业源不可用（{exc}），回退新浪行业")
        industries = fd.sina_industries()
        ind_map = fd.sina_industry_map(industries, workers)
        industry_stats = build_industry_stats(industries, market_rows, ind_map, universe)

        def industry_key_of(code):
            return ind_map.get(code)

        print(f"  行业 {len(industry_stats)} 个，映射覆盖 {len(ind_map)} 只")
    if tdx_ok:
        try:
            concepts = td.fetch_concept_boards(20)
        except Exception:
            pass

    total_inflow = sum(v["inflow"] for v in industry_stats.values())
    regime = factors.market_regime(indices, breadth, total_inflow)

    print("[4/6] 拉取候选股日线并计算技术因子 ...")
    kline_results = td.run_batch(candidates, kline_item, workers, "个股日线")

    session_frac = td.session_fraction(now.strftime("%H%M%S"), now)
    enriched = []
    for stock, df, attach in kline_results:
        if df is None or len(df) < 25:
            continue
        tech = factors.compute_tech(df, attach, session_frac)
        if not tech:
            continue
        stock = dict(stock)
        stock["tech"] = tech
        if not stock.get("volume_ratio"):
            stock["volume_ratio"] = tech["vol_ratio_calc"]
        key = industry_key_of(stock["code"])
        stock["industry_name"] = key or "未分类"
        stock["industry_stat"] = industry_stats.get(key, {})
        enriched.append(stock)

    print("[5/6] 四维打分与交叉研判 ...")
    passed = [s for s in enriched if factors.gate(s, cfg)[0]]
    print(f"  通过硬门槛 {len(passed)} / {len(enriched)}")

    scored = factors.score_candidates(passed, industry_stats, cfg)
    scored = [s for s in scored if s["scores"]["ignition"] >= cfg["output"]["min_ignition"]]
    for s in scored:
        s["risk_tags"] = factors.risk_tags(s)
        s["reasons"] = factors.reasons_text(s)
        s["resonance"] = sum(1 for k in ("industry", "capital", "position", "ignition")
                             if s["scores"][k] >= 60)

    print("[5.5/6] 基本面与龙虎榜 ...")
    fund_map = {}
    try:
        fund_map = fd.eastmoney_fundamentals([s["code"] for s in scored])
        print(f"  基本面覆盖 {len(fund_map)} 只")
    except Exception as exc:
        print(f"  基本面不可用：{exc}")
    lhb_date, lhb_map = "", {}
    try:
        lhb_date, lhb_map = fd.eastmoney_dragon_tiger()
        print(f"  龙虎榜 {lhb_date or '无数据'}，{len(lhb_map)} 只")
    except Exception as exc:
        print(f"  龙虎榜不可用：{exc}")

    fcfg = cfg.get("fundamentals", {})
    bonus_map = fcfg.get("bonus", {})
    for s in scored:
        f = fund_map.get(s["code"])
        if not f:
            f = {"pe": s.get("pe") or None, "pb": s.get("pb") or None}
        s["fund"] = f
        s["fund_grade"], s["fund_tags"] = classify_fund(f)
        s["lhb"] = lhb_map.get(s["code"])

        base = s["scores"]["composite"]
        adj = float(bonus_map.get(s["fund_grade"], 0)) if fcfg.get("enable", True) else 0.0
        s["fund_adjust"] = round(adj, 1)
        s["scores"]["composite_base"] = base
        s["scores"]["composite"] = round(max(0.0, min(100.0, base + adj)), 1)
    scored.sort(key=lambda x: x["scores"]["composite"], reverse=True)

    top_n = args.top or cfg["output"]["top_n"]
    top = scored[:top_n]
    print(f"  四维共振（4 项≥60）{sum(1 for s in scored if s['resonance']==4)} 只")
    print(f"  基本面加减分：A {sum(1 for s in scored if s['fund_grade']=='A')} / "
          f"B {sum(1 for s in scored if s['fund_grade']=='B')} / "
          f"D {sum(1 for s in scored if s['fund_grade']=='D')}，已重排")

    lhb_top = sorted(lhb_map.values(), key=lambda x: x["net_buy"], reverse=True)[:10]
    pick_codes = {s["code"] for s in top}
    for x in lhb_top:
        x["picked"] = x["code"] in pick_codes
    print(f"  入榜标的上龙虎榜 {sum(1 for s in scored if s['lhb'])} 只")

    print("[6/6] 输出报告 ...")
    outdir = args.outdir or os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                         "output", now.strftime("%Y%m%d"))
    os.makedirs(outdir, exist_ok=True)
    payload = {
        "generated_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        "market": regime,
        "stats": {
            "universe": len(universe), "filtered": len(filtered),
            "candidates": len(candidates), "scored": len(scored),
            "resonance": sum(1 for s in scored if s["resonance"] == 4),
            "lhb_count": sum(1 for s in scored if s.get("lhb")),
            "fund_ab": sum(1 for s in scored if s["fund_grade"] in ("A", "B")),
            "fund_coverage": len(fund_map),
            "elapsed_sec": round(time.time() - t_start, 1),
        },
        "top_industries": sorted(industry_stats.values(),
                                 key=lambda x: x["chg"], reverse=True)[:15],
        "concepts": concepts[:15],
        "lhb_date": lhb_date,
        "lhb_top": lhb_top,
        "picks": scored,
    }
    with open(os.path.join(outdir, "scan.json"), "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2, default=str)

    write_csv(scored, os.path.join(outdir, "picks.csv"))
    html_text = render_html(payload, top, cfg)
    report_path = os.path.join(outdir, "report.html")
    with open(report_path, "w", encoding="utf-8") as f:
        f.write(html_text)
    latest = os.path.join(os.path.dirname(outdir), "latest.html")
    with open(latest, "w", encoding="utf-8") as f:
        f.write(html_text)

    print(f"  报告: {report_path}")
    print(f"  CSV : {os.path.join(outdir, 'picks.csv')}")
    print(f"  用时: {time.time()-t_start:.1f}s")
    print("=" * 62)
    print(f"市场状态: {regime['level']}（上涨占比 {regime['breadth']*100:.0f}%）")
    for s in top[:10]:
        sc = s["scores"]
        print(f"  {s['code']} {s['name']:<6} 综合 {sc['composite']:5.1f} "
              f"| 行业 {sc['industry']:4.1f} 资金 {sc['capital']:4.1f} "
              f"位置 {sc['position']:4.1f} 启动 {sc['ignition']:4.1f} "
              f"| {s['industry_name']}")
    return 0


def _txt(v, nd=1, suffix=""):
    return "—" if v is None else f"{v:.{nd}f}{suffix}"


def classify_fund(f):
    """基本面评级：仅作校验，不参与四维评分。"""
    pe, pb, roe = f.get("pe"), f.get("pb"), f.get("roe")
    rev, profit = f.get("rev_yoy"), f.get("profit_yoy")
    tags = []
    if pe is None:
        tags.append("PE缺失")
    elif pe <= 0:
        tags.append("亏损")
    elif pe >= 80:
        tags.append("高估值")
    elif pe <= 20:
        tags.append("低估值")
    if roe is not None:
        if roe >= 15:
            tags.append("高ROE")
        elif roe < 0:
            tags.append("ROE为负")
    if rev is not None and profit is not None:
        if rev >= 20 and profit >= 20:
            tags.append("高成长")
        elif profit <= -30:
            tags.append("业绩大幅下滑")
    if pb is not None and pb >= 10:
        tags.append("PB偏高")

    if pe is not None and pe <= 0:
        grade = "D"
    elif (roe or 0) >= 15 and (profit or 0) >= 15 and pe and 0 < pe <= 50:
        grade = "A"
    elif (roe or 0) >= 8 and (profit or 0) >= 0 and pe and 0 < pe <= 80:
        grade = "B"
    elif profit is not None and profit <= -30:
        grade = "D"
    else:
        grade = "C"
    return grade, tags


def write_csv(rows, path):
    cols = [
        ("排名", lambda i, s: i + 1),
        ("代码", lambda i, s: s["code"]), ("名称", lambda i, s: s["name"]),
        ("行业", lambda i, s: s["industry_name"]),
        ("现价", lambda i, s: f"{s['price']:.2f}"),
        ("涨幅%", lambda i, s: f"{s['chg']:.2f}"),
        ("综合分", lambda i, s: f"{s['scores']['composite']:.1f}"),
        ("原始综合分", lambda i, s: f"{s['scores'].get('composite_base', s['scores']['composite']):.1f}"),
        ("基本面加减分", lambda i, s: f"{s.get('fund_adjust', 0):+.1f}"),
        ("行业分", lambda i, s: f"{s['scores']['industry']:.1f}"),
        ("资金分", lambda i, s: f"{s['scores']['capital']:.1f}"),
        ("位置分", lambda i, s: f"{s['scores']['position']:.1f}"),
        ("启动分", lambda i, s: f"{s['scores']['ignition']:.1f}"),
        ("主力净流入(亿)", lambda i, s: f"{s['main_inflow']/1e8:.2f}"),
        ("资金强度%", lambda i, s: f"{s['main_inflow']/s['free_mcap']*100:.2f}"),
        ("量比", lambda i, s: f"{s['volume_ratio']:.2f}"),
        ("换手率%", lambda i, s: f"{s['turnover']:.2f}"),
        ("自由流通市值(亿)", lambda i, s: f"{s['free_mcap']/1e8:.1f}"),
        ("PE(动)", lambda i, s: _txt(s["fund"].get("pe"), 1)),
        ("PB", lambda i, s: _txt(s["fund"].get("pb"), 2)),
        ("ROE%", lambda i, s: _txt(s["fund"].get("roe"), 1)),
        ("营收同比%", lambda i, s: _txt(s["fund"].get("rev_yoy"), 1)),
        ("净利同比%", lambda i, s: _txt(s["fund"].get("profit_yoy"), 1)),
        ("毛利率%", lambda i, s: _txt(s["fund"].get("gross_margin"), 1)),
        ("总市值(亿)", lambda i, s: (_txt((s["fund"].get("mktcap") or 0) / 1e8, 0)
                                    if s["fund"].get("mktcap") else "—")),
        ("基本面评级", lambda i, s: s["fund_grade"]),
        ("基本面标签", lambda i, s: "、".join(s["fund_tags"])),
        ("龙虎榜净买(亿)", lambda i, s: _txt(s["lhb"]["net_buy"] / 1e8, 2) if s.get("lhb") else "—"),
        ("龙虎榜原因", lambda i, s: s["lhb"]["reason"] if s.get("lhb") else ""),
        ("60日分位%", lambda i, s: f"{s['tech']['pct60']*100:.0f}"),
        ("距60日高点%", lambda i, s: f"{s['tech']['dist60high']*100:.1f}"),
        ("20日涨幅%", lambda i, s: f"{s['tech']['ret20']*100:.1f}"),
        ("突破", lambda i, s: "60日" if s["tech"]["breakout60"] else ("20日" if s["tech"]["breakout20"] else "")),
        ("均线金叉", lambda i, s: "是" if s["tech"]["ma_cross"] else ""),
        ("MACD翻红", lambda i, s: "是" if s["tech"]["macd_turn"] else ""),
        ("风险", lambda i, s: "、".join(s["risk_tags"])),
        ("入选理由", lambda i, s: " ".join(s["reasons"])),
    ]
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow([c[0] for c in cols])
        for i, s in enumerate(rows):
            w.writerow([c[1](i, s) for c in cols])


# ---------------------------------------------------------------- HTML
def esc(x):
    return html.escape(str(x))


def score_bar(value, color):
    return (f'<div class="bar"><i style="width:{max(2, min(100, value)):.0f}%;'
            f'background:{color}"></i></div>')


def render_html(payload, top, cfg):
    m = payload["market"]
    st = payload["stats"]
    now = payload["generated_at"]
    level_class = {"进攻": "good", "中性": "warn", "防守": "bad"}.get(m["level"], "warn")
    idx_cards = ""
    for code, _, name in INDEX_LIST:
        d = m["indices"].get(code, {})
        chg = d.get("chg", 0)
        cls = "up" if chg >= 0 else "down"
        idx_cards += f"""<div class="idx"><span>{esc(name)}</span>
          <b class="{cls}">{chg:+.2f}%</b><em>{d.get('price',0):.2f}</em></div>"""

    ind_bars = ""
    max_abs = max([abs(x["chg"]) for x in payload["top_industries"]] + [1])
    for x in payload["top_industries"][:10]:
        width = abs(x["chg"]) / max_abs * 100
        inflow = x["inflow"] / 1e8
        ind_bars += f"""<div class="indrow"><span class="indname">{esc(x['name'])}</span>
          <div class="indtrack"><i class="{'pos' if x['chg']>=0 else 'neg'}"
            style="width:{max(3,width):.0f}%"></i></div>
          <span class="indval {'up' if x['chg']>=0 else 'down'}">{x['chg']:+.2f}%</span>
          <span class="indflow">{inflow:+.1f}亿</span></div>"""

    rows = ""
    for i, s in enumerate(top, 1):
        sc = s["scores"]
        f = s.get("fund") or {}
        pe = f.get("pe")
        pe_txt = "亏损" if (pe is not None and pe <= 0) else _txt(pe, 1)
        fund_html = (f'<b class="g{esc(s["fund_grade"])}">{esc(s["fund_grade"])}</b>'
                     f'<span class="fundmeta">PE {pe_txt} · PB {_txt(f.get("pb"), 2)}'
                     f' · ROE {_txt(f.get("roe"), 1, "%")}</span>'
                     f'<span class="fundmeta">营收 {_txt(f.get("rev_yoy"), 1, "%")}'
                     f' · 净利 {_txt(f.get("profit_yoy"), 1, "%")}</span>')
        lh = s.get("lhb")
        if lh:
            lhb_html = (f'<b class="{"up" if lh["net_buy"] >= 0 else "down"}">'
                        f'{lh["net_buy"]/1e8:+.2f}亿</b>'
                        f'<span class="fundmeta">{esc((lh.get("reason") or "")[:18])}</span>')
        else:
            lhb_html = '<span class="muted">—</span>'
        tags = "".join(f'<span class="tag risk">{esc(t)}</span>' for t in s["risk_tags"])
        if s["resonance"] == 4:
            tags = '<span class="tag star">四维共振</span>' + tags
        adj = s.get("fund_adjust", 0)
        adj_html = (f'<span class="adj {"up" if adj > 0 else "down"}">{adj:+.1f}</span>'
                    if adj else "")
        rows += f"""<tr>
          <td class="rank">{i}</td>
          <td class="stock"><b>{esc(s['name'])}</b><span>{esc(s['code'])}</span></td>
          <td class="ind">{esc(s['industry_name'])}</td>
          <td class="num">{s['price']:.2f}</td>
          <td class="num {'up' if s['chg']>=0 else 'down'}">{s['chg']:+.2f}%</td>
          <td class="scorecell"><b>{sc['composite']:.1f}</b>{adj_html}
            {score_bar(sc['composite'], 'linear-gradient(90deg,#22d3a6,#5eead4)')}</td>
          <td class="num sm">{sc['industry']:.0f}</td>
          <td class="num sm">{sc['capital']:.0f}</td>
          <td class="num sm">{sc['position']:.0f}</td>
          <td class="num sm">{sc['ignition']:.0f}</td>
          <td class="num">{s['main_inflow']/1e8:.1f}</td>
          <td class="num">{s['volume_ratio']:.2f}</td>
          <td class="num">{s['turnover']:.1f}%</td>
          <td class="fundcell">{fund_html}</td>
          <td class="lhbcell">{lhb_html}</td>
          <td class="tags">{tags}</td>
        </tr>"""

    lhb_date = payload.get("lhb_date") or ""
    fund_rows = ""
    for s in top[:10]:
        f = s.get("fund") or {}
        pe = f.get("pe")
        pe_txt = "亏损" if (pe is not None and pe <= 0) else _txt(pe, 1)
        fund_rows += f"""<tr>
          <td>{esc(s['name'])}<span class="code">{esc(s['code'])}</span></td>
          <td><b class="g{esc(s['fund_grade'])}">{esc(s['fund_grade'])}</b></td>
          <td class="num">{pe_txt}</td>
          <td class="num">{_txt(f.get('pb'), 2)}</td>
          <td class="num">{_txt(f.get('roe'), 1, '%')}</td>
          <td class="num">{_txt(f.get('rev_yoy'), 1, '%')}</td>
          <td class="num">{_txt(f.get('profit_yoy'), 1, '%')}</td>
          <td class="num">{_txt(f.get('gross_margin'), 1, '%')}</td>
        </tr>"""

    lhb_rows = ""
    for i, x in enumerate(payload.get("lhb_top") or [], 1):
        badge = '<span class="tag pick">入选</span>' if x.get("picked") else ""
        lhb_rows += f"""<div class="lhbrow">
          <span class="lhbrank">{i}</span>
          <span class="lhbname">{esc(x['name'])}{badge}</span>
          <span class="lhbnet {'up' if x['net_buy']>=0 else 'down'}">{x['net_buy']/1e8:+.2f}亿</span>
          <span class="lhbreason" title="{esc(x['reason'])}">{esc((x['reason'] or '')[:26])}</span>
        </div>"""
    if not lhb_rows:
        lhb_rows = '<div class="foot">暂无龙虎榜数据（盘后更新）</div>'

    cards = ""
    for i, s in enumerate(top[:8], 1):
        sc = s["scores"]
        reason = "".join(f"<li>{esc(x)}</li>" for x in s["reasons"])
        risks = "、".join(s["risk_tags"]) if s["risk_tags"] else "无明显短期风险信号"
        f = s.get("fund") or {}
        pe = f.get("pe")
        pe_txt = "亏损" if (pe is not None and pe <= 0) else _txt(pe, 1)
        adj = s.get("fund_adjust", 0)
        base = s["scores"].get("composite_base", s["scores"]["composite"])
        adj_txt = (f'<span class="{"up" if adj > 0 else "down"}"> {adj:+.1f}分</span>'
                   if adj else "")
        fundline = (f'<div class="fundline"><b class="g{esc(s["fund_grade"])}">基本面 {esc(s["fund_grade"])}</b>'
                    f'{adj_txt} <span class="muted">基础 {base:.1f}</span> '
                    f'PE {pe_txt} · PB {_txt(f.get("pb"), 2)} · ROE {_txt(f.get("roe"), 1, "%")} '
                    f'｜ 营收 {_txt(f.get("rev_yoy"), 1, "%")} · 净利 {_txt(f.get("profit_yoy"), 1, "%")}')
        lh = s.get("lhb")
        if lh:
            fundline += (f'<br>龙虎榜净买 <b class="{"up" if lh["net_buy"] >= 0 else "down"}">'
                         f'{lh["net_buy"]/1e8:+.2f}亿</b> · {esc((lh.get("reason") or "")[:30])}')
        fundline += "</div>"
        cards += f"""<div class="card">
          <div class="cardhead"><span class="rankbadge">{i}</span>
            <div><b>{esc(s['name'])}</b><span class="code">{esc(s['code'])} · {esc(s['industry_name'])}</span></div>
            <div class="cardscore">{sc['composite']:.1f}</div></div>
          <div class="dims">
            <div><span>行业</span>{score_bar(sc['industry'],'#60a5fa')}<em>{sc['industry']:.0f}</em></div>
            <div><span>资金</span>{score_bar(sc['capital'],'#22d3a6')}<em>{sc['capital']:.0f}</em></div>
            <div><span>位置</span>{score_bar(sc['position'],'#c084fc')}<em>{sc['position']:.0f}</em></div>
            <div><span>启动</span>{score_bar(sc['ignition'],'#f5a524')}<em>{sc['ignition']:.0f}</em></div>
          </div>
          <ul class="reasons">{reason}</ul>
          {fundline}
          <div class="riskline">风险：{esc(risks)}</div>
        </div>"""

    scatter = build_scatter(top)

    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>A股四维扫描 · {now[:10]}</title>
<style>
:root{{--bg:#0b0f17;--panel:#121826;--panel2:#171f2f;--line:#222c3f;
--text:#e6edf7;--muted:#8b98ad;--green:#22d3a6;--red:#ff5c7a;--amber:#f5a524;
--blue:#60a5fa;--purple:#c084fc}}
*{{box-sizing:border-box}}
body{{margin:0;background:radial-gradient(1200px 600px at 20% -10%,#152033 0,var(--bg) 60%);
color:var(--text);font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;
padding:28px 22px 60px}}
.wrap{{max-width:1360px;margin:0 auto}}
header{{display:flex;flex-wrap:wrap;align-items:flex-end;justify-content:space-between;gap:16px;margin-bottom:22px}}
h1{{font-size:26px;margin:0;letter-spacing:.5px}}
h1 small{{display:block;color:var(--muted);font-size:12px;font-weight:400;margin-top:6px;letter-spacing:1px}}
.badge{{padding:7px 14px;border-radius:999px;font-size:13px;font-weight:600}}
.good{{background:rgba(34,211,166,.15);color:var(--green);border:1px solid rgba(34,211,166,.35)}}
.warn{{background:rgba(245,165,36,.14);color:var(--amber);border:1px solid rgba(245,165,36,.35)}}
.bad{{background:rgba(255,92,122,.14);color:var(--red);border:1px solid rgba(255,92,122,.35)}}
.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin-bottom:18px}}
.idx{{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:14px 16px}}
.idx span{{display:block;color:var(--muted);font-size:12px;margin-bottom:8px}}
.idx b{{font-size:20px}} .idx em{{display:block;font-style:normal;color:var(--muted);font-size:12px;margin-top:4px}}
.up{{color:var(--red)}} .down{{color:var(--green)}}
.panel{{background:linear-gradient(180deg,var(--panel2),var(--panel));border:1px solid var(--line);
border-radius:16px;padding:20px;margin-bottom:18px;overflow:hidden}}
.panel h2{{font-size:15px;margin:0 0 16px;display:flex;align-items:center;gap:8px}}
.panel h2::before{{content:"";width:4px;height:16px;border-radius:2px;background:var(--green)}}
.two{{display:grid;grid-template-columns:1.1fr .9fr;gap:18px}}
@media(max-width:900px){{.two{{grid-template-columns:1fr}}}}
.indrow{{display:flex;align-items:center;gap:10px;margin:9px 0;font-size:13px}}
.indname{{width:84px;color:#c3ccdd}} .indtrack{{flex:1;height:6px;background:#1c2536;border-radius:4px;overflow:hidden}}
.indtrack i{{display:block;height:100%;border-radius:4px}} .indtrack .pos{{background:linear-gradient(90deg,#ff5c7a,#ff8fa5)}}
.indtrack .neg{{background:linear-gradient(90deg,#22d3a6,#5eead4)}}
.indval{{width:58px;text-align:right;font-variant-numeric:tabular-nums}}
.indflow{{width:58px;text-align:right;color:var(--muted);font-size:12px;font-variant-numeric:tabular-nums}}
table{{width:100%;border-collapse:collapse;font-size:13px}}
th{{text-align:left;color:var(--muted);font-weight:500;font-size:12px;padding:10px 8px;
border-bottom:1px solid var(--line);white-space:nowrap;position:sticky;top:0;background:#141c2b}}
td{{padding:12px 8px;border-bottom:1px solid rgba(34,44,63,.55);vertical-align:middle}}
tr:hover td{{background:rgba(96,165,250,.05)}}
.rank{{color:var(--muted);font-variant-numeric:tabular-nums;width:34px}}
.stock b{{font-size:14px}} .stock span{{display:block;color:var(--muted);font-size:11px;margin-top:2px}}
.num{{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}}
.sm{{color:#b9c4d6}} .ind{{color:#b9c4d6;font-size:12px}}
.scorecell{{min-width:110px}} .scorecell b{{display:block;font-size:16px;margin-bottom:5px;color:var(--green)}}
.bar{{height:5px;background:#1c2536;border-radius:4px;overflow:hidden}}
.bar i{{display:block;height:100%;border-radius:4px}}
.tag{{display:inline-block;padding:2px 7px;border-radius:6px;font-size:11px;margin:2px 2px 2px 0;white-space:nowrap}}
.tag.risk{{background:rgba(245,165,36,.12);color:var(--amber)}}
.tag.star{{background:rgba(34,211,166,.16);color:var(--green)}}
.fundcell,.lhbcell{{font-size:11px;line-height:1.55}}
.fundcell{{white-space:nowrap}}
.fundcell>b{{display:inline-block;padding:1px 6px;border-radius:5px;background:#1b2434;margin-right:4px}}
.adj{{font-size:11px;font-weight:600;margin-left:4px;vertical-align:middle}}
.fundmeta{{display:block;color:var(--muted);font-size:10.5px;margin-top:1px;white-space:nowrap}}
.lhbcell{{max-width:160px;white-space:normal}} .lhbcell>b{{font-size:12.5px}}
.muted{{color:var(--muted)}}
.gA{{color:#22d3a6}} .gB{{color:#60a5fa}} .gC{{color:#f5a524}} .gD{{color:#ff5c7a}}
.mini td,.mini th{{padding:8px 6px;font-size:12px}}
.lhbrow{{display:flex;align-items:center;gap:8px;padding:9px 0;
border-bottom:1px solid rgba(34,44,63,.55);font-size:12.5px}}
.lhbrank{{width:18px;color:var(--muted);font-variant-numeric:tabular-nums}}
.lhbname{{width:92px;display:flex;align-items:center;gap:4px}}
.lhbnet{{width:64px;text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}}
.lhbreason{{flex:1;color:var(--muted);font-size:11px;overflow:hidden;
text-overflow:ellipsis;white-space:nowrap}}
.tag.pick{{background:rgba(34,211,166,.16);color:var(--green);font-size:10px;padding:1px 5px}}
.fundline{{margin-top:9px;padding:8px 10px;background:#141c2b;border:1px solid var(--line);
border-radius:8px;font-size:11.5px;line-height:1.75;color:#c3ccdd}}
.fundline b{{font-weight:700}}
.cards{{display:grid;grid-template-columns:repeat(auto-fit,minmax(330px,1fr));gap:14px}}
.card{{background:var(--panel2);border:1px solid var(--line);border-radius:14px;padding:16px}}
.cardhead{{display:flex;align-items:center;gap:12px;margin-bottom:12px}}
.cardhead b{{font-size:16px}} .code{{display:block;color:var(--muted);font-size:11px;margin-top:3px}}
.rankbadge{{width:24px;height:24px;border-radius:8px;background:#1e2a3d;color:var(--green);
display:flex;align-items:center;justify-content:center;font-size:12px;font-weight:700}}
.cardscore{{margin-left:auto;font-size:22px;font-weight:700;color:var(--green);font-variant-numeric:tabular-nums}}
.dims{{display:grid;grid-template-columns:1fr 1fr;gap:8px 16px;margin-bottom:10px}}
.dims>div{{display:flex;align-items:center;gap:8px;font-size:12px;color:var(--muted)}}
.dims .bar{{flex:1}} .dims em{{font-style:normal;width:24px;text-align:right;color:var(--text)}}
.reasons{{margin:0;padding-left:16px;color:#c3ccdd;font-size:12.5px;line-height:1.75}}
.reasons li{{margin:2px 0}}
.riskline{{margin-top:10px;padding-top:9px;border-top:1px dashed var(--line);
color:var(--amber);font-size:12px}}
.foot{{color:var(--muted);font-size:12px;line-height:1.9;margin-top:8px}}
.foot b{{color:#b9c4d6}}
.kpis{{display:flex;flex-wrap:wrap;gap:22px}}
.kpi b{{display:block;font-size:22px;color:var(--text)}}
.kpi span{{color:var(--muted);font-size:12px}}
svg text{{fill:var(--muted);font-size:11px}}
</style></head><body><div class="wrap">
<header>
  <h1>A股四维扫描 · 低位启动 × 主力进场
    <small>行业景气 · 资金强度 · 位置 · 启动信号 · 基本面加减分 ｜ {esc(now)}</small></h1>
  <div class="badge {level_class}">市场状态：{esc(m['level'])} · {esc(m['text'])}</div>
</header>

<div class="grid">{idx_cards}
  <div class="idx"><span>全市场上涨占比</span><b class="up">{m['breadth']*100:.0f}%</b>
    <em>行业主力净流入合计 {m['total_inflow']/1e8:.0f} 亿</em></div>
  <div class="idx"><span>扫描漏斗</span><b>{st['universe']} → {st['candidates']}</b>
    <em>入池 {st['filtered']} · 精算 {st['candidates']} · 入选 {len(top)}</em></div>
  <div class="idx"><span>四维共振</span><b class="up">{st.get('resonance', 0)}</b>
    <em>行业 / 资金 / 位置 / 启动 均 ≥ 60</em></div>
  <div class="idx"><span>龙虎榜上榜</span><b class="{'up' if st.get('lhb_count') else ''}">{st.get('lhb_count', 0)}</b>
    <em>最近交易日 {esc(payload.get('lhb_date') or '—')}</em></div>
  <div class="idx"><span>基本面 A/B</span><b class="up">{st.get('fund_ab', 0)}</b>
    <em>入榜标的 · 最新报告期</em></div>
</div>

<div class="two">
  <div class="panel"><h2>今日强势行业 TOP10</h2>{ind_bars}</div>
  <div class="panel"><h2>四维交叉分布</h2>{scatter}
    <div class="foot">横轴为位置分（越右越低位），纵轴为启动分（越上越刚启动），
    圆点越大资金分越高、越绿行业分越高；右上象限为「低位 + 刚启动」共振区。</div></div>
</div>

<div class="panel"><h2>核心榜单 TOP{len(top)}</h2>
<div style="overflow:auto;max-height:640px"><table>
<thead><tr><th>#</th><th>股票</th><th>行业</th><th>现价</th><th>涨幅</th><th>综合</th>
<th>行业</th><th>资金</th><th>位置</th><th>启动</th><th>主力(亿)</th><th>量比</th><th>换手</th>
<th>基本面</th><th>龙虎榜</th><th>标签</th></tr></thead>
<tbody>{rows}</tbody></table></div></div>

<div class="two">
  <div class="panel"><h2>入选标的基本面</h2>
    <div style="overflow:auto"><table class="mini">
    <thead><tr><th>股票</th><th>评级</th><th>PE</th><th>PB</th><th>ROE</th>
    <th>营收同比</th><th>净利同比</th><th>毛利率</th></tr></thead>
    <tbody>{fund_rows}</tbody></table></div>
    <div class="foot">PE 为动态市盈率；评级参与综合分加减（A +5 / B +1.5 / C 0 / D −5），不改四维明细。数据来自东方财富最新报告期。</div>
  </div>
  <div class="panel"><h2>龙虎榜资金 TOP 10{(' · ' + esc(lhb_date)) if lhb_date else ''}</h2>{lhb_rows}
    <div class="foot">龙虎榜为最近交易日盘后数据；盘中当日榜单尚未发布时显示上一交易日。
    「入选」表示同时在本次四维榜单中。</div>
  </div>
</div>

<div class="panel"><h2>重点标的解读</h2><div class="cards">{cards}</div></div>

<div class="panel"><h2>方法与口径</h2>
<div class="foot">
<b>行业景气</b>：申万二级行业（腾讯/东财）今日平均涨幅、成分股上涨占比、行业内正流入个股主力资金合计的横截面分位。<br>
<b>资金强度</b>：主力净额 / 自由流通市值、量比、换手健康度、成交额放大、净流入规模。<br>
<b>位置</b>：60 日价格分位、偏离 60 日线、20 日涨幅、距 60 日高点，偏好「底部抬升但未炒高」。<br>
<b>启动</b>：当日涨幅、量比、20/60 日平台突破、均线金叉、MACD 翻红、收盘位置。<br>
<b>硬门槛</b>：主力净流入 &gt; 0、站上 20 日线、60 日分位 ≤ {cfg['scan']['max_pct60']:.0%}、
偏离 60 日线 ≤ {cfg['scan']['max_dist_ma60']:.0%}、20 日涨幅 ≤ {cfg['scan']['max_ret20']:.0%}；
剔除 ST/退市/次新/北交所与涨停附近标的。<br>
<b>基本面</b>：PE(动)、PB、ROE、营收/净利同比、毛利率、总市值，来自东方财富最新报告期；
评级用于综合分加减，不改四维明细。<br>
<b>龙虎榜</b>：最近交易日上榜个股的净买入与上榜原因，盘后更新；当日盘中未发布时显示上一交易日。<br>
<b>基本面评级</b>：A＝ROE≥15% 且净利增速≥15% 且 0&lt;PE≤50；
B＝ROE≥8% 且净利正增长 且 0&lt;PE≤80；
D＝亏损或净利下滑≥30%；其余为 C。<br>
<b>综合分</b>：四维加权分 + 基本面加减分；A +5.0、B +1.5、C 0、D −5.0，
可在 config.py 的 <code>fundamentals.bonus</code> 调整或关闭。<br>
<b>说明</b>：本报告为量化初筛结果，不构成投资建议；盘中数据为实时快照，收盘后复跑更稳定。
</div></div>
</div></body></html>"""


def build_scatter(top):
    if not top:
        return "<div class='foot'>暂无数据</div>"
    w, h = 620, 380
    ml, mr, mt, mb = 46, 18, 18, 40
    pw, ph = w - ml - mr, h - mt - mb

    def x(v):
        return ml + max(0, min(100, v)) / 100 * pw

    def y(v):
        return mt + ph - max(0, min(100, v)) / 100 * ph

    grid = ""
    for v in range(0, 101, 20):
        grid += f'<line x1="{x(0)}" y1="{y(v)}" x2="{x(100)}" y2="{y(v)}" stroke="#1e2738"/>'
        grid += f'<text x="{ml-8}" y="{y(v)+4}" text-anchor="end">{v}</text>'
        grid += f'<line x1="{x(v)}" y1="{y(0)}" x2="{x(v)}" y2="{y(100)}" stroke="#1e2738"/>'
        grid += f'<text x="{x(v)}" y="{h-mb+18}" text-anchor="middle">{v}</text>'

    # 右上象限底色
    quad = (f'<rect x="{x(50)}" y="{y(100)}" width="{x(100)-x(50)}" '
            f'height="{y(50)-y(100)}" fill="rgba(34,211,166,.06)"/>'
            f'<text x="{x(52)}" y="{y(96)}" fill="#22d3a6" font-size="11">低位 + 刚启动 共振区</text>')

    dots = ""
    for i, s in enumerate(top):
        sc = s["scores"]
        r = 3 + sc["capital"] / 28
        hue = 165 if sc["industry"] >= 60 else (200 if sc["industry"] >= 40 else 215)
        fill = f"hsla({hue},70%,55%,.78)"
        cx, cy = x(sc["position"]), y(sc["ignition"])
        dots += (f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" fill="{fill}" '
                 f'stroke="#0b0f17" stroke-width="1"/>')
        if i < 8:
            dots += (f'<text x="{cx+7:.1f}" y="{cy-6:.1f}" font-size="10" '
                     f'fill="#dbe5f3">{esc(s["name"])}</text>')
    return (f'<svg viewBox="0 0 {w} {h}" width="100%" height="auto">{quad}{grid}{dots}'
            f'<text x="{w/2}" y="{h-6}" text-anchor="middle">位置分</text>'
            f'<text x="14" y="{h/2}" transform="rotate(-90 14 {h/2})" text-anchor="middle">启动分</text>'
            f'</svg>')


def main():
    ap = argparse.ArgumentParser(description="A股全市场四维扫描")
    ap.add_argument("--top", type=int, default=None, help="榜单数量")
    ap.add_argument("--workers", type=int, default=None, help="并发线程数")
    ap.add_argument("--outdir", type=str, default=None, help="输出目录")
    args = ap.parse_args()
    try:
        sys.exit(run(args))
    except KeyboardInterrupt:
        print("\n已中断")
        sys.exit(130)


if __name__ == "__main__":
    main()
