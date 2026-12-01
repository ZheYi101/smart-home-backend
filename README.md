# Smart Home Backend

智能家居课程设计的后端项目。FastAPI 提供户型、设备与场景接口，SQLite 保存业务数据，自研软件模拟器执行设备指令。设备确认状态经 WebSocket 推送给 Vue 3 前端。

## 当前阶段

已建立 FastAPI 应用装配、系统状态用例和 SQLite 初始化。当前可通过 `GET /api/health` 检查服务以及数据库是否就绪。户型写入、账号、控制和场景接口按后续模块接入。

## 本机启动

使用 Python 3.12+ 与 uv。在本仓库运行

```sh
uv run --locked uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000
```

也可执行 `sh start.sh`。服务启动时初始化 `data/smart-home.sqlite3`，后续启动检查迁移版本。可通过 `SMART_HOME_DB_PATH` 指定数据库文件。健康检查为 `http://127.0.0.1:8000/api/health`，接口文档位于 `/api/docs`。

前端仓库的 Vite 开发代理默认访问该地址，并转发 `/api` 与 `/ws`。

| 文档 | 内容 |
| --- | --- |
| [需求规格说明书](docs/requirements.md) | 单家庭场景、F1～F5、2D 和 3D、用例图、领域类图、智能灯状态机与验收目标 |
| [后端框架设计](docs/backend-architecture.md) | 五层架构、接口、状态事件、保存与错误恢复 |
| [数据库设计](docs/database-design.md) | ER 图、数据约束、布局版本、设备绑定、命令幂等、历史与场景运行 |
| [SQLite 初始迁移](docs/schema.sql) | 运行时初始化空数据库，记录迁移版本 |
| [前端框架与页面设计](https://github.com/ZheYi101/smart-home-frontend/blob/main/docs/frontend-architecture.md) | Vue 3 页面、SVG 编辑、Babylon.js 预览和状态管理 |

## 开发协作

采用轻量敏捷协作。先确定需求与核心框架，组员在共同设计上分工做精修和提高功能，合并前交叉评审，每周进行完整联调。详见[团队协作方式](docs/team-workflow.md)和[后端开发约定](AGENTS.md)。

[前端仓库](https://github.com/ZheYi101/smart-home-frontend)
