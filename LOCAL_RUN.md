# A股四维扫描 · 本地运行指南

面向把代码放到自己电脑上运行的场景。整套系统只依赖 Python 和两个第三方库，数据源以公开行情接口为主，通达信为可选项。

---

## 0. 五分钟快速开始

macOS / Linux：

```bash
git clone https://github.com/JerryWuJinMei/Stock-Analysis.git
cd Stock-Analysis/ashare
python3 -m venv .venv && source .venv/bin/activate
pip install pandas numpy
python3 scan.py --top 25
```

Windows（PowerShell）：

```powershell
git clone https://github.com/JerryWuJinMei/Stock-Analysis.git
cd Stock-Analysis\ashare
py -m venv .venv
.venv\Scripts\Activate.ps1
pip install pandas numpy
python scan.py --top 25
```

运行完成后打开：

```
ashare/output/YYYYMMDD/report.html
```

---

## 1. 环境要求

| 项目 | 要求 |
|---|---|
| Python | 3.9 及以上，推荐 3.10–3.12 |
| 依赖 | `pandas`、`numpy`（其余全部是标准库） |
| 网络 | 能访问新浪财经、腾讯行情、东方财富 |
| 操作系统 | Windows / macOS / Linux |
| 时区 | 建议设为 `Asia/Shanghai` |

时区很重要：盘中量比折算、报告日期都按本机时间计算。如果本机不在东八区，建议：

```bash
# macOS / Linux 临时指定
TZ=Asia/Shanghai python3 scan.py --top 25
```

Windows 建议直接在系统设置里把时区改为「北京」。

---

## 2. 获取代码

### 方式一：Git 克隆（推荐）

```bash
git clone https://github.com/JerryWuJinMei/Stock-Analysis.git
```

后续更新：

```bash
cd Stock-Analysis
git pull
```

### 方式二：ZIP

GitHub 仓库页 → `Code` → `Download ZIP`，解压即可。

解压后的目录结构：

```
Stock-Analysis/
├── README.md
└── ashare/
    ├── scan.py                 # 主流程
    ├── factors.py              # 四维因子与硬门槛
    ├── free_data.py            # 免费数据源
    ├── tdx_data.py             # 通达信数据
    ├── mcp_client.py           # 通达信 MCP 客户端
    ├── config.py               # 参数与权重
    └── intraday_scheduler.py   # 盘中定时刷新
```

`cache/`、`output/`、`logs/` 是运行时目录，已被 `.gitignore` 忽略，首次运行会自动创建。

---

## 3. 安装依赖

建议使用虚拟环境，避免污染系统 Python。

### macOS / Linux

```bash
cd Stock-Analysis/ashare
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install pandas numpy
```

### Windows PowerShell

```powershell
cd Stock-Analysis\ashare
py -m venv .venv
.venv\Scripts\Activate.ps1
pip install --upgrade pip
pip install pandas numpy
```

如果 PowerShell 提示禁止运行脚本：

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

### 验证

```bash
python -c "import pandas, numpy; print(pandas.__version__, numpy.__version__)"
```

---

## 4. 可选：接入通达信数据

不配置也能完整运行。程序默认走免费数据通道；配置后优先使用通达信的全市场主力资金，资金口径更完整。

需要两个环境变量：

| 变量 | 说明 |
|---|---|
| `TDX_MCP_URL` | MCP 地址，默认 `https://txmcp.tdx.com.cn:3001/traemcp` |
| `TDX_AUTH_TOKEN` | 通达信授权 token |

### 设置方式

macOS / Linux（当前终端生效）：

```bash
export TDX_AUTH_TOKEN="你的token"
python3 scan.py --top 25
```

Windows PowerShell：

```powershell
$env:TDX_AUTH_TOKEN="你的token"
python scan.py --top 25
```

Windows CMD：

```bat
set TDX_AUTH_TOKEN=你的token
python scan.py --top 25
```

长期生效请写入 shell 配置文件（`~/.zshrc`、`~/.bashrc`）或系统环境变量。

### 额度与降级

- 通达信调用有额度限制。额度不足时日志会提示，程序会自动切到新浪资金流，不会中断。
- 免费通道建议扫描间隔不低于 10 分钟，避免触发接口限流。

