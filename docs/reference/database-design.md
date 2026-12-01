# 数据库设计

SQLite 保存单层户型、类型模板、确认状态、历史和场景执行。布局保存以楼层为单位，实时控制以设备为单位。两类数据独立校验和提交。[SQLite 初始迁移](../../app/persistence/migrations/001-initial.sql) 在应用启动时为新库建表，一并记录迁移版本。

## 关系模型

```mermaid
erDiagram
  USER ||--o{ SESSION : 登录
  USER o|--o{ DEVICE_COMMAND : 提交
  USER ||--o{ SCENE_RUN : 触发
  FLOOR ||--o{ ROOM : 包含
  FLOOR ||--o{ WALL : 包含
  ROOM ||--o{ ITEM : 布放
  ROOM ||--o{ ENVIRONMENT_SAMPLE : 采样
  FURNITURE_TYPE ||--o{ ITEM : 生成
  DEVICE_TYPE o|--o{ FURNITURE_TYPE : 声明控制类型
  DEVICE_TYPE ||--|{ DEVICE_CAPABILITY : 定义
  DEVICE_TYPE ||--o{ DEVICE : 实例化
  ITEM ||--o| DEVICE : 绑定
  DEVICE ||--o{ DEVICE_COMMAND : 执行
  DEVICE ||--o{ DEVICE_STATE_HISTORY : 记录
  SCENE ||--o{ SCENE_ACTION : 编排
  DEVICE ||--o{ SCENE_ACTION : 作为目标
  SCENE ||--o{ SCENE_RUN : 执行
  SCENE_RUN ||--o{ SCENE_RUN_STEP : 包含
  DEVICE ||--o{ TEMPERATURE_SESSION : 参与
  ROOM ||--o{ TEMPERATURE_SESSION : 提供读数
  SCENE_RUN ||--o{ TEMPERATURE_SESSION : 启动
```

稳定外部 ID 为字符串，由客户端新建草稿时或服务端生成。服务器校验格式、重复和外键。时间统一为 UTC ISO 8601，写入统一使用带毫秒的 UTC 表示。布尔值在 SQLite 用 0、1 表示，API 使用 JSON 布尔值。关键状态机、范围和关系用列与约束表达。房间轮廓、模板配置、设备能力值和规则条件使用结构化 JSON，由服务端按领域模型校验。

| 数据表 | 主键和主要字段 | 约束与查询 |
| --- | --- | --- |
| `users`、`sessions` | 用户 ID、登录名、角色、密码哈希、状态。会话摘要、用户、到期及撤销时间 | 登录名唯一，角色仅 admin/member。禁用账户不能续用会话。 |
| `floors` | ID、名称、`revision`、更新时间 | 首版限制唯一楼层。空白布局可包含零个房间、墙和物品。 |
| `rooms`、`walls` | ID、楼层 FK。房间名称与轮廓。墙端点、厚度和高度 | 房间边界由服务端校验顶点和自交。墙体约束正尺寸与非零长度。 |
| `furniture_types` | ID、名称、品类、默认尺寸、图标、示意图、配置结构、可选设备类型 FK | 有效模板必须能加载示意图。普通家具的设备类型为空。 |
| `device_types`、`device_capabilities` | 类型 ID。能力联合主键 `(device_type_id, capability_key)`，值类型、单位、默认值、范围或候选值、可写标记 | 控制层按类型与能力键校验命令。模板使用新能力格式前须先有对应渲染和校验支持。 |
| `items` | ID、楼层、房间、模板、名称、坐标、尺寸、角度、静态属性、归档时间 | 房间与楼层使用复合 FK。活动列表可按房间、模板品类和名称筛选。 |
| `devices` | ID、物品 ID、设备类型、在线标记、确认值、`version`、确认时间 | 每个物品最多绑定一个设备。布放智能模板时事务内自动建立设备和默认值。版本按设备递增。 |
| `device_commands`、`device_state_history` | 命令键 `(device_id, request_id)`，操作者、能力、参数、进度、原因。历史键 `(device_id, version)` | 请求重复按原输入归并。确认状态历史按设备与确认时间索引，可关联导致变化的命令。 |
| `environment_samples` | 样本 ID、房间、采样时间、室内外温度、湿度、光照、人体存在、来源 | 环境温湿度支持缺测。按房间、采样时间、样本 ID 降序取最近一条。 |
| `scenes`、`scene_actions` | 场景 ID、三种预设、条件 JSON、启用状态。动作键 `(scene_id, position)`、目标设备、类型、参数、延时 | 预设类型唯一，步骤顺序明确，设备引用可查询。动态温控参数和普通命令参数均按动作类型校验。 |
| `scene_runs`、`scene_run_steps` | 运行 ID、场景 ID、请求 ID、操作者、进度版本、当次配置快照。步骤键 `(run_id, position)` 与结果 | 场景内请求 ID 唯一。保存执行依据、步骤结果、错误及温控说明。历史记录保留运行时的配置。 |
| `temperature_sessions` | 会话 ID、设备、房间、触发运行、本次目标温度、制冷或制热模式、计算依据、起止时间 | 部分唯一索引保证设备仅有一个活动温控会话。 |

