-- Digger 台帳（設計 5 章）。調査ごとに 1 ファイル。
-- 時刻は UTC の ISO 8601 文字列、ファイル時刻はナノ秒整数。パスは対象ルートからの相対パス（区切り "/"、ルート自身は ""）。
-- 設計に無い列・索引・ビューには「追加」と書いた。意味を変える変更は設計書を先に直すこと。

CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
-- schema_version, root, root_key, created_at, scan_generation, phase, extractor_version, rule_version
-- 追加：session_id, scan_started_at, scan_finished_at, scan_completed（"1"/"0"）

CREATE TABLE IF NOT EXISTS folders(
  id INTEGER PRIMARY KEY, parent_id INT, rel_path TEXT UNIQUE, name TEXT,
  ctime_ns INT, mtime_ns INT, state TEXT, reason TEXT,
  direct_files INT, desc_files INT, seen_gen INT,
  folder_key TEXT                     -- 追加：安定キー（files.file_key と同じ作り方）
);
-- 追加：直下のファイルがない各フォルダについて、子の有無を全表走査せずに調べる。
CREATE INDEX IF NOT EXISTS ix_folders_parent_gen ON folders(parent_id, seen_gen);

CREATE TABLE IF NOT EXISTS files(
  id INTEGER PRIMARY KEY, folder_id INT, rel_path TEXT UNIQUE, name TEXT, ext TEXT,
  size INT, mtime_ns INT, ctime_ns INT,
  file_key TEXT,          -- "dev:ino"。取れないときは "path:<rel_path>"
  attrs INT,              -- Windows の属性ビット。他 OS は 0
  state TEXT,             -- pending / verified / failed / skipped
  reason TEXT,            -- 6.3 の理由コード
  attempts INT DEFAULT 0, last_attempt_at TEXT,
  noise TEXT,             -- NULL / 'system'（隔離候補）/ 'temp'（一時・自動生成）
  partial_hash TEXT, sha256 TEXT, hash_state TEXT,   -- none / unique_size / unique_partial / full / failed
  seen_gen INT
);
CREATE INDEX IF NOT EXISTS ix_files_folder ON files(folder_id);
CREATE INDEX IF NOT EXISTS ix_files_size ON files(size);
CREATE INDEX IF NOT EXISTS ix_files_sha ON files(sha256);
CREATE INDEX IF NOT EXISTS ix_files_key ON files(file_key);
CREATE INDEX IF NOT EXISTS ix_files_gen ON files(seen_gen);

CREATE TABLE IF NOT EXISTS extracts(
  file_id INT PRIMARY KEY, status TEXT, reason TEXT, method TEXT, title TEXT, title_source TEXT,
  text TEXT, char_count INT, truncated INT,
  segments_json TEXT,   -- [{"loc":"Sheet1","start":0,"end":812}, {"loc":"p.3",...}]
  meta_json TEXT,       -- シート名、ページ数、差出人、マクロ有無 など
  warnings_json TEXT,   -- 7.4 の疑い（文字列の配列）
  src_size INT, src_mtime_ns INT, extractor_version TEXT, extracted_at TEXT,
  attempts INT DEFAULT 0  -- 追加：timeout / error の試行回数（3 回で打ち切り）
);

CREATE TABLE IF NOT EXISTS features(
  file_id INT PRIMARY KEY, name_norm TEXT, name_key TEXT, name_generic INT,
  version_json TEXT, dates_json TEXT, identifiers_json TEXT, terms_json TEXT,
  skeleton_json TEXT, sketch BLOB, body_len INT, rule_hash TEXT
);

CREATE TABLE IF NOT EXISTS groups(
  id INTEGER PRIMARY KEY, kind TEXT,        -- dup / series / case / template / term
  gkey TEXT,                                -- 再分析をまたいで同じ群を指すキー（8 章）
  auto_name TEXT, user_name TEXT,
  status TEXT,                              -- auto / confirmed / dismissed
  evidence_json TEXT, file_count INT, total_bytes INT, run_id INT,
  UNIQUE(kind, gkey)
);
-- 追加：種類別一覧の既定順。件数が同じ場合は rowid（群番号）順。
CREATE INDEX IF NOT EXISTS ix_groups_size ON groups(kind, file_count DESC);
CREATE TABLE IF NOT EXISTS group_members(
  group_id INT, file_id INT, role TEXT,     -- rep / member
  evidence_json TEXT, source TEXT,          -- auto / user
  PRIMARY KEY(group_id, file_id)
);
CREATE INDEX IF NOT EXISTS ix_group_members_file ON group_members(file_id);
-- 追加：ファイル番号順とは異なる、まとまり内の登録順でページを切る。
CREATE INDEX IF NOT EXISTS ix_group_members_order ON group_members(group_id);

