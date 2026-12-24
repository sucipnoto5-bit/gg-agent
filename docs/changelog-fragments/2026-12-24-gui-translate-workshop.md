### Added
- 翻译工坊接入真实操作（issue #36）：
  - 「原文来源」：LunaTranslator 原文消费端可探测/启动/停止，状态连不连
    得上、收到几句、HOOK 判定与降级建议都如实显示；剪贴板监听受控开关，
    链里有云端后端时按后端要求先确认「会把复制内容发出去」才开启；
    OCR 未实现就明说未实现。
  - 「翻译测试」：选后端（或按优先级自动）手动翻一句，显示译文、命中
    缓存与降级链次数；无启用后端、后端未启用、后端故障各有下一步提示。
  - 「后端配置」：四个后端（Ollama / OpenAI 兼容 / 微软免费 / 谷歌免费）
    逐个启用、改端点模型、填 key（只写不读）、调优先级、单独测试；
    术语表按「原词=译词」编辑并随配置保存。
- 新增 `lunaWsStatus`/`lunaWsProbe`/`lunaWsStart`/`lunaWsStop`/
  `translateInfo`/`translateSave`/`translateTest`/`translateText`/
  `clipboardStatus`/`clipboardStart`/`clipboardStop` 客户端方法与
  `LunaWsStatus`、`TranslateBackendsInfo`、`TranslateResult` 等类型契约。

### Changed
- 翻译工坊页从「解析补丁 + 引擎检测」两块扩为五个卡片，原有两块保留；
  引擎检测与分享文案解析不再用 any 类型的响应。

### Fixed
- 翻译结果 `attempts` 按后端真实形状（逐环对象数组）渲染，不再把对象
  当文本渲染导致整页崩掉。
