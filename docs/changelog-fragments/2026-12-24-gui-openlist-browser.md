### Added
- 获取游戏页新增「OpenList 文件」（issue #37）：经 OpenList 中转的网盘
  文件可以直接浏览——面包屑 + 目录导航（进子目录/上一级/点面包屑），
  文件列表带大小，点下载提交后台任务，进度在本卡片任务列表，完成后
  落在工作区 downloads；取消保留 .part，重试可续传。渠道没配置时诚实
  说明要设 GG_AGENT_OPENLIST_URL/TOKEN，不影响贴链接下载。
- 新增 `openlistList` / `openlistDownload` 客户端方法与 `OpenListEntry`
  等类型契约；`capabilities.openlist.configured` 决定卡片形态。

### Fixed
- 直链下载 URL 含非 ASCII（真实中转可能返回未编码的中文文件名）时
  百分号编码后再请求：`direct_download` 与 `health_check` 都走这层，
  此前直接抛 UnicodeEncodeError 任务失败（OpenList 联调实录）。