-- まとまりごとの判断。再分析で groups を再構築するため、群番号ではなく内容のキーを使う。
CREATE TABLE IF NOT EXISTS group_decisions(
  kind TEXT NOT NULL, gkey TEXT NOT NULL, mode TEXT NOT NULL, signature TEXT NOT NULL,
  latest_path TEXT, latest_sha TEXT,
  PRIMARY KEY(kind, gkey)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ix_group_decisions_latest ON group_decisions(latest_sha) WHERE latest_sha IS NOT NULL;

-- ファイルごとの性質（版 2）：文書の種類・相手先・話題・期間・案件・部署・タグ・業務の資料でないもの
CREATE TABLE IF NOT EXISTS file_facets(
  file_id INT, facet TEXT, value TEXT, label TEXT, score REAL, source TEXT, run_id INT,
  PRIMARY KEY(file_id, facet, value)
);
CREATE INDEX IF NOT EXISTS ix_file_facets_facet ON file_facets(facet, value);

CREATE TABLE IF NOT EXISTS overrides(
  id INTEGER PRIMARY KEY, action TEXT, kind TEXT, gkey TEXT, file_key TEXT,
  payload_json TEXT, created_at TEXT, active INT DEFAULT 1
);
CREATE TABLE IF NOT EXISTS rules(key TEXT PRIMARY KEY, value_json TEXT);
CREATE TABLE IF NOT EXISTS analysis_runs(
  id INTEGER PRIMARY KEY, started_at TEXT, finished_at TEXT, rule_hash TEXT,
  summary_json TEXT, diff_json TEXT
);

CREATE TABLE IF NOT EXISTS plans(
  id INTEGER PRIMARY KEY, name TEXT, levels_json TEXT, options_json TEXT,
  status TEXT,                               -- draft / reviewing / approved / executed
  created_at TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS plan_nodes(
  id INTEGER PRIMARY KEY, plan_id INT, parent_id INT, level INT, axis TEXT, value TEXT,
  name TEXT, user_name TEXT, rel_path TEXT,
  status TEXT,                               -- pending / approved / rejected / skipped
  reject_reason TEXT, direct_files INT, desc_files INT, basis_json TEXT
);
CREATE INDEX IF NOT EXISTS ix_plan_nodes_plan ON plan_nodes(plan_id, level);
-- 追加：ツリーの各行が持つ子フォルダ数と、展開した枝の読み出し。
CREATE INDEX IF NOT EXISTS ix_plan_nodes_parent ON plan_nodes(parent_id);
CREATE INDEX IF NOT EXISTS ix_plan_nodes_path ON plan_nodes(rel_path);
CREATE TABLE IF NOT EXISTS plan_items(
  plan_id INT, file_id INT, node_id INT, dest_name TEXT,
  action TEXT,                               -- place / dup_copy / leave
  source TEXT,                               -- auto / user
  PRIMARY KEY(plan_id, file_id)
);
CREATE INDEX IF NOT EXISTS ix_plan_items_node ON plan_items(node_id);
-- 追加：案ごとの配置件数と要確認の集計。
CREATE INDEX IF NOT EXISTS ix_plan_items_action ON plan_items(plan_id, action, source, file_id, node_id);
CREATE TABLE IF NOT EXISTS plan_rules(
  id INTEGER PRIMARY KEY, plan_id INT, kind TEXT, payload_json TEXT, created_at TEXT
);

CREATE TABLE IF NOT EXISTS executions(
  id INTEGER PRIMARY KEY, plan_id INT, kind TEXT,   -- organize / quarantine / trash_dups
  mode TEXT, dest_root TEXT, options_json TEXT,
  status TEXT,                               -- planned / running / interrupted / done / undone
  started_at TEXT, finished_at TEXT, summary_json TEXT
);
CREATE TABLE IF NOT EXISTS ops(
  id INTEGER PRIMARY KEY, execution_id INT, seq INT,
  op TEXT,                                   -- mkdir / copy / move / trash / rmdir
  src TEXT, dst TEXT, file_id INT, size INT, sha256 TEXT,
  status TEXT,                               -- planned / doing / done / failed / skipped / undone
  error TEXT, src_mtime_ns INT, dst_mtime_ns INT, done_at TEXT,
  -- 追加（版 3）：操作の段階と実体の識別（設計 11.4。原本を守るため）
  phase TEXT,          -- NULL（始まっていない）/ queued / copied_verified / published / source_removed / done / rolled_back / tmp_left
  tmp_token TEXT,      -- 一時ファイルの名前の乱数（書く前に確定する。残骸が Digger のものかを台帳で確かめる）
  tmp_ident TEXT,      -- 書いて確かめた一時ファイルの識別 "dev:ino"
  src_ident TEXT,      -- 元の識別（走査の file_key、無ければ実行の直前に取る）
  dst_ident TEXT       -- 作った整理先（ファイル・フォルダ）の識別
);
CREATE INDEX IF NOT EXISTS ix_ops_exec ON ops(execution_id, seq);
-- 追加（版 4）：事前確認で確定した確認の明細を、操作の順（ord は 0 から）に並べたもの。digest は確認の結果の版
-- （executions.options_json の sensitive_check.digest）。版が違う行は読まない（実行の担当。Codex 第 28 回 低3）
CREATE TABLE IF NOT EXISTS sensitive_items(
  execution_id INT, digest TEXT, ord INT, op_id INT, file_id INT,
  reasons TEXT, owner_key TEXT, owner_label TEXT, personal INT, sensitive INT,   -- 確定したときの理由（JSON の配列）と持ち主
  PRIMARY KEY(execution_id, digest, ord)
);

-- 追加：今回の走査で見つかったファイル・フォルダだけを見るビュー。
-- 前回まであって今回見つからなかった行（reason = not_found_during_scan）は入らない。
CREATE VIEW IF NOT EXISTS current_files AS
  SELECT * FROM files
  WHERE seen_gen = (SELECT CAST(value AS INTEGER) FROM meta WHERE key = 'scan_generation');
CREATE VIEW IF NOT EXISTS current_folders AS
  SELECT * FROM folders
  WHERE seen_gen = (SELECT CAST(value AS INTEGER) FROM meta WHERE key = 'scan_generation');
