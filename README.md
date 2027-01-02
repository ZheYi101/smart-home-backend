# Smart Home Backend

智能家居课程设计的后端项目。FastAPI 提供户型、设备与场景接口，SQLite 保存业务数据，自研软件模拟器执行设备指令。设备确认状态经 WebSocket 推送给 Vue 3 前端。

## 当前阶段

已接入 SQLite 和布局 JSON 接口。`homes.layout_json` 是楼层边界、楼层几何、房间轮廓、墙体、门洞、窗户和物品位置的唯一持久化来源；房间、物品、门窗的名称和模板等身份信息保存在关系表，`items.element_kind` 区分普通物品、门洞和窗户。物品支持地面、墙面、吊顶三种安装方式，家具和门窗模板由 `item_types` 管理，含默认尺寸、安装方式、程序化渲染键和示意图。可控元素保存时自动绑定设备；配置 `device_type_id` 的智能门和电动窗同样走设备命令与确认状态流程。设备支持命令下发、确认状态、状态历史和 `/ws/state` 实时推送，内置模拟器可切换在线/离线并注入失败或延迟。场景模块提供回家、离家、睡眠预设、逐步运行记录和环境读数注入，自定义场景可加入扫地机器人指令（开始 / 暂停 / 继续 / 停止 / 回充，开始可选房间）；动态温控按季节、室内外温度和湿度计算目标温度，并以 1°C 滞回控制空调，支持手动接管与离家结束会话。业务接口和实时连接按账号隔离。首页与场景页共用房间规则。可开启自动补光、除湿和无人关闭，查看每次决策，逐台手动接管或恢复。扫地机器人按 25 cm 栅格地图与最近段排序的牛耕式 + A* 规划覆盖路径，支持按房间、一次多块的划区、三档吸力（影响速度与耗电）、扫完自动回座充电、低电回充后的断点续扫与每次任务的清扫记录，充电座随家具挪动，`robot.state` 以增量方式实时上报位置、朝向、电量、吸力档位、面积、已运行时长、预计剩余时间、沿路径转折的轨迹与不可达反馈，家具移动后只补扫剩余格子。参见[联动验收与计时](docs/records/2026-12-30-room-automation.md)、[覆盖清扫验收](docs/records/2026-12-30-robot-cleaning.md)与[机器人打磨实测](docs/records/2027-01-01-robot-polish.md)。

## 本机启动

使用 Python 3.12+ 与 uv。在本仓库运行

```sh
uv run --locked uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000
```

也可执行 `sh start.sh`。服务启动时初始化或迁移 `data/smart-home.sqlite3`。可通过 `SMART_HOME_DB_PATH` 指定另一个数据库文件。健康检查为 `http://127.0.0.1:8000/api/health`，接口文档位于 `/api/docs`。

