# 网盘图标素材库（统一 SVG）

15 家网盘 + Telegram 登录图标，全部统一规格，避免各站 favicon
大小、形状、背景、留白不一致：

- 画布统一 `viewBox="0 0 64 64"`，圆角统一 `rx=14` 裁切；
- 光学尺寸统一：字形/圆形标志占 40–48px 居中，全幅应用图标铺满画布；
- 无自带背景的字形统一放在白色圆角底上；
- 随包入库、离线显示，不运行时取图、不退首字。

## 来源与许可

矢量源优先。Simple Icons 与 SVG Logos 均为 CC0-1.0
（图标集本身的许可；品牌商标仍归各权利方所有，仅作登录入口
的品牌识别用途）：

| 文件 | 服务 | 来源 |
|---|---|---|
| dropbox.svg | Dropbox | Simple Icons `dropbox`（CC0），品牌色 #0061ff |
| gdrive.svg | Google Drive | SVG Logos `google-drive-2020`（CC0，绿/黄/蓝三色三角；Simple Icons 单色版颜色不对，不用） |
| mega.svg | Mega | Simple Icons `mega`（CC0），品牌色 #d9272e |
| telegram.svg | Telegram | Simple Icons `telegram`（CC0），品牌色 #26a5e4 |
| onedrive.svg | OneDrive | SVG Logos `microsoft-onedrive`（CC0，彩色云形） |

其余 10 家在统一矢量源中没有收录（或只有错版：Simple Icons `baidu` 是百度搜索熊掌、不是百度网盘标志，不用），用各服务官方站点图标
（2026-12-23 取自官方域名）按上面的统一规格规范化嵌入 SVG：
裁掉原图多余留白、缩放到统一光学尺寸、统一圆角裁切。
商标归各权利方所有，仅作登录入口的品牌识别用途。

| 文件 | 服务 | 官方来源 |
|---|---|---|
| quark.svg | 夸克网盘 | pan.quark.cn/favicon.ico |
| pan123.svg | 123云盘 | 123pan.com 官方站图标 |
| aliyun.svg | 阿里云盘 | alipan.com 官方站图标 |
| baidu.svg | 百度网盘 | 百度官方 CDN 网盘 logo（staticsns.cdn.bcebos.com，蓝/粉三环云形），裁字形规范化 |
| uc.svg | UC网盘 | UC 官方图标（images.uc.cn，橙底白松鼠；drive.uc.cn 的黑色 favicon 不用） |
| tianyi.svg | 天翼云盘 | cloud.189.cn 官方站图标 |
| yidong.svg | 移动云盘 | yun.139.com 官方站图标 |
| 115.svg | 115网盘 | 115.com/favicon.ico |
| pikpak.svg | PikPak | mypikpak.com/favicon.ico |
| xunlei.svg | 迅雷云盘 | pan.xunlei.com/icon.png（官方站图标，蓝底白鸟） |

上游版本：Simple Icons 16.41.0、SVG Logos（@iconify-json/logos），
2026-12-24 取用。哪家以后被统一矢量源收录，优先换成纯矢量。
