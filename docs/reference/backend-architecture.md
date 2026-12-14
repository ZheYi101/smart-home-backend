# 后端框架设计

[文档索引](../README.md)

本阶段定义 FastAPI 后端在课程要求的五层架构中的职责、关键接口和一致性规则。系统按单户、多层、单后端进程设计，以软件模拟器走通建图、布放、控制、查状态和一键场景。数据库采用 SQLite，Vue 3 的 SVG 编辑器与 Babylon.js 视图共用户型与确认状态。需求见[需求规格](requirements.md)，持久化模型见[数据库设计](database-design.md)。

## 五层架构

```mermaid
flowchart TB
  subgraph view["展示层"]
    Vue["Vue 3 · SVG 户型 · Babylon.js 3D"]
    API["FastAPI REST 路由 · WebSocket 入口"]
    Vue -->|"同源 HTTP"| API
  end
  subgraph policy["策略层"]
    UseCases["户型与目录用例 · 单控意图 · 场景与温控"]
  end
  subgraph control["控制层"]
    Command["能力校验 · 幂等 · 串行下发 · 超时 · 状态回写"]
  end
  subgraph device["设备层"]
    Adapter["DeviceAdapter · 进程内灯、空调与窗帘模拟器"]
  end
  subgraph data["数据层"]
    Repositories["仓储接口的 SQLite 实现 · 事务"]
    DB[("SQLite")]
    Repositories --> DB
  end
  Events["应用入口装配的状态事件分发器"]
  API -->|"调用用例"| UseCases
  UseCases -->|"DeviceControlPort"| Command
  Command -->|"DeviceAdapter 协议"| Adapter
  UseCases -.->|"布局、目录、场景、环境"| Repositories
  Command -.->|"设备、命令与历史"| Repositories
  Command -.->|"事务提交后发布"| Events
  Events -.->|"已确认事件"| API
  Events -.->|"环境和设备事件"| UseCases
```

实线是用例和命令调用，虚线是经仓储接口访问数据或经接口传递事件。启动入口注入仓储、控制服务、设备适配器和事件分发器。HTTP 和 WS 入口负责鉴权、参数解析与响应转换。模拟设备接收能力与参数，返回结果或传感值。设备适配器无需访问 SQLite。设备观察值经控制层校验后写回。回传消息属于运行时事件，订阅者经启动入口装配。

| 模块 | 计划目录 | 职责与依赖 |
| --- | --- | --- |
| 接入 | `app/api/` | 按认证、户型、目录、设备、场景、环境拆分路由。通过应用用例处理请求。 |
| 策略与用例 | `app/application/`、`app/policy/` | 维护房间与布局、模板权限、场景条件与动作，计算动态目标温度、运行滞回策略，通过控制接口提交单设备命令。 |
| 控制 | `app/control/` | 管理 `requestId`、每设备执行顺序、能力校验、等待超时、确认值、状态版本与事件。 |
| 设备 | `app/devices/` | 定义适配器协议，软件模拟开关、亮度、色温、温度、模式、风速与开合度，并产生在线、离线与反馈。 |
| 数据 | `app/persistence/` | 实现布局、模板、设备、场景、环境、认证仓储。管理外键、迁移、写入事务与索引。 |
| 装配与共享类型 | `app/main.py`、`app/domain/` | 应用生命周期、依赖装配、事件分发注册、领域类型和错误码。领域类型服务各层。 |

## HTTP 接口

两仓本地通过前端代理和线上通过同源网关对接 `/api` 与 `/ws`。外部 JSON 使用 camelCase，ID 为稳定字符串。成功响应使用业务对象，列表返回 `{items: [...]}`。错误统一为 `{code, message, details}`，批量验证错误在 `details` 中提供对象或数组下标。

