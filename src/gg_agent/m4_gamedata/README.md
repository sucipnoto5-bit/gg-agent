# M4 游戏体验增强（数据改写）

## 职责

- 内存修改：Cheat Engine 集成 + 自研 ReadProcessMemory/WriteProcessMemory 封装
- 存档编辑：自研存档解析器（.es3 / RPG Maker JSON 系 / 各引擎格式）
- 存档数值编辑（#260 D1，已实现）：解读说明驱动的静态数值修改（金币/HP/属性/道具数量等），见 `value_engine.py`
- 修改模板库：金币/HP/属性/道具/全CG解锁等常见修改（D1 起为数据驱动，写进解读说明的 `templates`）

## 数值编辑引擎：能做 / 不能做（如实）

能做：

- 明文 JSON 存档：RPG Maker MV/MZ 的 `.rpgsave`（base64+zlib 包 JSON）和任意通用 JSON 存档（`.es3` 等只要内容是 JSON 就行）
- 按解读说明精确改**已存在**的键；支持 set / add 两种操作；字段可声明 `scale` 换算率（显示值 = 存储值 × scale，如存档存"分"界面显示"元"）
- 改前出计划卡（改哪个游戏哪个字段、从什么改成什么），用户确认拿到一次性确认码才落盘
- 写回四步：备份（`backups/value-engine/`，带日期与随机后缀）→ `core.safety.guarded_write` 原子写入 → SHA256 前后校验 → 失败自动回滚；写完再把文件读回来逐字段复验
- 全程 op_log（core.db，module=m4）；事后可按 `sha256_before` 从备份逐字节还原（`restore_backup`）

不能做（本轮如实不做）：

- **二进制/专有格式一律拒改**：Ren'Py `.save`、Ruby Marshal（`.rvdata2` 等）、自定义打包。解析不了就不动，绝不盲扫盲改——这是和 save_inspect 一致的边界
- **不造新键**：只改存档里已有的键。凭空造出来的结构游戏不认，改了等于坏档
- **不猜路径**：解读说明没写的字段、对不上的键、类型不符、出范围、换算不整除，全部如实报错（422），绝不静默跳过、绝不四舍五入
- 重序列化会重排 JSON 排版（键序与缩进不保留，语义不变；游戏自己会重读重写存档）。要逐字节回到改前状态，走 rollback
- 真机未验：以上行为全部由合成 fixture 覆盖（离线全绿）；真实游戏存档、Windows 真机路径形态待后续轮次验证

## 解读说明（每游戏一份 JSON）

引擎只按解读说明的「显示标签 → 真实存储路径 → 类型/换算」定位，路径语法与 save_inspect 的 fields 键口径一致（`gold`、`actors[0].hp`、`items.potion`）。格式不设死，把话说清楚就行：

```jsonc
{
  "game": "某RPG MV",
  "save_file": "save1.rpgsave",        // 可选：存档目录里的默认文件名
  "wrapper": "base64_zlib",            // 可选：.rpgsave 后缀自动认，明文 JSON 用 "plain"
  "fields": [
    { "label": "金币",   "path": "gold",          "type": "int", "min": 0, "max": 9999999 },
    { "label": "HP",     "path": "actors[0].hp",  "type": "int", "min": 1, "max": 9999 },
    { "label": "力量",   "path": "actors[0].str", "type": "int", "min": 1, "max": 999 },
    { "label": "药水数量", "path": "items.potion", "type": "int", "min": 0, "max": 99 }
  ],
  "templates": {                        // 可选：修改模板（数据驱动，不硬编码）
    "首充大礼包": { "set": { "金币": 999999, "HP": 9999 } },
    "捡点药水":   { "add": { "药水数量": 10 } }
  }
}
```

通用 JSON 存档（含换算语义）：

```jsonc
{
  "game": "某独立游戏",
  "fields": [
    { "label": "金币(分)", "path": "wallet.cents", "type": "int", "scale": 100, "min": 0, "max": 100000000, "note": "界面显示元，存档存分" },
    { "label": "无敌",     "path": "flags.god",    "type": "bool" },
    { "label": "称号",     "path": "title",        "type": "str" }
  ]
}
```

字段口径：`type` 只认 int/float/str/bool（严格匹配，存档里 int 存成 str 就拒改）；`min`/`max` 是**存储值**口径；用户请求里的数值一律按**显示值**给，引擎按 `scale` 换算回存储值，换算不整除就拒绝。

## 安全护栏（红线级，全部经 core.safety）

1. 修改前自动备份原文件/存档
2. SHA256 写入校验
3. 失败自动回滚
4. 只改数据段，不碰代码段（JSON 存档整个文件就是数据；二进制根本不碰）
5. 全程操作日志，可撤销
6. **Agent 提议 → 用户逐点确认**（不做静默修改）：计划卡经 `.gg-agent/plans/`（core.agent_plans）与界面确认面签发一次性确认码，执行参数取自服务端计划存档，Agent 改不了也拿不到码

## 原则

任何写操作都是「备份→写入→校验→（失败）回滚」四步，缺一步不许执行。
