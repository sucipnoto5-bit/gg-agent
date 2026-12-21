# 内置密码字典

结构：`builtin.json`，`{"站点模式": ["密码", ...]}`。具体资源站密码是否进公开仓库
等 Sato 拍板（见进度 issue 人工清单），所以现在不放内容。用户自建密码走加密库
（Windows DPAPI / Linux Secret Service），不进这个目录。

接线已经通了：侧车启动时读这个文件，解压时和用户库一起按文件名匹配试密码。
文件不在就是空字典（当前常态），文件坏了（JSON 不合法、把列表写成字符串之类）
会按空字典跑并在 `/api/status` 和 GUI 密码库里报错，不会让解压陪葬。

想先自己用一份：照上面的结构写个文件，启动侧车时设
`GG_AGENT_BUILTIN_PWD_DICT=<路径>` 指过去，不用往仓库里放。

⚠️ 打包注意：wheel 不含仓库 `assets/`。将来真要随安装包带字典，得把文件放进
包内 `gg_agent/assets/pwd_dict/`（`default_builtin_path()` 会找那里），或由
启动方设环境变量。
