# 数据库设计

当前数据库版本为 **012**。18 张业务和身份表保持不变。每个账号可以有零或一套住宅，每套住宅至少有一层。注册只初始化模板、能力及预设场景，创建户型时再写入住宅。活动几何集中在 `homes.layout_json`，内部 `schema_version` 与坐标版本仍为 1。图片和模型返回值只参与生成草稿。

## 账号、楼层与迁移

| 迁移 | 范围与边界 |
| --- | --- |
| [007 布局 JSON](../../app/persistence/migrations/007-layout-json-rebuild.sql) | 旧的开发库重建步骤。源库为 001～006 时，原有实现会先备份，再清空旧数据重建。升级 007 及以上数据库不会执行该步骤 |
| [008 账号归属](../../app/persistence/migrations/008-account-ownership.sql) | 保留全局 `users`、`sessions`，其余 16 表增加 `owner_id`。保留布局、稳定编号、命令、状态历史、样本和场景运行，撤销旧会话 |
| [009 识图模板](../../app/persistence/migrations/009-photo-templates.sql) | 增加椅子、电视、盆栽、茶几、冰箱和马桶的普通模板，按账号补缺。同名或同编号的已有模板按原定义保留 |
| [010 楼层归档](../../app/persistence/migrations/010-floor-archive.sql) | `floors` 增加 `archived_at` 和 `archive_json`。归档时两个字段同时存在，活动层两者同时为空。活动楼层查询排除归档行 |
| [011 命令历史索引](../../app/persistence/migrations/011-command-history.sql) | 按账号、设备与命令号回查确认历史，不改变窗户模板 |
| [012 房间联动](../../app/persistence/migrations/012-room-automation.sql) | 复用房间、环境样本、设备与命令，增加规则、决策、恢复版本和触发样本关联 |

### 原有数据如何交接

升级先停止旧进程。[初始化](../../app/persistence/sqlite.py)对有版本的旧库使用 SQLite 在线备份，文件保存在源库旁，包含已提交的 WAL 数据，通过 `quick_check` 后才执行迁移。010 → 012 生成 `.pre011-随机串.sqlite3`。007 → 012 生成 `.pre008-随机串.sqlite3`。若从 001～006 升级，先生成 `.pre007-随机串.sqlite3`，供旧版本恢复查阅。新建库无旧数据，不生成备份。回退时停服务，复制备份到新路径并用匹配的旧版服务打开。不要将旧程序直接连接到已升级的数据库。

- 旧库有真实管理员时，按创建顺序把旧业务记录归给首位管理员，原操作人字段保持不变。原成员保留账号和密码，初始化独立的空白工作区后只管理自己的数据。账号切换需要重新登录。
- 若仅有 `system-demo`，旧记录先保留在该历史身份下。[首个本机账号创建事务](../../app/persistence/accounts.py)延迟检查外键，整体接手旧记录并检查关联完整性。演示身份不能登录。后续注册只按[初始数据](../../app/persistence/account_defaults.sql)建自己的模板、能力和预设。
- 一份数据库保留多套独立数据，不增加家庭、成员关系或识图表。默认住宅编号 `home` 和内置模板编号可以在不同账号中重复。历史操作者仍引用全局用户。

### 家庭与楼层边界

`homes` 通过 `UNIQUE(owner_id)` 限制每个账号一户，`users.id` 是所有权来源。每个账号可有 1～100 个活动楼层。用户表保留原角色列兼容已有身份，新账号的 `admin` 只代表可管理自己的资源。

- [SQLiteDatabase.for_owner](../../app/persistence/sqlite.py)按已认证用户建立连接，注册 `current_owner()`。业务仓储读 `own_*` 视图，插入由列默认值填充当前归属。更新和删除必须带 `owner_id = current_owner()`，冲突更新必须使用包含归属的键。查看原表和做统计时必须显式限定账号，外部 SQLite 客户端默认没有此自定义函数。
- 业务身份通常由 `(owner_id, id)` 标识，跨业务表外键包含归属。环境样本保留全库递增整数 ID，房间外键和读取范围按账号限定。设备幂等键由账号、设备和请求号组成。预设的种类唯一性与设备的活动温控唯一性均按账号约束。模板目录、运行时队列、模拟器和事件订阅也按账号分开。
- 楼层顺序与标高从快照派生。整屋保存按楼层 ID 检查保留层版本，按提交顺序从底层向上重算 `level` 和 `elevation_cm`。重排保留房间、设备、动作和历史关联。全景显示间距与低墙显示只影响渲染。

