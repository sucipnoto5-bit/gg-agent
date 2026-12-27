# 内置密码字典

结构：`builtin.json`，`{"站点模式": ["密码", ...]}`。站点模式 `*` 表示通用池
（不按文件名匹配、永远排后试）。用户自建密码走加密库（Windows DPAPI /
Linux Secret Service），不进这个目录。

接线已经通了：侧车启动时读这个文件，解压时和用户库一起按文件名匹配试密码。
`builtin.json` 的通用池首批内容经 Sato 拍板落地（2026-12-22），来源是社区共享站点的公开共享密码（绅士星河、btnull.top、xhacg.top、xingheacg.com、唯ai雪莉酒、酒精Game、0daydown，均为站点名/站方公开口令，非用户私密密码）；文件不在就是空字典，文件坏了（JSON 不合法、把列表写成字符串之类）
会按空字典跑并在 `/api/status` 和 GUI 密码库里报错，不会让解压陪葬。

想先自己用一份：照上面的结构写个文件，启动侧车时设
`GG_AGENT_BUILTIN_PWD_DICT=<路径>` 指过去，不用往仓库里放。

找文件的顺序：环境变量 → 源码仓库的 `assets/pwd_dict/` → 打包产物的
`_internal/assets/pwd_dict/`（安装包里 `release.yml` 用 `--add-data` 放的）→
包内 `gg_agent/assets/pwd_dict/`，取第一个存在的。wheel 不含仓库 `assets/`。
本机没有凭证后端时（macOS、没装 `secret-tool` 的 Linux）用户库读不了，这份
内置字典照样试。

## 本地字典文件（字典攻击）

往这个目录（或工作区根的 `pwd_dict/`）放 `*.txt`（UTF-8；GBK 等非 UTF-8 行整行跳过，请先转码），
一行一条密码，`#` 开头按注释跳过、带首尾空格的密码进不了字典，上限 2 万条。
解压时密码本 → 本地字典 → 社区密码库 → 共享库 懒顺序依次尝试（上一级命中就不碰下一级），
命中来源如实回报
（vault / builtin / dict / community / shared-db）。热门资源的共享密码字典（如 GitHub 上的
ArchivePass「网络流行资源压缩包密码」）下载后改名为 `archivepass.txt` 放进来
即可生效；仓库不随包分发任何大字典，版权与来源自己把关。

## 社区密码库（默认关）

匿名的小服务，存「压缩包指纹 → 密码」，靠用户解压成功后分享攒起来。服务端在
`services/pwd-library`，来龙去脉见 `docs/adr/0004-community-pwd-library.md`。

- **默认不联网。** 界面上打开「社区密码库」后才会用：找不到密码时去查，解压成功后
  把资源站公开的口令分享出去。用户手输的密码要另开一个开关才分享。
- **只发三样**：指纹哈希的前 4 位（查的时候）、指纹哈希和密码（分享的时候）。不发
   文件名、路径、游戏名。指纹哈希是 `sha256(整个压缩包的 MD5)`。
- **端点从哪来**：环境变量 `GG_AGENT_PWD_LIBRARY_URL`，其次本目录的 `community.json`。仓库里
  带的那份指向官方服务 `https://gg-agent-pwd-library.gga-pwd.workers.dev`（源码和部署步骤在
  `services/pwd-library`）；要换成自建的，改环境变量或这个文件：

  ```json
  { "endpoint": "https://<服务端地址>" }
  ```

  只认 https（本机回环的 http 只给自建和测试用），配得不合法当没配；两个都没有就不联网。
  官方端点在 `workers.dev` 上，大陆网络直连不通，挂着代理才用得了。
- ⚠️ 隐私知情：发指纹仍然等于告诉服务端「我持有这个文件」。服务端按前 4 位分桶、
  不记 IP，但它终究知道是哪个地址来问的。

## 共享密码库指纹查询（可选）

`endpoints.json`（本目录下）形如 `["https://example.com/query?md5={md5}"]`，
模板必须含 `{md5}` 且占位符不能在主机名里，只接受 https（本机 http 供自建/测试；私网/链路本地字面 IP 与带账号密码的 URL 一律拒，防配置被诱导时打内网）。只配你信任的端点：域名解析层面的内网指向挡不住。本地密码本与字典
都试不中时才本地算 MD5、只发指纹，响应支持 `{"password": "…"}` JSON 或纯文本。
端点按序查询、失败静默跳过；文件本体与文件名永不上传。不建这个文件就完全
不发网络请求、也不算指纹。

⚠️ 隐私知情：指纹是整个压缩包文件内容的 MD5。端点能凭它反查这是哪个已知
资源，也就知道这个 IP 此刻持有该文件——配端点等于同意把这件事告诉端点方。

打包注意：wheel 不含仓库 `assets/`。安装包（PyInstaller onedir）里这个目录由
`release.yml` 的 `--add-data` 放在 `_internal/assets/pwd_dict/`，`default_builtin_path()`
会找到那里。
