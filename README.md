# quant-audit-learning

**你的回测到底试过多少次？让它替你记账，不替你吹牛。**

一个纯标准库、零依赖的 **L1/L2 审计型学习内核**：把每次参数、窗口、滚动验证试验按配置与数据指纹分桶记进持久化账本，让审计看到的试验次数 `N`、同桶 Sharpe 经验方差 `V[SR]` 与净化状态随试验累积而变准。

> 这是**审计记忆**，不是策略进化：不自动调参、不自动改配置、不放行策略、不推荐标的、不提供投资建议。L3（把审计结论自动回填配置）未实施。

### 30 秒看懂

| 给它什么 | 它算什么 | 它绝不做什么 |
|---|---|---|
| 试验账本 `_trials.json`（配置/数据指纹、参数、样本内 Sharpe） | 同桶真实试验次数 `N`、经验 `V[SR]`、诊断用 `dsr_empirical`、净化状态 | 调参、改配置、放行策略、荐股、给买卖点或收益承诺 |

**与付费技能的关系**：本仓库是 MIT 开源内核源码；`a-share-quant-research` 是方法学审查与合规边界的成品封装，内嵌由 `tools/sync_to_skill.py` 生成的同源自包含单文件（`tools/verify_sync.py` 校验指纹）。两侧的「审计记忆、不放行策略」边界完全一致。

## 它能做什么

| 能力 | 机制 | 作用 |
|---|---|---|
| 试验计数 `N` | 按 `(config_hash, data_hash)` 分桶，幂等去重 | 审计读到真实 `N`；无账本时 `dsr=null` 并标高风险，绝不以 `N=1` 的 PSR 冒充 DSR |
| 经验 `V[SR]`（L2） | 同桶历史年化 Sharpe 样本方差 / 252 | 输出 `sr_var_empirical` 与诊断用 `dsr_empirical`；样本 < 3 返回 `null`，仅诊断不作放行依据 |
| 口径隔离 | 策略源码指纹进 `config_hash`，关键列与复权口径进 `data_hash` | 改策略或换数据自动开新桶，不同口径的 `N` 不混算 |
| 账本加固 | 损坏账本先备份 `_trials.json.corrupt-<ts>` + 显式告警 + 默认 fail-closed | 杜绝静默归零放宽 DSR 门槛；显式授权才继续并留痕操作者、备份与 `N` |
| 净化状态 | `pbo_unpurged` / `pbo_purged` / `purge_applied` 分离 | 块长不足时 `pbo_purged=null` 并告警，只给闭环建议，不自动改配置 |

## 安装

```bash
pip install .
```

Python 3.8+，**无第三方依赖**，不联网、不读取行情、不连接券商。

## 快速开始

### Python API

```python
from quant_audit_learning import TrialLedger, config_hash_of, data_hash_of, diagnose

cfg_hash, _ = config_hash_of(
    {"strategy": {"name": "demo"}},
    strategy_path="my_strategy.py",
)
data_hash = data_hash_of(
    ["date", "open", "high", "low", "close", "volume", "open_bfq", "close_bfq"],
    adjustment_basis="proportional_qfq",
)

ledger = TrialLedger("_trials.json")
ledger.record({
    "config_hash": cfg_hash,
    "data_hash": data_hash,
    "kind": "backtest",
    "params": {"window": 20},
    "is_metric": {"sharpe": 0.42},
})

report = diagnose(ledger, cfg_hash, data_hash, annualized_sr=0.42)
print(report["N"], report["sr_var_empirical"], report["dsr_empirical"])
```

### CLI

```bash
# 写一条试验（幂等，重复运行不重复计 N）
qal record --config config.json --data-columns date,open,close,volume \
  --adjustment proportional_qfq --kind backtest --params '{"window":20}' \
  --sharpe 0.42 --ledger _trials.json

# 审计诊断（风险提示置顶，dsr_empirical 仅诊断）
qal audit --config config.json --data-columns date,open,close,volume \
  --adjustment proportional_qfq --annualized-sr 0.42 --ledger _trials.json

# 查看账本完整性与各桶 N
qal doctor --ledger _trials.json
```

完整可运行示例见 `examples/demo.py`（纯合成数据，不写项目目录）。

## 账本字段契约

账本落盘在结果目录，文件名 `_trials.json`，顶层为 `{"schema_version": "1.0", "trials": [...]}`（兼容纯数组）。每条试验至少包含：

| 字段 | 含义 |
|---|---|
| `config_hash` | 配置＋策略源码指纹，源码变更必须开新桶 |
| `data_hash` | 数据关键列＋复权口径指纹，换数据/换口径必须开新桶 |
| `kind` | 试验类型（backtest / optimize / walkforward / rotation / rebalance 等） |
| `params` | 参数快照，与去重键相关 |
| `is_metric.sharpe` | 样本内年化 Sharpe（口径须标注），经验方差诊断输入；缺失不补造 |
| `record_id` | 幂等去重键；缺省时由 `(config_hash, data_hash, kind, params)` 规范化生成 |

分桶规则：按 `(config_hash, data_hash)` 分组累计 `N` 与同桶历史 Sharpe。任何一项指纹变化即开新桶，禁止跨桶合并计算 DSR。

## 输出边界

`diagnose()` 的结果始终携带：`disclaimer`（风险提示置顶）、`audit_memory_only: true`、`strategy_evolution: false`、`auto_tuning: false`、`config_modified: false`、`l3_closed_loop: false`、`release_gate: "not_evaluated"`。

- 无账本或 `N <= 1`：`dsr=null`、`risk_level="high"`，不得以单试验 PSR 冒充 DSR。
- 同桶 Sharpe 样本 `< 3`：`sr_var_empirical=null`、`dsr_empirical=null`，不猜测。
- `dsr_empirical` **仅作诊断**，不作真实 DSR 放行依据；未过独立样本外验证的结论不得称策略有效。
- 账本损坏：默认 `blocked=true`、`dsr=null`；仅在显式 `--allow-corrupt-ledger` + 操作者留痕后才继续，且未传 `--n-trials` 时 DSR 仍不可得。

## 验证

```bash
python -m unittest discover -s tests -v
python examples/demo.py
```

## 免责声明

历史回测不代表未来表现，本内容仅为研究方法学讨论，不构成投资建议。本库不提供标的、目标价、目标仓位、持仓清单、交易指令或收益承诺，也不连接券商或操作任何账户。

## License

[MIT](LICENSE)
