# 后端框架设计

[文档索引](../README.md)

FastAPI 后端遵守课程的五层架构。服务按单进程运行，每个账号独立管理一套多层住宅。软件模拟器走通建图、布放、控制、查状态和一键场景。数据库采用 SQLite，Vue 3 的 SVG 编辑器与 Babylon.js 视图共用户型与确认状态。需求见[需求规格](requirements.md)，持久化模型见[数据库设计](database-design.md)。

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
| 视觉服务适配 | `app/integrations/` | 实现识图用例的适配器接口。CPU 推理和兼容服务只输出候选，没有写布局和控制设备的依赖 |
| 装配与共享类型 | `app/main.py`、`app/workspaces.py`、`app/domain/` | 应用生命周期、账号工作区与事件分发、领域类型和错误码 |

## HTTP 接口

开发通过 Vite 代理，部署时同源转发 `/api` 和 `/ws`。JSON 使用 camelCase。身份在账号内稳定。业务列表一般返回 `{items: [...]}`，识图提供商直接返回数组。错误包含 `code` 和 `message`，布局错误可附带 `details` 定位对象或下标。

| 方法与路径 | 用途与返回约定 |
| --- | --- |
| `POST /api/auth/setup` · `POST /api/auth/register` | 首个账号由服务器本机初始化，后续自助注册。请求均为 `{username,password}`。创建成功自动登录。旧的 `/auth/members` 入口已移除 |
| `POST /api/auth/login` · `GET /api/auth/me` · `POST /api/auth/logout` | 登录签发 HttpOnly 同源会话 Cookie，`me` 返回当前用户和角色，退出撤销会话并返回 204。写操作校验请求来源。 |
| `POST /api/home` · `GET /api/home` | 创建或查看房屋。创建时可传长宽、轮廓、总高和楼层数。返回房屋和每层五类数组，并按稳定 ID 合并房间名称、物品模板/属性、门窗身份和 `deviceId`，另含计算得到的层高、标高和房屋总高。 |
| `POST /api/home/archive-preview` | 提交 `{revision,removedFloorIds}`，返回 `token`、楼层和受影响场景名、房间、元素、设备、动作与活动温控数量 |
| `PUT /api/home` | 提交 `name`、`revision`、`boundary`、`defaultFloorHeightCm` 和 `floors`。已保存层必须携带原 ID 与修订号，数组自下而上重排。可选 `targetTotalHeightCm` 将总高差额均摊给各层。归档时额外提交 `removedFloorIds`、`archiveToken`，预览范围与保存事务必须一致 |
| `GET /api/floors` | 按楼层顺序返回 `{items: [...]}`。还未创建房屋时列表为空。 |
| `GET /api/floors/{floorId}/layout` | 返回 `{id, name, level, elevationCm, heightCm, revision, homeRevision, boundary, rooms, walls, doorways, windows, items}`。`items[].deviceId`、`doorways[].deviceId`、`windows[].deviceId` 为服务端关联结果，设备确认状态由设备接口提供。 |
| `PUT /api/floors/{floorId}/layout` | 提交 `{revision, homeRevision, rooms, walls, doorways, windows, items}`。全量草稿服务端按稳定 ID 求差并原子保存；版本冲突返回 409，错误码 `REVISION_CONFLICT` 和 `details.currentRevision`。 |
| `PATCH /api/floors/{floorId}/layout/items/{itemId}` | 三维拖动后提交 `{revision, homeRevision, position, roomId?, wallId?}`。`position` 按 anchor 使用地面 `{xCm, yCm, zCm}`、沿墙 `{offsetCm, zCm}` 或吊顶 `{xCm, yCm, offsetFromCeilingCm}`。沿用同一版本与几何校验，返回更新后的楼层布局。 |
| `GET /api/floors/{floorId}/items/export` · `POST /api/floors/{floorId}/items/import` | 默认导出版本 2 的普通物品。带 `?includeOpenings=true` 时导出版本 3 的普通物品、门洞和窗户，使用 `elementKind` 区分。两种格式均携带 `sourceFloorId` 和 `items`。导入提交 `revision`、`homeRevision`、`formatVersion` 和 `items`，整批追加成功后由服务端分配新设备。 |
| `GET /api/item-types` · `POST /api/item-types` · `PUT /api/item-types/{typeId}` | 读取家具、门洞和窗户模板，用户新增和更新。模板携带 `elementKind`、默认尺寸、`imageRef`、`configSchema`、`defaultAnchorType`、程序化 `renderKey`、可选 `deviceTypeId` 和能力描述。 |
| `GET /api/device-types` · `POST /api/device-types` · `PUT /api/device-types/{typeId}` | 读取能力元数据，由用户注册或更新设备类型。已有设备使用的能力变更需校验已有值和场景引用。 |
| `GET /api/devices` | 查询确认快照，可按 `floorId`、`roomId`、`typeId` 筛选。空间归属由 `homes.layout_json` 推导，不读 `items` 空间列；未指定房间的窗户 `roomId` 为 `null`。设备状态包含 `deviceId, itemId, floorId, roomId, typeId, name, online, values, version, updatedAt`。 |
| `POST /api/devices/{deviceId}/commands` · `GET /api/devices/{deviceId}/commands/{requestId}` | 请求 `{requestId, capability, value}`。新命令或处理中重传返回 202 和 `{requestId, deviceId, status, capability, value}`。同一请求已有终态时返回 200 与原结果。查询接口用于等待超时和重连后确认。 |
| `GET /api/devices/{deviceId}/history` | 按 `from`、`to`、`limit` 返回确认历史，按时间升序，每项包含 `version, observedAt, online, values`。 |
| `POST /api/simulation/devices/{deviceId}/online` · `GET / POST /api/simulation/devices/{deviceId}/fault` | 用户切换模拟设备在线状态，查看或设置单次失败和命令延迟。默认延迟 150 ms。单次失败在模拟器实际执行时消耗，参数拒绝、离线或执行前超时不会消耗。 |
| `GET /api/scenes` | 查看回家、离家、睡眠预设及自定义场景。 |
| `POST /api/scenes` · `PUT /api/scenes/{sceneId}` | 创建和配置场景，请求包含 `{name, enabled, conditions, actions}`。创建返回 201，类型为 `custom`。名称去除首尾空白后为 1～80 字符。更新省略 `name` 时沿用原名，类型固定。允许保存空动作列表，执行时记录跳过原因。新配置应用于新运行。`actions[].actionType` 可为 `device_command`、`dynamic_temperature`、`stop_temperature` 或 `robot_command`。 |
| `POST /api/scenes/{sceneId}/run` · `GET /api/scene-runs/{runId}` · `GET /api/scenes/{sceneId}/runs` | 提交 `{requestId}`。需确认家中无人时可带 `{context: {confirmedEmpty: true}}`。返回 202 和 `{runId, sceneId, status}`，重传复用同一 runId。运行详情含步骤、原因与温控依据，列表返回最近运行。 |
| `GET /api/env/latest` | 每间房的最新样本、服务端快照时间 `asOf`、有效规则 `automation`、接管列表 `holds` 和本样本最近一次决策 `lastRun`，包含未采样房间 |
| `PUT /api/env/rooms/{roomId}/automation` | 提交 `version,enabled,lighting,drying,vacantOff,lightBelowLux,dryAtPercent,manualMinutes`，首次版本为 0。冲突返回 409。光照阈值 1～5000 lx，湿度阈值 40～95% |
| `POST /api/env/rooms/{roomId}/devices/{deviceId}/resume` | 用正在接管的设备确认版本 `{version}` 主动恢复该设备，版本已变时返回 409 |
| `GET /api/env/rooms/{roomId}/history?limit=20` | 倒序返回 1～100 条环境采样与各自的规则快照、触发原因和逐设备结果，默认 20 条 |
| `POST /api/simulation/environment` | 用户提交 `{roomId, indoorTemperature, outdoorTemperature, humidityPercent, season?, illuminanceLux?, occupied?, adaptive?}`。服务校验室温、湿度范围和房间，按服务器时钟记录样本，通过 `env.updated` 通知前端并触发当前温控会话重新检查启停。`season` 可显式指定夏季、冬季或过渡季，省略时按服务器月份推断。 |
| `GET /api/temperature/sessions` | 按房间查询活动的自动温控会话，返回本次目标温度、计算依据和最近一次滞回决策。手动接管或离家场景结束会话后不再返回。 |
| `GET /api/robots` · `GET /api/robots/{deviceId}` | 查询本账号扫地机器人的位置、朝向、电量、工作状态、覆盖率、已扫/目标格数、不可达格数、清扫范围、吸力档位（`suction`）、关着的门（`closedDoors`）、栅格边长、任务开始时刻、预计剩余秒数、轨迹与版本。首次发现机器人设备时补建运行时状态。 |
| `POST /api/robots/{deviceId}/plan` | 按当前楼层布局构建 25 cm 栅格地图，预览牛耕式 + A* 覆盖路径、目标格、可达与不可达栅格数及反馈原因，不启动仿真。可选请求体 `{scope}`：`{roomIds}` 按房间、`{zones: [{xCm, yCm, widthCm, depthCm}, …]}` 按一块或多块区域（可与 `roomIds` 同给合成一个任务，兼容旧的单块 `zone`），省略为整层。 |
| `POST /api/robots/{deviceId}/commands` | 提交 `{action, scope?, suction?}`，取 `start`、`pause`、`resume`、`stop`、`dock`、`suction`；`scope` 只对 `start` 生效并随任务持久化，`suction`（`quiet` / `standard` / `strong`）只对 `suction` 生效，任何任务状态都能切（清扫中切换不打断任务；和开始、回充一样要求设备在线），缺档位返回 422 `SUCTION_REQUIRED`。离线、电量低于 15%、状态不匹配或范围为空返回受控错误码。 |
| `GET /api/robots/{deviceId}/runs?limit=20` | 返回本账号这台机器人的清扫记录 `{items: RobotRun[]}`，最新在前，`limit` 限 1～50。每条含开始 / 结束时刻、时长、状态（`completed` / `partial` / `stopped` / `interrupted`）、范围、覆盖 / 总数 / 不可达格数、栅格边长与收尾消息；任务收尾时由机器人用例恰好写入一条。 |
| `GET /api/vision/providers` | 返回 `[{name,baseUrl,model,requiresKey}]` 供前端配置。服务列表由服务器控制 |
| `GET/POST /api/vision/local-model` | 查询 `ready`、`downloading`、`progress`、`canPrepare`。仅服务所在电脑可发起模型下载 |
| `POST /api/vision/recognize` | 已登录用户发送一张图片，返回 `{rooms,skipped}`。识别不创建物品、设备或命令 |

