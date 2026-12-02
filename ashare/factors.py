"""四维因子：行业景气 / 资金强度 / 位置 / 启动，以及综合评分。"""
import math
import numpy as np
import pandas as pd

DIMENSIONS = ("industry", "capital", "position", "ignition")


def _gauss(x, mu, sigma):
    if x is None or not np.isfinite(x):
        return 0.0
    return 100.0 * math.exp(-0.5 * ((x - mu) / sigma) ** 2)


def _pct(series, value, higher_better=True):
    """value 在 series 中的分位（0~100）。"""
    s = pd.Series(series).dropna()
    if len(s) == 0 or not np.isfinite(value):
        return 50.0
    p = float((s < value).mean() * 100)
    return p if higher_better else 100 - p


def ema(series, n):
    return pd.Series(series).ewm(span=n, adjust=False).mean()


def macd_hist(close):
    dif = ema(close, 12) - ema(close, 26)
    dea = ema(dif, 9)
    return dif, dea, dif - dea


def compute_tech(df, attach, session_frac=1.0):
    """从日 K 线计算位置、趋势、启动与技术指标。"""
    if df is None or len(df) < 25:
        return None
    close = df["Close"].astype(float).values
    high = df["High"].astype(float).values
    low = df["Low"].astype(float).values
    vol = df["Volume"].astype(float).values
    amt = df["Amount"].astype(float).values if "Amount" in df else np.zeros_like(close)

    c = close[-1]
    n = len(close)
    win60 = close[-60:]
    hi60, lo60 = float(np.max(win60)), float(np.min(win60))
    pct60 = (c - lo60) / (hi60 - lo60) if hi60 > lo60 else 0.5
    dist60high = c / hi60 - 1 if hi60 > 0 else 0.0

    ma = {k: float(np.mean(close[-k:])) for k in (5, 10, 20, 60)}
    prev20max = float(np.max(close[-21:-1])) if n >= 22 else float(np.max(close[:-1]))
    prev60max = float(np.max(close[-61:-1])) if n >= 62 else float(np.max(close[:-1]))
    ret20 = c / close[-21] - 1 if n >= 22 else 0.0
    ret5 = c / close[-6] - 1 if n >= 7 else 0.0

    dif, dea, hist = macd_hist(pd.Series(close))
    macd_turn = bool(hist.iloc[-1] > 0 and (hist.iloc[-4:-1] <= 0).any())
    ma5 = pd.Series(close).rolling(5).mean().values
    ma20 = pd.Series(close).rolling(20).mean().values
    ma_cross = False
    for i in range(max(1, n - 6), n):
        if np.isfinite(ma5[i]) and np.isfinite(ma20[i]) and ma5[i] > ma20[i] and ma5[i - 1] <= ma20[i - 1]:
            ma_cross = True
            break

    prev_amt5 = float(np.mean(amt[-6:-1])) if n >= 6 else 0.0
    amount_ratio = (amt[-1] / session_frac) / prev_amt5 if prev_amt5 > 0 else 1.0

    prev_vol5 = float(np.mean(vol[-6:-1])) if n >= 6 else 0.0
    vol_ratio_calc = (vol[-1] / session_frac) / prev_vol5 if prev_vol5 > 0 else 1.0

    unit = attach.get("unit") or 100
    vwap = amt[-1] / (vol[-1] * unit) if vol[-1] > 0 else c
    vwap_strength = c / vwap - 1 if vwap > 0 else 0.0
    rng = high[-1] - low[-1]
    close_pos = (c - low[-1]) / rng if rng > 0 else 0.5

    trs = []
    for i in range(n - 10, n):
        if i <= 0:
            continue
        tr = max(high[i] - low[i], abs(high[i] - close[i - 1]), abs(low[i] - close[i - 1]))
        trs.append(tr / close[i] if close[i] else 0)
    atr10 = float(np.mean(trs)) if trs else 0.0

    return {
        "close": c, "pct60": pct60, "dist60high": dist60high,
        "ma5": ma[5], "ma10": ma[10], "ma20": ma[20], "ma60": ma[60],
        "dist_ma20": c / ma[20] - 1 if ma[20] else 0.0,
        "dist_ma60": c / ma[60] - 1 if ma[60] else 0.0,
        "ret5": ret5, "ret20": ret20,
        "above_ma20": bool(c > ma[20]),
        "breakout20": bool(c > prev20max),
        "breakout60": bool(c > prev60max),
        "ma_cross": ma_cross,
        "macd_turn": macd_turn,
        "macd_hist": float(hist.iloc[-1]),
        "amount_ratio": amount_ratio,
        "vol_ratio_calc": vol_ratio_calc,
        "vwap_strength": vwap_strength,
        "close_pos": close_pos,
        "atr10": atr10,
        "bars": n,
    }


