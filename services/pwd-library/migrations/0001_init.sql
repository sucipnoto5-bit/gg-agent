-- 社区密码库表结构。改结构时新增 0002_*.sql，不要改这个文件。

-- 一个「文件指纹哈希」对应一条条「密码」。h 是客户端算的：
-- sha256(压缩包文件 MD5 的十六进制串)，64 位小写十六进制。
-- 这里不存文件名、大小、来源，也没有任何用户标识。
CREATE TABLE IF NOT EXISTS entries (
  id           INTEGER PRIMARY KEY,
  h            TEXT NOT NULL,
  pw           TEXT NOT NULL,
  hits         INTEGER NOT NULL DEFAULT 0,   -- 回报「能用」的不同来源数
  misses       INTEGER NOT NULL DEFAULT 0,   -- 回报「不能用」的不同来源数
  miss_streak  INTEGER NOT NULL DEFAULT 0,   -- 连续回报「不能用」的次数，一有「能用」清零
  created_at   INTEGER NOT NULL,             -- Unix 秒
  last_hit_at  INTEGER,
  hidden       INTEGER NOT NULL DEFAULT 0    -- 1 = 不再返回给查询方
);

-- 同一密码只存一份；(h, pw) 唯一索引同时服务按 h 前缀的范围查询。
CREATE UNIQUE INDEX IF NOT EXISTS entries_h_pw ON entries(h, pw);

-- 命中回报的去重：同一来源（假名）一天内对同一条只算一次。
-- 主键把 day 放最前，清理时按天范围删，不用全表扫。
CREATE TABLE IF NOT EXISTS reports (
  day       INTEGER NOT NULL,                -- Unix 天序号
  entry_id  INTEGER NOT NULL,
  who       TEXT NOT NULL,                   -- 来源假名：HMAC(密钥, IP + 天)，不含 IP
  PRIMARY KEY (day, entry_id, who)
) WITHOUT ROWID;

-- 每来源每小时的上传/回报计数。键 = 用途:小时桶:假名，exp 过期后由清理删除。
CREATE TABLE IF NOT EXISTS rl (
  k    TEXT PRIMARY KEY,
  n    INTEGER NOT NULL DEFAULT 1,
  exp  INTEGER NOT NULL
) WITHOUT ROWID;

-- 全站每日总量。值的构成见 src/index.ts 的 bumpDaily。
CREATE TABLE IF NOT EXISTS meta (
  k  TEXT PRIMARY KEY,
  v  INTEGER NOT NULL
) WITHOUT ROWID;