| 方法与路径 | 用途与返回约定 |
| --- | --- |
| `POST /api/auth/setup` · `POST /api/auth/members` | 本机仅可初始化一次管理员。后者仅管理员可用，创建普通成员。两者接收 `{username, password}`，返回 201。 |
| `POST /api/auth/login` · `GET /api/auth/me` · `POST /api/auth/logout` | 登录签发 HttpOnly 同源会话 Cookie，`me` 返回当前用户和角色，退出撤销会话并返回 204。写操作校验请求来源。 |
| `POST /api/home` · `GET /api/home` | 创建或查看房屋。创建时可传长宽、轮廓、总高和楼层数。返回房屋和每层五类数组，并按稳定 ID 合并房间名称、物品模板/属性、门窗身份和 `deviceId`，另含计算得到的层高、标高和房屋总高。 |
| `PUT /api/home` | 提交 `name`、`revision`、`boundary`、`defaultFloorHeightCm` 和 `floors`。已有楼层携带楼层修订号，新增楼层按数组顺序追加。可选 `targetTotalHeightCm` 将差额均摊给各层。各层草稿包含 `{id, name, revision?, boundary?, heightCm?, rooms, walls, doorways, windows, items}`，整栋布局原子保存。 |
| `GET /api/floors` | 按楼层顺序返回 `{items: [...]}`。还未创建房屋时列表为空。 |
| `GET /api/floors/{floorId}/layout` | 返回 `{id, name, level, elevationCm, heightCm, revision, homeRevision, boundary, rooms, walls, doorways, windows, items}`。`items[].deviceId`、`doorways[].deviceId`、`windows[].deviceId` 为服务端关联结果，设备确认状态由设备接口提供。 |
| `PUT /api/floors/{floorId}/layout` | 提交 `{revision, homeRevision, rooms, walls, doorways, windows, items}`。全量草稿服务端按稳定 ID 求差并原子保存；版本冲突返回 409，错误码 `REVISION_CONFLICT` 和 `details.currentRevision`。 |
| `PATCH /api/floors/{floorId}/layout/items/{itemId}` | 三维拖动后提交 `{revision, homeRevision, position, roomId?, wallId?}`。`position` 按 anchor 使用地面 `{xCm, yCm, zCm}`、沿墙 `{offsetCm, zCm}` 或吊顶 `{xCm, yCm, offsetFromCeilingCm}`。沿用同一版本与几何校验，返回更新后的楼层布局。 |
| `GET /api/floors/{floorId}/items/export` · `POST /api/floors/{floorId}/items/import` | 导出 `{formatVersion:2, sourceFloorId, items}`，不包含设备绑定；物品携带 `anchorType`、`roomId`、`wallId`、`dimensions` 和 `position`。导入 `{revision, homeRevision, formatVersion:2, items}`，校验 ID 冲突、房间、模板、安装方式与几何后整批追加，设备绑定由服务端重建。 |
| `GET /api/item-types` · `POST /api/item-types` · `PUT /api/item-types/{typeId}` | 读取家具、门洞和窗户模板，管理员新增和更新。模板携带 `elementKind`、默认尺寸、`imageRef`、`configSchema`、`defaultAnchorType`、程序化 `renderKey`、可选 `deviceTypeId` 和能力描述。 |
| `GET /api/device-types` · `POST /api/device-types` · `PUT /api/device-types/{typeId}` | 读取能力元数据，由管理员注册或更新设备类型。已有设备使用的能力变更需校验已有值和场景引用。 |
| `GET /api/devices` | 查询确认快照，可按 `floorId`、`roomId`、`typeId` 筛选。空间归属由 `homes.layout_json` 推导，不读 `items` 空间列；未指定房间的窗户 `roomId` 为 `null`。设备状态包含 `deviceId, itemId, floorId, roomId, typeId, name, online, values, version, updatedAt`。 |
| `POST /api/devices/{deviceId}/commands` · `GET /api/devices/{deviceId}/commands/{requestId}` | 请求 `{requestId, capability, value}`。新命令或处理中重传返回 202 和 `{requestId, deviceId, status, capability, value}`。同一请求已有终态时返回 200 与原结果。查询接口用于等待超时和重连后确认。 |
| `GET /api/devices/{deviceId}/history` | 按 `from`、`to`、`limit` 返回确认历史，按时间升序，每项包含 `version, observedAt, online, values`。 |
| `POST /api/simulation/devices/{deviceId}/online` · `GET / POST /api/simulation/devices/{deviceId}/fault` | 管理员切换模拟设备在线状态，查看或设置单次失败和命令延迟。默认延迟 150 ms。单次失败在模拟器实际执行时消耗，参数拒绝、离线或执行前超时不会消耗。 |
| `GET /api/scenes` | 查看回家、离家、睡眠预设及自定义场景。 |
| `POST /api/scenes` · `PUT /api/scenes/{sceneId}` | 创建和配置场景，请求包含 `{name, enabled, conditions, actions}`。创建返回 201，类型为 `custom`。名称去除首尾空白后为 1～80 字符。更新省略 `name` 时沿用原名，类型固定。允许保存空动作列表，执行时记录跳过原因。新配置应用于新运行。 |
| `POST /api/scenes/{sceneId}/run` · `GET /api/scene-runs/{runId}` · `GET /api/scenes/{sceneId}/runs` | 提交 `{requestId}`。需确认家中无人时可带 `{context: {confirmedEmpty: true}}`。返回 202 和 `{runId, sceneId, status}`，重传复用同一 runId。运行详情含步骤、原因与温控依据，列表返回最近运行。 |
| `GET /api/env/latest` | 按房间返回最近环境样本与其采样时间，包含室内外温度、湿度、来源和数据新鲜度。未采样的房间也会返回，便于演示注入。 |
| `POST /api/simulation/environment` | 管理员提交 `{roomId, indoorTemperature, outdoorTemperature, humidityPercent, season?, illuminanceLux?, occupied?, adaptive?}`。服务校验室温、湿度范围和房间，按服务器时钟记录样本，通过 `env.updated` 通知前端并触发当前温控会话重新检查启停。`season` 可显式指定夏季、冬季或过渡季，省略时按服务器月份推断。 |
| `GET /api/temperature/sessions` | 按房间查询活动的自动温控会话，返回本次目标温度、计算依据和最近一次滞回决策。手动接管或离家场景结束会话后不再返回。 |