---

## 5. 运行一次扫描

```bash
cd Stock-Analysis/ashare
python3 scan.py --top 25
```

### 命令行参数

| 参数 | 默认 | 说明 |
|---|---|---|
| `--top` | 25 | 报告展示的榜单数量 |
| `--workers` | 8 | 并发线程数；网络不稳定时调低到 4 |
| `--outdir` | `output/YYYYMMDD` | 自定义输出目录 |

示例：

```bash
python3 scan.py --top 30 --workers 4
```

### 控制台输出

正常会经过六个阶段：

```
[1/6] 全市场快照与指数
[2/6] 主力资金
[3/6] 行业景气与成分映射
[4/6] 拉取候选股日线并计算技术因子
[5/6] 四维打分与交叉研判
[5.5/6] 基本面与龙虎榜
[6/6] 输出报告
```

最后打印市场状态和前 10 名，单轮通常 10–20 秒。

---

## 6. 输出文件

| 文件 | 内容 |
|---|---|
| `output/YYYYMMDD/report.html` | 可视化报告 |
| `output/YYYYMMDD/picks.csv` | 全量入榜明细，UTF-8 BOM，可直接用 Excel 打开 |
| `output/YYYYMMDD/scan.json` | 结构化结果，便于二次开发 |
| `output/latest.html` | 最新一次报告副本，路径固定 |

打开报告：

```bash
# macOS
open output/20261202/report.html

# Windows
start output\20261202\report.html

# Linux
xdg-open output/20261202/report.html
```

报告包含：指数与市场状态、强势行业、四维散点、核心榜单、基本面画像、龙虎榜资金 TOP、重点标的解读、方法与口径。

---

## 7. 盘中每 30 分钟自动刷新

### 常驻运行

```bash
cd Stock-Analysis/ashare
python3 intraday_scheduler.py
```

固定时点：

```
09:35 / 10:05 / 10:35 / 11:05
13:05 / 13:35 / 14:05 / 14:35 / 15:05
```

- 周末自动跳过。
- 每个时点会用上证指数快照日期判断是否开市，休市日跳过。
- 15:05 之后自动等待下一个工作日，不需要每天重启。
- 启动时如果正处于交易时段，会立即补跑一次。

### 其他参数

```bash
python3 intraday_scheduler.py --no-now   # 启动时不立即跑
python3 intraday_scheduler.py --once     # 立即跑一次后退出
```

### 后台常驻

macOS / Linux：

```bash
nohup python3 intraday_scheduler.py > logs/scheduler.out 2>&1 &
```

停止：

```bash
pkill -f intraday_scheduler.py
```

Windows：保持一个终端窗口运行即可；如果希望开机自启，可在「任务计划程序」中创建任务，操作为 `python.exe`，参数 `intraday_scheduler.py`，起始目录设为 `...\ashare`。

### 日志

```
logs/intraday.log
```

每轮会记录开始时间、耗时、返回码和前几名摘要。

### 用 cron 代替常驻（可选）

如果只想在固定时点各跑一次，可以不常驻，改用系统定时任务：

```cron
35 9 * * 1-5 cd /path/to/Stock-Analysis/ashare && /usr/bin/python3 scan.py --top 25 >> logs/scan.log 2>&1
5 10 * * 1-5 cd /path/to/Stock-Analysis/ashare && /usr/bin/python3 scan.py --top 25 >> logs/scan.log 2>&1
```

注意：cron 的时区取决于系统时区，务必确认是 `Asia/Shanghai`。

---

## 8. 参数调整（config.py）

所有核心参数都在 `ashare/config.py`，改完直接重跑即可，不需要改代码。

### 四维权重

```python
"weights": {
    "industry": 0.18,
    "capital": 0.30,
    "position": 0.20,
    "ignition": 0.32,
}
```

四项合计必须为 1.0。偏短线可提高 `ignition`；偏稳健可提高 `position` 或 `industry`。

### 基本面加减分

```python
"fundamentals": {
    "enable": True,
    "bonus": {"A": 5.0, "B": 1.5, "C": 0.0, "D": -2.0},
}
```

