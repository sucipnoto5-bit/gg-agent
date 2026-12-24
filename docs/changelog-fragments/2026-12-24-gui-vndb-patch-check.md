### Added
- 游戏详情抽屉新增「匹配 VNDB」（issue #38）：按资料标题查 VNDB 条目与
  发行版列表。matched / ambiguous / not_found / degraded / rate_limited
  五种状态各有下一步说明；多候选不自动绑定，可跳转 VNDB 页面人工核对；
  发行版形态标「本地推断」，机翻语言、有/无补丁、官方/非官方如实显示，
  缓存与过期缓存注明来源，并保留 VNDB 数据署名。
- 详情抽屉新增「补丁兼容检查」（issue #38）：填本体版本/发行版与补丁
  名称/版本/说明文案，后端按文案推断补丁类型与适用发行版（未知不冒充
  人工，AI 相关明标），再对照本体给兼容结论——不兼容时逐条给原因，
  能装但没确认的项单独提醒。只读检查，不改任何文件。
- 新增 `vndbMatch` / `patchCheck` 客户端方法与 `PatchCompatibility` 等
  类型契约；VNDB 语言与平台码转人话显示。

### Fixed
- 内置 MCP 列表加载不再在 effect 里同步 setState（消除 lint 警告）。