### 前端适配要点（后端 PR #6）

前端 #8 已接入新版布局。家庭登录、权限、冲突处理和实时刷新须配合后续前端分支联调。

| 调用 | 新版约定 |
| --- | --- |
| 模板目录 | 使用 `/api/item-types`，按 `elementKind` 区分普通物品、门洞、窗户，保留 `defaultAnchorType` 和 `renderKey`。 |
| 保存楼层 | 房间用 `vertices` 和 `ceilingHeightCm`，墙用 `start` 和 `end`。提交完整的五类数组，遗漏的元素会按删除处理。 |
| 布放物品 | 使用 `itemTypeId`、`roomId`、`anchorType`、`dimensions` 和 `position`。墙挂物品另传 `wallId`，高度以房间地面为基准，计入地面偏移后顶部不能超过墙顶。 |
| 导入导出 | 使用 `formatVersion: 2`。复制物品先分配未使用的 ID。后端按完整占地重新判断地面和吊顶物品的目标房间。墙挂物品要指定目标层的有效墙 ID。若两侧都有房间，须传目标侧的房间 ID。无法确定唯一房间返回 `422 IMPORT_ROOM_UNRESOLVED`，不写入整批数据。 |
| 设备和场景 | 两者按相同的物品 ID 查找房间。门洞使用 `roomIds[0]`，未指定房间的窗户返回 `roomId: null`。房间和元素归档后不可复用 ID。 |

### 布局 JSON 与稳定 ID

- `homes.layout_json` 是楼层边界、楼层几何、房间轮廓、墙体、门窗和物品位置的唯一持久化来源。JSON 保留 `rooms`、`walls`、`doorways`、`windows`、`items` 五类数组；房间名称、物品模板/属性、门窗名称和 `deviceId` 在关系表中，由读取接口合并。
- `floors[].id`、`rooms[].id`、`items[].id` 是稳定业务 ID；`doorways[].id`、`windows[].id` 与 `items[].id` 共用统一身份表，由 `items.element_kind` 判别。`walls[].id` 只在当前快照内有效，可随重画、拆分、合并重建，不作为跨版本身份。
- 地面物品使用 `{xCm, yCm, zCm}`；墙面物品使用 `roomId + wallId` 和 `{offsetCm, zCm}`，实例旋转角固定为 0，朝向由墙体决定；吊顶物品使用 `{xCm, yCm, offsetFromCeilingCm}`。门洞必须记录两侧相邻房间 `roomIds`；窗户 `roomId` 可选。
- 读取时把 JSON 几何与 `floors/rooms/items/devices` 身份合并为 API 视图，并建立 `itemId → (floorId, roomId)` 索引供设备、场景和环境使用。保存时在 `BEGIN IMMEDIATE` 事务中校验 `revision`、schema/坐标版本、全屋 ID 唯一性、房间/墙/门窗/锚点几何、模板类别与安装方式，再分别写入 JSON 和身份表；任一失败整单回滚。
- 未出现在新快照中的房间、物品和门窗按归档处理，关联场景动作或处理中命令时拒绝归档；墙可随快照整体替换。配置了 `deviceTypeId` 的模板在保存时由服务端创建设备，设备确认状态和命令仍走原有控制流程。

