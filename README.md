# Smart Home Backend

智能家居课程设计的后端项目。FastAPI 提供户型、设备与场景接口，SQLite 保存业务数据，自研软件模拟器执行设备指令。设备确认状态经 WebSocket 推送给 Vue 3 前端。

## 当前阶段

已接入 SQLite 和布局 JSON 接口。`homes.layout_json` 是楼层边界、楼层几何、房间轮廓、墙体、门洞、窗户和物品位置的唯一持久化来源；房间、物品、门窗的名称和模板等身份信息保存在关系表，`items.element_kind` 区分普通物品、门洞和窗户。物品支持地面、墙面、吊顶三种安装方式，家具和门窗模板由 `item_types` 管理，含默认尺寸、安装方式、程序化渲染键和示意图。可控元素保存时自动绑定设备；配置 `device_type_id` 的智能门和电动窗同样走设备命令与确认状态流程。设备支持命令下发、确认状态、状态历史和 `/ws/state` 实时推送，内置模拟器可切换在线/离线并注入失败或延迟。场景模块提供回家、离家、睡眠预设、逐步运行记录和环境读数注入；动态温控按季节、室内外温度和湿度计算目标温度，并以 1°C 滞回控制空调，支持手动接管与离家结束会话。业务接口和实时连接使用家庭账户。场景页还可按一次模拟采样触发低照开灯、高湿除湿或无人关闭。

## 本机启动

使用 Python 3.12+ 与 uv。在本仓库运行

```sh
uv run --locked uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000
```

也可执行 `sh start.sh`。服务启动时初始化或迁移 `data/smart-home.sqlite3`。可通过 `SMART_HOME_DB_PATH` 指定另一个数据库文件。健康检查为 `http://127.0.0.1:8000/api/health`，接口文档位于 `/api/docs`。

**迁移 007 会重建开发库并清空旧户型、设备、场景、环境、账号和会话数据。** 升级前请停止旧服务。应用首次升级 v1～v6 库时，先在同目录生成并校验 `<原文件名>.pre007-<随机串>.sqlite3`，日志会显示路径。备份失败则停止升级。新库不自动回填旧数据。需要查看原数据时，请用匹配原版本的后端打开备份的副本。不要直接手动执行 007 脚本，脚本本身不负责备份。

与[全景首页和家庭管理分支](https://github.com/ZheYi101/smart-home-frontend/tree/feature/layout-device-consistency)配套联调。前端 #8 已接入新版几何协议，使用本分支还需要登录界面。开发时保持两个服务仅监听本机回环地址。代理转发原始 Host 和 Origin，浏览器从同一地址访问页面、HTTP 接口与 WebSocket。

### 第一次登录

1. 启动后端再打开前端。空库从本机创建首个家庭管理员，用户名 2～40 个字符，密码至少 10 个字符。没有预设密码。直接测试接口时，在同源的 `/api/docs` 先调用 `POST /api/auth/setup`，已有管理员时用 `POST /api/auth/login`，请求体包含 `username` 和 `password`。
2. 管理员可在账户页添加普通成员、保存房屋、维护模板和场景、注入模拟数据。成员可读取状态、控制设备和执行场景。公开的健康检查可用于启动探测。会话有效期 12 小时，退出后注销。
3. 在一次性测试库运行 `uv run --locked python -m unittest discover -s tests` 验证接口、权限和控制逻辑。测试会在临时目录建库。

现有部署只管理一户。管理员和普通成员登录后共享同一套多层房屋。配置从前端「家庭管理」进入。首次建家可选空白或参考户型，选择参考户型后还需保存首层，才会有可控制的设备。

首次读取尚未配置的预设时，按房间用途和户型顺序选设备。回家优先玄关灯、客厅灯和客厅空调，睡眠优先卧室灯。已有场景不会自动改绑。旧库需要换灯时，在「场景与环境」编辑相应动作。参见[预设选择规则](docs/reference/backend-architecture.md#首次生成场景动作)与[家庭边界](docs/reference/database-design.md#家庭与楼层边界)。

在 `/api/docs` 可用 `POST /api/home` 创建空白户型。请求体 `{"widthCm": 800, "depthCm": 600, "floorCount": 2, "totalHeightCm": 560}` 会生成一栋两层房屋。随后用 `PUT /api/floors/{floorId}/layout` 提交 `rooms`、`walls`、`doorways`、`windows`、`items` 五类数组；房间携带 `ceilingHeightCm` 和 `vertices`，墙体使用 `start`/`end`，物品和门窗携带稳定 ID、模板、安装方式和几何。请求中的 `revision` 和 `homeRevision` 取自读取接口返回值。模板目录使用 `/api/item-types`。

前端仓库的 Vite 开发代理默认访问该地址，并转发 `/api` 与 `/ws`。

| 文档 | 内容 |
| --- | --- |
| [后端文档索引](docs/README.md) | 供 AI 与组员查阅的需求、架构、数据库设计与开发记录 |
| [SQLite 初始迁移](app/persistence/migrations/001-initial.sql) | 运行时初始化空数据库，记录迁移版本 |
| [多层户型迁移](app/persistence/migrations/002-home-layout.sql) | 增加房屋、楼层轮廓和层高、物品竖向坐标，并注册基础模板 |
| [目录元数据迁移](app/persistence/migrations/003-catalog-metadata.sql) | 补充家具模板、设备类型和能力元数据 |
| [设备演示迁移](app/persistence/migrations/004-device-demo.sql) | 演示环境设备上线，收尾遗留的处理中命令 |
| [场景与环境迁移](app/persistence/migrations/005-scenes-environment.sql) | 初始化回家、离家、睡眠预设，增加环境样本季节字段和演示用户 |
| [自定义场景迁移](app/persistence/migrations/006-custom-scenes.sql) | 支持多个自定义场景并保留预设唯一性 |
| [布局 JSON 重建迁移](app/persistence/migrations/007-layout-json-rebuild.sql) | 开发期破坏性重建：布局几何集中到 `homes.layout_json`，统一物品/门洞/窗户身份，扩展模板与门窗设备类型 |
| [前端仓库](https://github.com/ZheYi101/smart-home-frontend) 的 `docs/README.md` | 前端页面、交互设计、UI 风格与联调记录 |

## 开发协作

采用轻量敏捷协作。先确定需求与核心框架，组员在共同设计上分工做精修和提高功能，合并前交叉评审，每周进行完整联调。详见[团队协作方式](docs/reference/team-workflow.md)和[后端开发约定](AGENTS.md)。

[前端仓库](https://github.com/ZheYi101/smart-home-frontend)