## 通用坐标与布局保存

后端坐标以厘米表示，平面原点在左上，+X 向右、+Y 向下。物品 `xCm/yCm` 为中心，`rotationDeg` 为绕中心顺时针角度，范围为 [0, 360)。`widthCm/depthCm` 为未旋转占地尺寸，`heightCm` 表示高度。房间 `boundary` 采用顶点数组 `[{xCm, yCm}, ...]`，闭合边从末点连接到首点。管理员手动创建和确认房间轮廓。墙体使用两个端点与实际厚度和高度，与房间轮廓独立保存。Babylon.js 在渲染边界将位置转换为米制 X/Z，旋转方向通过轴向对照测试确认。

布局响应包括楼层 `revision`、墙体、房间和物品。物品的 `itemId`、`deviceId`、布局 `revision`、设备状态 `version` 用途各自独立。布局接口校验设备绑定字段由服务器生成，前端快照中的 `deviceId` 可原样回传用于核对。改变位置或旋转时保留设备 ID。

1. 服务校验 JSON 类型、对象数量、几何范围、房间归属、模板和引用。将变更按稳定 ID 分为新增、更新和归档。
2. 在同一事务用传入 `revision` 作条件更新。受影响行数为零时返回版本冲突，保留本地草稿供重载和比对。更新成功后应用全部变更并返回新版本。
3. 删除布局内的物品时归档，关联设备一起归档，以保留审计记录。管理员先解除场景中对该设备的现存引用，等待执行中的动作或命令结束，再移除设备。墙可物理删除。移除房间之前处理其活动物品，旧环境与审计引用保留。
4. 批量 JSON 导入使用同一校验与版本事务。已有 ID 冲突时逐项报告并回滚整批。导出包含配置与布局属性，设备确认值、命令历史、用户资料及会话数据独立保管。

## 状态一致性与历史

设备的 `state_json` 为服务端已确认的能力值。能力元数据约束合法值，例为灯具 `power`、`brightness`、`colorTemperature`，空调 `targetTemperature`、`mode`、`fanSpeed`，窗帘 `opening`。数值量程、单位、选项和默认值由模板管理。确认值如需改变，在同一事务内执行以下操作。

1. 更新设备 `state_json`、在线标记、`version + 1` 和更新时间。
2. 若来自命令，写入命令终态。写入相同版本的状态历史并关联命令。
3. 事务提交后发布确认状态快照、命令反馈。前端按每设备版本合并。执行失败或超时仅更新命令记录，保留最近确认状态。

场景运行保存当次配置版本内容和条件输入。步骤状态与运行版本一起提交，WS 推送包含当前已记录进度。动态温控保存一次会话的目标值及解释。之后按室温样本检查 1°C 滞回，只有确认开关需要变化时才下发命令。关键的启动决策依据写入运行步骤。室温缺测、读数过期或设备离线时记录原因。重复实时事件可用存储记录和版本消除。

## SQLite 部署与演进

- 每个连接显式启用外键。按部署环境配置 WAL 和有界的 `busy_timeout`，用短事务处理写入。等待设备和场景延时发生在事务外。避免在网络共享目录运行数据库。
- 后端单进程负责进程内设备队列和 WS 分发。重启后按持久任务状态恢复可重排工作，其余按本次中断收尾。启动时校验迁移版本，数据库、环境文件和演示口令由本地配置管理。
- 账号使用加盐密码哈希，会话保存不可逆摘要。API 时间窗口和条数上限保护历史查询，保留策略优先覆盖课程演示与关键日志。
- E1 可在既有环境样本上增加自动化策略、接管期限与结果日志。E2 另加机器人任务与轨迹表，复用设备状态及楼层几何。首版建表稿的机器人数据模型留到对应提高项设计。

技术依据见 [SQLite 外键约束](https://www.sqlite.org/foreignkeys.html)和 [SQLite WAL 说明](https://www.sqlite.org/wal.html)。
