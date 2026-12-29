# 社区密码库服务端

一个匿名的小服务：存「压缩包指纹哈希 → 解压密码」，给 GG-Agent 客户端查。
Cloudflare Worker + D1，免费额度内跑，不记访问者 IP，没有账号体系。

代码在 `src/index.ts`，表结构在 `migrations/`，测试在 `test/`。
协议和隐私边界的来龙去脉见 `docs/adr/0004-community-pwd-library.md`。

## 接口

| 方法 | 路径 | 作用 |
|---|---|---|
| `GET` | `/v1/info` | 公开信息：前缀长度、单指纹上限 |
| `POST` | `/v1/entries` | 上传一条：`{"h": "<64 位十六进制>", "pw": "<密码>"}`。新建 201，已有人传过 200 |
| `GET` | `/v1/lookup/<前 4 位>` | 取这一个桶里的条目，客户端再按完整哈希筛 |
| `POST` | `/v1/report` | 回报某条能不能用：`{"id": 7, "ok": true}` |
| `GET` | `/v1/admin/stats` | 总量、今日上传/回报（要管理令牌） |
| `GET` | `/v1/admin/entries?prefix=0000` | 按前缀看条目和分数（要管理令牌） |
| `POST` | `/v1/admin/entries/<id>/hide` 或 `unhide` | 手动下架 / 恢复（要管理令牌） |

管理接口带 `X-Admin-Token` 请求头。令牌不对或没配时一律 404，和接口不存在一样。

## 库里存什么

- `entries`：键、密码、分数（能用 `hits` 减不能用 `misses`）、连续不能用次数、创建与最近命中时间、是否手动下架。
- `reports`：谁在哪天评过哪一条，只用来说去重。存的是来源假名，不是 IP。
- `rl`：每来源每小时的计数，带过期时间，过期的会被清掉。
- `meta`：全站每日上传 / 回报总数。

没有文件名、大小、来源站点，也没有任何用户标识。

## 几条设计上的硬线

- **查询只发哈希前 4 位。** 服务端只知道调用方在找 65536 个桶里的哪一个。完整比对在客户端做。
- **密码能不能用由客户端拿真包验证。** 服务端的分数只决定先试哪条。投毒的最坏结果是让客户端多白试几条。
- **分数掉到 −5 以下不再返回，回升就自动恢复。** 同一来源一天对同一条只算一次，所以自己刷不高自己的条目，几次恶意差评也埋不掉真密码。
- **同一个指纹最多留 6 条。** 满了腾掉分数最低、还没被别人证实的那条。
- **限速三道。** 每来源每分钟（Cloudflare 限流绑定：上传 6 / 查询 120 / 回报 30）、每来源每小时（上传 20 / 回报 120，D1 计数）、全站每天（上传 2000 / 回报 4000）。被任何一道拒掉的请求回 429，不写库，并带 `Retry-After`（要等的秒数）：每分钟那道是 60，按小时、按天的等到下一个整点。客户端据此把「被限速，等一会儿再试」和「库里没有」分开说。
- **没配限速密钥就不收数据**（上传和回报 503）。限流绑定缺失时限流判定不放行（同样回 429，但不带 `Retry-After`：那是服务端没配好，等多久都没用）。
- **不记 IP。** 调用日志关掉（Cloudflare 默认每次请求记一行，其中带请求头）；代码里只打错误类型名。来源假名是 `HMAC(密钥, 时段 + IP)` 的前 16 字节，按小时或按天换盐，过了那个时段就对不上人。

## 本地开发与测试

```sh
npm ci
npm run typecheck
npm test                      # 真运行时（Miniflare）里跑，D1 / 缓存 / 定时任务都是真的
npm run db:migrate:local      # 建表到 .wrangler/state
npm run dev                   # 本地起服务，默认 8787 端口
npm run dry-run               # 只打包不部署
```

本地运行时不模拟每分钟限流绑定（设了上限也全放行），所以那三道的真实计数要到部署后连打验证。能本地验的是「绑定缺失时不放行」和「绑定说超限就 429」，见 `test/limits.spec.ts`。

## 部署

要先 `wrangler login`，并确认 `wrangler whoami` 是要用的账号。

