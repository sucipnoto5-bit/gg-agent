### Added
- 存储与清理页新增「隔离区」卡片（`GET /api/quarantine`）：列出原位置、大小、进入原因、
  保留期与冲突提示；恢复走计划→确认→执行（`quarantineRestore*`），过期清理走
  计划→确认→执行（`quarantinePurge*`），确认框明确写「永久删除、不进回收站」并需勾选核对。
- 确认弹窗新增「恢复」「永久删除」两种确认文案（`kind="restore" | "purge"`）。

### Changed
- 确认弹窗范围摘要支持自定义说明文字（`detail`）。
