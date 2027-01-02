# 2027 年 1 月 2 日 · 机器人运行时状态的时间字段

## 背景

前端要在清扫面板显示面积、已运行时长和预计剩余时间。三个值都依赖后端才知道的事实（栅格边长、任务何时开始、还剩多少路 / 差多少电），所以放进 `RobotState` 随 `robot.state` 一起下发，而不是让浏览器自己猜。

## 实现

- `cellCm`：`_apply_plan` 与开始时无格可扫的分支从 `CoveragePlan.cell_cm` 写入；`DEFAULT_CELL_CM` 从策略层挪到 `app/domain/robot.py`，策略与持久化共用一个来源。
- `startedAt`：任务从待机 / 不可达进入运行（清扫、暂停、回充、充电）时记下，回到待机时清空；暂停、低电回充、充满续扫都算同一个任务。随 `plan_json` 持久化，重启恢复后不归零。
- `etaSeconds`：行进（清扫 / 回充）= `policy.path_length_cm(当前位置, 剩余路径) ÷ (step_cm / tick_seconds)`；充电 = `(100 − 电量) ÷ CHARGE_PER_TICK × tick_seconds`；暂停与待机为空。
- 三个字段由 `_stamp` 在 `_publish` 开头统一补上，所以缓存、落库、全量事件、增量事件里的值一定一致，各处构造状态时不用各自记得填。`CHARGE_PER_TICK` 提成常量，估算与实际充电用同一个数。

## 验证

- 新增 `test_state_carries_cell_size_start_time_and_eta`：开始时 `cellCm` 等于规划栅格、`etaSeconds > 0`；行进中 ETA 递减且 `startedAt` 不变；暂停时 ETA 为空、`startedAt` 保留；收尾后两者清空；手动回充的回充段有 ETA，充电段 ETA 等于 `(100 − 电量) / 2 × tick`；充满后清空。重启恢复用例补了「开始时刻随快照持久化」。
- `python -m unittest discover -s tests` 94 项通过。
