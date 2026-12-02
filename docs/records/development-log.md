# 后端开发与联调记录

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
