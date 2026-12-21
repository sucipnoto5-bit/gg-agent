### Added
- 启动前体检（`m5_library.prelaunch` + `POST /api/library/prelaunch` + 游戏库页按钮）：
  中文/特殊符号/260 上限/保留名、存放位置风险、写权限与只读文件、主程序挑选
  （过滤 unins000/Config）、引擎文件完整性（改名的 Unity exe、缺 RGSS DLL）、
  存档定位、磁盘空间、下载残片，每项给严重度和人话建议，全程只读。
- PE 静态解析（`m5_library.pe_inspect`，纯标准库）：位数/架构、导入表与延迟导入、
  .NET、清单里的管理员需求。运行库需求（VC++/DirectX/RTP 带位数）和「DLL 被杀软
  掏走」都从导入表推，系统实际装没装查不了就明说，进真机清单。
- 转区提示按位数分流：32 位 Locale Emulator，64 位 Locale Remulator/Ntleas。
