# 后端 AI 文档索引

`docs/` 存放 AI 生成或维护的项目文档，供后续 AI 和组员查阅。从这里进入对应主题，再按需查看源代码和记录。

## 长期维护 `reference/`

每个主题维护一份当前文档。需求、设计或协作口径变化时，直接更新对应文件。涉及尚未实现的行为时，在相关章节标注当前状态。

- [共享需求与验收](reference/requirements.md)
- [后端架构与接口](reference/backend-architecture.md)
- [数据库设计](reference/database-design.md)
- [团队分工与协作](reference/team-workflow.md)

## 持续记录 `records/`

按日期记录实际发生的变更、决策原因、验证结果和待办，最近的条目放在最上面。有源码、验证证据或 PR 时附链接。影响长期规则的决策同时更新对应的 `reference/` 文档，并从记录链接过去。

- [第三轮九条优化：规划提速、多块划区、吸力档位、清扫记录](records/2027-01-02-robot-round3.md)
- [访问顺序、扫完自动回座、收尾清轨迹、机器人动作进场景](records/2027-01-02-robot-return-and-order.md)
- [E2 机器人打磨与按房间 / 划区清扫实测](records/2027-01-01-robot-polish.md)
- [机器人运行时状态的时间字段](records/2027-01-02-robot-timing-fields.md)
- [F1～F5 复测与 E1 房间环境联动](records/2026-12-30-room-automation.md)
- [E2 覆盖清扫与 E1 复查](records/2026-12-30-robot-cleaning.md)
- [独立账号、拍照画房和楼层归档验收](records/2026-12-15-accounts-and-photo.md)
- [开发与联调记录](records/development-log.md)

启动方式见[项目 README](../README.md)，开发约定见 [AGENTS.md](../AGENTS.md)，运行时 SQL 迁移位于 [app/persistence/migrations/](../app/persistence/migrations/)。
