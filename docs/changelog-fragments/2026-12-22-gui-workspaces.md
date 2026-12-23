### Added
- 顶栏工作区名可打开「切换工作区」面板：显示当前工作区、最近打开列表与路径输入，
  走 `GET /api/workspaces` / `POST /api/workspaces/open`；有任务在跑时后端 409 只提示不打断；
  切换成功后整页重载，其他窗口通过 `workspace` SSE 事件重载。
