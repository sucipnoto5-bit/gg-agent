### Added
- aria2 RPC 接入（#63）：装了 aria2c 直链走多连接（默认 8、上限 16），
  没装自动回退标准库 Range 续传；磁力/BT 的 `download_torrent` 是库函数，
  侧车端点未接线，下完不播种。aria2 真下载 Linux 验过，BT 真下载与
  Windows 真机待 #40。
- 密码破解优化（#65）：本地字典文件（`*.txt`，上限 2 万条）字典攻击 +
  可选共享密码库指纹查询（只发文件 MD5，`endpoints.json` 不配置即零
  网络请求）；内置字典首批社区通用密码落地，来源逐项标注在
  `assets/pwd_dict/README.md`。
