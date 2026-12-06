# 规格契约文档 · golf_tee_rank

## 1. 数据结构契约

- **`TeeSlotCandidate`**：`tee_id: str`, `course_loop: str`, `tee_block: str`, `par_tier: str`, `tee_ts: int`, `open_spots: int`, `frost_hold: bool`, `cart_path_only: bool`, 浮点特征 `booking_cvr_prior`, `handicap_slope_fit`, `pace_of_play_score`, `green_fee_value`, `weather_comfort`, `cart_friction`（所有浮点特征均须满足 `math.isfinite`，否则触发 `CorruptTeeSlotFault`）。
- **`CourseEpochSpec`**：包含 `course_id`, `epoch_num`, 规范化 SHA-256 `config_hash`、效用权重、温度参数、OOD 半径阈值、露水衰减参数、果岭规则权重、难度分散参数、开球块配额比及球场当地 IANA 时区 `course_timezone`（默认 `UTC`，非法时区触发 `CorruptTeeSlotFault`）。
- **跨模块边界**：七个子包之间仅通过 `__init__.py`、`contracts.py`、`service.py` 交互，严禁引用兄弟子包私有算法实现文件。
- **可售开球表幂等生成**：`tee_sheet_generation_snapshots` 以 `sheet_id` 为主键保存 `(epoch_num, config_hash, request_hash, result_json, ledger_seq, generation_status)`；同一 `sheet_id` 的同请求重试只回放原结果（`idempotent_replay=true`，不新增排位、不新增账本行），跨世代或请求哈希漂移触发 `SheetGenerationConflictFault`。

## 2. 数学定义与数值容限

- **稳定 Softmax**：`p_i = exp(v_i / tau - max(v / tau)) / sum_j exp(v_j / tau - max(v / tau))`，相对 50 位 `Decimal` 参考结果逐元素最大绝对误差 `< 1e-6`。
- **OOD 距离与温度校准**：`d_ood = sqrt(sum_f ((x_f - mu_f) / sigma_f)^2)`；当 `d_ood > ood_radius_limit` 或 `|utility| > 22.0` 时触发 `ood_blocked = True`，订场概率被截断至 `<= min(confidence_floor, 0.10)`。
- **半开维护黑窗**：维护窗口 `[start_ts, end_ts)` 当 `start_ts <= tee_ts < end_ts` 时判定阻塞；`tee_ts == end_ts` 视为草坪维护完毕可开放开球。
- **球道养护封禁范围裁定**：维护窗口携带 `closed_fairways`（封闭球道）与可选 `course_loops`（显式封闭环线）。`LoopClosureResolver` 依据 `course_loop_topology`（环线→途经球道映射）求交：凡环线途经任一封闭球道（18 洞环线已无法完整打完）即整体封禁，未受影响环线（如北场清扫时的南场九洞）保持可售；无范围窗口沿用整场封禁语义。判定式为 `blocks(tee_ts, loop) = (start_ts <= tee_ts < end_ts) AND (course_wide OR loop ∈ affected_loops)`，封禁依据经 `closure_basis` 随结果返回。
- **当地时刻黄金时段**：黄金时段加成按 `ZoneInfo(course_timezone)` 把 `tee_ts` 换算为球场当地墙钟小时后再判定 `prime_hour_start <= local_hour < prime_hour_end`，严禁以统一 UTC 小时替代；每次评估回传 `local_hour` 与 `prime_band_local`。
- **分数精确最大余额法**：基于 `fractions.Fraction` 计算精确理论槽位 `exact = sheet_slots * ratio / sum(ratios)`，取整数下界后按余数降序分配差额，确保 `assigned_total == total_sheet_slots`。
- **缓存哈希失效**：`dew_window_decay`、`par_tier_spread` 与 `tee_cap_allocator` 均以 `(epoch_num, config_hash)` 键控内部缓存，收到 `course_rank_versioner` 的哈希变更广播后立即清零重建。

## 3. 分桶状态与诊断原因码

| 状态/原因码 | 产生模块 | 触发条件 |
|---|---|---|
| `ood_radius_exceeded` | `fairway_utility_scorer` | OOD 欧氏 z-距离超过 `ood_radius_limit` |
| `below_confidence_floor` | `fairway_utility_scorer` | 校准后订场概率低于 `confidence_floor` |
| `maintenance_blackout` | `green_open_reranker` | `tee_ts` 落入半开维护区间 `[start_ts, end_ts)` 且该时段所在环线被窗口封禁 |
| `past_tee_time` | `green_open_reranker` | `tee_ts <= now_ts` |
| `frost_hold` | `green_open_reranker` | 球场处于霜冻延误锁定 |
| `no_open_spots` | `green_open_reranker` | `open_spots <= 0` |
| `SheetGenerationConflictFault` | `golf_rerank_ledger` | 同一 `sheet_id` 在不同 `(epoch_num, config_hash)` 或不同请求哈希下再次生成（HTTP 映射 409） |
| `NO_OPEN_TEES` | `golf_rerank_ledger` | 全场均被关闭导致开放候选为空 |
| `EMPTY_RELEVANT_SET` | `golf_rerank_ledger` | 未提供相关开球时段标签集 |
| `ZERO_RELEVANT_HITS` | `golf_rerank_ledger` | 终排前 K 位未命中任何标签项 |
