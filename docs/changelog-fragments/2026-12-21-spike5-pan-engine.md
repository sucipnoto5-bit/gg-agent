## spike-5 pan-engine 真机实测通过（夸克主链路）

- 真机环境：Windows 11，pan-engine v2.9.2（锁版本，源码编译）
- 链路：detect 吃整段文案 → openShare（目录树）→ addShareTasks → 下载 → 引擎侧 CRC64 verified + 7z 本地校验 `Everything is Ok`
- 断点续传/持久化：引擎进程重启后队列任务保留，可 resume；重复提交被 `duplicate` 去重拒收
- 凭证：夸克扫码登录（startQR/pollQR），凭证存引擎数据目录，stderr 全程 0 字节无泄漏
- 适配层：`m1_downloader/pan_engine.py` 的 PanEngineClient 对真引擎协议兼容（detect/tasks/事件流）
- 待补：百度扫码链路（Owner 后置，Day 7 前补测）；验证码错误形态（pendingCaptchas）实测
