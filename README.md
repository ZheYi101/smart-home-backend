# Smart Home Backend

智能家居课程设计的后端项目。FastAPI 提供户型、设备与场景接口，SQLite 保存业务数据，自研软件模拟器执行设备指令。设备确认状态经 WebSocket 推送给 Vue 3 前端。

## 当前阶段

已接入 SQLite 和基础户型接口，支持从空白创建房屋、编辑多层户型、调整层高和布放物品。可控物品保存时自动绑定设备，物品支持按楼层 JSON 导入导出，家具模板与设备类型/能力元数据可通过接口维护。设备支持命令下发、确认状态、状态历史和 `/ws/state` 实时推送，内置模拟器可切换在线/离线并注入失败或延迟。场景模块提供回家、离家、睡眠预设，并支持创建自定义场景；运行记录逐步保存状态、原因和温控依据。动态温控按季节、室内外温度和湿度计算目标温度，并以 1°C 滞回控制空调，支持手动接管与离家结束会话。当前设备、场景和环境接口供本机联调使用，账号按后续模块接入。

## 本机启动

使用 Python 3.12+ 与 uv。在本仓库运行

```sh
uv run --locked uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000
```

也可执行 `sh start.sh`。服务启动时初始化或迁移 `data/smart-home.sqlite3`。可通过 `SMART_HOME_DB_PATH` 指定另一个数据库文件。健康检查为 `http://127.0.0.1:8000/api/health`，接口文档位于 `/api/docs`。

在 `/api/docs` 可用 `POST /api/home` 创建空白户型。请求体 `{"widthCm": 800, "depthCm": 600, "floorCount": 2, "totalHeightCm": 560}` 会生成一栋两层房屋。随后用 `PUT /api/floors/{floorId}/layout` 提交房间、墙段和物品。请求中的 `revision` 和 `homeRevision` 取自读取接口返回值。

前端仓库的 Vite 开发代理默认访问该地址，并转发 `/api` 与 `/ws`。

| 文档 | 内容 |
| --- | --- |
| [后端文档索引](docs/README.md) | 供 AI 与组员查阅的需求、架构、数据库设计与开发记录 |
| [SQLite 初始迁移](app/persistence/migrations/001-initial.sql) | 运行时初始化空数据库，记录迁移版本 |
| [多层户型迁移](app/persistence/migrations/002-home-layout.sql) | 增加房屋、楼层轮廓和层高、物品竖向坐标，并注册基础模板 |
| [目录元数据迁移](app/persistence/migrations/003-catalog-metadata.sql) | 补充家具模板、设备类型和能力元数据 |
| [设备演示迁移](app/persistence/migrations/004-device-demo.sql) | 演示环境设备上线，收尾遗留的处理中命令 |
| [场景与环境迁移](app/persistence/migrations/005-scenes-environment.sql) | 初始化回家、离家、睡眠预设，增加环境样本季节字段和演示用户 |
| [自定义场景迁移](app/persistence/migrations/006-custom-scenes.sql) | 允许创建 `custom` 场景，预设类型保留唯一约束 |
| [前端仓库](https://github.com/ZheYi101/smart-home-frontend) 的 `docs/README.md` | 前端页面、交互设计、UI 风格与联调记录 |

## 开发协作

采用轻量敏捷协作。先确定需求与核心框架，组员在共同设计上分工做精修和提高功能，合并前交叉评审，每周进行完整联调。详见[团队协作方式](docs/reference/team-workflow.md)和[后端开发约定](AGENTS.md)。

[前端仓库](https://github.com/ZheYi101/smart-home-frontend)
