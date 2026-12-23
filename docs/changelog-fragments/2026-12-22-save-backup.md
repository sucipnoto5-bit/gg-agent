### Added
- 存档备份/导出/恢复（issue #35 存档段）：`save_path` 单值升级为多位置
  （迁移 007 `save_locations`，旧值回填、兼容字段保留）；扫描登记目录内
  全部存档目录，目录外探测 VirtualStore 影子、Ren'Py 双写
  （game/saves + AppData\RenPy）、Documents（含 OneDrive 候选根）/
  AppData/LocalLow 同名目录，命中全列不擅自选一，探不到可手选登记。
  备份打 zip 到 `backups/<游戏>/`，manifest 带游戏版本/时间/每位置
  来源/逐文件 SHA256；恢复走计划→确认→执行（一次性 token 绑定计划
  哈希），验包在动目标之前、恢复前打 pre-restore 快照、旧目录整棵进
  隔离区、写后复验；哈希不符/包内穿越/未登记目标一律拒绝，导入包须
  显式 remap。VirtualStore 与 OneDrive 重定向真路径待 Windows 真机。
