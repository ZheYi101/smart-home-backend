# 2027 年 1 月 2 日 · 第三轮九条优化：规划提速、多块划区、吸力档位、清扫记录、充电座跟家具

## 背景

前两轮把机器人做到「房间优先、扫完自动回座、动作进场景」（见[访问顺序与回座](2027-01-02-robot-return-and-order.md)）之后，评审又留下九条改进（「第三轮：九条优化」），这一轮一次做完。后端承担其中六块：规划变慢了要提速；划区一次只能框一块不够用；场景连跑两遍会把清扫进度清零；想调吸力没有入口；任务收尾什么都没留下；挪动机器人家具时充电座留在原地。

## 规划提速：账只算一遍、洪水填充提前停

上一轮把访问顺序改成「房间扫完再换房间」后，规划耗时从 18 ms 涨到约 200 ms，原因有两处重复计算：`_flood` 每次都从当前位置淹整张图，房间内每挑完一段就淹一次；邻接又在每次扩展时现算。改法都不影响结果（[policy/robot.py](../../app/policy/robot.py)）：

- 邻接表按可通行域只建一遍（`moves = {cell: _moves(cell, reachable) …}`），整场规划共用。
- 房间内挑下一段前的 `_flood` 加 `until` 提前停：房间里剩下各段的两端都已「落定」就不再扩展。结果仍精确——距离按从小到大弹出，落定的距离是最终值，没落定的端点只会更远，所以挑出来的段不会变。

参考户型（779 个可通行格）整层规划 200 ms → 55 ms，路径不变（218.7 m）。不需要并发。

## 划区一次框多块

`RobotScope` 加 `zones: list[RobotZone]`，旧的单块 `zone` 原样保留：`boxes` 属性统一取矩形（`zones` 非空用 `zones`，否则退回 `[zone]`），`is_empty` 两个字段都看；目标格用 `cells_in_zones` 求并集。`POST /api/robots/{id}/plan` 与 `commands` 的 `scope` 都接受 `{roomIds, zones: [...]}`，房间与划区可以同给、合成一个任务，状态快照原样回显。

## 场景「开始」幂等

场景里 `robot_command` 的 `start` 之前直接下发指令，「出门扫地」连跑两遍，第二遍会把第一遍的进度清零。[application/scenes.py](../../app/application/scenes.py) 现在先看机器人是否已在没结束的任务里（`cleaning` / `paused`，或充电、回充路上还挂着待续扫路径）：是就不重发指令，步骤仍算成功，`details.note = "already-running"`、`details.message = "机器人已在清扫中，未重复开始"`。测试 `test_start_step_is_idempotent_while_robot_is_cleaning`。

## 吸力档位

`RobotState.suction ∈ quiet / standard / strong`，缺省标准档，随 `plan_json` 持久化、随快照下发。`POST /api/robots/{id}/commands {action: "suction", suction: "strong"}` 在任何任务状态下都接受（清扫中也能切，任务不中断），消息如「已切换到强力吸力」；和开始、回充一样要求设备在线（离线 409 `ROBOT_OFFLINE`），缺档位返回 422 `SUCTION_REQUIRED`。档位改行进速度与耗电（速度 × / 耗电 ×）：安静 0.6 / 0.6，标准 1 / 1，强力 1.3 / 1.8——`_advance` 每 tick 的步长预算与电量消耗乘上系数，`_stamp` 的预计剩余按同一速度折算（[application/robot.py](../../app/application/robot.py)）。

## 清扫记录

迁移 [015-robot-runs.sql](../../app/persistence/migrations/015-robot-runs.sql) 新建 `robot_runs` 表，归属与 013 的 `robots` 表同构：按账号作用域、`own_robot_runs` 视图过滤、外键指向 `devices`；仓储在 [persistence/robot_runs.py](../../app/persistence/robot_runs.py)。`ManageRobots(runs=…)` 保证一次任务结束恰好写一条：

- `completed` 扫完收尾；`partial` 有到不了的格子；`stopped` 手动叫停；`interrupted` 异常中断（重启清掉了路径、整层搬家）。
- 被新指令顶掉的未完成任务同样记 `stopped`：没扫完就重新开始、或手动回充，被顶掉的那次不会凭空消失（消息「已重新开始清扫，上一次清扫提前结束」「已手动回充，清扫未完成」）。
- 一次任务只有一条：扫完的记录在转入回充那一刻写下并把结果存进 `pending_result`，之后回充、充电途中再被叫停或打断都不重记；低电回充满电续扫仍算同一次任务。
- 字段：开始与结束时刻、时长、范围、覆盖 / 总数 / 不可达格数、栅格边长、收尾消息。

顺带收口两处边角：「开始」改为先规划再停旧任务，范围里没有地面被拒（422）时进行中的清扫原样继续，重新开始会把 `started_at` 记成新的；布局变化后剩余目标格全没了（比如被新放的家具盖住）按扫完收尾——记一条、回座充电，收尾消息带上原因，不再停在「清扫中」却没有路。

`GET /api/robots/{deviceId}/runs?limit=20` 返回 `{items: RobotRun[]}`，最新在前，`limit` 限 1～50。

## 充电座跟着机器人家具走

之前布局保存只重规划路线：机器人家具挪走后，充电座留在原地，机器人却到了新位置。`on_layout_changed` 现在先跑 `_follow_dock`：充电座直接挪到机器人条目的新位置；机器人当时正好坐在旧座上（待机、不可达或充电中、距旧座 35 cm 以内）就随座一起挪，停在别处则不动；之后进行中的任务照旧按新布局重规划。

## 验证

- 全量 `python -m unittest discover -s tests` 共 122 项通过（本轮新增：吸力 4、充电座跟随 4、清扫记录 9、场景幂等 1）。
- 全新库接口冒烟：多框划区 81 格扫完回座、记录按时间倒序、三档吸力 1 秒内已扫格数安静 14 < 标准 22 < 强力 32、挪动机器人家具后充电座跟到新位置、场景「开始」幂等；旧临时库原地升级到版本 15（迁移前自动备份）。
- 参考户型整层规划 55 ms、路径 218.7 m，与上一轮同一条路径。