def build_industry_stats(board_stats):
    """行业景气：今日涨幅、5/20 日动量、主力净流入、上涨家数占比。"""
    stats = {}
    for row in board_stats:
        stats[row["code"]] = dict(row)
    if not stats:
        return stats

    pool = list(stats.values())
    for m, key in [
        ("industry_chg_pct", "chg"),
        ("industry_ret5_pct", "ret5"),
        ("industry_ret20_pct", "ret20"),
        ("industry_inflow_pct", "inflow"),
        ("industry_breadth_pct", "breadth"),
    ]:
        src = [v[key] for v in pool]
        for v in pool:
            v[m] = _pct(src, v[key], True)
    return stats


def score_candidates(candidates, industry_stats, cfg):
    """对候选股做四维打分。candidates: list[dict]，含 tech / industry 字段。"""
    if not candidates:
        return []

    def dim_industry(c):
        ind = c.get("industry_stat") or {}
        subs = {
            "行业今日涨幅": (ind.get("industry_chg_pct", 50), 0.30),
            "行业5日动量": (ind.get("industry_ret5_pct", 50), 0.25),
            "行业资金": (ind.get("industry_inflow_pct", 50), 0.25),
            "行业广度": (ind.get("industry_breadth_pct", 50), 0.20),
        }
        return _weighted(subs), subs

    def dim_capital(c):
        t = c["tech"]
        intensity = c["main_inflow"] / c["free_mcap"] * 100 if c["free_mcap"] > 0 else 0
        subs = {
            "资金强度": (_pct(c["_all_intensity"], intensity, True), 0.35),
            "量比": (_pct(c["_all_vr"], c["volume_ratio"], True), 0.25),
            "换手健康度": (_gauss(c["turnover"], 7.0, 6.0), 0.15),
            "成交额放大": (_pct(c["_all_amt_ratio"], t["amount_ratio"], True), 0.15),
            "净流入规模": (_pct(c["_all_inflow"], c["main_inflow"], True), 0.10),
        }
        return _weighted(subs), subs

    def dim_position(c):
        t = c["tech"]
        subs = {
            "60日位置": (_gauss(t["pct60"], 0.42, 0.26), 0.45),
            "偏离60日线": (_gauss(t["dist_ma60"], -0.01, 0.10), 0.25),
            "20日涨幅": (_gauss(t["ret20"], 0.05, 0.18), 0.15),
            "距60日高点": (_gauss(t["dist60high"], -0.03, 0.15), 0.15),
        }
        return _weighted(subs), subs

    def dim_ignition(c):
        t = c["tech"]
        breakout = 100 if t["breakout60"] else (80 if t["breakout20"] else 30)
        subs = {
            "当日涨幅": (_gauss(c["chg"], 4.0, 3.0), 0.20),
            "量比强度": (_gauss(c["volume_ratio"], 2.3, 1.2), 0.20),
            "平台突破": (breakout, 0.20),
            "均线金叉": (100 if t["ma_cross"] else 35, 0.13),
            "MACD翻红": (100 if t["macd_turn"] else 45, 0.13),
            "收盘位置": (t["close_pos"] * 100, 0.14),
        }
        return _weighted(subs), subs

    def _weighted(subs):
        total_w = sum(w for _, w in subs.values())
        return sum(v * w for v, w in subs.values()) / total_w if total_w else 0

    # 为资金维度准备横截面参考值
    all_intensity = [c["main_inflow"] / c["free_mcap"] * 100 for c in candidates if c["free_mcap"] > 0]
    all_vr = [c["volume_ratio"] for c in candidates]
    all_amt = [c["tech"]["amount_ratio"] for c in candidates]
    all_inflow = [c["main_inflow"] for c in candidates]
    for c in candidates:
        c["_all_intensity"] = all_intensity
        c["_all_vr"] = all_vr
        c["_all_amt_ratio"] = all_amt
        c["_all_inflow"] = all_inflow

    w = cfg["weights"]
    out = []
    for c in candidates:
        ind_s, ind_sub = dim_industry(c)
        cap_s, cap_sub = dim_capital(c)
        pos_s, pos_sub = dim_position(c)
        ign_s, ign_sub = dim_ignition(c)
        comp = (ind_s * w["industry"] + cap_s * w["capital"] +
                pos_s * w["position"] + ign_s * w["ignition"])
        c["scores"] = {
            "industry": round(ind_s, 1), "capital": round(cap_s, 1),
            "position": round(pos_s, 1), "ignition": round(ign_s, 1),
            "composite": round(comp, 1),
        }
        c["details"] = {
            "industry": {k: round(v, 1) for k, (v, _) in ind_sub.items()},
            "capital": {k: round(v, 1) for k, (v, _) in cap_sub.items()},
            "position": {k: round(v, 1) for k, (v, _) in pos_sub.items()},
            "ignition": {k: round(v, 1) for k, (v, _) in ign_sub.items()},
        }
        out.append(c)

    for c in out:
        for k in ("_all_intensity", "_all_vr", "_all_amt_ratio", "_all_inflow"):
            c.pop(k, None)
    out.sort(key=lambda x: x["scores"]["composite"], reverse=True)
    return out