### 删除已保存楼层

1. [预览](../../app/persistence/floor_archive.py)检查待归档 ID 都在当前住宅，至少保留一个原有楼层。返回房间、元素、设备、活动温控、引用动作数量与场景名。摘要覆盖整屋版本、待归档层、设备归属、动作内容和活动会话。摘要只确认影响范围，权限由会话校验。
2. `PUT /api/home` 中省略的楼层必须和 `removedFloorIds` 完全相同，携带预览的 `archiveToken`。不接受同时把归档层的房间或物品 ID 迁入其他层。提交时在 `BEGIN IMMEDIATE` 内重算摘要。引用变化返回 `ARCHIVE_CHANGED`，有未完成命令或未结束的场景运行快照引用设备时返回 `ARCHIVE_BUSY`，两者都不落部分修改。
3. 楼层的 `archive_json.layout` 保存当时房屋坐标、边界及该层几何，`sceneActions` 保存解除的场景引用。关联场景停用并关闭默认动作回填，只移除指向归档设备的动作，其他动作按原顺序重新编号。重新使用前应检查剩余动作并显式启用。
4. 房间、物品、门窗与设备按身份归档，结束对应温控。命令和状态历史、原场景运行快照与步骤、环境样本继续保留。活动列表不再返回这些实体。当前没有从归档历史一键恢复原设备的接口。另一个窗口的未保存草稿可以另存为新层，复制时生成新编号，不接管历史或场景。

### 并发保存

| 操作 | 事务中的修订检查 |
| --- | --- |
| 保存本层、移动单件、批量导入 | 锁内读取当前整屋，必须匹配目标层 `revision`，`homeRevision` 可落后、不能超前。只替换目标层，复核整屋几何和 ID 后推进本层及整屋版本 |
| 两个窗口修改同层 | 后提交的一方得到 409，由前端比较原版、草稿与最新版并重新提交 |
| 整屋设置、增层、重排或归档 | 整屋与全部保留层版本必须匹配。保留层的修订号全部递增，新层从 0 开始，避免旧草稿覆盖新的边界或层高 |

不同楼层可从同一个整屋版本分别提交。SQLite 写入仍串行，整屋 JSON 仍需整体校验和写回。课程规模下采用该做法以保留原来的快照和事务边界。

## 活动布局与实例身份

### 表职责

| 表 | 当前职责 |
| --- | --- |
| `homes` | 房屋 ID、名称、`revision` 和唯一非空 `layout_json`；不再保存房屋边界 JSON 或默认层高 |
| `floors` | 稳定楼层 ID、房屋 ID、名称、`revision`、更新时间和归档快照。活动楼层的顺序、标高、轮廓和层高只在 JSON |
| `rooms` | 稳定房间 ID、名称、语义类型 `room_type` 和归档时间；多边形只在 JSON |
| `items` | 统一元素身份表：`element_kind` 取 `item`、`doorway`、`window`，保存模板、名称、属性、实例 `anchor_type` 和归档时间；不保存楼层、房间、墙、坐标或尺寸 |
| `item_types` | 家具、门洞和窗户模板：`element_kind`、默认尺寸、`icon_ref`、`image_ref`、`default_anchor_type`、属性 schema、程序化 `render_key` 和可选 `device_type_id` |
| `devices` | 运行时设备：`item_id` 可指向任意一类元素，保存设备类型、在线状态、确认值、版本和归档时间；不保存几何或 anchor |
| `walls` | 已删除；墙体几何只存在于 `layout_json.floors[].walls` |

`rooms.floor_id` 和 `items.floor_id/room_id/wall_id/x_cm/y_cm/z_cm/rotation_deg/width_cm/depth_cm/height_cm` 均不再存在。设备、场景和环境需要空间归属时，从 `layout_json` 建立 `item_id → (floor_id, room_id)` 索引，不再 JOIN `items` 的空间列。

### 布局 JSON 结构

`layout_json` 使用 snake_case，与 API 的 camelCase 通过别名转换。只保存几何和实例尺寸，不保存名称、模板、属性或 `device_id`。