业务接口未登录返回 401，权限不足返回 403。首次访问 `auth/me` 的 `SETUP_REQUIRED` 引导用户创建管理员。成员可读工作区、发手动命令和运行场景。写布局、改目录、配置场景、模拟设备与环境须管理员身份。目标不存在返回 404，保存版本或幂等键冲突返回 409，字段或引用违规返回 422。命令被接收后的离线、故障、超时属于执行结果，包含在命令详情或 WS 消息。重复使用有效 `requestId` 必须携带原意图，并绑定原调用人。若命令已完成且操作者要重新执行，发新 ID。设备模拟接口仅用于本机演示，正式环境应限制为管理员或移除。

场景运行按创建时的配置快照执行。条件不满足时整次运行记为 `skipped` 并保留原因；条件通过后逐步更新步骤状态。设备命令复用控制服务的幂等、串行和状态写回，单个动作失败、超时或设备离线不会阻断后续动作，最终结果为全部成功、部分成功、失败或跳过。动态温控在动作开始时读取房间最近样本，将季节、输入读数、目标温度和理由写入步骤与会话；读数缺测、过期或处于过渡季时该步骤记为 `skipped` 并说明原因。之后的环境注入会触发活动会话按 1°C 滞回重新检查，只有确认开关需要变化时才下发命令。

同一设备的温控启动和重查按顺序处理，重查读取最新环境样本及设备确认状态。首次受理手动命令时结束该设备的活动温控会话，并撤销尚未确认的旧温控命令。重传同一请求 ID 时返回原命令结果。

环境输入首版来自模拟器预置数据和管理员注入的演示样本。部署采用同源 Cookie，使用 HttpOnly、SameSite=Strict、生产 HTTPS 下 Secure。会话仅在数据库存摘要，密码存哈希。WS 握手校验会话及 Origin，退出、过期或权限变化后撤销连接授权。

### 首次生成场景动作

前端首页与场景管理共用 `GET /api/scenes`。只有允许默认动作且动作列表为空的预设才参与生成。首次命中时，设备仓储在同一个读事务里取出布局位置、未归档设备和 `rooms.room_type`。三个预设共用这份候选列表。按楼层、实例在布局中的顺序选择同一用途的首件内置设备，设备清单的展示排序保持不变。普通设备名称和房间名称均不作为用途判断依据。

| 预设 | 首次生成的动作 |
| --- | --- |
| 回家 | 有玄关灯且与主灯不同时先开玄关灯。打开主灯并调到 70%，再按空调所在房间的样本启动动态温控 |
| 离家 | 确认无人后关掉上述灯，结束自动温控并关机。如有窗帘，延时 1 秒关闭 |
| 睡眠 | 先关掉与睡眠用灯不同的玄关灯和客厅灯。睡眠用灯设为 20% 和 2700 K，5 秒后关闭 |

主灯优先取客厅灯，依次回退到玄关灯、第一盏灯。睡眠用灯优先卧室灯，缺少时复用主灯。空调和窗帘优先客厅，缺少时取同类型首件。没有对应设备时略过那组动作。默认动作只覆盖选中的设备，跨楼层的更多目标应由管理员明确添加。

[应用服务](../../app/application/scenes.py)调用[预设策略](../../app/policy/presets.py)。[场景仓储](../../app/persistence/scenes.py)写入时重新检查空列表和默认标记，保留已有绑定及用户显式清空的配置。换灯或补家具后如需调整，可在管理页修改目标设备。运行实例仍以启动时快照为准。

### 房间环境联动

`adaptive` 默认为 false，仅本次写入显式选中才运行环境联动。温控会话仍按原策略复查。有人且低于 150 lx 时开灯，湿度达到 70% 时先确认除湿模式再开空调。无人时关闭房内灯和空调，缺少占用信息时保持现状。适用模板为内置灯与空调。

待确认的手动命令、最近 10 分钟内成功的手动命令和活动温控会话均优先。排队和设备返回后检查采样编号、手动操作与设备归属，过期操作不回写。联动结果和跳过原因随 `decisions` 返回，进程保留最近 256 个联动样本的说明。样本和实际命令落库，日志以 sample ID 关联。

