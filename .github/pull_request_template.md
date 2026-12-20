## 变更内容

<!-- 一句话说清这个 PR 改了什么 -->

## 动机

<!-- 为什么改；关联 issue/ADR 编号 -->

## 测试证据

- [ ] 新增/修改测试通过（`uv run pytest` 输出粘贴于此）
- [ ] 真实样本验证（哪个样本、什么结果）
- [ ] SAFETY 红线：涉及删除/写回/凭证的改动附回滚测试证据

## 影响面

<!-- 涉及模块 / 是否破坏兼容 / 是否需要数据迁移 -->

## 许可证合规

<!-- 新增依赖的许可证，对照 docs/reference-projects.md 合规表 -->

## Checklist

- [ ] commit 符合 Conventional Commits（docs/git-workflow.md §2）
- [ ] 文档已同步（docs/ 或模块 README）
- [ ] CHANGELOG 条目已写（用户可感知的变更）
- [ ] CI 全绿（lint + test + safety-scan + build）
- [ ] 无游戏本体/资源文件提交（版权边界）