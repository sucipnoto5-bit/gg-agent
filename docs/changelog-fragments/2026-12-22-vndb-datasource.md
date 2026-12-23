### Added
- VNDB 数据源后端（issue #38 第 1、2 项）：补丁类型标注层
  （`m3_translator/patch_types.py`：人工/AI 润色/纯机翻/未知 + 适用发行版
  + 来源/置信度/证据，未知不冒充人工、AI 补丁明标，文案可抽标注）；
  路线 A 排序改类型优先、发行版错配沉底，兼容检查从只比版本号升级到
  版本+发行版双查、错发行版拦下并人话说明。Kana API 客户端
  （`m3_translator/vndb.py`：180/300s 限流自律、429 冷却、内存+磁盘缓存
  7 天、过期缓存 stale 降级、标题匹配置信度与 ambiguous 不自动绑定、
  release 发行版形态推断标注）；侧车端点 `POST /api/vndb/match` 与
  `POST /api/translate/patch-check`（查不到/限流回 200+status 降级）。
  旧 `agent.tools.search_vndb` 薄客户端改走新客户端。数据源合作
  （第 3 项）仍等 Sato 拍板，不做未许可抓取；官方购买入口字段未核实未接。
