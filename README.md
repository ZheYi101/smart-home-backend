# Smart Home Backend

智能家居课程设计的后端项目。FastAPI 提供户型、设备与场景接口，SQLite 保存业务数据，自研软件模拟器执行设备指令。设备确认状态经 WebSocket 推送给 Vue 3 前端。

## 当前阶段

已接入 SQLite 和布局 JSON 接口。`homes.layout_json` 是楼层边界、楼层几何、房间轮廓、墙体、门洞、窗户和物品位置的唯一持久化来源；房间、物品、门窗的名称和模板等身份信息保存在关系表，`items.element_kind` 区分普通物品、门洞和窗户。物品支持地面、墙面、吊顶三种安装方式，家具和门窗模板由 `item_types` 管理，含默认尺寸、安装方式、程序化渲染键和示意图。可控元素保存时自动绑定设备；配置 `device_type_id` 的智能门和电动窗同样走设备命令与确认状态流程。设备支持命令下发、确认状态、状态历史和 `/ws/state` 实时推送，内置模拟器可切换在线/离线并注入失败或延迟。场景模块提供回家、离家、睡眠预设、逐步运行记录和环境读数注入；动态温控按季节、室内外温度和湿度计算目标温度，并以 1°C 滞回控制空调，支持手动接管与离家结束会话。当前设备、场景和环境接口供本机联调使用，账号按后续模块接入。

## 本机启动

使用 Python 3.12+ 与 uv。在本仓库运行

```sh
uv run --locked uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000
```

也可执行 `sh start.sh`。服务启动时初始化或迁移 `data/smart-home.sqlite3`。可通过 `SMART_HOME_DB_PATH` 指定另一个数据库文件。健康检查为 `http://127.0.0.1:8000/api/health`，接口文档位于 `/api/docs`。

**迁移 007 会重建开发库并清空旧户型、设备、场景、环境、账号和会话数据。** 升级前请停止旧服务。应用首次升级 v1～v6 库时，先在同目录生成并校验 `<原文件名>.pre007-<随机串>.sqlite3`，日志会显示路径。备份失败则停止升级。新库不自动回填旧数据。需要查看原数据时，请用匹配原版本的后端打开备份的副本。不要直接手动执行 007 脚本，脚本本身不负责备份。

前端 main（`36f2938`）仍使用旧目录、旧版布局和导入格式。新版前端需按[接口约定](docs/reference/backend-architecture.md)同步适配。后端可独立通过 `/api/docs` 测试。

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
