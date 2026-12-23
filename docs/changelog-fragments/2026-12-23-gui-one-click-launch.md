### Added
- 游戏详情抽屉新增「启动游戏」（issue #35 二期）：先拼启动计划给用户核对——
  模式与原因、区域/时区、降级链每环（LE/LR/Ntleas/direct）的可尝试或跳过原因、
  管理员与体检硬伤提示——确认后才调 `/api/library/launch` 真启动；失败逐环
  说人话并带后端分类建议，可重新生成计划。转区链全不可用时给出需配置说明
  与系统区域提示（只提示、绝不自动改）。
- 新增 `launchPlan` / `launch` / `launchProfileGet` / `launchProfileSave` /
  `launchFeedback` 客户端方法与 `LaunchPlan` 等类型契约。

### Changed
- 详情抽屉底部说明从「启动游戏与打开目录尚未接入」改为「打开游戏目录尚未接入」。