移动空调的布局事务会结束旧房间的活动温控会话。控制层和仓储在写回前核对设备所属房间，旧房间的迟到确认无法更新新房间的状态。

## 实时事件和业务生命周期

WebSocket 路径为 `/ws/state`。消息信封 `{type, data, at}`，时间为 UTC ISO 8601。单对象持久化版本可去除重复或过时快照，租户范围与 HTTP 鉴权一致。

| 类型 | 数据 | 客户端处理 |
| --- | --- | --- |
| `device.state` | 设备确认快照，含 `deviceId, online, values, version, updatedAt`。 | 对每个设备应用更新版本。2D、3D、设备列表和控制面板一起更新。 |
| `device.command` | `requestId, deviceId, status, reason?`。状态为 `pending/running/succeeded/failed/timed_out`。 | 只更新命令进度。确认值通过快照消息更新。 |
| `scene.run` | `runId, sceneId, status, version, steps`，步骤包含序号、状态和说明。 | 按快照版本更新运行进度。结果保留跳过、部分失败和温控计算依据。 |
| `simulation.changed` | `deviceId` 指定模拟设置发生变化的设备。 | 管理员打开演示面板后按编号回读，重新设置和一次故障触发都会通知。 |
| `workspace.changed` | `scope` 取 `layout`、`catalog` 或 `scenes`。 | 按范围重查布局、目录、设备与场景摘要，保留未提交草稿。 |
| `env.updated` | 房间环境读数和 `observedAt`。 | 界面按采样时间更新环境值和新鲜度。 |
| `temperature.session` | 温控会话 ID、设备、房间、目标温度、计算依据、最近决策和 `status`（`active` 或 `ended`）。 | 更新活动会话列表和滞回说明；`ended` 时移除会话。 |

客户端启动或重连时先订阅并暂存实时事件，再 GET 设备列表和正在查看的运行记录，合并暂存消息。每份快照只覆盖更旧版本。同一个命令进入终态后锁定结果，状态不明时通过 GET 查询。WS 断线期间以 HTTP 快照和状态查询补齐显示。

```mermaid
sequenceDiagram
  participant U as Vue 设备面板
  participant A as FastAPI 路由
  participant P as 单控用例
  participant C as 控制服务
  participant D as 模拟设备
  participant S as SQLite 仓储
  participant W as WS 分发

  U->>A: POST 命令，携带 requestId
  A->>P: 转交认证后的操作请求
  P->>C: 提交设备控制意图
  C->>S: 原子登记请求
  C-->>P: 受理成功
  P-->>A: 返回受理结果
  A-->>U: 202，等待设备反馈
  C->>D: 校验在线与能力后，按设备顺序执行
  alt 确认成功
    D-->>C: 确认值
    C->>S: 一次事务写入终态、设备版本与历史
    C->>W: device.state + device.command
  else 离线、失败或超时
    C->>S: 记录命令终态与原因
    C->>W: device.command
  end
  W-->>U: 反馈进度，按版本更新确认状态
```

### 保存和恢复

- 户型保存校验房间、墙段和引用，将新版本与全部改动放进同一个短事务。版本冲突保留当前草稿，重新读取线上版本比对。
- 设备命令按设备串行。后台任务在 SQLite 事务外等待模拟返回，到达期限后记录超时。成功提交确认值、历史和命令终态之后发布事件。
- 启动时处理遗留的处理中命令和场景。可确认尚未开始的任务按持久记录重新排队。已开始但缺少确认的任务记中断失败，并保留最近确认状态。恢复时客户端用 HTTP 快照校准。
- 场景复制当次条件与动作配置作为运行依据，顺序调度，独立步骤可在非关键失败后继续。延时在事务外等待。动态温控保存本次目标和计算理由，依据室温采样和 1°C 滞回状态机提交控制意图。离家或有权限的手动温控操作停止会话。

## 第十一周评审核对

用一间客厅和一盏灯检查同一布局、同一设备标识在 2D 与 3D 中的位置。说明 HTTP 受理、模拟确认、SQLite 提交和 WS 状态回传各阶段。评审同时覆盖管理员权限、非法坐标、旧版本保存、设备离线和重复命令。性能指标按[需求规格](requirements.md)设计为后续实测项目。技术参考见 [FastAPI WebSocket 文档](https://fastapi.tiangolo.com/advanced/websockets/)。
