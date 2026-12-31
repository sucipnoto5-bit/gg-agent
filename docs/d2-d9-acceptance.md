# D2–D9 里程碑验收（Muse）

已验证（Linux + 合成 fixture + mock 协议 + 本地 HTTP）：安全护栏、嵌套解压闭环、
密码流程、pan-engine 协议、三路降级、全链路流水线、MCP 端到端。
VNDB/Bangumi 公开 API 真测通。

未验证，不假装：Windows 真机全部（Tauri spawn、DPAPI、回收站、7-Zip/unrar 真路径、
真加密包）、网盘真账号、真实汉化包、商业 MCP 客户端、Luna/Translumo/GARbro 真机。
xp3 只有降级报告。直链已接 aria2：装了 aria2c 走 RPC 多连接，aria2c 不在 PATH 时自动回退标准库单连接续传（#63）；磁力/种子已接线（#185）：下完不播种（seed-ratio=0/seed-time=0），元数据+内容两阶段合并为一个任务，aria2c 不在 PATH 时入口如实 501（BT 无标准库回退）。GUI 不止侧车骨架：前端工作台已接真实 API（#66/#80）；Tauri 真机窗口与转区启动真机效果仍待 #40。