def gate(c, cfg):
    """硬门槛 + 风险否决。返回 (是否通过, 原因列表)。"""
    u = cfg["universe"]
    s = cfg["scan"]
    t = c["tech"]
    reasons = []
    if c["price"] < u["min_price"]:
        reasons.append("股价过低")
    if c["free_mcap"] < u["min_free_mcap"]:
        reasons.append("自由流通市值过小")
    if not (u["min_turnover"] <= c["turnover"] <= u["max_turnover"]):
        reasons.append("换手率不在区间")
    if c["listed_days"] < u["min_listed_days"]:
        reasons.append("次新股")
    if c["volume_ratio"] < u["min_volume_ratio"]:
        reasons.append("量比不足")
    if c["main_inflow"] <= 0:
        reasons.append("主力净流出")
    if not t["above_ma20"]:
        reasons.append("未站上20日线")
    if t["pct60"] > s["max_pct60"]:
        reasons.append("60日位置偏高")
    if t["dist_ma60"] > s["max_dist_ma60"]:
        reasons.append("偏离60日线过大")
    if t["ret20"] > s["max_ret20"]:
        reasons.append("20日涨幅过大")
    triggers = sum(1 for x in (t["breakout20"], t["breakout60"],
                              t["ma_cross"], t["macd_turn"]) if x)
    strong_volume = (c["volume_ratio"] >= 2.0 and c["chg"] >= 2.5
                     and t["close_pos"] >= 0.6)
    if triggers == 0 and not strong_volume:
        reasons.append("缺少启动信号")
    return (len(reasons) == 0), reasons


def risk_tags(c):
    tags = []
    t = c["tech"]
    if c["chg"] >= 7:
        tags.append("追高风险")
    if c["turnover"] >= 15:
        tags.append("换手过热")
    if t["pct60"] >= 0.8:
        tags.append("位置偏高")
    if t["ret20"] >= 0.25:
        tags.append("短期涨幅大")
    if c["volume_ratio"] >= 5:
        tags.append("量比异常")
    if t["dist_ma60"] >= 0.10:
        tags.append("偏离均线")
    if c["listed_days"] < 120:
        tags.append("次新")
    return tags


def reasons_text(c):
    t = c["tech"]
    ind = c.get("industry_stat") or {}
    inflow_yi = c["main_inflow"] / 1e8
    intensity = c["main_inflow"] / c["free_mcap"] * 100 if c["free_mcap"] else 0
    parts = []
    if ind:
        parts.append(f"行业「{ind.get('name','')}」今日 {ind.get('chg',0):+.2f}%，"
                     f"5日 {ind.get('ret5',0)*100:+.1f}%，资金净流入 {ind.get('inflow',0)/1e8:.1f} 亿")
    parts.append(f"主力净流入 {inflow_yi:.2f} 亿（占自由流通市值 {intensity:.2f}%），量比 {c['volume_ratio']:.2f}，换手 {c['turnover']:.1f}%")
    parts.append(f"60日价格分位 {t['pct60']*100:.0f}%，距60日高点 {t['dist60high']*100:+.1f}%，"
                 f"20日涨幅 {t['ret20']*100:+.1f}%")
    ign = []
    if t["breakout60"]:
        ign.append("突破60日平台")
    elif t["breakout20"]:
        ign.append("突破20日平台")
    if t["ma_cross"]:
        ign.append("均线金叉")
    if t["macd_turn"]:
        ign.append("MACD红柱初现")
    if t["close_pos"] >= 0.75:
        ign.append("收盘接近日内高点")
    if t["vwap_strength"] > 0.005:
        ign.append("站上当日均价")
    parts.append("启动信号：" + ("、".join(ign) if ign else "温和放量"))
    return parts


def market_regime(indices, breadth, total_inflow):
    up = breadth * 100
    idx = indices.get("000001", {})
    chg = idx.get("chg", 0)
    if up >= 60 and chg > 0:
        level, text = "进攻", "市场普涨，可正常执行超短计划"
    elif up >= 45:
        level, text = "中性", "结构性行情，优先行业景气与资金共振标的"
    else:
        level, text = "防守", "赚钱效应偏弱，控制仓位、只做最强主线"
    return {
        "level": level, "text": text, "breadth": breadth,
        "index_chg": chg, "total_inflow": total_inflow,
        "indices": indices,
    }
