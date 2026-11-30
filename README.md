# Smart Home Backend

智能家居课程设计的后端项目。FastAPI 提供户型、设备与场景接口，SQLite 保存业务数据，自研软件模拟器执行设备指令。设备确认状态经 WebSocket 推送给 Vue 3 前端。

## 当前阶段

当前交付第 11 周的需求分析和框架设计。SQLite DDL 是用于评审的数据模型草案，REST 接口与运行服务安排在后续迭代。

| 文档 | 内容 |
| --- | --- |
| [需求规格说明书](docs/requirements.md) | 单家庭场景、F1～F5、2D 和 3D、用例图、领域类图、智能灯状态机与验收目标 |
| [后端框架设计](docs/backend-architecture.md) | 五层架构、接口、状态事件、保存与错误恢复 |
| [数据库设计](docs/database-design.md) | ER 图、数据约束、布局版本、设备绑定、命令幂等、历史与场景运行 |
| [SQLite 建表草案](docs/schema.sql) | 可在空数据库中执行的设计 DDL |
| [前端框架与页面设计](https://github.com/ZheYi101/smart-home-frontend/blob/main/docs/frontend-architecture.md) | Vue 3 页面、SVG 编辑、Babylon.js 预览和状态管理 |

## 开发协作

采用轻量敏捷协作。先确定需求与核心框架，组员在共同设计上分工做精修和提高功能，合并前交叉评审，每周进行完整联调。详见[团队协作方式](docs/team-workflow.md)和[后端开发约定](AGENTS.md)。

[前端仓库](https://github.com/ZheYi101/smart-home-frontend)
