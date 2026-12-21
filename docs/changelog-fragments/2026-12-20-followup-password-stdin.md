### 安全
- 7z/unrar 密码不再进命令行：不传 `-p`，经 stdin 应答工具提示（Linux 真加密包已验，Windows 待真机）
- 侧车 token 比较改 `secrets.compare_digest`
- Linux-only 的 secret-tool 测试在 Windows 上明确 skip，不再挂 CI
