# 后端开发与联调记录

## 2026-12-13 后端 PR #6 互评与复测

- [首轮评审](https://github.com/ZheYi101/smart-home-backend/pull/6#pullrequestreview-6318500847)基于 `f0b7b77`。原 9 项单元测试通过。另用临时库复现了场景丢失房间、已归档房间沿用旧环境数据、跨层导入找不到房间、物品高于墙顶和门洞仅端点相邻仍可保存的问题。
- 修复场景动作的位置索引，保证设备与场景在同一读取事务内各自读取布局和身份。禁用已归档房间 ID。升级旧库前自动备份并校验，备份失败停止升级。007 仍会重建开发库。
- 跨楼层导入根据目标楼层重新判断房间。墙挂物品校验墙顶高度，门窗按墙面全宽检查相邻关系。单元测试 `python -m unittest discover -s tests -v` 共 16 项通过。
- 通过 HTTP 在独立临时库验证了 v6 备份可读、v7 重建、场景开灯与运行记录、错误回滚、跨层导入、智能门与电动窗的房间归属、重启后保留布局和开灯状态。SQLite 外键检查通过。
- 前端 `36f2938` 尚未适配。回放其请求时，查询旧目录返回 404，保存旧布局返回 422。本次只合并后端，前端由组员按[适配要点](../reference/backend-architecture.md#前端适配要点后端-pr-6)另行实现，整体验收待联调。

## 2026-12-13 布局 JSON 重建与后端适配

- 修复并注册迁移 007：原脚本在未删除旧表的情况下重复 `CREATE TABLE device_types`，执行会失败；现改为删除 `device_capabilities`、`device_types` 后重建，并注册为第 7 个迁移。`item_types` 增加 `image_ref`，补回家具模板的示意图和属性 schema。
- 新 schema 以 `homes.layout_json` 为唯一几何真源：保留 `rooms`、`walls`、`doorways`、`windows`、`items` 五类数组；`rooms`、`items` 只保存稳定身份和非几何字段，`walls` 表删除。`items.element_kind` 统一区分普通物品、门洞和窗户，门窗身份也落在 `items`。
- 后端领域模型和校验重写：支持地面、墙面、吊顶三种安装位置；墙面实例旋转固定为 0，安装方向由 `room_id + wall_id` 决定；门洞校验两侧相邻房间，窗户可选 `room_id`；校验房间净高、墙体范围、开口重叠、模板类别和默认安装方式。
- 保存链路改为事务内的整快照校验：布局 JSON 与 `floors/rooms/items` 身份、设备绑定同事务写入；未出现的房间和元素归档，关联场景动作或处理中命令时拒绝。
- 接口调整：模板目录改为 `/api/item-types`，模板增加 `elementKind`、`defaultAnchorType`、`renderKey`、`imageRef`；楼层布局和整屋保存增加 `doorways`、`windows`；物品导入导出升为 `formatVersion: 2`。
- 设备、场景和环境不再读取 `items` 的空间列：由布局 JSON 建立 `itemId → (floorId, roomId)` 索引，设备快照的 `roomId` 允许为空，温控动作在设备未归属房间时返回失败原因。
- 更新测试：`test_custom_scenes.py` 增加布局 JSON 往返和 007 重建用例；`test_temperature_regression.py` 改用新布局用例构建设备。前端尚未同步，页面仍使用旧字段和旧目录接口。
- 验证命令：`python -m compileall -q app tests`、`python -m unittest discover -s tests -v`。本次代码提交未执行命令校验，结果待运行后补充。

## 2026-12-03 修复手动接管与自动温控并发

- 新受理的手动命令会使旧温控操作失效，包括等待执行、等待确认和准备创建会话的操作。同一请求 ID 的重试返回已记录结果。
- 同一设备的温控重查按顺序处理，每次读取最新环境和确认状态。会话结束后停止写入或广播旧决策。
- 后端 8 项测试通过。新增用例覆盖手动关机和重查并发、会话启动期间接管、历史命令重试和连续读数。

## 2026-12-03 自定义场景

- 场景接口支持创建自定义场景并编辑场景名称、条件和有序动作。保存明确的空动作列表后按原样保留，运行记录显示执行时的名称与配置。
- 迁移 006 支持多个自定义场景，保留三个预设及原有动作、历史和温控会话关系。
- 验证 4 项自动化测试，包括旧库升级、自定义场景创建与执行、预设动作自动填充和清空。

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
