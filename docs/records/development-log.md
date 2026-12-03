# 后端开发与联调记录

## 2026-12-03 支持创建自定义场景

- 迁移 006 重建 `scenes` 表，`kind` 扩展为 `home`、`away`、`sleep`、`custom`；移除全局 `UNIQUE(kind)`，改为三个预设类型的部分唯一索引，自定义场景可以有多个。
- 新增 `POST /api/scenes`：提交 `{name, enabled, conditions, actions}`，服务端生成 `scene-...` ID，动作复用现有能力、参数和温控策略校验；返回 201 和完整场景。
- `ManageScenes.list` 的预设动作自动补齐只作用于 `home`、`away`、`sleep`，自定义场景保留创建时的动作；列表按预设优先、自定义按更新时间排序。
- 新增 `tests/test_scene_creation.py`：覆盖创建两个有序动作、列表顺序、配置更新、空名称和非法能力拒绝；与温控回归测试一起通过。
- 验证：本机接口创建自定义场景返回 201，列表包含 `custom`，执行两个设备动作均成功，配置更新生效；迁移在全新数据库和现有演示库副本上均通过，现有场景、动作和运行记录数量不变。
- 前端已同步新增场景面板和 `POST /api/scenes` 调用，浏览器创建并执行自定义场景通过。

## 2026-12-02 修正温控会话开启时未应用目标温度

- 修复 `TemperatureService._apply_decision`：会话期望开启时先同步模式和目标温度，再下发开关。覆盖“会话启动时空调关闭、之后升温重查开启”的路径，避免会话目标 26°C 而空调仍沿用旧目标 24°C。
- 新增 `tests/test_temperature_regression.py` 回归用例：空调初始 24°C 且关闭，注入 25.5°C 后启动目标 26°C 的会话，再注入 28.0°C 触发重查，断言电源开启、模式为制冷且目标温度为 26°C。
- 验证：`python -m unittest discover -s tests -v` 通过；本机接口回归确认重查后 `power=true`、`targetTemperature=26`；缺测和过期跳过逻辑保持正常。

## 2026-12-02 一键场景、环境注入与动态温控

- 新增场景与环境领域模型、SQLite 仓储：场景条件/动作、运行与步骤、环境样本、温控会话；运行步骤保存动作快照、命令结果、温控计算与最近决策。
- 新增动态温控策略：夏季目标约束 24～28°C、冬季 18～22°C、过渡季建议自然通风；按室温、室外温度和湿度记录调整理由。实现制冷 `T+1` 开、`T` 关，制热 `T−1` 开、`T` 关的 1°C 滞回，阈值之间保持当前确认状态。
- 新增 `GET/PUT /api/scenes`、运行与运行记录接口、`/api/env/latest`、`POST /api/simulation/environment` 和 `/api/temperature/sessions`。场景设备命令复用控制服务并记录 `source=scene` 或 `temperature`；手动命令结束同设备的活动温控会话。
- `/ws/state` 新增 `scene.run`、`env.updated`、`temperature.session`；环境注入后后台重查活动会话并按滞回决定是否下发命令。
- 迁移 005 初始化回家、离家、睡眠预设，增加环境样本季节字段和 `system-demo` 演示用户；启动时把中断的场景运行标记为失败。
- 验证：无环境读数时回家场景为部分成功并标注跳过原因；注入夏季读数后目标 26°C 并开启制冷；室温 26.5 / 25.5 / 28.5°C 分别保持、关闭、开启；冬季 16°C 目标 20°C，过渡季跳过；离家未确认无人时整次跳过，确认后关灯并结束温控；手动命令结束会话；重复 `requestId` 复用同一 `runId`；非法策略阈值返回 422；前端场景页浏览器验证通过。

## 2026-12-02 设备控制、状态历史与实时推送

- 新增设备层和控制层：`SimulatedDeviceAdapter` 执行能力并支持在线/离线、失败和延迟注入；`DeviceControlService` 负责能力校验、`requestId` 幂等、按设备串行、3 秒确认超时、事务写回状态与历史，以及事务提交后的 `device.state` / `device.command` 事件。
- 新增 `GET /api/devices`、设备快照、命令提交与查询、状态历史接口，以及 `/ws/state` WebSocket。连接时先发送设备快照，之后推送确认状态和命令进度；断线重连后客户端用 HTTP 快照补齐。
- 新增本机演示接口 `POST /api/simulation/devices/{deviceId}/online` 和 `/fault`，用于验证离线、失败和超时反馈。
- 迁移 004 将演示设备置为在线，并把遗留的处理中命令标记为中断失败；新建智能设备默认在线。
- 验证：AC 电源命令从 `pending` 到 `succeeded`，状态版本和状态历史递增；重复 `requestId` 返回原结果，不同意图返回 409；非法范围返回 422；离线返回 `DEVICE_OFFLINE`；失败注入返回 `failed`；延迟注入返回 `timed_out` 且保留最近确认状态；WebSocket 收到初始快照、`running`、`device.state` 和 `succeeded` 事件。

## 2026-12-02 家具模板与设备能力元数据

- 迁移 003 补齐目录：新增餐桌、床、空调、窗帘家具模板；为灯具增加亮度和色温能力；新增空调、窗帘设备类型及能力（目标温度、模式、风速、开合度等）；已有灯具设备补齐默认状态。
- 新增 `POST/PUT /api/furniture-types` 与 `GET/POST/PUT /api/device-types`。校验 `configSchema` 的属性类型、默认值、范围和枚举；校验设备能力值类型、范围、枚举默认值；更新已有设备类型时检查设备当前状态和场景引用，避免删除或改型正在使用的能力。
- 验证：迁移后 GET 返回 6 个种子模板和 3 个种子设备类型；创建自定义家具/设备类型成功；非法数值范围返回 `INVALID_CAPABILITY`；合法更新成功；现有布局保存和物品导入导出回归通过。本机测试创建的书桌和加湿器已在验证后清理，不属于迁移种子。

## 2026-12-02 物品 JSON 导入导出

- 新增 `GET /api/floors/{floorId}/items/export` 与 `POST /api/floors/{floorId}/items/import`。导出只包含布局与配置，剔除设备绑定；导入校验 `formatVersion`、批次内重复 ID、现有物品 ID 冲突、房间、模板、尺寸与坐标，成功后整批追加并返回新布局，设备由服务端重建。
- 验证：本机 curl 导出 3 件物品，导入一件测试物品成功（revision 递增），随后通过整层保存清理测试数据；现有户型保存和房间检测联调未受影响。

## 2026-12-01 文档目录整理

- 将需求、架构、数据库和协作方式迁入长期维护区，统一由文档索引进入。[后端 AI 文档索引](../README.md)
- 数据库设计链接到后端启动时读取的迁移目录。[数据库设计](../reference/database-design.md) · [SQLite 迁移](../../app/persistence/migrations/)