### 前端适配要点

前端 #8 已接入 007 版布局。账号、跨层保存、归档及识图需要[前端 #9](https://github.com/ZheYi101/smart-home-frontend/pull/9)。

| 调用 | 新版约定 |
| --- | --- |
| 模板目录 | 使用 `/api/item-types`，按 `elementKind` 区分普通物品、门洞、窗户，保留 `defaultAnchorType` 和 `renderKey`。 |
| 保存楼层 | 房间用 `vertices` 和 `ceilingHeightCm`，墙用 `start` 和 `end`。提交完整的五类数组，遗漏的元素会按删除处理。 |
| 布放物品 | 使用 `itemTypeId`、`roomId`、`anchorType`、`dimensions` 和 `position`。墙挂物品另传 `wallId`，高度以房间地面为基准，计入地面偏移后顶部不能超过墙顶。 |
| 导入导出 | 版本 2 和 3 均可读取。门窗必须用版本 3，校验沿墙位置和相邻房间。复制物品先分配未使用的 ID。后端按完整占地重新判断地面和吊顶物品的目标房间。墙挂物品要指定目标层的有效墙 ID。若两侧都有房间，须传目标侧的房间 ID。无法确定唯一房间返回 `422 IMPORT_ROOM_UNRESOLVED`，不写入整批数据。 |
| 设备和场景 | 两者按相同的物品 ID 查找房间。门洞使用 `roomIds[0]`，未指定房间的窗户返回 `roomId: null`。房间和元素归档后不可复用 ID。 |