```json
{
    "schema_version": 1,
    "coordinate_system_version": 1,
    "unit": "cm",
    "coordinate_system": {"origin": "home", "x_axis": "right", "y_axis": "down", "z_axis": "up"},
    "boundary": [{"x_cm": 0, "y_cm": -400}, {"x_cm": 1000, "y_cm": -400},
                 {"x_cm": 1000, "y_cm": 800}, {"x_cm": 0, "y_cm": 800}],
    "default_floor_height_cm": 280,
    "floors": [{
        "id": "floor1",
        "level": 0,
        "elevation_cm": 0,
        "height_cm": 280,
        "boundary": null,
        "rooms": [
            {
                "id": "room1",
                "floor_offset_cm": 0,
                "ceiling_height_cm": 280,
                "vertices": [{"x_cm": 0, "y_cm": 0}, {"x_cm": 1000, "y_cm": 0},
                             {"x_cm": 1000, "y_cm": 800}, {"x_cm": 0, "y_cm": 800}]
            },
            {
                "id": "room2",
                "floor_offset_cm": 0,
                "ceiling_height_cm": 280,
                "vertices": [{"x_cm": 0, "y_cm": -400}, {"x_cm": 1000, "y_cm": -400},
                             {"x_cm": 1000, "y_cm": 0}, {"x_cm": 0, "y_cm": 0}]
            }
        ],
        "walls": [{
            "id": "wall-current-1",
            "start": {"x_cm": 0, "y_cm": 0},
            "end": {"x_cm": 1000, "y_cm": 0},
            "height_cm": 280,
            "thickness_cm": 14
        }],
        "doorways": [{
            "id": "doorway1", "wall_id": "wall-current-1", "room_ids": ["room1", "room2"],
            "offset_cm": 500, "width_cm": 90, "bottom_cm": 0, "height_cm": 210
        }],
        "windows": [{
            "id": "window1", "wall_id": "wall-current-1", "room_id": "room1",
            "offset_cm": 200, "width_cm": 180, "bottom_cm": 90, "height_cm": 120
        }],
        "items": [
            {"id": "item-floor", "anchor_type": "floor", "room_id": "room1",
             "dimensions": {"width_cm": 60, "depth_cm": 60, "height_cm": 150},
             "position": {"x_cm": 300, "y_cm": 300, "z_cm": 75}, "rotation_deg": 0},
            {"id": "item-wall", "anchor_type": "wall", "room_id": "room1", "wall_id": "wall-current-1",
             "dimensions": {"width_cm": 60, "depth_cm": 15, "height_cm": 40},
             "position": {"offset_cm": 300, "z_cm": 220}, "rotation_deg": 0},
            {"id": "item-ceiling", "anchor_type": "ceiling", "room_id": "room1",
             "dimensions": {"width_cm": 50, "depth_cm": 50, "height_cm": 20},
             "position": {"x_cm": 700, "y_cm": 300, "offset_from_ceiling_cm": 10},
             "rotation_deg": 0}
        ]
    }]
}
```

### 稳定 ID 与快照 ID

- `floors[].id` 对应 `floors.id`；`rooms[].id` 对应 `rooms.id`。
- `doorways[].id`、`windows[].id`、`items[].id` 都引用 `items.id`，由 `items.element_kind` 判别类别；不另设 `instance_id`。
- `walls[].id` 只在当前 `layout_json` 内有效。重画、拆分、合并墙体时可生成新 ID；门窗和墙挂物品在同一次快照中重新绑定。保存时按提交的完整快照校验所有 `wall_id`，不把旧 wall ID 当作跨版本身份。
- 复制元素创建新 ID；删除有关联设备、命令或场景引用的元素时拒绝或归档，已归档 ID 禁止复用。墙可随快照整体替换。

### 坐标与锚点

- 长度统一为厘米，字段显式带 `_cm`。原点固定在房屋基准点，X 向右、Y 向下、Z 向上。楼层共享房屋平面坐标；`elevation_cm` 是楼层完成面相对房屋基准面的标高。
- 房间 `floor_offset_cm` 是房间地面相对楼层完成面的偏移；`ceiling_height_cm` 是从房间地面向上的净高，且 `floor_offset_cm + ceiling_height_cm <= height_cm`。
- 地面 item 的 `position` 为 `{x_cm, y_cm, z_cm}`，`z_cm` 是物品几何中心相对房间地面的高度；底面落地时 `z_cm = height_cm / 2`。
- 墙面 item 的 `position` 为 `{offset_cm, z_cm}`，并通过 `room_id + wall_id` 唯一确定朝向房间的一侧；`offset_cm` 是中心沿 `start → end` 的投影，`z_cm` 是中心距房间地面的高度。实例 `rotation_deg` 必须为 0，朝向由墙体决定。
- 吊顶 item 的 `position` 为 `{x_cm, y_cm, offset_from_ceiling_cm}`，后者是中心到天花板的竖直距离，向下为正；顶部贴天花板时等于 `height_cm / 2`。
- 墙挂物品的顶部相对楼层的高度为 `floor_offset_cm + z_cm + height_cm / 2`，不得超过所属墙体的高度。
- 门洞记录两侧不同的稳定 `room_ids`。门洞在墙体两侧的全宽线段须分别落在两间房内。窗户的 `room_id` 可选，提供时检查同一侧全宽相邻，省略时不建立房间归属。

