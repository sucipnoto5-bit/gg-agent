### 桌面端：真正支持 Wallpaper Engine 网页类壁纸（type=web）整站导入与沙箱运行

- 以前 Wallpaper Engine 目录只支持 `video`/`image` 主文件直读，`web` 类（HTML/JS/Canvas 网页壁纸，例如「完美壁纸」）只退化成一张 `preview` 静态图。现在 `project.json` 的 `type=web` 会整站导入：过滤隐藏目录（`.idea` 等）、可执行/无关扩展名与 0 字节文件后，把 `index.html`、脚本、样式、`project.json`、图片/音视频按白名单流式上传到工作区 `.wallpapers/sites/<id>/`。
- 导入过程沿用画廊占位格：先显示「正在生成预览图…」「正在创建网页壁纸…」，再按 3 路并发上传并用 XHR `upload.onprogress` 汇总真实字节进度（0–99%），完成才替换为正式缩略图并选中；失败自动 `abort` 把半截目录移入隔离区，并弹出原来的居中报错弹框写明原因。
- 渲染：独立源（侧车 8765 直连，不走 1420 同源代理）的 `sandbox="allow-scripts allow-same-origin"` iframe 加载站点入口，相对路径自动携带能力路径里的随机 `site_key`；侧车只对能力路径放行只读 GET/HEAD，并校验 `site_key` 与路径都在该壁纸站点目录内；响应带 CSP（`connect-src 'self'`、`frame-src 'none'`、`object-src 'none'`）、`nosniff`，音视频支持 Range。
- 模拟 Wallpaper Engine 宿主：服务端在 HTML 响应里注入属性桥，按 `project.json` 的 `general.properties` 默认值在页面脚本全部加载后调用 `wallpaperPropertyListener.applyUserProperties`（`file`/`directory`/`textinput` 缺省补空串，某一个属性抛错时逐个补调），让网页壁纸能按默认配置初始化自己的背景/视频/音频/粒子逻辑。
- 隐私模式、省电模式或关闭动态效果时不挂载 iframe，只显示从 `preview` 生成的静态海报；删除仍走后台卸载任务，整站目录 `recycle` 进 `.quarantine`（流保护等待静态资源流关闭，防 Windows 文件占用）。
- 限制：`scene`（`.pkg` 专有场景包）与 `application`（exe）仍不解析/不运行，沿用预览图；网页壁纸的第三方外网请求（如天气接口）被 CSP 拦截。