- 设为 `"enable": False` 可完全关闭基本面调整。
- 想更看重质量：提高 A，或把 D 调得更负。
- 想弱化基本面：把 A/B/D 都调小。

### 股票池门槛

```python
"universe": {
    "min_price": 3.0,
    "min_free_mcap": 1.0e9,
    "min_turnover": 1.5,
    "max_turnover": 25.0,
    "min_listed_days": 60,
    "min_volume_ratio": 1.0,
    "min_chg": 0.5,
    "max_chg_main": 8.5,
    "max_chg_gem": 13.0,
}
```

- 想排除小市值：提高 `min_free_mcap`。
- 想避免追高：降低 `max_chg_main`。
- 想放宽换手：调整 `max_turnover`。

### 位置与启动上限

```python
"scan": {
    "max_pct60": 0.88,
    "max_dist_ma60": 0.15,
    "max_ret20": 0.35,
}
```

### 输出

```python
"output": {
    "top_n": 25,
    "min_ignition": 50,
}
```

`min_ignition` 是启动分下限。调高会更偏向“已经动起来”的票，调低会纳入更多潜伏型。

---

## 9. 常见问题

**Q1：扫描结果为空或只有几十只？**

先检查网络是否能访问新浪/腾讯/东财；免费接口在短时间内频繁请求会被限流，等待 10 分钟后重试。也可以用 `--workers 4` 降低并发。

**Q2：日志提示「通达信不可用 / quota」怎么办？**

不用处理。程序会自动切到免费数据通道，只是主力资金口径略有差异。等额度恢复后会自动优先使用通达信。

**Q3：龙虎榜为什么不是今天的？**

龙虎榜由交易所盘后发布，盘中只能看到上一交易日。想看当天榜单，请在 18:30 之后手动跑一次：

```bash
python3 scan.py --top 25
```

**Q4：基本面显示「—」或评级为 C？**

说明该股票在东方财富最新报告期缺少对应字段，或 PE 为负。程序不会编造数据，缺失就显示「—」。

**Q5：Windows 下中文乱码？**

报告本身是 UTF-8；CSV 带 BOM，Excel 可直接打开。终端乱码可执行 `chcp 65001`。

**Q6：Python 3.8 报 `zoneinfo` 错误？**

升级到 Python 3.9+。无法升级时安装：

```bash
pip install backports.zoneinfo
```

**Q7：报告时间和当前时间对不上？**

检查系统时区是否为 `Asia/Shanghai`。非东八区会导致日期、量比折算出现偏差。

**Q8：能否在收盘后跑？**

可以，而且更稳定。收盘后数据是最终值，不受尾盘波动影响。

---

## 10. 数据口径

| 数据 | 来源 | 说明 |
|---|---|---|
| 实时行情 | 新浪 / 腾讯 | 全市场快照与日线 |
| 主力资金 | 通达信优先，新浪回退 | 通达信额度不足时自动降级 |
| 行业 | 腾讯申万二级 + 东财 | 行业涨幅、资金、广度 |
| 基本面 | 东方财富 | PE/PB/ROE/营收与净利同比，最新报告期 |
| 龙虎榜 | 东方财富 | 最近一个有数据的交易日，盘后更新 |

评分结构：

```
综合分 = 行业 × 18% + 资金 × 30% + 位置 × 20% + 启动 × 32% + 基本面加减分
```

基本面只调整综合分与排名，不改变四维明细。

---

## 11. 目录说明

```
ashare/
├── cache/        # 行业映射、基本面缓存（自动生成，已忽略）
├── logs/         # 调度器日志（自动生成，已忽略）
├── output/       # 每日报告与 CSV（自动生成，已忽略）
├── config.py
├── factors.py
├── free_data.py
├── intraday_scheduler.py
├── mcp_client.py
├── scan.py
└── tdx_data.py
```

---

## 12. 风险声明

本工具是量化初筛，不是投资建议。四维评分与基本面加减分只用于缩小范围和排序，不保证上涨。盘中数据为实时快照，尾盘可能变化；请结合仓位管理、止损纪律和自身风险承受能力使用。
