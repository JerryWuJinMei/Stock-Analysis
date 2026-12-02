"""扫描参数与权重。超短（1-3 日）风格默认配置，可直接改这里调参。"""

CONFIG = {
    # 四维权重（合计 1.0）
    "weights": {
        "industry": 0.18,   # 行业景气
        "capital": 0.30,    # 资金强度
        "position": 0.20,   # 位置（低位）
        "ignition": 0.32,   # 启动信号（超短核心）
    },

    # 股票池硬门槛
    "universe": {
        "min_price": 3.0,             # 最低股价
        "min_free_mcap": 1.0e9,       # 最小自由流通市值（元），10 亿
        "min_turnover": 1.5,          # 最小换手率 %
        "max_turnover": 25.0,         # 最大换手率 %
        "min_listed_days": 60,        # 上市天数下限，剔除次新
        "min_volume_ratio": 1.0,      # 最小量比
        "min_chg": 0.5,               # 当日涨幅下限 %
        "max_chg_main": 8.5,          # 主板涨幅上限 %（避免追涨停）
        "max_chg_gem": 13.0,          # 创业板/科创板涨幅上限 %
        "limit_up_main": 9.7,         # 主板涨停判定
        "limit_up_gem": 19.7,         # 双创涨停判定
        "exclude_markets": ["2"],     # 2=北交所
        "exclude_name_keywords": ["ST", "退", "N", "C"],
    },

    # 进入 K 线精算的候选数量（按资金强度预排序）
    "prefilter": {
        "top_by_intensity": 260,
        "top_by_inflow": 160,
        "top_by_volume_ratio": 120,
    },

    # 技术面 / 启动判定
    "scan": {
        "kline_bars": 130,
        "max_pct60": 0.88,        # 60 日价格分位上限（越低越靠底部）
        "max_dist_ma60": 0.15,    # 高于 60 日线不超过 15%
        "max_ret20": 0.35,        # 20 日涨幅上限，避免已经炒高
    },

    # 基本面加减分：只调整综合分，不改四维明细
    "fundamentals": {
        "enable": True,
        "bonus": {"A": 5.0, "B": 1.5, "C": 0.0, "D": -2.0},
    },

    # 输出
    "output": {
        "top_n": 25,
        "min_composite": 55,      # 综合分下限，低于则标记为观察
        "min_ignition": 50,       # 启动分下限，避免选出“还没动”的票
    },

    # 并发
    "workers": 8,
}