```sh
# 1. 建库，把输出的 database_id 填进 wrangler.jsonc
npx wrangler d1 create gg-agent-pwd-library

# 2. 建表
npm run db:migrate:remote

# 3. 发布。账号还没有 workers.dev 子域时，这一步会先问要不要注册、子域叫什么，
#    只能在终端里回答，没有命令行参数。证书要等一两分钟才签好，之前握手会失败
npm run deploy

# 4. 两个密钥（不进仓库），每放一个就发布一个新版本。
#    没配 RL_SECRET 之前上传和回报一律 503；没配 ADMIN_TOKEN 管理接口一律 404
openssl rand -hex 32 | npx wrangler secret put RL_SECRET   # 限速用的，谁都不需要知道它的值
npx wrangler secret put ADMIN_TOKEN                        # 管理令牌，自己留着
```

发布后把得到的地址填进仓库的 `assets/pwd_dict/community.json`：

```json
{ "endpoint": "https://<你的子域>.workers.dev" }
```

客户端只认 https（本机回环的 http 只给自建和测试用），配错了当没配。

### 部署后要验的四件事

```sh
E=https://gg-agent-pwd-library.<你的子域>.workers.dev
curl -s $E/v1/info                                   # {"ok":true,"prefix_len":4,"max_per_hash":6}
curl -s -o /dev/null -w '%{http_code}\n' $E/v1/admin/stats   # 没带令牌：404

# 每分钟限流：同一个地址并发打 200 次查询（上限 120），应该是一大批 200 加一批 429
#（边缘计数在并发下会多放几条）。用查询验而不是上传，不往库里留测试条目
seq 1 200 | xargs -P 25 -I{} curl -s -o /dev/null -w '%{http_code}\n' "$E/v1/lookup/0000?i={}" | sort | uniq -c
```

第四件是拿侧车真传一条、再从另一个工作区不带密码解一次。curl 代表不了客户端：Python 标准库默认的
UA 会被 Cloudflare 边缘拦成 403（错误码 1010），客户端为此自报 `gg-agent/<版本>`。联调留下的测试条目按下面「日常」里说的删掉。

### 日常

- 看库里有多少、今天收了多少：`curl -H "X-Admin-Token: <令牌>" $E/v1/admin/stats`
- 发现不该收的条目：`POST /v1/admin/entries/<id>/hide`。客户端最多 5 分钟后查不到它。
- 真删条目（比如联调留下的测试数据）：管理接口只能下架，要删得直接改库，
  `npx wrangler d1 execute gg-agent-pwd-library --remote --command "DELETE FROM entries WHERE id = <id>"`。
  改库不会清缓存，那个桶最多 5 分钟后才查不到它。
- 改表结构：新增 `migrations/000N_*.sql`，不要改已经上过线的迁移文件；然后 `npm run db:migrate:remote`。

## 花费

全部在 Cloudflare 免费额度内：Workers 每天 10 万次请求，D1 每天 500 万行读、10 万行写、5 GB 存储。

一天的写入量有硬上限。被拒的请求不写库，收下来的每一步写几行是固定的（INSERT / UPDATE / DELETE 都算，条目表的唯一索引也算，之后的清理一并算进去）：

| 一步 | 写几行 |
|---|---|
| 新上传一条 | 限速计数 1 + 每日计数 1 + 条目和索引 2 + 之后清计数 1 = 5 |
| 重复上传（算一次旁证） | 限速计数 2 + 每日计数 2 + 回报记录 1 + 条目 1 + 之后清理 3 = 9 |
| 一次回报 | 限速计数 1 + 每日计数 1 + 回报记录 1 + 条目 1 + 之后清理 2 = 6 |

日上限取上传 2000、回报 4000：最坏全按重复上传算，2000 × 9 + 4000 × 6 = 42000 行，是写入额度的四成出头。要调这两个数，先按上表重算一遍。

读取那边只有查询会碰库（没命中缓存时读一次），除了每来源每分钟 120 次没有全站上限：有人换着地址刷，理论上能把当天的读取额度或请求总数用光。表现是当天查不了（客户端当成这一级没有），第二天 0 点（UTC）恢复，不产生费用。
