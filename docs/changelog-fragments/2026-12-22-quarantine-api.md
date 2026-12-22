### Added
- 隔离区后端接口（issue #59 后端切片）：`GET /api/quarantine` 列条目
  （原路径/原因/时间/大小/所在区/是否过期/能否恢复，枚举口径同存储
  统计：根目录与各区 `.quarantine`）；恢复走计划→确认→执行
  （`restore/plan|confirm` + `POST /api/quarantine/restore`），原处已有
  文件拒绝覆盖、`SafetyError` 原样返回；过期清理
  （`purge/plan|confirm` + `POST /api/quarantine/purge`）是文件真删的
  唯一入口，只清超过 30 天保留期的条目（不整块清空，待 Sato 拍板），
  二次确认（`acknowledge_permanent`）+一次性过期 token+`op_log`，
  路径严格限定在隔离区内、防穿越与符号链接逃逸，真删本体只在
  `core.safety.purge_quarantine_entries`，safety_scan 只放行该文件。
  存储页隔离区卡片待前端切片。
