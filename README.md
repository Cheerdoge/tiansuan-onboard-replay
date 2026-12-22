# tiansuan-onboard-replay (A4 · 星上计算与下传回放器)

面向 [OPEN-TianSuan](https://github.com/OPEN-TianSuan) 民用遥感场景的离散事件回放器，用于在同一任务序列与星地接触窗口下成对比较不同调度策略，并核对**字节、时间、能量、温度与任务质量**账本。

当前支持 **5 种在线策略与 1 种离线最优参照**，已统一为 A 组联调标准单位（**UTC、秒、字节、摄氏度、瓦、焦耳**），直接接入 A2 轨道接触窗口与 A3 遥感图像配对测量产物，并为 A1 遥测与热模型预留标准外部接口。

---

## 运行环境与设备

- **设备**：普通个人电脑（无需 GPU 或专用硬件）
- **环境**：Python >= 3.10（纯标准库实现，零第三方依赖）
- **验证环境**：Windows + Python 3.13

---

## 快速复现步骤

所有命令均从仓库根目录离线执行，无随机过程，重复运行结果完全一致：

### 1. 上游 A2 / A3 全量无缩放实读与 A1 预留接口校验

```bash
python scripts/verify_upstream.py
```

直读 A2 连续 3 天北京站 17 个过境窗口（总容量 `2,681,632,650 B`）、A3 冻结 20 张 Sentinel-2 切片双路径 40 行成本表（原图 `349,267 B` vs JPEG Q60 `27,908 B`）及 A1 占位遥测/热参数，验证三种能耗来源分支并写出 `outputs/upstream_verification/verification_report.json`。也可通过 `--a2-windows`、`--a3-costs`、`--a1-config`、`--a1-telemetry` 指向外部仓库目录实读。

### 2. 运行第二周双场景成对对照实验（基准窗口 vs 等容量移动窗口）

```bash
python scripts/run_demo.py \
  --scenario data/week2/scene1_baseline.json data/week2/scene2_shifted_window.json \
  --out-dir outputs/week2_comparison
```

终端输出两个场景的 6 策略对照表与逐任务轨迹，并在 `outputs/week2_comparison/` 下导出合并的 `comparison_table.csv`、全组交接表 `handoff_tasks.csv`、`summary.json` 及分场景子目录。

### 3. 运行第一周合成手算与资源约束样例

```bash
python scripts/run_demo.py
python scripts/run_demo.py --scenario data/synthetic/resource_tradeoff.json --out-dir outputs/resource_tradeoff
```

### 4. 运行全量单元测试（手算对账、边界条件、上游适配器与第二周双场景回归）

```bash
python -m unittest discover -s tests -v
```

---

## A 组统一单位与接口字段映射

全仓内部模型、适配器与导出日志统一使用：**ISO-8601 UTC（`...Z`）、秒（`s`）、字节（`B`）、字节每秒（`B/s`）、摄氏度（`°C`）、瓦（`W`）、焦耳（`J`）**。

### 1. 上游输入到 A4 内部字段映射

| 接口方向 | 上游文件与字段 | A4 内部结构与字段 | 处理与换算规则 |
| :--- | :--- | :--- | :--- |
| **A1 → A4**<br>（预留接口） | 遥测 CSV：`device_id, timestamp_utc, temp_c, power_w, data_source, is_missing`<br>热参数 JSON：`device_id, prediction_step_s, data_source, gap_notes, satellite.*` | `SatelliteConfig`（`p_idle_w, p_compute_w, p_tx_w, t_init_c, t_amb_c, t_max_c, heat_rate_c_per_s, cool_rate_c_per_s, initial_energy_j, reserve_energy_j`） | `inspect_a1_telemetry_csv` 校验时间序与缺失标记；当热参数中 `t_init_c` 留空时自动取遥测表首个非缺失温度；溯源保留 `data_source` 与缺口说明 |
| **A2 → A4** | `windows.csv`（19 列或最低 5 列）：`window_id, station_id, aos_utc, los_utc, capacity_bytes, link_profile`<br>附 `metadata.json` | `ContactWindow`（`id, start_s, end_s, rate_bytes_per_s, station_id, capacity_basis`） | 有 `metadata.json` 时按链路配置扣除建链/断链开销还原有效传输区间 `[aos + setup, los - teardown]`；短过境零容量行自动跳过；`rate_bytes_per_s = capacity_bytes / duration_s` 保证窗口字节严格守恒 |
| **A3 → A4** | `task_costs.csv`（14 列）：`run_id, task_id, processing_mode, transmitted, input_bytes, output_bytes, latency_s, quality_f1, energy_j, energy_source_type`<br>附 `device_and_run_metadata.json` | `A3PairedTaskProfile` → `TaskSpec`（`raw_bytes, proc_bytes, compute_s, direct_quality_score, proc_quality_score, direct_quality_passed, proc_quality_passed, proc_transmitted, compute_energy_j`） | 按 `task_id` 配对直传与星上处理双模式，校验 `input_bytes` 一致性；由场景 `quality_threshold` 判定两模式各自质量是否合格；支持 `measured_only` / `use_all` / `satellite_model` 三种能耗来源分支 |

### 2. A4 导出给全组的字段映射（`handoff_tasks.csv` / `tasks_<策略>.csv`）

导出 CSV 的前 9 列直接对应第二周联调交接约定，其后附详细对账列：

| 交接要求字段 | A4 导出列名 | 类型 / 单位 | 说明 |
| :--- | :--- | :--- | :--- |
| 场景 ID | `scenario_id` | string | 场景唯一标识 |
| 策略 | `policy_name` | string | 调度策略名称 |
| 任务 ID | `task_id` | string | 对应 A3 `sample_id` / 任务编号 |
| 到达时间 | `arrival_utc`（附 `arrival_s`） | UTC / `s` | 任务到达星上队列时刻 |
| 截止时间 | `deadline_utc`（附 `deadline_s`） | UTC / `s` | 最晚有效交付截止时刻 |
| 交付时间 | `delivery_utc`（附 `delivery_s`） | UTC / `s` | 按时完成下传（或 0 字节筛选完成）时刻；未按时送达为空 |
| 质量是否合格 | `quality_passed`（附 `quality_score`） | bool | 所选模式在地面评估器下是否达到场景质量阈值 |
| 按时且质量合格 | `qualified_on_time` | bool | **核心验收判定**：按时送达且 `quality_passed == True` |
| 失败原因 | `failure_reason` | string | 合格交付为空；失败取值：`deadline_missed`、`quality_failed`、`horizon_reached` |

---

## 数据来源与假设标注

| 数据项 | 来源类别 | 具体出处与说明 |
| :--- | :--- | :--- |
| **接触窗口几何** | **轨道推算（A2）** | 归档自 [`gs-contact-window`](https://github.com/Dailiduzhou/gs-contact-window)（commit `169997a`）`outputs/run_iss_bj_3d/`：ISS（NORAD `25544`，TLE 历元 `2023-04-06T04:31:22.156036Z`）对北京站 `BJ_GS`（最低几何仰角 `10°`，WGS84 无折射，SGP4 双引擎交叉核验通过） |
| **图像体积、耗时与质量** | **公开样本实测（A3）** | 归档自 [`rs-task-bench`](https://github.com/dailiduzhou/rs-task-bench)（commit `7ae19b1`）`outputs/run_a3/`：Sentinel-2 公开船舶数据集（CC BY 4.0）冻结 20 图子集，`direct_png` 与 `compress_jpeg_q60` 在 i5-1135G7 上预热 1 轮 + 正式 3 轮的实测字节、秒制中位数耗时与冻结检测器 `sample_f1`，**未做任何数值缩放** |
| **任务计算能耗** | **估算值分支处理（A3/A1）** | A3 原表 `energy_source_type = estimated`（基于假设功率 `3.0 W / 6.5 W`）；第二周场景默认启用 `energy_policy = "measured_only"`，自动忽略非实测估算值并采用卫星功率模型积分（`verify_upstream.py` 与单元测试同时覆盖 `use_all` 分支） |
| **卫星热电模型** | **合成占位（A1 待接入）** | A1 在轨遥测对齐尚未就绪；`data/week2/a1_synthetic_thermal.json` 与 `a1_telemetry_placeholder.csv` 显式标注 `data_source = "synthetic"` 并记录缺口，初温 `42.0 °C` 经预留遥测接口读取，待机/计算/发射功率设为 `1.5 / 6.5 / 4.0 W`，可用电量预算 `13,500 J` |
| **任务时间表与链路配额** | **人为设定场景参数** | 选取 10 个代表性 A3 样本（6 正 + 4 负）分两批于 `W0001`、`W0002` 进站前到达；设任务质量合格线 `F1 >= 0.60`；为匹配单张 `128×128` 切片体积（`9.7–35.3 KB`），将每窗遥感实验子信道配额设为 `46,000 B`（两窗总容量固定 `92,000 B`），场景二保持总容量不变将窗口整体后移 `+210 s` |

---

## 调度策略与失败归因规则

任务到达时决策一次：直传（`direct`）直接排入下传 FIFO 队列；星上处理（`onboard_compute`）先排入计算 FIFO 队列，完成后将输出载荷排入下传队尾（若为筛选丢弃 `proc_transmitted=False, proc_bytes=0`，计算完成即交付）。计算与下传可并行，关窗暂停、下窗续传。

| 策略 | 决策规则 |
| :--- | :--- |
| `direct_downlink` | 一律直传原始图像。 |
| `process_then_downlink` | 一律先执行星上处理（压缩/筛选），再下传处理结果。 |
| `window_only` | 仅检查截止前剩余窗口容量扣除已承诺字节后能否放下原图；放不下即压缩，忽略计算耗时、热电与质量损失。 |
| `thermal_battery_only` | 只要能减小体积且预计峰温、电量预算不超限即压缩，不看接触窗口、截止时间与质量损失。 |
| `joint` | 兼顾窗口、截止时间、温度、电量与质量：若星上处理会导致质量失格而直传合格，拒绝有损压缩；若原图预计能按时传完且不超电量预算则优先直传，否则在资源与质量均安全时切换星上处理。 |
| `offline_oracle` | 离线穷举全部 $2^n$ 种动作组合（支持 $n \le 12$），按“超预算量最小 → **质量合格且按时送达数最多** → 按时送达总数最多 → 过温时长最短 → 总能耗最低 → 字典序偏好直传”严格选优。 |

---

## 第二周手算核对（A2 `W0001` + A3 真实三任务）

取基准时刻 `2023-04-06T02:40:00Z`（`t = 0 s`），单窗口 `W0001`（A2 几何过境 `[302.631476, 632.199433] s`，扣除 `15 s` 建链与 `5 s` 断链后有效传输区间为 `[317.631476, 627.199433] s`，有效时长 `309.567957 s`），配额 `30,000 B`，有效速率：

$$R = \frac{30000}{309.567957} \approx 96.909255\text{ B/s}$$

3 个真实 A3 任务均在开窗前到达，截止时间均为 `t = 660 s`（`02:51:00Z`），质量阈值 `F1 >= 0.60`：
- `S2V_0002`（`t=30 s`）：原图 `10,365 B`（`F1=0.80` 合格），压缩 `919 B`（耗时 `0.000436 s`，`F1=0.80` 合格）
- `S2V_0008`（`t=60 s`）：原图 `18,195 B`（`F1=0.6667` 合格），压缩 `1,145 B`（耗时 `0.000747 s`，`F1=0.50` **不合格**）
- `S2V_0015`（`t=90 s`）：原图 `14,350 B`（`F1=1.00` 合格），压缩 `948 B`（耗时 `0.000531 s`，`F1=1.00` 合格）

手算与回放器逐项核对一致（见 [`TestWeek2HandCalculation`](tests/test_adapters_and_week2.py)）：
1. **`direct_downlink`**：总生成 `42,910 B`。`S2V_0002` 传 `106.955729 s` 于 `424.587205 s` 送达；`S2V_0008` 传 `187.752968 s` 于 `612.340173 s` 送达；`S2V_0015` 在关窗前剩余 `14.859260 s` 内仅传出 `1,440 B`，于 `660 s` 超时丢弃剩余 `12,910 B`。结果：**按时合格 `2/3`**（`1` 个 `deadline_missed`），字节账 `28560 + 1440 + 12910 = 42910 B`（误差 `0`）。
2. **`process_then_downlink`**：3 任务在 `t < 91 s` 完成压缩，待传合计 `919 + 1145 + 948 = 3,012 B`（压缩削减 `39,898 B`），开窗后仅用 `31.080623 s`（至 `348.712099 s`）全部传完；但 `S2V_0008` 因压缩后 `F1 = 0.50 < 0.60` 判定 `quality_failed`。结果：按时送达 `3/3`，**按时合格 `2/3`**（`1` 个 `quality_failed`）。
3. **`joint` / `offline_oracle`**：保留 `S2V_0002`（`10,365 B`）与质量敏感的 `S2V_0008`（`18,195 B`）直传，仅将 `S2V_0015` 压缩为 `948 B`，总下传 `29,508 B <= 30,000 B`，耗时 `304.491053 s`，于 `622.122529 s`（关窗前 `5.08 s`）全部完成。结果：**按时合格 `3/3`（100%）**。

---

## 第二周 10 任务双场景对照结果

两个场景共用完全相同的 10 个 A3 任务（总原始字节 `173,368 B`）、到达与截止时间、电量预算（`13,500 J`）、温度上限（`70 °C`，初温 `42 °C`）及**完全相同的接触窗口总容量（`46,000 + 46,000 = 92,000 B`）**。

### 场景一：基准接触窗口（[`data/week2/scene1_baseline.json`](data/week2/scene1_baseline.json)，`time_shift_s = 0 s`）

`W0001`（`[317.63, 627.20] s`）与 `W0002`（`[6088.64, 6451.69] s`）完整落在两批任务截止时间（`660 s`、`6480 s`）之前，截止前可用总容量为 `92,000 B`。

| 策略 | 按时且质量合格 | 按时送达总数 | 质量不合格 (`quality_failed`) | 超时未完 (`deadline_missed`) | 有效送达字节 (B) | 压缩削减字节 (B) | 总耗电 (J) | 峰温 (°C) / 过温 (s) |
| :--- | :---: | :---: | :---: | :---: | ---: | ---: | ---: | :---: |
| `direct_downlink` | **5/10 (50.0%)** | 5/10 | 0 | 5 | 85,483 | 0 | 13,040.46 | 42.0 / 0.0 |
| `process_then_downlink` | **8/10 (80.0%)** | 10/10 | 2 (`S2V_0008, S2V_0030`) | 0 | 13,229 | 160,139 | 10,743.92 | 42.0 / 0.0 |
| `window_only` | **7/10 (70.0%)** | 8/10 | 1 (`S2V_0030`) | 2 | 88,522 | 80,855 | 13,013.70 | 42.0 / 0.0 |
| `thermal_battery_only` | **8/10 (80.0%)** | 10/10 | 2 (`S2V_0008, S2V_0030`) | 0 | 13,229 | 160,139 | 10,743.92 | 42.0 / 0.0 |
| `joint` | **7/10 (70.0%)** | 7/10 | 0 | 3 | 87,578 | 20,729 | 13,013.68 | 42.0 / 0.0 |
| `offline_oracle` | **10/10 (100.0%)** | 10/10 | 0 | 0 | 42,726 | 130,642 | 11,595.83 | 42.0 / 0.0 |

### 场景二：等容量移动接触窗口（[`data/week2/scene2_shifted_window.json`](data/week2/scene2_shifted_window.json)，`time_shift_s = +210 s`）

保持两窗口总容量 **`92,000 B` 不变**，将两窗口整体后移 `+210 s`（`W0001` 变为 `[527.63, 837.20] s`，`W0002` 变为 `[6298.64, 6661.69] s`）。每窗后半段越过批次截止时间，使得截止前实际可用容量缩减至 `42,219 B`。

| 策略 | 按时且质量合格 | 按时送达总数 | 质量不合格 (`quality_failed`) | 超时未完 (`deadline_missed`) | 有效送达字节 (B) | 压缩削减字节 (B) | 总耗电 (J) | 相对场景一变化 |
| :--- | :---: | :---: | :---: | :---: | ---: | ---: | ---: | :--- |
| `direct_downlink` | **2/10 (20.0%)** | 2/10 | 0 | 8 | 22,840 | 0 | 11,604.91 | 合格交付由 `5/10` 跌至 `2/10` |
| `process_then_downlink` | **8/10 (80.0%)** | 10/10 | 2 | 0 | 13,229 | 160,139 | 10,743.92 | 压缩载荷小（`13.2 KB`），不受窗口后移影响 |
| `window_only` | **8/10 (80.0%)** | 10/10 | 2 | 0 | 34,237 | 139,131 | 11,363.20 | 因截止前容量变小提早触发压缩，超时清零但失格增至 2 |
| `thermal_battery_only` | **8/10 (80.0%)** | 10/10 | 2 | 0 | 13,229 | 160,139 | 10,743.92 | 稳定 `8/10`，无视窗口位置 |
| `joint` | **3/10 (30.0%)** | 3/10 | 0 | 7 | 25,114 | 27,824 | 11,604.92 | 首任务贪心直传占去半窗，质量敏感任务随后阻塞队列 |
| `offline_oracle` | **9/10 (90.0%)** | 10/10 | 1 (`S2V_0008`) | 0 | 25,676 | 147,692 | 11,136.86 | 第一窗截止前仅 `19.7 KB`，物理上界由 `10/10` 降至 `9/10` |

### 实验现象解读与下一轮验证重点

- **核心现象**：直接下传不损质量但受接触窗口容量与相位限制最严重（窗口后移 `+210 s` 即从 `5/10` 跌至 `2/10`）；一律先压缩再下传对窗口偏移最鲁棒（稳定 `10/10` 按时送达并省电约 `18%`），但有损压缩令边缘目标切片（`S2V_0008`、`S2V_0030`）跌破质量阈值导致上限锁死在 `8/10`；离线参照通过“提前压缩保质大图、为质量敏感图预留原图带宽”在基准场景拿到 `10/10`。
- **下一轮最值得验证的现象（一句话）**：在线策略在先验未知任务压缩质量损失时容易因早期贪心直传耗尽窗口配额（如 `joint` 在窗口后移后跌至 `3/10`），下一轮最值得在接入 A1 实测热模型与整景大图耗时后，验证“预留质量敏感带宽水线 + 截止期前主动丢弃不可达排头任务”能否逼近离线参照上界。

---

## 第一周合成样例对照结果（已统一为字节单位）

### 1. 两窗口手算样例（[`data/synthetic/two_window_demo.json`](data/synthetic/two_window_demo.json)）

回放 `300 s`，`W1=[60, 120] s`、`W2=[200, 260] s` 速率均为 `1,000,000 B/s`（各 `60,000,000 B`）；4 个任务原图均为 `50,000,000 B`，压缩耗时 `20 s`，输出 `10,000,000 B`。

| 指标 | `direct_downlink` | `process_then_downlink` | `window_only` / `joint` / `offline_oracle` |
| :--- | :---: | :---: | :---: |
| 按时且质量合格率 | 2/4 (50.0%) | 4/4 (100.0%) | 4/4 (100.0%) |
| 有效送达 / 压缩削减 / 无效已传 / 丢弃 (B) | 100M / 0 / 20M / 80M | 40M / 160M / 0 / 0 | 120M / 80M / 0 / 0 |
| 字节守恒误差 (B) | 0.000000 | 0.000000 | 0.000000 |
| 计算时间 / 下传时间 (s) | 0.0 / 120.0 | 80.0 / 40.0 | 40.0 / 120.0 |
| 电池消耗：待机 / 计算 / 发射 / 合计 (J) | 600 / 0 / 600 / **1200** | 600 / 800 / 200 / **1600** | 600 / 400 / 600 / **1600** |

### 2. 资源约束样例（[`data/synthetic/resource_tradeoff.json`](data/synthetic/resource_tradeoff.json)）

可用电量预算 `1,350 J`（初始 `1,500 J`、预留 `150 J`），温度上限 `70 °C`。

| 策略 | 动作序列 | 按时合格交付 | 总耗电 (J) | 超预算 (J) | 峰温 (°C) | 过温时长 (s) |
| :--- | :---: | :---: | ---: | ---: | ---: | ---: |
| `direct_downlink` | `DDDD` | 2/4 | 1200 | 0 | 40.0 | 0.0 |
| `process_then_downlink` | `CCCC` | 4/4 | 1600 | 250 | 77.5 | 37.5 |
| `window_only` | `DCDC` | 4/4 | 1650 | 300 | 75.0 | 15.0 |
| `thermal_battery_only` | `CDCD` | 3/4 | 1500 | 150 | 65.0 | 0.0 |
| `joint` | `DCDD` | 3/4 | 1300 | 0 | 50.0 | 0.0 |
| `offline_oracle` | `DCCD` | 4/4 | 1350 | 0 | 50.0 | 0.0 |

---

## 目录结构

```text
├── data/
│   ├── synthetic/                         # 第一周两窗口手算与资源约束合成样例（Bytes 单位）
│   ├── upstream/                          # A2 (ISS-北京 3 天窗口) 与 A3 (Sentinel-2 20 图成本) 冻结归档及 SHA256 清单
│   └── week2/                             # A1 预留接口合成占位样例 + 第二周 10 任务基准与移窗双场景清单
├── scripts/
│   ├── run_demo.py                        # 单场景/多场景策略回放、对照表与全组交接 CSV 导出入口
│   └── verify_upstream.py                 # A1/A2/A3 上游全量无缩放实读与能耗分支核验脚本
├── src/tiansuan_replay/
│   ├── models.py                          # UTC 工具、统一字节/秒/瓦/焦耳/摄氏度数据模型、质量字段与四类账本
│   ├── adapters.py                        # A1 预留接口、A2 窗口适配器、A3 任务成本适配器与联调清单加载器
│   ├── simulator.py                       # 离散事件回放器核心引擎
│   └── policies/                          # direct / process_then_downlink / window_only / thermal_battery_only / joint / offline_oracle
└── tests/
    ├── test_accounting.py                 # 第一周手算对账与引擎边界测试
    ├── test_policies.py                   # 策略阈值、离线排序与六策略对比测试
    └── test_adapters_and_week2.py         # A1-A3 适配器、能耗分支、第二周三任务手算对账与 10 任务双场景测试
```

## 已知限制

- **A1 真实热模型待联调**：当前 A1 接口已按最低交接字段实现并验证，但使用的是标注为 `synthetic` 的简化分段线性温升/降温参数；A3 单张 `128×128` 切片在桌面 CPU 上耗时仅约 `0.6 ms`，因此在第二周单切片场景中几乎不产生温升（热约束边界由 `resource_tradeoff.json` 验证）。待 A1 BUPT-1 拟合热模型与星载板卡实测耗时到位后可直接替换配置文件复跑。
- **队列调度机制**：当前引擎采用到达时一次性决策与双 FIFO 不丢弃队列（超时才出队），尚未支持在轨充电及排头任务主动抢占/丢弃。
