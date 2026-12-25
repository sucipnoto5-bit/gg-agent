### Added
- 存储与清理支持统一卸载游戏本体、游戏内存档和外部关联目录：规则扫描覆盖
  Windows 常见用户目录（Documents/My Games、Saved Games、AppData Roaming/Local、
  LocalLow、ProgramData）、隐藏目录、其他盘同名目录和已登记存档位置，界面逐个列出
  文件数与体积，勾选后走「计划 → 二次确认 → 隔离区」。
- `POST /api/uninstall/scan`、`POST /api/uninstall/ai-plan` 与新 MCP 只读工具
  `uninstall_scan` / `uninstall_inspect`：AI 分析使用临时只读 ACP 会话与只读 MCP，
  返回的候选仍需后端校验和用户确认，不能直接删除。
- 卸载移入的外部关联目录在隔离区 `.meta` 标 `scope=external`，可在受控校验下恢复
  回原路径；普通隔离条目仍只允许恢复工作区四区。

### Changed
- 左侧导航移除独立「存档」页（原偏好里的该项自动清理），游戏详情不再单列
  「存档位置」，存档与外部数据统一放到卸载核对里管理。
- 卸载确认弹窗明确区分游戏目录、外部关联目录和游戏内存档；未勾选「并存档一并
  移入隔离区」时阻断继续，AI 分析结果也需逐项确认。
- 反复点击「重新扫描 / 补充目录」不再重置已勾选范围，手动路径校验失败会列出原因
  且不再卡住后续计划。

### Fixed
- `uninstall_scan` 返回的 `selected[].absolute_path` 不再被相对路径结果覆盖。
- 外部目录/恢复校验拒绝盘根、公共根、系统目录、工作区及祖先、符号链接/junction；
  卸载执行失败时尽量回滚已移动项，回滚异常不再中断剩余回滚。