**运行环境先按版本备份。** 停止旧后端后再启动本分支。应用自动备份并校验有版本的旧库。007 升到 012 会保留原布局、设备与历史，撤销旧会话。001～006 仍会经过原有 007 破坏性重建，备份不会自动导回。需要旧版数据时用原版后端打开备份副本。详见[数据库设计](docs/reference/database-design.md#原有数据如何交接)。

与[前端](https://github.com/ZheYi101/smart-home-frontend)的 `feature/room-adaptation` 分支联调，合并后使用对应版本的 main。开发时保持两个服务仅监听本机回环地址。代理转发原始 Host 和 Origin，HTTP 与 WebSocket 使用同源地址。

### 登录与新建户型

1. 在服务所在电脑上访问前端，首次创建账号。用户名 2～40 个字符，密码至少 10 个字符，无预设口令。也可在同源 `/api/docs` 调用 `POST /api/auth/setup`。旧版管理员保留原住宅。只有历史演示身份的旧库由首位本机初始化的用户接手。
2. 后续从登录页「注册新账号」，或从头像「退出并注册新账号」。新账号使用 `POST /api/auth/register`，原账号使用 `POST /api/auth/login`，均传 `username` 和 `password`。成功后自动登录，会话有效期 12 小时。旧成员账号保留凭据并改用独立工作区。每个账号最多拥有一套住宅，不再提供共享成员入口。
3. 注册后先选「空白绘制」再点「从空白开始画」。也可显式选首层参考草稿，保存后才有可控设备。首次读取未配置预设时，回家优先玄关灯、客厅灯和客厅空调，睡眠优先卧室灯。[已保存的场景](docs/reference/backend-architecture.md#首次生成场景动作)不会因新增设备自动改绑。
4. 在本仓库执行 `uv run --locked python -m unittest discover -s tests`。测试使用临时数据库和测试服务，无需外部密钥。[本轮验收记录](docs/records/2026-12-15-accounts-and-photo.md)

### 楼层与保存

单层保存使用本层版本和读取时的整屋版本。其他层先保存不会阻塞本层。整屋设置按楼层 ID 核对版本与归属，重排后重算标高。删除已有楼层前先请求 `POST /api/home/archive-preview`，核对受影响的房间、设备、场景及温控，再提交整屋保存。历史保留，至少留一个已保存层。详见[并发与归档规则](docs/reference/database-design.md#删除已保存楼层)。

在 `/api/docs` 可用 `POST /api/home` 创建空白户型。请求体 `{"widthCm": 800, "depthCm": 600, "floorCount": 2, "totalHeightCm": 560}` 会生成一栋两层房屋。随后用 `PUT /api/floors/{floorId}/layout` 提交 `rooms`、`walls`、`doorways`、`windows`、`items` 五类数组；房间携带 `ceilingHeightCm` 和 `vertices`，墙体使用 `start`/`end`，物品和门窗携带稳定 ID、模板、安装方式和几何。请求中的 `revision` 和 `homeRevision` 取自读取接口返回值。模板目录使用 `/api/item-types`。

前端仓库的 Vite 开发代理默认访问该地址，并转发 `/api` 与 `/ws`。

## 识图服务

浏览器端「按墙线识别」、纸张校正和铺底图不需要后端模型。选项和密钥从前端头像 →「AI 识图设置」或「拍照画房」窗口配置。识图用例只生成候选，手绘与保存流程不依赖模型。

### 本地识别照片

在运行后端的电脑上点击「下载本地模型」。第一次需要访问 Hugging Face，后续使用 CPU 推理，无需外部密钥。其他客户端也能使用已准备好的模型，图片只交给本应用后端。识别支持部分常见家具，会建议房间类型和相对位置。照片不能提供准确尺寸。

离线使用可先从 [Xenova/yolos-tiny](https://huggingface.co/Xenova/yolos-tiny) 取得 [onnx/model.onnx](https://huggingface.co/Xenova/yolos-tiny/blob/main/onnx/model.onnx)，放到数据库所在目录的 `vision-models/yolos-tiny-0dbdd37573.onnx`。校验值如下，模型文件不提交到 Git。

```text
SHA-256  0dbdd37573fb6b6ed836aa980ab729c81b659deec900799f37b6a09a57762e88
bytes    26227993
```

感谢 [YOLOS-Tiny 的 ONNX 转换项目](https://huggingface.co/Xenova/yolos-tiny)（Apache-2.0）。推理过程参考[预处理配置](https://huggingface.co/Xenova/yolos-tiny/blob/main/preprocessor_config.json)和[标签映射](https://huggingface.co/Xenova/yolos-tiny/blob/main/config.json)。

### 外部视觉 API

内置[阿里云百炼北京地域](https://help.aliyun.com/zh/model-studio/vision)和 [OpenAI Chat Completions](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create)。选支持图像输入的模型。百炼需要填写业务空间 ID。若使用其他兼容服务，在启动后端前设置 `SMART_HOME_VISION_BASE_URLS`，用逗号分隔受信的 API 根地址，例如 `http://127.0.0.1:1234/v1`。外部地址只接受 HTTPS，回环地址可以使用 HTTP。服务端自动附加 `/chat/completions`，不要在地址内包含凭据或查询参数。重启后即可在前端选择，填写模型和密钥。

仅用户点击「发送图片并识别」时转交当前图片，第三方服务可能计费。API Key 来自当前浏览器页面，后端仅在本次请求中使用。切勿在请求日志中记录密钥或图片，使用远程后端时应同源部署并启用 HTTPS。详见[请求与返回约束](docs/reference/backend-architecture.md#拍照画房)。

## 项目文档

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
| [账号归属 008](app/persistence/migrations/008-account-ownership.sql) | 保留原有业务编号与历史，按账号隔离所有业务数据 |
| [识图模板 009](app/persistence/migrations/009-photo-templates.sql) | 为已有模板库补足六种普通物品 |
| [楼层归档 010](app/persistence/migrations/010-floor-archive.sql) | 保存归档几何和解除的场景引用 |
| [房间联动 012](app/persistence/migrations/012-room-automation.sql) | 按房间保存策略，保留样本决策和接管记录，沿用原有 18 张表 |
| [覆盖清扫 013](app/persistence/migrations/013-robot-cleaning.sql) | 新增机器人运行时状态与轨迹，补齐扫地机器人类型与模板 |
| [前端仓库](https://github.com/ZheYi101/smart-home-frontend) 的 `docs/README.md` | 前端页面、交互设计、UI 风格与联调记录 |

## 开发协作

采用轻量敏捷协作。先确定需求与核心框架，组员在共同设计上分工做精修和提高功能，合并前交叉评审，每周进行完整联调。详见[团队协作方式](docs/reference/team-workflow.md)和[后端开发约定](AGENTS.md)。

[前端仓库](https://github.com/ZheYi101/smart-home-frontend)