### 保存与一致性

1. 读取时从 `homes.layout_json` 解析快照，再按 ID 合并 `floors.name/revision`、`rooms.name/room_type`、`items` 身份和 `devices` 绑定，组装 API 的五类数组。
2. 保存时在 `BEGIN IMMEDIATE` 事务中校验 `revision`、schema/坐标版本、全屋 ID 唯一性、房间多边形、墙段、门窗开口、三种 anchor、房间净高、模板类别与安装方式；随后更新 `layout_json`、身份记录和自动创建/恢复设备，任一失败整单回滚。
3. 未出现在新快照中的房间和元素归档而不物理删除。已归档房间和元素的标识不能复用。单件移除时，遇到场景动作引用或处理中命令会拒绝。整层归档遵循前述影响预览规则。设备随元素归档。
4. `item_types` 只提供默认尺寸和默认安装方式，不静默改写已有实例几何；已有元素使用的模板不能修改类别、默认安装方式或设备类型。

### 运行约束与账户

当前 18 张表中，登录身份与业务归属分别处理。普通物品、门洞和窗户的 `properties` 只允许模板声明的键。数字范围、枚举选项、布尔类型、字符串和颜色在保存、导入及修改已有模板前校验，失败回滚整批。归档过的元素 ID 不可再使用，复制时生成新 ID，由服务端建立新设备。

- `users.password_hash` 保存带随机盐的 scrypt 派生结果。`sessions.token_digest` 保存随机令牌的 SHA-256 摘要，校验到期时间和撤销时间。系统演示身份不参与登录或首次管理员判定。
- `device_commands.actor_id` 与 `scene_runs.actor_id` 记录手动操作人。请求号重传要与原操作者和意图一致。场景动作与动态温控仍走各自的来源。
- 布局写回会核对 `temperature_sessions.room_id` 和当前设备位置。移房后同一事务写入结束时间和原因，设备及既有历史保留。
- `rooms.automation_json` 以版本号保护每套房间规则。空对象映射到关闭状态。调整阈值不影响几何版本。
- `environment_samples.illuminance_lux` 与 `occupied` 允许缺测。采样按时间与 ID 排序。每次重算在 `automation_runs_json` 追加当时的规则、触发原因和结果。修改规则、恢复接管都不会更改采样时间。
- 联动命令沿用 `source=scene`，`device_commands.environment_sample_id` 指向触发样本。仅当上一次成功操作来自同一房间的环境样本时，读数恢复才自动关灯或结束除湿。设备确认值、历史、成功命令同事务写回。
- 手动接管按已确认命令的完成时间与保护分钟数计算，`devices.resumed_version` 记录主动恢复时的设备版本。只有更新的手动确认才再次获得接管。用当前账号和房间限制读取与释放。
- 数据库使用本机 WAL。只在同一账号、线程的批量处理期间复用空闲连接。每次归还清理未提交事务，不在等待设备时持有写锁。运行中备份用 SQLite backup，不能单独拷贝主文件。

### 迁移验证

启动后应得到 `PRAGMA user_version = 12`、`PRAGMA quick_check` 返回 `ok`、`PRAGMA foreign_key_check` 无返回行。检查所有住宅的 `json_valid(layout_json)`，核对每户活动楼层与快照对应、归档快照和归属完整性。复测见[房间联动验收](../records/2026-12-30-room-automation.md)。

## 目录元数据（迁移 003）

[迁移 003](../../app/persistence/migrations/003-catalog-metadata.sql) 不改变表结构，只补充家具模板与设备能力数据：