### 布局 JSON 与稳定 ID

- `homes.layout_json` 是楼层边界、楼层几何、房间轮廓、墙体、门窗和物品位置的唯一持久化来源。JSON 保留 `rooms`、`walls`、`doorways`、`windows`、`items` 五类数组；房间名称、物品模板/属性、门窗名称和 `deviceId` 在关系表中，由读取接口合并。
- `floors[].id`、`rooms[].id`、`items[].id` 是稳定业务 ID；`doorways[].id`、`windows[].id` 与 `items[].id` 共用统一身份表，由 `items.element_kind` 判别。`walls[].id` 只在当前快照内有效，可随重画、拆分、合并重建，不作为跨版本身份。
- 地面物品使用 `{xCm, yCm, zCm}`；墙面物品使用 `roomId + wallId` 和 `{offsetCm, zCm}`，实例旋转角固定为 0，朝向由墙体决定；吊顶物品使用 `{xCm, yCm, offsetFromCeilingCm}`。门洞必须记录两侧相邻房间 `roomIds`；窗户 `roomId` 可选。
- 读取时把 JSON 几何与 `floors/rooms/items/devices` 身份合并为 API 视图，并建立 `itemId → (floorId, roomId)` 索引供设备、场景和环境使用。保存时在 `BEGIN IMMEDIATE` 事务中校验 `revision`、schema/坐标版本、全屋 ID 唯一性、房间/墙/门窗/锚点几何、模板类别与安装方式，再分别写入 JSON 和身份表；任一失败整单回滚。
- 单件删除时保留历史，有场景引用或未完成命令时拒绝。整层归档先核对影响，再停用受影响的场景、解除对应动作并结束温控。归档快照保留在该层，活动布局、设备和场景动作同步提交。详见[数据库归档规则](database-design.md#删除已保存楼层)。

### 账号与会话

未登录返回 401。首次访问 `auth/me` 返回 `SETUP_REQUIRED` 时从本机创建首个账号。之后任何新账号只初始化自己的模板、能力和预设。业务范围由会话决定，客户端不能传入其他所有者。前端在业务请求附带 `X-Account-Id`，若与 Cookie 对应用户不同，返回 `ACCOUNT_CHANGED`，用于防止多标签页换号后误写。模拟工具仅供本机课程演示。

[Workspaces](../../app/workspaces.py)按已认证用户装配仓储、模拟器、队列、场景和温控服务及事件总线。应用启动按归属收尾中断的命令和运行。未找到本账号目标返回 404，修订冲突或不可复用的请求号返回 409，非法字段或引用通常返回 422。重试同一命令必须保留原操作者、意图和请求号，主动再次执行使用新号。

场景运行按创建时的配置快照执行。条件不满足时整次运行记为 `skipped` 并保留原因；条件通过后逐步更新步骤状态。设备命令复用控制服务的幂等、串行和状态写回，单个动作失败、超时或设备离线不会阻断后续动作，最终结果为全部成功、部分成功、失败或跳过。动态温控在动作开始时读取房间最近样本，将季节、输入读数、目标温度和理由写入步骤与会话；读数缺测、过期或处于过渡季时该步骤记为 `skipped` 并说明原因。之后的环境注入会触发活动会话按 1°C 滞回重新检查，只有确认开关需要变化时才下发命令。

动作类型另有 `robot_command`（扫地机器人指令）：`capability` 复用为指令名 `start` / `pause` / `resume` / `stop` / `dock`，`parameters.roomIds` 只对 `start` 生效，缺省或空数组即整层。保存时校验设备必须是 `builtin.robot_vacuum`（否则 422 `ACTION_DEVICE_UNSUPPORTED`；反过来机器人也不能作为其它三类动作的目标）、指令名合法（`INVALID_ROBOT_ACTION`）、范围是字符串数组（`INVALID_ROBOT_SCOPE`）。执行时直接调用机器人用例的命令入口：指令一接受步骤即成功，`details` 带 `robotStatus` / `message` / `coveragePercent` / `totalCells`，机器人之后在首页继续清扫、扫完自动回座；`start` 幂等——机器人已在未完成任务（清扫中 / 暂停，或充电、回充路上还挂着待续扫路径）时不重发指令，步骤仍成功，`details.note = "already-running"`、`details.message = "机器人已在清扫中，未重复开始"`，同一场景连跑两遍不会把进度清零；`RobotError`（离线、低电、状态不匹配、范围为空）的中文消息作为步骤失败原因，`details.code` 为错误码。三个预设的默认动作不包含机器人。迁移 014 放宽了 `scene_actions` 对动作类型的 CHECK 约束（SQLite 不能改约束，重建表并复制历史行）。

同一设备的温控启动和重查按顺序处理，重查读取最新环境样本及设备确认状态。首次受理手动命令时结束该设备的活动温控会话，并撤销尚未确认的旧温控命令。重传同一请求 ID 时返回原命令结果。

环境输入首版来自模拟器预置数据和用户注入的演示样本。部署采用同源 Cookie，使用 HttpOnly、SameSite=Strict、生产 HTTPS 下 Secure。会话仅在数据库存摘要，密码存哈希。WS 握手校验会话及 Origin，退出、过期或权限变化后撤销连接授权。

### 布局版本

整层保存、单件移动和物品导入使用同一写事务入口。先读取当前最新整屋，再比较本层修订号。其他层先保存使 `homeRevision` 落后时可以继续，传入未来版本会拒绝。整屋保存严格校验住宅与所有保留层的版本，全部保留层的修订号随结构保存递增。不同窗口同层冲突时由前端核对后再提交。

### 拍照画房

1. [识图路由](../../app/api/vision.py)先校验用户和来源，只接受 JSON，流式限制为 3,600,000 字节。每个账号同时识别一张，全进程最多四张。输入 `image` 为不含 URL 前缀的 Base64。最长边限制 1800 像素，只解码静态 JPEG、PNG 或 WebP，处理方向并重新编码。应用不把图片或凭据写入业务表。
2. 本地模式使用 `{engine:"local",mode:"photo",model:"yolos-tiny",image}`，不带服务地址或密钥。首次按需获取固定摘要的权重。在工作线程内用 ONNX Runtime CPU 推理，支持床、沙发、电视等 12 类标签。保留置信度至少 0.60 的候选并去掉明显重复框，根据物品类别推断房间用途，按画面投影估计相对位置。[本地适配器](../../app/integrations/local_photo.py)
3. 外部模式传入 `{mode,baseUrl,model,apiKey,image}`，`mode` 取 `floorplan` 或 `photo`。仅请求受信服务的 `/chat/completions`，不跟随重定向。发送单张重编码图片和固定提示，外部凭据仅用于本次请求。超时、拒绝、超限或非法结果返回受控错误，不回显原始响应。服务配置见[README](../../README.md#识图服务)。[兼容适配器](../../app/integrations/vision.py)
4. [识图用例](../../app/application/vision.py)仅保留房名、用途、0～1000 相对坐标、置信度和有限的家具信息。图纸最多 32 间房，每间 32 个轮廓顶点与 32 件物品，总计至多 96 件。室内照片只保留一间、矩形起步。检查轮廓非退化且无自交。前端按实际模板和户型校验并生成可撤销草稿。此接口不下发命令，最终保存仍走原有布局接口。

### 首次生成场景动作

前端首页与场景管理共用 `GET /api/scenes`。只有允许默认动作且动作列表为空的预设才参与生成。首次命中时，设备仓储在同一个读事务里取出布局位置、未归档设备和 `rooms.room_type`。三个预设共用这份候选列表。按楼层、实例在布局中的顺序选择同一用途的首件内置设备，设备清单的展示排序保持不变。普通设备名称和房间名称均不作为用途判断依据。

| 预设 | 首次生成的动作 |
| --- | --- |
| 回家 | 有玄关灯且与主灯不同时先开玄关灯。打开主灯并调到 70%，再按空调所在房间的样本启动动态温控 |
| 离家 | 确认无人后关掉上述灯，结束自动温控并关机。如有窗帘，延时 1 秒关闭 |
| 睡眠 | 先关掉与睡眠用灯不同的玄关灯和客厅灯。睡眠用灯设为 20% 和 2700 K，5 秒后关闭 |

主灯优先取客厅灯，依次回退到玄关灯、第一盏灯。睡眠用灯优先卧室灯，缺少时复用主灯。空调和窗帘优先客厅，缺少时取同类型首件。没有对应设备时略过那组动作。默认动作只覆盖选中的设备，跨楼层的更多目标应由用户明确添加。

[应用服务](../../app/application/scenes.py)调用[预设策略](../../app/policy/presets.py)。[场景仓储](../../app/persistence/scenes.py)写入时重新检查空列表和默认标记，保留已有绑定及用户显式清空的配置。换灯或补家具后如需调整，可在管理页修改目标设备。运行实例仍以启动时快照为准。

### 房间环境联动

房间规则在首次启用前只记录读数。关闭状态下保留旧接口的 `adaptive=true` 单次触发。启用后每次新增读数都会评估，保存规则时只根据最新样本重算。设置保存和主动恢复都校验版本。开启规则不会改变历史样本的时间，也不会为新账号默认开灯。

| 顺序 | 本次决策 |
| --- | --- |
| 1 | 校验账号、房间、样本和规则版本。读数超过 30 分钟、设备离线、设备已移房或收到新样本时跳过旧操作。缺少人体读数时 E1 保持原状 |
| 2 | 待确认的手动命令立即取得优先权。确认成功后，仅该设备暂停 1～120 分钟，默认 10 分钟。到期按最新样本重算，用户可提前恢复。操作失败不产生新的接管时长 |
| 3 | 明确无人且启用了无人关闭时，取消该房间正在启动和已启用的温控，关闭未被手动接管的灯和空调。无人时即使又暗又潮也不补光、不除湿 |
| 4 | 有人时灯与空调独立执行。活动的 F5 温控会话优先于除湿。同一台空调先确认除湿模式，再尝试开机。灯亮度为 0 时先恢复到 50% |
| 5 | 补光默认低于 150 lx 开启，回升至 200 lx 关闭。除湿默认达到 70% 开启，回落至 65% 停止。光照、湿度恢复时仅关闭本房间联动控制的设备。缺哪种传感器就跳过对应动作 |

[纯决策](../../app/policy/adaptive.py)只返回意图和原因。[环境用例](../../app/application/environment.py)协调读数、温控与到期复查，[联动执行器](../../app/application/adaptive.py)逐设备串行、跨设备并行，队列出队和确认时重查条件。指令状态与历史复用现有控制层。每次结果都留在原样本上，包括保持、跳过、失败和取消。首页读 `lastRun`，旧客户端仍可读 `decisions`。重启后首次进入工作区重新安排未到期计时器。未接入物理传感器或独立后台守护进程。

新的手动命令或显式场景可覆盖旧场景在同一设备上尚未执行的步骤。延时睡眠场景只跳过被接管的那盏灯，其他设备继续执行。门窗在入队和取得设备锁后均须校验开合与锁定状态。操作模拟设备前读取最新值，设备回执成功时确认状态、历史、成功命令同事务落库。

移动空调的布局事务会结束旧房间的活动温控会话。控制层和仓储在写回前核对设备所属房间，旧房间的迟到确认无法更新新房间的状态。

### E2 覆盖清扫

扫地机器人通过 `builtin.robot-vacuum` 模板绑定 `builtin.robot_vacuum` 设备类型，空间归属仍由 `homes.layout_json` 推导，运行时状态单独落在 `robots` 表（迁移 013），不污染设备命令历史。机器人的 `power`、`status`、`batteryPercent` 能力均为只读，设备面板与场景只展示状态，启停统一经 `/api/robots/{deviceId}/commands`，避免两条写入路径打架。

1. [栅格与覆盖策略](../../app/policy/robot.py)从房间多边形、墙体、落地门洞和地面家具占地构建 25 cm 栅格，按机身半径 14 cm 做安全内缩，门洞开口放行。**关着的智能门按墙体处理**：`build_grid(..., closed_opening_ids=...)` 把 `open` 不为真的智能门门洞排除出可通行开口，门后区域随之不可达；普通门洞没有设备，始终可通行；锁不影响通行，只看开合。牛耕式逐行扫描将目标格切成连续段（同一行里跨房间的段在房间边界处断开，门洞格并入同行的前一段）；访问顺序是「房间扫完再换房间」：先把离当前位置最近的房间整个扫完，房间内每次挑两端离当前位置最近的段、从近端进入（牛耕式单元分解在段邻接图上的最近邻），同一行的不同房间不会来回穿门，床边、桌边的窄条也不会被落到别的房间扫完之后再来回补。「最近」按可走距离算（`_flood` 从当前位置做单源最短路，而不是直线距离）：门在墙另一侧的房间直线距离很近，实际要绕门洞，按直线挑会先跑去远处再折回来。参考户型实测：转场踏进未扫区域的格数 20 → 2，最长一段转场 32 → 21 步，总路径 225 → 219 m。实现不再重复算账：八邻域邻接表每次规划只建一遍（`moves = {cell: _moves(cell, reachable) …}`）；房间内挑段前的 `_flood` 支持提前停（`until`）——房间里剩下各段的两端都已落定就不再扩展，落定的距离是最终值、没落定的端点只会更远，挑出的段不变。整层规划 200 ms → 55 ms，路径仍是 218.7 m。段间用八邻域最短路连接（斜行代价 √2、直行 1；回充路线与段内小跳步仍用 A*，启发式取八角距离；斜行不切角——两侧的直行格都必须可通行，所以连通性与四邻域 BFS 一致，机身过不去只在角上相接的缝）。起点 BFS 连通分量之外的格子单独计入不可达，并给出「封堵通路 / 不可达」反馈；有门关着时 `coverage_summary` 把原因说成「卧室门未开，N 个栅格不可达」而不是泛泛的「家具或墙体」。`plan_coverage(grid, start, targets)` 可限定目标格：整层清扫传 `None`，按房间、划区与回充后续扫只覆盖尚未到达的格子。路径点带首次到达标记 `marks`，途经格计入覆盖。
2. [机器人用例](../../app/application/robot.py)管理每台设备的异步推进：在一个 tick 的步长预算内连续消化路径点，更新朝向、电量与轨迹；覆盖率只随首次到达的目标格增长，跑完时不再硬编码 100%，收尾消息按实际覆盖格数与不可达格数生成（`coverage_summary`），续扫、继续或重规划之后仍报告真实结果。**扫完自动回座**：覆盖完成后不就地收尾，先规划回充电座的路线（`returning`，消息「清扫完成，正在返回充电座」），抵座后充电，充满才落到待机并给出收尾消息；划区、按房间、低电续扫都一样，下一次任务从充电座出发。回座与收尾之间的状态记在快照字段 `pending_status` / `pending_result` 里（随 `plan_json` 持久化，不进接口响应），重启后照常走完。充电座回不去（门关着等）时就地收尾，消息为「清扫结果；卧室门未开，充电座不可达，请先开门或清理通路」；手动 `stop` 是用户叫停，留在原地不自动回去。轨迹只属于进行中的任务：状态离开运行态（待机 / 不可达）时由 `_stamp` 清空，地图上不再留着线。轨迹在 tick 末按 ≥35 cm 采样，并记录途中经过的转折点，二维与三维都沿真实路径转折（牛耕行为直角、段间过渡可含 45° 斜行），上限 1200 点。清扫范围 `scope`（`roomIds` 与一块或多块 `zones`，兼容旧的单块 `zone`）随 `start` 与预览传入并持久化、随快照回显，重规划与续扫沿用。电量低于 15% 自动规划回充并保存剩余任务，充满后回到断点续扫；手动 `stop` 或重新 `start` 会清除续扫任务。开始与继续的电量下限同为 15%。吸力档位 `suction`（`quiet` / `standard` / `strong`，缺省标准档）随 `plan_json` 持久化并进快照：`suction` 指令在任何状态下都接受（清扫中也能切、不校验在线），档位按 0.6/0.6、1/1、1.3/1.8 的速度 / 耗电系数改 `_advance` 每 tick 的步长预算与电量消耗，`_stamp` 的预计剩余按同一速度折算。布局保存时先让充电座跟着机器人家具挪（`on_layout_changed` 先跑 `_follow_dock`）：充电座移到机器人条目的新位置，机器人正好停在旧座上（待机、不可达或充电中、35 cm 以内）就随座一起挪，停在别处则不动，进行中的任务随后重规划：清扫只补剩余目标格，回充只重算路线。机器人服务订阅 `device.state`：智能门开合后对同楼层进行中的任务即时重规划（清扫只补门的这一侧仍可到达的格子，另一侧划为不可达；回充路线被门挡住则点名门并进入不可达）。机器人被关在某个房间里时，会先把房间内扫完再报「门未开」；门关着导致所选范围一格都到不了时（例如只选卧室而卧室门关着），`start` 落为不可达并提示「卧室门未开，所选范围内没有可到达的地面，请先开门」，而不是泛泛的家具封堵。设备离线、电量过低与状态不匹配都在入口拒绝并返回明确错误码。
3. 运行时快照按状态迁移、重规划与每 8 个 tick 落库（清扫与充电同一节拍，充满时立即落库），tick 之间只更新内存缓存并广播增量 `robot.state`；同步设备能力值时复用控制层的确认状态写回与 `device.state` 广播。工作区初始化时按持久状态恢复未完成的清扫、回充与充电任务，暂停前的方向与待续扫路径一并恢复；离线设备转为暂停，客户端按版本合并乱序事件。`RobotState` 另带三个由 `_stamp` 在发布前统一补上的字段：`cellCm`（随规划写入，前端据此把格数换算成面积）、`startedAt`（任务从待机进入运行时记下、收尾清空，暂停与回充续扫算同一任务）、`etaSeconds`（行进 = 剩余路径真实长度 ÷ 速度，充电 = 差多少电量 ÷ 每 tick 充量，其余为空）；前两者随 `plan_json` 持久化，重启后「已运行」不归零。任务收尾时另写一条清扫记录：迁移 [015-robot-runs.sql](../../app/persistence/migrations/015-robot-runs.sql) 新建 `robot_runs` 表，归属与 013 的 `robots` 表同构（按账号作用域、`own_robot_runs` 视图、外键指向 `devices`），仓储在 [persistence/robot_runs.py](../../app/persistence/robot_runs.py)；`ManageRobots(runs=…)` 保证一次任务恰好落一条——`completed` 扫完、`partial` 有不可达格、`stopped` 手动停止（没扫完就被重新开始或手动回充顶掉的任务也记这一种）、`interrupted` 异常中断（重启清掉路径、整层搬家）；一次任务只落一条——结果记过之后（`pendingResult` 非空）回充、充电途中再被打断不重记。记录开始与结束时刻、时长、范围、覆盖/总数/不可达格数、栅格边长和收尾消息，经 `GET /api/robots/{deviceId}/runs` 查询。
4. 异常路径：充电座被封堵时明确反馈不可达而不直线穿墙；暂停与继续保留原工作方向；整屋结构或楼层归档时停止已移除设备的仿真，代际计数阻止旧任务迟到写回覆盖新指令。

## 实时事件和业务生命周期

WebSocket 路径为 `/ws/state`。前端附带 `?account=<当前账号 ID>` 交叉核对会话。订阅仅进入这个账号的事件总线。消息信封 `{type, data, at}`，时间为 UTC ISO 8601，客户端按对象持久化版本去掉重复或过时快照。

| 类型 | 数据 | 客户端处理 |
| --- | --- | --- |
| `device.state` | 设备确认快照，含 `deviceId, online, values, version, updatedAt`。 | 对每个设备应用更新版本。2D、3D、设备列表和控制面板一起更新。 |
| `device.command` | `requestId, deviceId, status, reason?`。状态为 `pending/running/succeeded/failed/timed_out`。 | 只更新命令进度。确认值通过快照消息更新。 |
| `scene.run` | `runId, sceneId, status, version, steps`，步骤包含序号、状态和说明。 | 按快照版本更新运行进度。结果保留跳过、部分失败和温控计算依据。 |
| `simulation.changed` | `deviceId` 指定模拟设置发生变化的设备。 | 用户打开演示面板后按编号回读，重新设置和一次故障触发都会通知。 |
| `workspace.changed` | `scope` 取 `layout`、`catalog` 或 `scenes`。 | 按范围重查布局、目录、设备与场景摘要，保留未提交草稿。 |
| `env.updated` | 含规则、接管、最近决策的房间快照。 | 按样本 ID、快照时间和规则版本过滤迟到的事件与查询结果。 |
| `temperature.session` | 温控会话 ID、设备、房间、目标温度、计算依据、最近决策和 `status`（`active` 或 `ended`）。 | 更新活动会话列表和滞回说明；`ended` 时移除会话。 |
| `robot.state` | 指令回执、状态迁移与重规划时为完整快照：机器人设备 ID、楼层、坐标、朝向、电量、状态、覆盖率、已扫/目标格数、不可达格数、清扫范围、吸力档位、栅格边长、开始时刻、预计剩余秒数、剩余路径、轨迹和版本（任务收尾时轨迹清空，仍是完整快照）。tick 之间为增量：省略未变化的 `path` 与 `trail`，只带变化的标量与 `trailAppend`（本 tick 新增的轨迹点，含途中转折点，可能不止一个）。 | 按版本过滤迟到事件；增量只覆盖携带的字段，`trailAppend` 追加到现有轨迹末尾并按 1200 点截断。前端据此在三维全景里让机器人模型跟随位姿并显示充电座、轨迹与状态光环，清扫面板显示位置、朝向、电量、面积、已运行时长、预计剩余与进度（机器人操作入口只在首页，户型编辑页不消费这些事件）。 |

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

用一间客厅和一盏灯检查同一布局、同一设备标识在 2D 与 3D 中的位置。说明 HTTP 受理、模拟确认、SQLite 提交和 WS 状态回传各阶段。评审同时覆盖用户权限、非法坐标、旧版本保存、设备离线和重复命令。性能指标按[需求规格](requirements.md)设计为后续实测项目。技术参考见 [FastAPI WebSocket 文档](https://fastapi.tiangolo.com/advanced/websockets/)。
