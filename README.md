# tiansuan-onboard-replay (A4 · 星上计算与下传回放器)

面向 [OPEN-TianSuan](https://github.com/OPEN-TianSuan) 民用遥感场景的离散事件回放器，用于在同一任务序列与星地接触窗口下成对比较不同调度策略，并严格核对字节、时间、能量与温度账本。

本仓库当前完成 **第 1 周交付里程碑**：跑通可手算的两窗口固定样例，展示两种策略的交付差异，并导出逐任务日志与对账汇总。

## 运行环境与设备

- **设备**：普通个人电脑（无需 GPU 或专用硬件）
- **环境**：Python >= 3.10（纯标准库实现，零第三方依赖）
- **验证环境**：Windows + Python 3.13

## 数据来源

- 第 1 周采用人工构造的可手算合成样例：`data/synthetic/two_window_demo.json`（2 个接触窗口、4 个遥感图像任务、确定性无随机过程）。
- 后续阶段将通过适配器接入上游服务。

## 复现步骤

### 1. 运行第 1 周现场演示（成对比较 + 导出原始日志）

```bash
python scripts/run_demo.py
```

命令将在终端打印对比表和逐任务轨迹，并将原始记录导出至 `outputs/week1_demo/`：
- `outputs/week1_demo/summary.json`：场景元信息与策略汇总账本
- `outputs/week1_demo/tasks_direct_downlink.csv`：直接下传策略逐任务日志
- `outputs/week1_demo/tasks_window_only.csv`：只看接触窗口策略逐任务日志

### 2. 运行自动对账测试（字节账 / 时间账 / 能量账 / 温度账）

```bash
python -m unittest discover -s tests -v
```

## 手算两窗口样例对照结果

固定输入：`W1=[60, 120]s`、`W2=[200, 260]s`（速率均 1 MB/s，各 60 MB）；4 个任务原图均 50 MB，星上压缩耗时 20 s、输出 10 MB；功耗 $P_{\text{idle}}=2\text{ W}$、$P_{\text{comp}}=10\text{ W}$、$P_{\text{tx}}=5\text{ W}$；总时长 300 s。

| 指标 | `direct_downlink` | `window_only` |
| :--- | :---: | :---: |
| 按时送达率 | 2/4 (50.0%) | 4/4 (100.0%) |
| 失败任务及原因 | `T2, T4` (`deadline_missed`) | 无 |
| 有效送达 / 压缩削减 / 无效已传 / 丢弃 (MB) | 100 / 0 / 20 / 80 | 120 / 80 / 0 / 0 |
| 字节守恒误差 (MB) | 0.000000 | 0.000000 |
| 计算时间 / 下传时间 (s) | 0.0 / 120.0 | 40.0 / 120.0 |
| 电池消耗：待机 / 计算 / 发射 / 合计 (J) | 600 / 0 / 600 / **1200** | 600 / 400 / 600 / **1600** |
| 峰值温度 / 过温时长 | 40.0 °C / 0.0 s | 60.0 °C / 0.0 s |

## 目录结构

```text
├── data/synthetic/two_window_demo.json   # 第 1 周可手算两窗口固定样例
├── scripts/run_demo.py                   # 演示与日志导出入口
├── src/tiansuan_replay/
│   ├── models.py                         # 场景、状态、逐任务记录与四类账本定义
│   ├── simulator.py                      # 离散事件回放器核心引擎
│   └── policies/
│       ├── base.py                       # 统一策略接口
│       ├── direct.py                     # 策略 1：直接下传
│       └── window_only.py                # 策略 2：只看接触窗口
└── tests/test_accounting.py              # 手算对账与边界场景单元测试
```

## 已知限制与后续计划

- 当前仅实现了 2 种基础在线策略（`direct_downlink`、`window_only`），尚未实现 `thermal_battery_only`、`joint` 与离线参照 `offline_oracle`。
- 当前热模型为简化分段线性模型，尚未接入 A1 拟合的在轨热模型、A2 的 UTC 窗口文件格式与 A3 的实测任务质量损失指标。
- 尚未对低电量强行关机或过温保护强制中止任务建模（当前仅精确统计累计过温时长）。