- 家具模板新增餐桌、床、空调、窗帘；`config_schema_json` 记录物品可配置属性，包含键、标签、类型（文本/数值/布尔/枚举/颜色）、默认值、单位、数值范围或枚举选项。
- 设备类型新增空调、窗帘；灯具增加亮度和色温能力；空调提供开关、目标温度、模式、风速；窗帘提供开合度。能力约束继续存于 `constraints_json`（`min`、`max`、`options`）和 `default_json`。
- 已有灯具设备在同一迁移中补齐新增能力的默认状态，避免历史设备缺少状态键。

## 设备演示状态（迁移 004）

[迁移 004](../../app/persistence/migrations/004-device-demo.sql) 把演示环境的设备设为在线，并将遗留的 `pending`、`running` 命令标记为中断失败。新建智能设备默认在线；运行时的在线切换、失败注入和延迟只影响进程内模拟器，重启后恢复数据库中的在线状态。

## 场景、环境与温控（迁移 005）

[迁移 005](../../app/persistence/migrations/005-scenes-environment.sql) 不改变已有业务表结构，补充场景与环境演示数据：

- `environment_samples` 增加可空 `season` 列，取值 `summer`、`winter`、`transition`。为空时按服务器月份推断；管理员注入样本时可显式指定，便于在任意日期演示夏季 24～28°C、冬季 18～22°C 和过渡季自然通风。
- 初始化回家、离家、睡眠三个预设场景。首次生成动作时从布局位置关联房间用途，优先选择玄关、客厅或卧室设备。已保存的动作和主动清空的配置都保持原样。详见[首次生成场景动作](backend-architecture.md#首次生成场景动作)。
- 账号接入前，场景运行的操作者使用 `system-demo` 演示用户，满足 `scene_runs.actor_id` 外键。

场景配置保存在 `scenes` 与 `scene_actions`，运行时复制为 `scene_runs.config_snapshot_json`，后续修改配置不影响已创建运行。步骤状态、原因和温控详情写入 `scene_run_steps`，运行 `version` 随进度递增。`temperature_sessions` 的部分唯一索引保证同一设备只有一次活动自动温控；最近一次滞回决策和结束原因合并写入 `calculation_json`，便于追溯。手动接管或离家动作将 `ended_at` 写入后，新会话才能创建。

## 自定义场景（迁移 006）

[迁移 006](../../app/persistence/migrations/006-custom-scenes.sql) 扩展 `scenes.kind` 以支持多个 `custom` 场景，用部分唯一索引维持三类预设各一条。迁移保留已有场景 ID、动作、运行与温控会话的外键。列表读取时，允许自动配置的空白预设会按现有设备填充默认动作。显式保存场景配置后，空动作列表会按用户保存的状态保留。运行记录读取执行时的名称和配置快照。


## 历史：基础户型设计（迁移 002）

### 从空白户型开始

管理员依次设置房屋、楼层、房间和物品。房屋可用长、宽生成初始矩形，再编辑轮廓顶点形成 L 形或其他非矩形平面。自定义轮廓的长、宽取其最大水平跨度。各层默认沿用房屋轮廓和默认层高，可单独设置轮廓和层高。用户在每层手动画出房间，房间完整位于本层轮廓内。房间可以共边，内部不得重叠。

用户可以回到上一级修改。修改上一级后重新检查受影响的楼层、房间、墙段和物品。轮廓缩小或层高降低造成越界时，编辑器保留草稿并指出待修正对象。管理员可以修正后一次提交，后端拒绝将不合法草稿保存为正式布局。以后辅助建图可生成同样的草稿，由管理员确认保存。

### 层高与房屋总高

创建房屋时默认起草一层，也可以先选楼层数。若输入初始总高，总高除以初始楼层数得到默认层高。当前层高取本层覆盖值，未设置时取房屋默认层高。楼层底部标高为下方各层层高之和，房屋总高为各层层高之和。

- 改某一层层高时，写入该层覆盖值，并重算总高与上方的楼层标高。上方物品保留在其所在楼层的局部坐标。
- 直接改房屋总高时，将 `(目标总高 − 当前总高) ÷ 楼层数` 等量加给每一层。房屋默认层高和已有的层高覆盖值都增加同一个差值，保留各层原有高差与继承关系。调低总高时也用同一算法。
- 层高必须为正。降低层高使已布放物品超过该层高度时，按布局越界处理。分摊按内部精度计算，界面显示时再四舍五入。

例如当前两层分别为 280 cm 和 300 cm。把总高从 580 cm 调到 620 cm 后，两层分别为 300 cm 和 320 cm，原有 20 cm 高差保留。

### 物品、设备与房间归属

`Item` 保存楼层内的中心点 `xCm`、`yCm`、`zCm`、长宽高和绕竖轴的旋转角。`zCm` 表示距本层地面的高度，地面摆放的物品中心默认取其自身高度的一半。`Device` 通过 `item_id` 绑定到一个物品，保存设备类型、在线状态和确认值。每个物品可绑定零个或一个设备，设备通过绑定物品获得空间位置。

后端从中心点、尺寸和角度计算旋转后的占地矩形及竖向范围。只有整个占地矩形都在同一个房间轮廓内，且竖向范围落在本层地面与天花板之间，才能保存。可以贴边。后端按完整边界确定房间归属，凹形房间须检查整个占地矩形。若物品跨房、部分位于房外或超出层高，保存失败并返回待修正的物品。物品完整移入另一房间后更新归属，保留原物品和设备 ID。

门窗按墙体开口处理，适用墙体规则。壁挂设备仍归所在一侧的房间。

### 对关系模型的改动

| 表 | 迁移 002 |
| --- | --- |
| `homes` | 新增房屋表。保存房屋轮廓、默认层高和房屋级布局修订号。 |
| `floors` | 去掉单层限制，增加 `home_id`、同一房屋内唯一的楼层顺序、可选轮廓和可选层高覆盖值。未设置轮廓时沿用房屋轮廓。 |
| `rooms`、`walls` | 继续关联实际楼层。房间轮廓和墙段由用户分别编辑。 |
| `items`、`devices` | 在 `items` 增加中心点 `z_cm`，保留现有平面中心点、尺寸、角度和房间外键。`devices` 沿用唯一的 `item_id` 绑定。 |

房屋级变更与受影响布局在同一事务中校验和提交。提交前校验房屋及受影响楼层的布局修订号，使旧楼层草稿无法覆盖较新的轮廓或层高。单层变更仍可按楼层修订号提交，同时校验编辑所基于的房屋版本。

设计验收使用一个从空白开始的两层户型。绘制非矩形轮廓，在两层各画房间并放置物品，逐层设置不同高度，再修改总高验证等量分摊和标高重算。随后缩小楼层或将灯移动到两个房间之间，确认能在草稿中修改，正式保存会给出对应的越界原因。

2026-12-01 确认由房屋到物品的建模顺序、层高与总高的双向调整，以及物品完整归属单一房间的规则。若后续需要地下层、挑空或跨房安装，重新核对标高与空间归属规则。

## 历史：基础关系模型（迁移 001–006）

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
| `scenes`、`scene_actions` | 场景 ID、预设或自定义类型、名称、条件 JSON、启用状态、是否允许填充默认动作。动作键 `(scene_id, position)`、目标设备、类型、参数、延时 | 每类预设保留一条，自定义场景可有多条。步骤按位置执行，设备引用及参数按动作类型校验。 |
| `scene_runs`、`scene_run_steps` | 运行 ID、场景 ID、请求 ID、操作者、进度版本、当次配置快照。步骤键 `(run_id, position)` 与结果 | 场景内请求 ID 唯一。保存执行依据、步骤结果、错误及温控说明。历史记录保留运行时的配置。 |
| `temperature_sessions` | 会话 ID、设备、房间、触发运行、本次目标温度、制冷或制热模式、计算依据、起止时间 | 部分唯一索引保证设备仅有一个活动温控会话。 |

## 历史：坐标与布局保存（迁移 001–006）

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
- E1 已使用现有环境样本保存决策。样本量较大时再评估按时间归档及独立日志索引，避免单条样本的重算数组长期增大。
- E2 由[迁移 013](../../app/persistence/migrations/013-robot-cleaning.sql)新增按账号隔离的 `robots` 表与 `own_robots` 视图，保存楼层、坐标、充电座坐标、朝向、电量、状态、覆盖率、剩余路径、轨迹和版本；同时为已有账号补齐扫地机器人设备类型、能力与物品模板。机器人复用设备与楼层几何，不新增布局来源，路径与轨迹由[机器人应用服务](../../app/application/robot.py)推进，状态事件经 `/ws/state` 推送。

技术依据见 [SQLite 外键约束](https://www.sqlite.org/foreignkeys.html)和 [SQLite WAL 说明](https://www.sqlite.org/wal.html)。
