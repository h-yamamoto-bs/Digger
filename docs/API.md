# Digger 基盤の API と拡張点

設計書 `docs/02_digger_design.md`（プロジェクト直下）の 2・3・9 章（台帳・走査・抽出・設定・API）を実装した基盤の説明。節番号は 2026-12-09 の書き直しの版。
後続（分析 `digger/analyze/`、整理案 `digger/plan/`、実行 `digger/execute/`）は、
**api.py・__main__.py・schema.sql を書き換えずに** 足せる。

## 1. 呼び方

すべて `Api.call(method, params) -> dict`。

- 成功：`{"ok": true, "data": <戻り値>}`
- 失敗：`{"ok": false, "error": {"code": "<コード>", "message": "<利用者に見せる日本語 1 文>"}}`
  - 想定外の例外は `code: "internal"`。詳細（追跡）はログ（`DIGGER_HOME/logs/digger.log`）にだけ書く。
- 呼び出しは `ctx.lock` で 1 つずつ（API 用の台帳接続を共有するため）。長い処理はジョブにする。

画面（pywebview）：`window.pywebview.api.call("file_list", {"limit": 50})`（Promise）。

開発用 HTTP：`python -m digger serve --port 8765 [--token T]` を明示して起動したときだけ動く。127.0.0.1 のみ。
配布版（`sys.frozen`）と `DIGGER_DISABLE_DEVSERVER=1` では起動しない。

```sh
curl -s -H 'X-Digger-Token: T' -H 'Content-Type: application/json' \
     -d '{"root":"/path/to/対象"}' http://127.0.0.1:8765/api/session_create
```

トークンは `X-Digger-Token`、`Authorization: Bearer T`、`?token=T` のどれか。違えば 401。
`GET /` は `digger/web/` の静的ファイル（無ければ案内の 1 枚）。

## 2. 共通の決まり

- パスは対象フォルダからの相対パス、区切り `/`、ルート自身は `""`。`..`・絶対パス・ドライブ名は
  `outside_root`。リンク経由で外に出るものも `ctx.abs_path` が `outside_root` にする。
- 一覧は `offset`（既定 0）と `limit`（既定 100、上限 1000）。戻り値に `total`。
- 時刻は UTC の ISO 8601（`2026-12-07T11:23:49Z`）。
- 主なエラーコード：`bad_params` `no_session` `not_found` `outside_root` `job_running` `unknown_job` `use_job`（長い処理なのでジョブで動かす。メッセージにジョブの kind）
  `unknown_method` `invalid_root` `root_missing` `session_locked` `ledger_too_new` `ledger_migration_failed`
  `ledger_broken` `copy_failed` `write_failed` `internal`。

## 3. メソッド（基盤）

### アプリ

| メソッド | params | data |
|---|---|---|
| `app_info` | なし | `name, version, schema_version, inventory_json_schema, extractor_version, python, platform, mode(dev/app/cli), home, sessions_dir, methods[], jobs[], extensions{}, extension_errors{}, default_workers, pick_folder_supported, log_dir, frozen` |
| `open_logs` | なし | `{opened, path}`（ログのフォルダを開く） |
| `pick_folder` | なし | `{supported, path}`。pywebview の窓が無いとき（開発用 HTTP）は `supported: false` |
| `open_in_explorer` | `file_id` か `folder_id` か `path`（相対） | `{opened, path}` |
| `open_copy` | `file_id` | `{opened, path}`。一時フォルダへ読み取り専用で複製して開く（原本は開かない） |

`DIGGER_NO_OPEN=1` のときは開かずに `opened: false` を返す（試験用）。

### 調査

| メソッド | params | data |
|---|---|---|
| `session_list` | なし | `{items:[{id, db_path, db_bytes, root, created_at, phase, scan_generation, scan_completed, scan_finished_at, file_count, in_use}], total, current}` |
| `session_create` | `root`（絶対パス） | `session_state` と同じ |
| `session_open` | `id` | `session_state` と同じ |
| `session_delete` | `id` | `{deleted, files[]}`。別の窓で開いていれば `session_locked` |
| `session_close` | なし | `{closed}`（閉じた調査の ID。開いていなければ `null`）。今の調査を閉じるだけで、ファイルにも台帳にも何もしない。ジョブが動いていれば `job_running` |
| `session_state` | なし | 下記 |

`session_state` の data：

```json
{"open": true, "session_id": "s-20261207-202349-da27", "root": "...", "root_exists": true,
 "db_path": "...", "created_at": "...", "phase": "scanned", "scan_generation": 1,
 "scan_completed": true, "scan_started_at": "...", "scan_finished_at": "...",
 "scan_interrupted": false, "file_count": 221,
 "root_risks": [{"code": "user_home", "message": "..."}], "execution_blocked": false,
 "schema_version": "1", "migration": {"from": 1, "to": 1, "backup": null},
 "running_job": null, "extensions": {"analyze": {...}}}
```

- `scan_interrupted`：走査が途中で止まっている（次の `job_start(scan)` で続きから）。
- `root_risks` の code：`drive_root` `user_home` `users_dir` `system_dir` `digger_home`。1 つでもあれば
  `execution_blocked: true`（実行の担当はこれを見て実行を止める）。
- 同じ調査を 2 つの窓（プロセス）で開くと `session_locked`。

### ジョブ

| メソッド | params | data |
|---|---|---|
| `job_start` | `kind`, `params`（オブジェクト） | ジョブの状態 |
| `job_status` | `id`（省略時は動いているもの） | ジョブの状態 |
| `job_cancel` | `id` | ジョブの状態（中止受付）。確定を始めた分析・事前確認、終了済みのジョブは `cancel_too_late` |
| `job_list` | なし | `{items:[ジョブの状態]}` |

ジョブの状態：`{id, kind, state(running/done/failed/cancelled), started_at, finished_at, result, error, phase, phase_label, done, total, current, failed, elapsed_sec}`。
`job_status` の `id` を省けるのは動いている間だけ。終わった後（done/failed/cancelled）の結果を見るには、
`job_start` が返した `id` を必ず渡す（省くと `bad_params`）。
ジョブは同時に 1 つ。動いている間の `job_start` と `session_create/open` は `job_running`。
分析（`analyze`）と整理案づくり（`plan_propose`・`plan_create`・`plan_update_choices`・`plan_questions` のジョブ、
API の中の整理案の作り直し）は、モジュールの共有の変数を使うため、プロセスの中で 1 つだけ（別の調査・別の窓・
CLI の直接の呼び出しからでも、動いている間は `job_running`）。
分析は 1 つの取引で確定する：中止・失敗したときは、途中で書いた候補（`case_candidates` などの meta）を含めて何も
確定せず、前の分析の結果がそのまま残る。走査など段階ごとに確定するジョブは、中止しても確定したところまで残る。
接続を作れないなどでジョブが始められなかったときも、ジョブは `failed` で終わり、次のジョブを始められる。

基盤のジョブ：

- `scan`：params `{workers?: 1..32, extract?: bool(既定 true), restart?: bool}`。列挙 → 部分ハッシュ → SHA-256 →
  抽出。途中で止まった調査は続きから（`restart: true` で最初から）。完了した調査でもう一度実行すると
  新しい世代で走査し直す（大きさと更新日時が同じなら、ハッシュと抽出は前の結果を使う）。
  result：`{generation, resumed, resumed_from, enumerate{}, hash{}, extract{}}`。
- `export`：params は `export_inventory` と同じ。

### 棚卸し

| メソッド | params | data |
|---|---|---|
| `inventory_summary` | なし | `{scan, totals, by_ext[], by_top[], by_year[], by_state, by_reason, folders, noise, extract, unanalyzed, groups}` |
| `file_list` | `offset, limit, sort, order, filter{}` | `{total, offset, limit, items[]}` |
| `file_detail` | `id` | ファイル 1 件の全部（抽出、属する群、features） |
| `folder_tree` | `parent`（省略でルート）, `offset, limit` | `{folder, children[], total, offset, limit}` |
| `export_inventory` | `path?`, `include_excerpt?` | `{path, bytes, file_count, group_count, totals}` |

`totals` のキー：`file_count total_bytes folder_count empty_folder_count verified_count failed_count skipped_count pending_count zero_byte_count duplicate_group_count duplicate_file_count reclaimable_bytes unreadable_count unanalyzed_count unclassified_count term_only_count noise_count missing_count`。
`unclassified_count` と `term_only_count` は分析が 1 回も終わっていなければ `null`。

`file_list` の filter（params の直下に書いてもよい）：`q`（パスの部分一致）, `ext`, `state`, `reason`,
`extract_status`（いずれも値か配列）, `noise`（system/temp/none）, `folder_id`（直下）, `folder`（相対パス、配下すべて）,
`top`, `year`, `dup_only`, `group_id`, `warning`, `unanalyzed`, `unanalyzed_reason`, `unclassified`, `include_missing`。
`unclassified`：`true`（未分類。読めたが、完全重複・版違い・番号・名称・様式のどのまとまりにも入っていない。無効の群は数えない。
`inventory_summary` の `unclassified_count` と同じ定義）／`"term_only"`（そのうち名前の語にだけ入るもの。`term_only_count` と同じ）／
`"no_term"`（名前の語にも入らないもの）。
`sort`：`rel_path name ext size mtime state reason id`、`order`：`asc/desc`。

`export_inventory` の `path` を省くと `DIGGER_HOME/exports/<調査ID>_inventory.json`。対象フォルダの中は
指定できない（第 1・第 2 段階は対象フォルダに書かない）。JSON の `totals` は `inventory_summary` の
`totals` と同じ値（同じ関数で数える）。

### 整理案・実行の画面の補助（基盤の `digger/api.py`）

整理案と実行の画面で使う、読むだけのメソッドと、開くだけのメソッド。どれも調査を開いていないと `no_session`。
`offset`・`limit` は `file_list` と同じ（`limit` の既定 100）。

| メソッド | params | data |
|---|---|---|
| `sensitive_files` | `plan_id?`, `kind?`（`sensitive`／`personal`）, `personal?`（真偽）, `sensitive?`（真偽）, `owner_key?`, `offset, limit` | `{total, offset, limit, items[], counts{sensitive, personal, sensitive_low, personal_origin, same_as_personal}, plan_id, used_facets, owner_source(facet/path), root_personal, basis, limits}`。見られる人が限られていそうな資料（`kind: sensitive`）と、個人のフォルダにあった資料（`kind: personal`）。`plan_id` を渡すと、その整理案で整理先に置くもの（`place`）と、置く 1 件と中身が同じ写し（`dup_copy`）だけ。判定は調査（と整理案）ごとに 1 回で、台帳が変わるまで結果を使い回す（ページ送りで判定し直さない）。items の項目は下の表 |
| `sensitive_file_ids` | `plan_id?` と、`sensitive_files` と同じ絞り込み（`kind?`・`personal?`・`sensitive?`・`owner_key?`）、`mode?`（copy/move）、`options?{dup_policy}` | `{ids[], count, same_content_ids[], plan_id, same_content_basis, same_content_candidate_count}`。当たるファイルの番号を、ページに分けずに全部返す（「〈持ち主〉の分をすべて外す」を、一覧を読み終える前でも正しく行うため）。`same_content_ids` は、`ids` を外すと事前確認で一緒に外れる同じ中身のファイル（`ids` に無いもの）。`mode` を渡すと、その設定で実際に置くはずだったものだけ（複製で写しを集める設定の写しは初めから置かないので入れない。`same_content_basis: "execution"`）。渡さなければ候補の全部（`"candidates"`）。候補は一覧と同じ条件（今の世代・ノイズでない・案の place と dup_copy）。持ち主の操作では `personal: true` も渡す（第 27 回 中5）。`same_as_file_id`（整数）を渡すと、ほかの絞り込みは使わず、そのファイルと中身がまったく同じファイルの番号を本人も含めて全部返す（`same_content_basis: "group"`、`same_as_file_id`。条件は一覧と同じ：今の世代・ノイズでない・`plan_id` があれば案の place と dup_copy。照合値の無いファイルなら本人だけ。無い番号は `not_found`）。行から写しを「戻す」ときに、`excluded_together`（50 件まで）に載らない写しも戻すため。`members[{file_id, owner_key, owner_label}]` に構成員ごとの持ち主を返す（組を戻すと、別の持ち主が明示で外したものも戻ることを示すため。第 28 回 中5） |
| `sensitive_owners` | `plan_id?`, `exclude_file_ids?[整数]`（今外しているファイル） | `{plan_id, owners[{owner_key, owner_label, owner_known, owner_place, owner_place_path, total, sensitive, excluded, excluded_by_content, excluded_by_other_owner, returns_if_released, remaining, state(none/some/all)}], owner_count, others{同じ項目}, total, excluded, excluded_by_content, exclude_not_listed}`。持ち主ごとの全件数と外している件数（第 27 回 中6：持ち主のボタンを、読み込んだ一覧ではなく全件から作るため）。`excluded_by_content` は、外していないが外したファイルと中身が同じで事前確認で一緒に外れるもの。持ち主の無いもの（業務の側の資料）は `others`。判定は `sensitive_files` と同じ（使い回す）。`excluded_by_other_owner` は、一緒に外れているもののうち、起点がすべてほかの持ち主（または持ち主の無いもの）にあるもの。`returns_if_released` は、この持ち主の分の除外をやめたら戻る件数（ほかの持ち主の除外で同じ中身が外れているものは戻らない）。`state` が `all` でも `returns_if_released` が 0 なら、この持ち主の側の「外すのをやめる」では何も戻らない（第 28 回 中5） |
| `sensitive_judge` | `file_ids[整数]`, `include_noise?` | `{items[]}`（`sensitive_files` の items と同じ項目）。指定したファイルと、その写しの組だけを判定する（実行の前の確認が使う。画面からは使わない。第 27 回 中7） |
| `plan_place_search` | `plan_id, q`（200 字まで。空白で区切った語をすべて含むもの）, `offset, limit` | `{total, offset, limit, items[{file_id, rel_path, name, size, action(place/dup_copy), dest_path, found_in}]}`。整理案で整理先に置くファイルを、名前・場所・題名・本文・タグの語で探す（`sensitive_files` に出ないファイルを外す入口。探し方は `file_list` の `q` と同じ）。`found_in` は当たった所（`名前・場所`／`題名`／`本文・タグ`）。`dest_path` は `place` のときだけ。`q` が空か整理案がまだ無ければ 0 件 |
| `review_check_files` | `plan_id, level?, last_level?, node_id?, offset, limit` | 整理案の `plan_check_files` があればそれと同じ（この文書の 7 章）。無いときは基盤の読み方で `{total, items[{file_id, node_id, rel_path, name, dest_path, node_path, level, why}], by_level{階層: 件数}, offset, limit}`。`level` を渡すとその階層にじかに置く要確認のファイル（`last_level` 以上の階層ではそれより深いものも）、`node_id` を渡すとそのフォルダとその下。整理案が無ければ `not_found`（「作り直された可能性があります」）。`node_id` がその整理案に無ければ `not_found` |
| `execution_renamed` | `execution_id`（`id` でも可）, `offset, limit` | `{total, offset, limit, items[{src, dst, from_name, to_name}]}`。整理先で名前を変えて置く（置いた）ファイル。操作の記録（`ops`）の複製・移動のうち、予定・実行中・済みで、元と整理先の名前が違うものを読むだけ。実行が無ければ 0 件 |
| `open_result` | `execution_id`, `what?`（`dest` 既定／`mapping`） | `{opened, path}`。`dest` は実行の整理先のフォルダを、`mapping` は対応表の CSV（整理先にあるものを先に、無ければ `DIGGER_HOME/exports` の写し）を開く。開くのは、この調査の実行の記録にある場所だけ。フォルダが無い（取り消した・動かした）・CSV が無い・実行が無いときは `not_found`（CSV は `mapping_export` で作り直せる）。`DIGGER_NO_OPEN=1` では開かずに `opened: false` |

外す起点と、同じ中身で一緒に外れるものは、`preflight`・`sensitive_file_ids`（`same_content_ids` と `same_as_file_id` の組）・`sensitive_owners` で同じ計算を使う（`digger.execute.preflight.exclusion_candidates` / `exclusion_effect`）。対象は、案で整理先に置くもの（place・dup_copy）で今の世代・ノイズでないもの（案が無ければ今の世代のノイズでないファイル）。`exclude_file_ids` に対象でない番号（残すファイル・古い世代）を渡しても、起点にはならない（その番号は対応表で `excluded_by_user` のまま、ほかのファイルを一緒に外さない）。

`sensitive_files` の items：

| 項目 | 意味 |
|---|---|
| `file_id, rel_path, name, size` | ファイル |
| `kind` | `sensitive`（見られる人が限られていそう）か `personal`（個人のフォルダにあっただけ）。一覧の並びと前の版の画面のための区分 |
| `sensitive`・`personal` | 真偽。`kind` と別に、見られる人が限られていそうか（中身が同じ写しで当たったものも真）と、個人の置き場の資料か（持ち主ごとの組はこちらで集める。`kind: sensitive` の個人の資料も入る） |
| `reasons[]` | 利用者に見せる短い文（名前・フォルダ名の語、表の見出し、パスワード付き、中身の分類、個人のフォルダ、調査の対象そのものが個人の置き場、当たったものと中身が同じ写し） |
| `same, same_count` | 中身がまったく同じファイルの組の印と件数 |
| `tier` | `high`／`low`（案件のまとまりに入る契約書・NDA で、名前の語だけで当たったもの） |
| `owner` | 持ち主の名前（NFKC）か `null`。`personal` が偽なら `null` |
| `owner_source` | 持ち主の決め方（行ごと）：`facet`（分析の性質 `owner`）／`analysis`（持ち主を付ける版の分析が、個人の置き場と見て持ち主を決めなかった。`null`）／`path`（前の版の分析・分析が見ていないファイル。道筋から） |
| `owner_known` | 持ち主が分かるか |
| `owner_place` | 置き場の見出し（NFKC。「デスクトップ」「OneDrive」「個人」など。組織名は出さない） |
| `owner_label` | 表示用：分かれば名前、分からなければ「持ち主不明（〈置き場の見出し〉）」 |
| `owner_key` | 持ち主ごとにまとめる鍵（表示名と別）：`owner:〈持ち主のフォルダの上の道筋〉::〈名前〉` か `place:〈置き場までの道筋〉`（第 27 回 中4 で置き場の道筋を含めた：別の置き場の同じ見出し、別の部門の同じ名前の人は別の鍵。第 28 回 中6 から、道筋は走査で読んだフォルダ名のまま（大小文字を区別する媒体の「TeamA」と「teama」は別の鍵）、持ち主のフォルダは置き場より下の同じ名前のもの（上の同じ名前の祖先を基点にしない））。組・ボタンの鍵はこれを使う。中身は決まりなので画面は解かずにそのまま使う |
| `owner_place_path` | 対象（調査の対象の上の置き場を含む）から個人の置き場までの道筋（元の表記）。表示名が同じで鍵が違う持ち主は、`owner_label` の後ろに「（〈道筋〉）」を足して見分ける |
| `same_in_work` | 個人の資料で、業務のフォルダに中身が同じファイルがある（外すと、その業務の側も一緒に外れる） |
| `same_as_personal` | 業務のフォルダの資料で、個人のフォルダの資料と中身がまったく同じ（`kind: personal`、`personal: false`。理由は「個人のフォルダの資料と同じ中身（…）」）。個人の側が写し（`dup_copy`）や整理案に入らないもので、業務の側が置く 1 件になっていても出す（第 27 回 高6） |
| `excluded_together[]`, `excluded_together_count` | このファイルを外すと、事前確認で一緒に外れる中身が同じファイルの番号（50 件まで）と件数 |
| `action, dest_path` | `plan_id` を渡したとき：置き方と置き場所 |

持ち主は、分析の性質 `owner`（第 25 回）があればそれ。分析の版（meta の `owner_facet_version` が 26 以上）がそのファイルを
個人の置き場と見て `owner` を付けなかったときは `null`。それ以外は道筋から：個人の置き場（`digger/personal.py`：「個人」「個人用」
「個人フォルダ」「私用」「プライベート」「自分用」「private」「personal」、「OneDrive」「OneDrive - 〈組織名〉」（区切りの違いもそろえる）、
デスクトップ、対象の中の「Users」、前の版から見ていた「My Documents」「マイドキュメント」）の直下のフォルダ名で、OS・クラウドの既定の名前・一時や作業用の
置き場でないもの。OneDrive の中は持ち主を決めない。ほかのファイルに `owner` があるかどうかでは変わらない。
調査の対象のフォルダそのもの（かその上）がデスクトップ・個人の OneDrive・個人用のフォルダなら、中の資料はすべて個人の資料
（`root_personal: true`。理由は「個人の置き場（調査の対象の「〈置き場〉」）にあった資料」）。対象の上は英語の「private」
「personal」や「My Documents」も見る。OS のフォルダ（macOS の「/private」とその下の /private/tmp・/private/var）は、
絶対パスの先頭の位置で見分けて当てない（第 27 回 高2）。Windows の形のパス（「C:\…」）はどの OS でもそのまま分ける。

個人由来の判定は `digger/personal.py` に共通にしてある（第 27 回 中3。分析・整理案・確認で同じ集合にするため）：

```python
from digger import personal
prefix = personal.root_prefix(調査の対象の絶対パス)          # 調査ごとに 1 回（対象そのものか、その上が個人の置き場なら並び）
o = personal.origin(rel_path, prefix, private_facet=分析の personal=private があるか, owner_facet=分析の owner か None)
o.personal     # 個人由来か（実行の前の確認で「個人の資料」に入るものと同じ）
o.source       # "facet"（分析の性質）/ "path"（道筋の中の個人の置き場）/ "root"（調査の対象が個人の置き場）/ None
o.place, o.place_path, o.owner   # 置き場の見出し、対象から置き場までの道筋、持ち主（分からなければ None）
personal.is_personal_file(rel_path, prefix, private_facet)   # o.personal だけ
personal.owner_key(rel_path, owner, prefix)                  # sensitive_files の owner_key と同じ鍵
```

## 4. 拡張点

### 4.1 API：`digger/<pkg>/api.py`

`pkg` は `analyze` `plan` `execute`。モジュールがあれば起動時に読み込む。無ければ黙って飛ばす。
import で失敗したら `app_info.extension_errors` に出る（基盤のメソッドは動き続ける）。

```python
# digger/analyze/api.py
from digger.errors import ApiError

def analyze_status(ctx, params):
    ctx.require()                      # 調査が開いていなければ no_session
    row = ctx.conn.execute("SELECT MAX(id), MAX(finished_at) FROM analysis_runs").fetchone()
    return {"last_run": row[0], "finished_at": row[1]}

def run_analysis(ctx, params, progress):
    conn = ctx.conn                    # ジョブのスレッドではジョブ専用の接続
    ids = [r[0] for r in conn.execute("SELECT id FROM current_files WHERE noise IS NULL")]
    progress.update(phase="analyze", total=len(ids), label="分析")
    for i, fid in enumerate(ids, 1):
        ...                            # features / groups を書く
        if i % 500 == 0:
            conn.commit()
            progress.update(done=i, current=str(fid))
            progress.check()           # 中止要求なら JobCancelled（確定の直後に呼ぶ）
    conn.commit()
    return {"files": len(ids)}

def session_state(ctx):              # 任意。session_state.extensions.analyze に入る
    return {"analyzed": ctx.meta("analyzed_at") is not None}

METHODS = {"analyze_status": analyze_status}
JOBS = {"analyze": run_analysis}
SESSION_STATE = session_state
```

- メソッドの関数：`fn(ctx, params: dict) -> JSON にできる値`。失敗は `ApiError(code, 日本語 1 文)` を投げる。
- ジョブの関数：`fn(ctx, params: dict, progress) -> JSON にできる値`。画面からは `job_start {"kind": "analyze"}`。
- 基盤と同じ名前のメソッド・ジョブは登録しない（`extension_errors` に出る）。
- 引数の取り出しは `digger.api` の `_int` `_str` `_bool` `_page` `_safe_rel` を使ってよい（`bad_params` を投げる）。

### 4.2 CLI：`digger/<pkg>/cli.py`

```python
# digger/analyze/cli.py
from digger.cli_support import open_session, print_json, run_job

def register(sub):
    p = sub.add_parser("analyze", help="分析する")
    p.add_argument("--session", required=True)
    p.set_defaults(func=_cmd)

def _cmd(args) -> int:
    ctx = open_session(args.session)   # Api を作るので拡張の JOBS も使える
    try:
        print_json(run_job(ctx, "analyze", {}))   # 標準エラーへ進捗
        return 0
    finally:
        ctx.close()
```

`python -m digger analyze --session s-...` で動く。`ApiError` は `__main__` が受けて終了コード 1。

### 4.3 ctx（`digger.context.Context`）

| 名前 | 意味 |
|---|---|
| `ctx.conn` | 台帳の接続（sqlite3.Row）。ジョブのスレッドではジョブ専用、それ以外は API 用 |
| `ctx.require()` | 調査が開いていなければ `ApiError("no_session")` |
| `ctx.root` / `ctx.session_id` | 対象フォルダの絶対パス / 調査 ID |
| `ctx.meta(key)` / `ctx.set_meta(key, v)` | 台帳の meta（確定は呼んだ側） |
| `ctx.abs_path(rel)` | 相対パス → 絶対パス。外に出るなら `outside_root`。Windows では長いパスに `\\?\` を付ける |
| `ctx.root_risks()` | 危ないルートの判定（実行の前に見る） |
| `ctx.jobs` | JobManager（`running()` など） |
| `ctx.api` | Api（`methods` `job_kinds`） |

### 4.4 progress（`digger.jobs.Progress`）

`update(phase=, done=, total=, current=, label=)`、`add_failed(n=1)`、`check()`（中止なら JobCancelled）、
`cancelled`。`phase` に `digger.jobs.PHASE_LABELS` に無い名前を使うときは `label` を渡す。

### 4.5 台帳

- 1 調査 1 ファイル：`DIGGER_HOME/sessions/<調査ID>.sqlite`（WAL）。設計 2.2 の表はすべて `schema.sql` が作る。
- **今回の走査で見つかったものだけを見るときは `current_files` / `current_folders` ビューを使う**
  （`files` には前の世代の行と `reason='not_found_during_scan'` の行が残る）。
- 本文は `extracts.text`（上限 `text_limit_chars`）、位置は `segments_json`、疑いは `warnings_json`。
  `extracts.status != 'ok'` のファイルは本文が無いか不完全。`warnings_json` に `truncated`（上限で切った）や
  `too_short` がある。分析で本文を使うかはそちらで決める。
- 群は `groups(kind, gkey)` が一意。基盤は `kind='dup'`（gkey = SHA-256）だけを書く。走査のたびに、同じ gkey の群は
  id・`user_name`・`status` を残したまま中身を書き直し、無くなった群は消す。ほかの kind には触れない。`group_members.role` は `rep` / `member`。
- 大量に書くときは `digger.ledger.BatchCommitter(conn, on_commit=progress.check)` を使い、`tick()` と最後の `flush()`。
  既定は 500 行か 2 秒ごとに確定。
- 列を足すとき：`schema.sql` を直し、`digger/ledger/migrations.py` の `SCHEMA_VERSION` を上げ、`MIGRATIONS[旧版]` に
  ALTER の関数を足す。古い台帳は移行の前に `<名>.sqlite.v<旧版>.bak` に複製される。新しすぎる台帳は開かない。

### 4.6 既定値（`digger/defaults.py`）

既定値（設計 9.1）はすべて `DEFAULTS` にある（後続の担当の分も先に入れてある）。コードに直書きしない。
調査ごとの上書きは `rules` 表（`thresholds` に JSON オブジェクト、または `folder_cap` `fiscal_year_start_month`）。

```python
from digger import defaults
s = defaults.effective(ctx.conn)      # 既定値 + rules
cap = s["folder_cap"]
```

### 4.7 ログ

```python
from digger import logs
log = logs.get("analyze")
log.info("分析を開始：調査 %s", ctx.session_id)
```

ログに本文・題名・抜粋を書かない（パス・理由コード・件数・例外は書いてよい）。

## 5. 環境変数

| 名前 | 意味 |
|---|---|
| `DIGGER_HOME` | 置き場所（台帳・ログ・一時ファイル・出力）。既定は Windows `%LOCALAPPDATA%\Digger`、macOS `~/Library/Application Support/Digger`、ほか `$XDG_DATA_HOME/Digger`（既定 `~/.local/share/Digger`） |
| `DIGGER_NO_OPEN=1` | エクスプローラーや関連付けアプリを開かない（試験用） |
| `DIGGER_DISABLE_DEVSERVER=1` | 開発用 HTTP を起動しない |

## 6. まとまり（判定の担当：`digger/analyze/`）

画面の「まとまり」（設計 9.3）と分析ジョブ。実装は `digger/analyze/api.py`。どのメソッドも調査を開いていることが前提
（無ければ `no_session`）。

### ジョブ

| kind | params | 結果 |
|---|---|---|
| `analyze` | なし | `{run_id, files, groups, unanalyzed, unclassified_count, term_only_count, unapplied_overrides[], applied_overrides, boilerplate_lines, excluded_dev_files, facets, model, scan_generation, seconds, diff}`（`excluded_dev_files`＝開発用として判定の対象から外したファイルの数、`facets`＝file_facets に書いた行の数）。走査が終わっていなければ `bad_params`。台帳だけを読み（原本は読まない）、最後に 1 回で確定する（中止なら何も書かない）。ルール・修正の変更後の再分析も同じジョブ。 |

進捗の phase：`analyze_features` → `analyze_sketch` → `analyze_groups` → `analyze_describe` → `analyze_write`。

### メソッド

| メソッド | params | 戻り値の要点 |
|---|---|---|
| `group_summary` | なし | `kinds.<kind>.{label, groups, files, confirmed, dismissed, candidates, candidate_files}`（`groups` `files` は候補を除く。候補の群の数とファイル数は `candidates` `candidate_files`。設計 4.1・旧 8.11 で追加）、`file_count` `noise_count` `analyzable_count` `unanalyzed` `unclassified_count` `term_only_count`、`analysis.{run_id, finished_at, stale_reason, unapplied_overrides, model}` |
| `group_list` | `kind`, `filter.{status: active(既定。無効と候補を除く)/auto/confirmed/dismissed/candidate(候補。設計 4.1・旧 8.11)/any, q, file_id, min_files}`（filter の中身は params 直下でも可）, `sort: file_count(既定)/name/total_bytes/id/status`, `order`, `offset`, `limit` | `{total, items[]}`。item：`id kind kind_label gkey name auto_name user_name status status_label layer(group/candidate。8.11) file_count total_bytes strength strength_label evidence_text reps[{file_id, rel_path, name}]`（dup は `reclaimable_bytes` も） |
| `group_detail` | `id`, `offset`, `limit` | 一覧の item に加えて `evidence`（群の根拠 JSON）、`members[]`（`file_id rel_path name ext size mtime file_key role source evidence evidence_text strength strength_label extract_status warnings unanalyzed_reason excerpt excerpt_missing_reason`、版違いは古い→新しいの順）、`member_total`、`overrides[]`、`allowed_actions[]`。`evidence.count` は文（`evidence.text`）に埋めた件数で、外す・入れる・まとめるの修正を当てた時点で、文の件数（番号の群は番号のある場所の内訳も）を今の構成員の数に合わせて書き直す（再分析を待たない） |
| `group_edit` | `action`, `group_id` ＋ 下記 | `{override_ids[], unapplied[], group}`。修正を記録し、台帳だけで群を作り直す（分析はやり直さない） |
| `group_create` | `kind`（series／case／template）, `file_ids`（2〜1000 件）, `name?`, `overlap?`（move＝同じ種類のほかのまとまりから外す。series・template の既定／keep＝そのまま。case の既定） | `{override_ids[1], unapplied[], group}`。利用者が作るまとまり（F8）。修正の記録（action=`create`、gkey は `user:…`）なので分析をやり直しても作り直され、状態は confirmed。名前の変更・入れる・外す・無効は `group_edit`、取り消しは `override_undo`（作った後にそのまとまりへ付けた修正も一緒に取り消す） |
| `override_list` | `active_only`, `offset`, `limit` | `{total, items[{id action action_label kind gkey group_name file_key file_path payload created_at active unapplied_reason}], unapplied_count}` |
| `override_undo` | `id` | `{undone, unapplied[]}`。取り消した修正は消さずに `active=false` で残る。`group_create` の記録を取り消すと、その後にそのまとまり（同じ gkey）へ付けた修正も `active=false` になる |
| `rules_get` | なし | `{rules, defaults, effective, ignored[], retired[], stale_reason}`（`retired`＝外した設定で、書かれていても読み捨てるもの。今は `pair_model`。保存は拒まず、分析がログに警告を残す） |
| `rules_set` | `rules: {キー: 値}`（値 null でそのキーを消す） | `rules_get` と同じ＋`needs_reanalysis`。キー：`identifier_exclude` `identifier_patterns`（正規化後の名前・本文に当てる正規表現。グループ 1 があればそれを識別子に） `generic_names` `term_stoplist`（文字列の配列）、`thresholds`（`defaults.py` のキー → 値）、`fiscal_year_start_month`、`folder_cap`。反映には `analyze` ジョブが要る |
| `analysis_runs` | `offset`, `limit` | 分析の履歴（新しい順） |
| `analysis_diff` | `run_id`（省略で最後） | `{run_id, summary, diff}`。diff：種類ごとに `added_members removed_members new_groups removed_groups examples[{change, change_label, gkey, group, file_id?, path?}]`（例は最大 50）と `changed` |
| `export_pred` | `path`（省略で `DIGGER_HOME/exports/<調査ID>_pred.csv`。対象フォルダの中は不可） | `{path, rows, bytes}`。評価用の予測 CSV（設計 9.2、UTF-8 BOM）。候補は `series_candidate` `case_candidate` `template_candidate` の列（`\|` 区切り）にだけ出す（候補の層。設計 4.1・10 章）。定期の記録（kind=record）は `periodic_group`（確かな層、`P<id>`）と `periodic_candidate`（候補）の列 |

`group_edit` の action：

| action | 追加の params | 意味 |
|---|---|---|
| `exclude` | `file_id` か `file_ids` | 群から外す |
| `include` | `file_id` か `file_ids`、任意で `from_group_id` | 群へ入れる（`from_group_id` を付けると元の群から外す＝移す） |
| `merge` | `other_group_id`（同じ種類） | other を group へまとめる。other は `dismissed` で残る |
| `dismiss` / `confirm` | なし | 無効にする／確定する |
| `adopt` / `reject` | なし | 候補（status=candidate）を採用する／「違う」とする。`confirm`／`dismiss` の別名（設計 4.1・旧 8.11）。採用すると status=confirmed になり、まとまりの層に上がる。既存のまとまりを広げる候補（根拠に `extends`＝まとまりの gkey。`group_list`／`group_detail` に `extends{gkey, name, added}`）は、採用するとそのまとまりに合流する（足すファイルが入り、まとまりは confirmed、候補は dismissed＝根拠「利用者が採用し、まとまり『X』に合流しました」）。それ以外の候補は採用後の根拠の強さを「利用者が採用」にし、「確認が要ります」を外す。一括で採用する操作は無い |
| `rename` | `name`（空文字で利用者の名前を消す） | 名前を変える |

`group_detail` の `allowed_actions` は、候補の群では先頭に `adopt` `reject` が付く。完全重複（dup）は `rename` と `confirm` だけ。無効の群に許すのは `dismiss` と `rename` だけ（先に無効を取り消す）。

### session_state の extensions.analyze

`{analyzed, last_run_id, finished_at, stale_reason, unapplied_overrides}`。`stale_reason`：`not_analyzed`／
`rescanned`（前回の分析の後に走査した）／`rules_changed`（ルールが変わった）／null（最新）。

### 台帳の読み方（整理・画面の担当向け）

- 最終の群は `groups`（kind, gkey, auto_name, user_name, status, evidence_json, file_count, total_bytes, run_id）と
  `group_members`（group_id, file_id, role=rep/member, evidence_json, source=auto/user）。修正はすでに当たっている
  （外したファイルは無い、入れたファイルは source=user、まとめられた群と無効の群は status=dismissed）。
  **status=dismissed の群は使わない。名前は `user_name` があればそれ、無ければ `auto_name`。**
- **候補の層（設計 4.1）**：status=candidate の群は「手がかりが 1 つだけ」の結び付き。画面では種類ごとに
  「候補（確認が要ります）」として、まとまりとは別の一覧に出す。**整理案の軸・未分類の数え方・群の件数には使わない**
  （`plan/facets.py`・`inventory.py`・`api.py` の未分類の絞り込みは候補を除く）。候補の gkey は `cand:` で始まる。
  候補の根拠の強さは最大でも weak（弱い）。利用者が採用（confirm）すると status=confirmed になり、まとまりとして使う。
- 種類 `case` の画面の名前は「同じ番号・名称を持つ資料」（設計 4.1・旧 8.11。`kind` は `case` のまま）。まとまりになるのは、番号が
  ファイル名・フォルダ名・題名にあるか、本文で項目名（番号・No・コード・型番など）の直後にあるもの。本文の中にだけ
  出る番号、項目名つきの名称（件名・工事名など）の一致、名称を含むフォルダの配下は候補。
- 根拠の強さ（設計 4.1・旧 8.11）：strong（強い）は独立した根拠が 2 つ以上（名前と内容、番号が名前とフォルダの両方など）。1 つなら
  medium（中）。群の根拠の文には、一致したものと一致していない（確かめていない）ものを両方書く。
- `gkey` は再分析で変わらない安定キー（series：名前キー、case：識別子の比較用キー、template・名前の違う series：
  代表のファイルの file_key、term：語、dup：基盤の gkey）。`groups.id` は (kind, gkey) が残る限り変わらない。
- 1 ファイルは series・template にそれぞれ高々 1 群（利用者の include を除く）、case は複数の群に入りうる。
  dup の写しは、元が入った series・case・template の群にも入る（根拠は「SHA-256 が一致」）。
- 根拠 `evidence_json`：`{type, strength(certain/strong/medium/weak), strength_label(確実/強い/中/弱い), text, ...}`
  （利用者がまとめた群から来た構成員は、その記録との配列）。`text` は画面にそのまま出せる日本語。
- 自動の結果（修正を当てる前）は `analysis_auto_groups` / `analysis_auto_members`（判定の担当が足した表。
  `CREATE TABLE IF NOT EXISTS` で作るので SCHEMA_VERSION は上げていない）。修正の当て直しはここから行う。
- 特徴は `features`（file_id, name_norm, name_key, name_generic, version_json, dates_json, identifiers_json,
  terms_json, skeleton_json, sketch（bottom-k、`<I` の並び）, body_len, rule_hash）。今回の走査に無いファイルの行は消す。

### ファイルの性質（ファセット）：表 `file_facets`（台帳の版 2 で追加）

`file_facets(file_id, facet, value, label, score, source, run_id)`、主キー (file_id, facet, value)。分析のたびに全部を
書き直す（run_id はその分析の `analysis_runs.id`）。1 ファイルに同じ種類の値が複数ありうる（score の高い順に使う）。
読むときは `digger.analyze.facets` を使う：`load(conn, facets=None) -> {file_id: [Facet(facet, value, label, score, source)]}`、
`values(conn, facet, min_score=0) -> [{value, label, count, score}]`（件数の多い順）、`summary(conn) -> {facet: {values, files}}`。

| facet | value | label | 作り方（describe.py） |
|---|---|---|---|
| `doctype` | 正規の種類名（「見積書」「議事録」「メール」「写真・画像」…） | 同じ | 名前 → 題名 → 本文の最初の行 → 様式の項目名の順に辞書で当てる。メールは件名によらず「メール」 |
| `party` | 寄せた名前（敬称・法人格を除く：「青嵐運送」） | 見せる名前 | 法人格（株式会社・㈱…）か敬称（様・御中・殿）付きの名詞のまとまり。人名・部署名は除く。一度見つけた名前は他のファイルの名前・題名でも当てる（0.6）。自分の会社（多くの文書に他の相手先と一緒に出る名前）は 0.3 に下げ、主の相手先にしない。多く出る名前から決め、一緒に出るのが先に決めた自分の会社だけの名前は相手先のまま（第 10 回：自分の会社の文書に必ず出る 1 つの得意先を自分の会社と見ていた）。第 11 回で足した出どころ：敬称の前の空白を越えた名前（「生協しらかば 御中」。人の呼び方・役職の付く名前は除く）、行の頭の欄（得意先・取引先・宛先・差出人・発行元・提出先など）の値（source=`field`、0.6）、相手先の番号（英字＋数字の鍵が 2 か所以上で同じ名前と対になり、鍵も名前も別の相手と対にならないもの。その鍵を持つファイルに付ける。source=`code`、0.6）、分かった名前をフォルダ名で当てたもの（source=`folder`、0.5）。自分の会社の判定は文書の中身（名前・題名・本文・欄）の出どころだけで数える。設定 `PARTY_HINT_ONLY` に挙げた出どころは party にせず party_hint に回す（既定は空）。第 12 回：差出人・発行元・発行者の欄は向きが分からないので source=`field_from`（0.5）に分け、主の相手先は宛先側の欄（`field`）を先にする。相手先の番号はファイルの番号か、パスを英数字で区切った語と完全に同じときだけ当てる（「XAB1234」に「AB123」を当てない）。分かった名前がフォルダ名の区切りの 1 つの全体でなく一部に当たっただけのもの（「旧〇〇製品互換」）は party にせず party_hint（source=`folder_part`）にする。自分の会社の判定では、一緒に出る相手を先に決めた自分の組織以外に限って割合を数える（自分の組織の文書にくり返し出る 1 つの取引先を、別の相手が 1 件同席しただけで自分の組織にしない） |
| `period` | `FY2025`（年度）、`2025-H1`/`2025-H2`（年度の上期・下期）、`2025-Q1`（四半期）、`2025-07`（年月。日付は年月に丸める）、`2025`（暦年） | 「2025年度」「2025年7月」 | 名前（0.9）→ フォルダ名（0.7）→ 題名（0.7）に書かれた対象期間。どれも無いときだけ更新時刻の年月（source=`mtime`、0.2、label に「（更新時刻）」）。2 桁年などの仮定を含むものは 0.6 |
| `project` | 案件番号の比較用キー（case 群の gkey と同じ作り方）か、案件名だけの群は `n:<gkey>` | 番号の表記・案件名 | 役割が案件の番号（`PJ-` などの頭、「案件番号」「工事番号」の後ろ）。案件の群（役割が案件か不明の番号で、番号に構成員の更新年の前後 3 年の年が入るもの。品番・設備番号は除く）の構成員にも付ける（自分の名前・題名に番号があれば 0.85、群からは 0.7、source=`body`／`group`）。**所属の候補**（設定 `project_candidates`、既定は入）：score 0.7 以上の案件を種に、番号の無い資料へ score 0.7 未満の値を足す。版違いの群の仲間（0.65、source=`near:series`）、案件の資料が集まった意味のある名前のフォルダ（0.55、`near:folder`）、主の相手先が同じで話題の語と時期（前後 120 日）が近いもの（0.3〜0.6、`near:party`）。短い期間に種類の違う資料が集まった意味のある名前のフォルダ（番号の無い事柄、value＝`e:<フォルダ>`、0.45、`near:event`。第 10 回で既定を入）。置き場をまたぐ件の結び付き（0.3〜0.45、`near:link`。第 10 回で既定を入）：文書ベクトルの語の近さに、相手先（`party_hint` の寄せも数える）か時期の一致を足したもの。語の近さが低くても（0.12 以上）、珍しい事柄の名前の句（名前・題名・見出し・本文の頭・フォルダ名の複合語で、全体で 6 件か 1% 以下・2 か所以上のフォルダに出るもの。片方では名前・題名・見出し・フォルダ名に出ること）と相手先が合えば結ぶ。句と時期なら語の近さ 0.20 以上で結ぶ。句だけでは結ばない。日付だけの名前のファイル（日報の 1 回分）と定期の記録は受け手にしない。受け手にしないもの（第 11 回）：名前に様式・書式・雛形・記入例・記載要領・書き方・手引・マニュアル・見本などがある文書（第 12 回から、名前の区切りの 1 つがその語で終わるときだけ。「流量計マニュアル切替工事」は除かない）、文書の種類が日報・週報・月次報告の文書、件の側に同じ種類で互いに無い固有の語を持つ文書がある文書（同じ様式を別の部署・相手先が埋めたもの）。句と時期で結ぶのは語の近さ 0.20 以上、句と相手先は 0.12 以上。第 12 回：2 つ以上の案件を挙げる文書（台帳・一覧）は件の構成員（種）にしない（所属の候補 near:series・near:folder・near:party の種にもしない）。確かな定期の記録（候補でない record の群）は、番号の無い事柄（near:event）・所属の候補・結び付きのどれにも入れない。事柄を件に寄せるときも、同じ様式を別の部署・相手先が埋めた文書があれば寄せない。件の近さは件の重心（構成員の文書ベクトルの平均）との内積で測り、候補は語・句の索引（200 を超える件に出る語は使わない）で絞る（10 万件で件の組を全部比べない）。件の相手先は相手先のある構成員の半分以上に出るものだけ。句には辞書の切れ目をまたぐ複合（長い名詞を短い単位に分けた連なりの部分列）と、行の頭の件名・表題・議題の欄の値も入れる。手がかりは 1−Π(1−s) で合わせ上限 0.69。2 つ以上の案件を指すファイルには付けない。まとまり（群）にはしない。0.5 未満は要確認として扱う |
| `number` | `<役割>:<キー>`（`invoice:INV20261203`） | 「請求番号 INV-2031-0777」 | 案件以外の番号。役割＝invoice/estimate/order/contract/delivery/meeting/number（不明）。頭（INV・PO…）か直前の項目名で決め、分からなければ持っているファイルの文書の種類の多数で決める（**追加**） |
| `dept` | 比較用の名前 | 見せる名前（「総務課」） | フォルダ名（先頭の番号を除く）が部署の形（部・課・室・係・センター…）か業務の分野の語（総務・経理…） |
| `tag` | 語（単語か名詞句） | 同じ | 下記。source は `<kind>:<場所>`（kind＝topic/party/doctype/dept、場所＝name/title/heading/body）。score は 0.4〜1（そのファイルの中での順位）。部署のタグはフォルダ名だけから取ったものは出さない。自分の組織（相手先の判定で自分の会社とみたもの、OneDrive の「OneDrive - 組織名」）はタグにしない（party には 0.3 で残す）。英字の語は「ZAICO-LINK」のようにハイフンでつないだ固有名も 1 語にする。タグは「その文書が何か」を表す語に限る：名前・題名・見出し（題名の無い文書の本文の最初の行。場所＝`heading`）の語と、本文で 2 回以上出て、ほかの文書の 5% 以下にしか出ない語。本文に 1 回だけ出た語、表（xlsx・csv）の中の値、本文で触れた書類の名前、振込先の銀行・支店は出さない。本文の定型の段落（個人情報の取扱い・免責・注意事項・お問い合わせ・振込先・※の注意書き・署名の連絡先）は、タグと主題の材料にしない。ほかに事実のタグ（source=`<kind>:fact`）：番号・型番（`number`、0.75）、名前・題名・本文の日付の年度「2025年度」（`period`、0.5。更新時刻からは付けない）、案件名（project の値の案件名、`case`、0.8） |
| `state` | `mail`／`unreadable`／`empty` | 「メール」「読取不可」「空ファイル」 | ファイルの状態（タグにしない。主題・フォルダの材料にしない）。メールは拡張子（eml・msg。0.9、source=`name`）、読取不可は抽出が暗号化・破損・失敗（1.0、source=`extract:<状態>`）、空は 0 バイト（1.0、source=`size`）。画面と書き出しではタグと並べて見せる |
| `party_hint` | 寄せた先の相手先（`party` の value） | 「別の書き方 → 相手先」（「sp-kitakami → ショッピングプラザ北上」） | 第 10 回。フォルダ名・ファイル名の区切りに出る相手先の別の書き方（ローマ字・頭文字・半角カナ・語の抜けた名前）と、相手先の名前どうしの寄せの候補。読み（辞書の全ての見出しの読みをローマ字にしたもの）と表記の部分が並びで合い、珍しい部分の重みの半分以上が合い、2 位の相手先との差が 0.2 以上のときだけ（地名だけ・辞書の普通名詞だけ・自分の組織とも合うものは寄せない）。score は 0.4 × 合った割合、source=`alias`。**相手先（party）は変えない**。画面で確かめてもらう候補で、置き場をまたぐ件の結び付き（`near:link`）の「相手先が同じ」にだけ使う |
| `name_hint` | 名前の候補 | 同じ | 名前が意味を持たないファイル（data (22)、検索結果 (24)、文書1、新規…）の、題名（0.6、source=`title`）か本文の最初の行（0.4、`heading`）から作った名前の候補。名前は変えない（整理案・画面で「名前の候補」として出すため） |
| `function` | 既定（`topic_method=org`）：`org:<鍵>`（その組織のフォルダの最上位の名前の鍵。「04.総務部」→ `org:総務`）か、フォルダが中身で分かれていない置き場では `grp:<鍵>`（中身のまとまりの名前の鍵）。`topic_method=dictionary` では分野の id（`hr`・`finance`…。taxonomy.py） | 元の部署名（「総務部」）・まとまりの名前 | 業務の分野（最上位）。下記「分野・主題の決め方」。source は `folder`（自分の置き場の最上位のまま）／`neighbor`（中身・群で別の最上位へ動かした）／`cluster`（中身だけで作った最上位）。score は 1 位の点 ÷ 点の合計（自分の置き場のままなら 0.55 以上）。1 ファイルに 1 つ。**追加** |
| `subject` | `<function の値>_<主題の名前の鍵>`（整理の担当の約束：function の値で始まる）。`topic_method=dictionary` では主題の id（`hr_training`…）か `t:<キー>` | 主題の名前（元のフォルダ名・辞書の主題の名前・特有の名詞句） | 業務の主題（最上位の中のまとまり）。source は `cluster`。score はまとまりの中の近さ（0.5〜1）。最上位と同じ名前になるもの・3 件未満で近いまとまりの無いもの（2 件でつながり 0.3 以上のものは主題にする）・名前の手がかりの無いまとまり・兄弟の名前と見分けられないまとまりには付けない。**追加** |
| `topic` | `t:<キー>` | 話題の名前（群の中で特徴的な語） | 名詞のまとまりの TF-IDF で近いファイルを平均連結でまとめたもの（topics.py）。3 件以上の群だけ。`topic_method=dictionary` のときだけ（既定の org では主題のまとまりがこれに当たるので出さない）。**追加** |
| `personal` | `private`／`temp`／`download` | 「個人用のフォルダ」など | フォルダ名（個人・私用・tmp・作業用・ダウンロード…）。個人の OneDrive（「OneDrive - 〈組織名〉」）とデスクトップも `private`（点 0.7）。部署などの下のローマ字の人の名前のフォルダで、同じ名前が別の親の下にもあるか中が雑多なもの（種類が 2 つ以上・名前キーが 3 つ以上でどれも半分に届かない）も `private`（点 0.6）。その名前は分野・主題の名前にしない。印だけで、判定の対象からは外さない |
| `sensitive` | `personal_list` | 「個人の情報の一覧」 | 表（Excel・CSV）の中身の形：見出しに名前の列（氏名・フリガナ…）と個人の列（社員番号・住所・電話・メール・生年月日・給与・健康…）があり、名前と個人の列の埋まった同じ形の行が 3 行以上。点は強い列（住所・生年月日・給与・健康など。表の題の語も可）で 0.7〜0.9、番号・連絡先だけなら 0.5〜0.6。内線・座席の列があり個人の列が連絡先だけの社内の一覧は当てない。名前か題名に人の一覧の語（名簿・連絡先・連絡網・住所録・勤務表・出勤簿）があり、名前の列のある表（名前の欄の埋まった行が 3 行以上）も当てる（点 0.5）。1 人分の欄・空の様式・名前と業務の列だけの表は当てない |
| `system` | 理由（`package`/`vcs`/`cache`/`env`/`build`/`code`/`devdoc`/`asset`） | 「外から入れた部品（開発用）」など | 業務の資料でないもの（nonbusiness.py）。source は `path:<判定の元になったフォルダ>`。**このファイルは判定の対象から外す**（まとまり・候補・タグに入らない。`rules.thresholds.exclude_dev_files=false` で外さない） |

source の値：`name`／`path`／`title`／`body`／`mtime`／`path:<フォルダ>`（system）／`<kind>:<場所>`（tag）／
`group`（案件の群から）／`near:series`・`near:folder`・`near:party`・`near:event`・`near:link`（project の所属の候補）／`alias`（party_hint）／`field`・`code`・`folder`（party。第 11 回）／`field_from`（party。第 12 回）／`folder_part`（party_hint。第 12 回）／`cluster`（話題のまとまりから）／`neighbor`（同じ群・同じフォルダのファイルから）／`user`・`user_group`（利用者の群の修正から）。

分野・主題の決め方（orgtopics.py。研究の担当の方法 `review/research_subject.md` 5 章。生成 AI・外部の辞書は使わない）：
1. 文書の入力：名前・題名（無ければ本文の 1 行目）2.0、見出し 1.0、表の列見出し 1.5、本文の冒頭 600 字 1.0、それ以降 0.5 の名詞と
   隣り合う 2 語の複合語の TF-IDF（全体の半分を超える文書に出る語は捨てる）。タグと違い、定型の段落・人名も入れる。
2. 元のフォルダの意味のある名前（個人の根と持ち主・ダウンロードなどの仮置き・old などの控え・年月・共有／資料／メモなどの一般の名前を
   飛ばす。番号の接頭辞・「部」「課」を外した鍵で寄せる）の 1 段目を教師にする（仮置き・控えの下は重み 0.5、部署の直下の雑多な場所は 0.6）。
   教師が 3 件以上かつ教師全体の 6% 以上の名前が最上位の候補。
3. 教師を 1 件ずつ抜いた kNN の正解率が偶然をほとんど超えない（κ < 0.25）なら、置き場のフォルダは中身で分けられていないとみなし、
   主題を先に作って主題の重心をまとめ、最上位を中身から作る（`grp:`）。
4. 最上位：近い教師 5 件の票と、最上位ごとの重心（1 件抜き）を半々に混ぜ、自分の置き場の最上位に 0.5×重みを足す。版違い・写し・案件の群で
   ならす（3 回くり返し、2 回目からは重心に教師でないファイルも入れる）。票には「辞書の主題 → 最上位」の分布（その組織の教師で数えたもの）を
   0.2 の重みで足す（語の重ならない同じ業務の文書を、その組織でその業務の教師が多い最上位へ）。
5. 主題：最上位ごとに、近さ＋同じ 2 段目の元フォルダ（0.3）・同じ名前の元フォルダ（0.2）・版違い・写し（0.2）・案件（0.5）・
   同じ辞書の主題（0.1。中身だけの場合は使わない）のつながりで平均連結の階層クラスタリング。粒度は大きさの目標（`topic_subject_size`、既定 5 件）に近いものを自動で選ぶ。
6. 名前：構成員の過半が共有する元フォルダの名前 → 過半が同じ辞書の主題（subject.py）→ 特有の名詞句 → 過半に届かない辞書の主題 →
   2 件以上に出る句・1 件の辞書の主題。中身を言わない名前は使わない：「その他」「資料」などの一般の名前、期間の語と数字だけの名前
   （「上期」「2024年度」「6月末」）、切り口だけの名前（末尾が「別」「ごと」「毎」）。候補が無いまとまりと、候補がどれも兄弟の名前と
   包含しあうまとまりは主題にしない（「その他（N）」「受入（2）」のような名前を出さない）。
語の番号は文字列の crc32（起動ごとに変わらない。同じ台帳なら何度分析しても同じ結果）。
10 万件では全ペアの近さを持たない（語の転置索引で近いファイル 20 件だけ。大きい最上位の主題は近いファイルとつながりの辺だけで併合）。

設定（`rules_set` の `thresholds`。反映は再分析）：
- `topic_method`：`org`（既定。上の方法）／`dictionary`（語の辞書 subject.py だけ。前の動き）。
- `topic_top_split`：`dept`（既定。最上位は元の部署・業務のフォルダから）／`content`（フォルダを使わず中身のまとまりで最上位を作る）。
- `topic_move_misc_files`：`true`（既定）／`false`（部署の「資料」「メモ」など雑多な場所のファイルは、中身が他部署のものでもその部署に残す）。
- `topic_subject_size`：主題の大きさの目標（既定 5。小さいほど細かく分ける）。
- `topic_weak_fit_review`：`true`（既定）／`false`（主題の名前が中身を言っていない（名前の語がファイルの句・元フォルダ・辞書の主題と重ならない）うえ、つながりが弱い（0.15 未満）ファイルの主題の点を 0.45 に下げる＝要確認の側。整理の側は置き場所を変えずに要確認にする）。
- `topic_fallback_dictionary`：`false`（既定）／`true`（上の方法で割り当てのないファイルに辞書の分野・主題を付ける）。
- 埋め込み：使わない（第 21 回に差し込み口 `orgtopics.mix_dense` も外した。リリースは学習済みモデルを使わない）。

語の辞書（subject.py。`topic_method=dictionary` のとき、または名前の候補）：分類体系 taxonomy.py（分野 19、主題 151。業種によらない業務の言葉で、主題ごとに説明と手がかりの語）の
語を、題名（1.5）・表の列見出し（1.5）・本文の冒頭 300 字（1.0）とその後（0.5）・名前（1.2、本文を読めたら 1.0）・フォルダ名（0.6）と照合する。
1 つの場所から 1 つの主題に入る点は飽和させ、多くのファイルに出る語・2 文字の語・複数の主題に出る語は下げる。文書の種類も手がかり
（見積書 → 見積）。読めないファイルは名前とフォルダ名だけで 0.7 倍。同じ版違い・案件・様式の群（0.6）と同じフォルダ（0.3）の点でならし、
それでも決まらないものは話題のまとまりで埋める。利用者は rules の `taxonomy` で直せる：
`{"add": [{"id", "function", "name", "cues": [...], "description"}], "cues": {id: [語]}, "rename": {id: 名前},
"rename_function": {id: 名前}, "merge": {id: 統合先}, "disable": [id]}`（id は変わらないので、改名しても再分析の前後で同じ主題を指す）。

群の修正との関係（facet_sync.py）：利用者が群を直すと（外す・入れる・まとめる・取り消す）、分析をやり直さずに、所属の変わったファイルの
`project`・`subject`・`function`・`doctype` を作り直す。自動の値は表 `analysis_auto_facets`（分析の担当の表）に残すので、取り消せば戻る。
文書の種類は、自分の根拠（名前・題名・本文）が無いファイルを版違い・様式の群へ入れたときだけ、群の構成員の多数の種類を付ける（source=`user_group`、0.5）。

走査の照合値（設定 `hash_all_files`、既定は入）：走査で、読める大きさのすべてのファイルの SHA-256 を取る（10 万件の合成データで走査が
約 80 秒 → 108 秒）。ネットワークの置き場で遅いときは切ると、先頭・末尾の部分の照合値が重なったファイルだけを読む（それ以外は抽出で取る）。

版違い・同一様式の候補の層に足したもの：同じフォルダにあり本文の 50% 以上が共通し、名前に共通の部分があって違いが相手先・番号・数字で
ないもの（版違いの候補、関係 `folder_content`）。同じ書式で名前の違いが数字だけのもの（時点違いの候補 `form_time`）。項目名が 4〜7 個の
様式で項目名の 70% 以上が共通し近いフォルダにあるもの（同一様式の候補。gkey は `cand:` で始まる、status=candidate）。

確かな層から候補の層へ移すもの（第 7 回）：
- 日付ごとの別々の記録（関係 `dated_record`）：名前の違いが日付（月・日・週の細かさ。年・年度だけの違いは年ごとの版として除く）だけで、
  本文の違い（数字を寄せた行どうし）が記入欄（「項目名＋値」の行で同じ項目名が相手にもあるもの・短い値の行）だけのもの。
  日付の後のものに行が増えている（課題の一覧・経費の内訳に行を足していく「時点」の資料）は同じ文書の更新として確かな層に残す。
  第 8 回から：名前の違いが日付のほか、回ごと・人ごとの短い印（回次、区切りの後の 1〜2 文字の英字・数字「評価票_A」「_B」）だけの
  ものも同じ扱い（両方の名前に印があり、版の表記・年だけの違い・長い語の違いは含めない）。こうした組のまとまりは版違いの候補でなく、
  独立した種類 `record`（表示名「定期の記録」）の確かな層のまとまり（status=auto）として出す。最新の印（latest）は付けない
  （古い回も要る記録なので、古い方を片付ける対象にしない）。説明は「「…」の定期の記録 N 件：…古い回も残します」。
  `group_list` の kind に `record` が加わる。予測 CSV では `periodic_group`／`periodic_candidate` の列に出す。
  名前の印は位置・書き方を問わない：日付・回次を除いた名前の鍵が同じで、月・日・週の日付か回次の値だけが違えばよい
  （「R6.6.26 打合せ記録」と「打合せ記録（R6.8.7）」）。版違いの関係が無い組にも当てる。ダウンロードの写しの番号「(12)」は
  回の印にしない。英字だけの印（「_A」「_B」）は定期の記録と決めず、版違いの候補（関係 `marker_form`）にする。
  時点違いの候補（`form_time`）だけでつながる候補は、定期の記録の候補（kind=record、status=candidate）として出す。
- 別々の相手・対象の置き場（関係 `other_place`）：2 つのパスが共通の親（最上位より下）から別々の兄弟のフォルダに分かれ、その兄弟が
  年・月の名前でなく、親の下に 3 つ以上のフォルダがあるか、兄弟の名前が同じ語で始まるか終わるか、名前に番号・法人格があるもの。
- 相手先の番号（案件）：フォルダ名でいつも同じ名前と対になる番号（「〈番号〉_〈名前〉」で、その名前は他の番号と対にならない）で、
  番号に年の部分（西暦・和暦）が無く、そのファイルが 2 つ以上の年か、中の 2 つ以上の案件にわたるもの。案件の確かな層にせず候補にし、
  対になる名前を `party`（source=path、点 0.75）として付ける。
- 相手先の名前にしないもの：文書の種類の語で始まるもの（「御見積書」）、番号・記号だけのもの。

抽出のときの照合値：抽出で読んだファイルは、中身全体の SHA-256 を `files.sha256` に残す（走査で照合値を取らなかった、大きさが重ならない
ファイルにも。読む前後で大きさ・更新時刻が変わったら残さない）。

タグの選び方：名前（版・日付・番号を除く）・題名・本文の冒頭 1,500 字（定型行を除き、中身を信用できるものだけ）を
形態素解析（SudachiPy。無ければ文字種で切る規則に縮退）し、名詞のまとまりから 1〜4 語の連なりを候補にする。
文書頻度 2 以上・全体の 25% 以下、長い語の中にしか出ない語（C-value の考え方）と、いつも同じ語が隣に付く語（左右の
多様さ）を除き、IDF・場所の重み（名前 1.0、題名 0.9、本文 0.5）で 1 ファイル 4 語まで。汎用語、敬称・法人格を含む語、
人名・短い固有名詞、英字の識別子（`AB-120` のような型番、英小文字の語、本文だけに出る英大文字の略語）、ひらがなを
含む文の切れ端、表の列名・様式の項目名は使わない。中身が同じ写しは頻度に数えない。

本文を根拠にするのは「読めて中身を信用できる」もの：抽出の警告（文字化け・切れ端・画像だけ・文字コードの推測）が無く、
文字（漢字・かな・英字）が 40 字以上で空白以外の 4 割以上。

整理の担当が使える共通の関数（`digger.analyze.textkit`）：`nfkc`、`fold`（比較用キー）、`parse_name`、
`find_periods(text, fy_start_month)`／`period_of_name`（期間の解析。value は上の period と同じ約束）、`fiscal_year`、
`party_key`／`strip_honorific`（相手先の寄せ方）、`doctype_of`（文書の種類）。業務の資料でない判定は
`digger.analyze.nonbusiness.classify(files)`／`folder_summary(verdicts)`（「このフォルダ以下 N 件は開発用」）。

群の名前（naming.py）：番号の群は「番号 相手先 話題」（請求・見積などの番号は「番号 相手先 文書の種類」）。1 つの文書の
名前を案件の名前にしない。様式の群は意味のある共通部分か「文書の種類 相手先（同じ様式）」、無ければ共通の項目名
（「部門・社員数・総労働時間の表（同じ様式）」）。名前の先頭の番号・補足の括弧（「(記入例)」「(別紙)」）・対になって
いない括弧は除き、32 字を超える名前は区切り（無ければ語の切れ目。後ろの助詞は落とす）で切る。種類 `term` の群は、各ファイルの最も確からしい話題のタグで作る。

### CLI

```
python -m digger analyze --session S                       # 分析（再分析も同じ）
python -m digger export-pred --session S --out pred.csv [--analyze]
python -m digger groups --session S [--kind series] [--id N]
```

### 利用者への質問（案。`digger/analyze/ask.py`。まだ API・画面には登録していない）

設定 `rules.thresholds.ask_questions`（既定 false）。false なら分析は今と同じで、質問も作らない。true なら分析のたびに
質問の候補を台帳の meta `ask_questions` に書き、meta `ask_answers` の答えを分野・主題（orgtopics の結果）と自分の組織の判定に当てる。
答えが 0 件なら分析の結果は false のときと同じ（tests/test_analyze_ask.py）。画面の流れは review/codex_design_ask_ui.md。
整理案は、答えに由来する分野・主題を `file_facets.source`=`user`（function と subject のそれぞれ）で見分けて崩さない
（「組み立て方」の「利用者の答えの受け口」）。主題の印は subject の行の source で見るので、答えで主題を決めたときは
subject の行も source=`user` にしてほしい（今は function だけ user で、subject は cluster）。
名前を承認しただけの答え（pick_categories の印など、資料ごとの行き先を決めていないもの）は `user:name` にしてほしい。
「この束は 1 つの件」の答えは project の行（value `u:<鍵>`、label 件の名前、source=`user`）で渡す。

画面の担当に用意してほしいメソッド（形の案。中身は ask.py の関数をそのまま呼ぶ）：

| メソッド | params | 戻り値 | 中身 |
|---|---|---|---|
| `ask_list` | `{n: 5}` | `{questions: [質問]}` | `ask.list_questions(conn, n)`。答えた・飛ばした質問は出さない。影響の重なりを引いて順位を付け直す |
| `ask_answer` | `{id, answer}` | `{saved: 1, needs_reanalysis: true}` | `ask.add_answers(conn, [{id, answer}])`。answer は選択肢の id・`none`・`unknown`（飛ばす） |
| `ask_undo` | `{id}` | `{revoked: true}` | `ask.revoke(conn, id)`。記録は残し、次の分析で答える前の判定に戻る |
| `ask_history` | `{}` | `{answers: [...]}` | `ask.load_answers(conn, include_revoked=True)` |

答えを当てるのは分析の中なので、`ask_answer`・`ask_undo` の後は `analyze` ジョブを動かす（数問まとめてからでよい）。

質問（evalkit/simuser.py の JSON と同じ形。利用者に見せない内部の項目は `ask_list` で落とす）：

```
{"id": "g:…", "type": "term_topic", "level": "leaf", "kind": "place" | "move",
 "term": "健康診断", "text": "この例の資料（「健康診断」など）は、どのまとまりに入れますか？",
 "paths": ["総務部/健康診断_受診案内.docx", …],          # 例の文書（最大 3 件。語句が名前・題名・見出しに出ている）
 "choices": [{"id": "c0", "label": "健康管理・安全衛生", "parent": "総務部", "paths": []}, …,   # 最大 4 つ
             {"id": "new", "label": "健康診断", "parent": "", "paths": []}]}                    # move だけ：句の名前で 1 つにまとめる
```

- 種類：`move`＝句の資料が 2 つ以上の主題に分かれている。答えの主題へそろえる。`place`＝置き場所に迷っているファイル（主題なし・
  主題の点が低い・主題の中身から遠い）を、辞書の主題が同じもの・中身の近いもので束にし、束ごと答えの主題へ。選択肢の先頭は
  辞書の主題の名前（新しいまとまり）になることがある。`split`（句の資料を主題から分ける）と `party`（自分の組織か相手先か）も
  作るが、既定では出さない（`ask.SERVE_KINDS`。測定で効かなかった。review/progress_ask.md）。第 20 回から、出す種類（`SERVE_KINDS`）に
  無い種類の質問は作らない（台帳 `ask_questions` にも残さない）。保存済みの答えは種類を問わず当てる。
  測り比べ用の入力（与えた名前・移動・件など）は `digger/analyze/_diag.py` の `Diag` に集めた（`_diag.ACTIVE`。既定 None で製品の経路は読まない）。
  途中の値は呼び出しごとの `ask.Step` で渡し、モジュールの変数には持たない。
- 第 2 回の型（既定で出すのは `keep_folder`・`pick_categories`・`pick_terms`。形は evalkit/simuser.py と同じ、`paths` は持たない）：
  `pick_categories`（`candidates` 12 個までから分類の名前に印、印は最上位の分類になる）・`pick_terms`（`category` と `terms` 12 個まで、
  印の語を種にした辞書で点を付け、点 4 以上・次との差 2 以上・別々の根拠 2 つ以上のファイルだけ動かす）・`scheme`（`options` の骨組み）・
  `keep_folder`（`folder`・`keep` 例・`move[{path,to}]` 例、答え move なら束を `to` へ）。答えの行き先は meta `ask_trace` に残す。
- 「どれでもない」（`none`）・「分からない・飛ばす」（`unknown`）は必ず選べ、選べば何も変えない。同じ質問は出し直さない
  （取り消した答えの質問は出し直す。`unknown` の質問は順位を下げて出し直すことがある）。
- 1 問の答えが動かすファイルは `ask.SPREAD_MAX`（300）件まで。超えたら当てない（保留）。答えで置いたファイルの function・subject は
  点 0.9、出どころ `user`。利用者の修正（overrides）はこの後で当て直されるので、答えより修正が優先する。
- 答えの記録（meta `ask_answers`）：`{id, type, answer, q: 質問の写し（内部の dest・anchor・members を含む）, at, revoked}`。
  再分析では、句の資料をその時点で引き直し（新しいファイルにも効く）、行き先は dest（分野の鍵・主題の名前）、無ければ目印のファイルで当て直す。
  別のフォルダへの持ち越しは未実装（設計だけ：句・選択肢の名前・肯否だけを版付きの JSON にし、パスと本文は持ち出さない）。

### 学習（設計 12 章で除いた記述）：第 21 回に外した

組の判定は規則だけ（設計 4.2 のしきい値）。学習した重みで判定する経路（`digger/analyze/train.py`・`model.py`、`requirements-train.txt`）は
リリースの要件（学習済みモデルを使わない）に合わせて外した。前の版で `rules.thresholds.pair_model` を書いた台帳は、保存を拒まず
読み捨てる（`rules_get` の `retired`、分析のログに警告）。`analyze` の結果の `model` と `group_summary` の `analysis.model` は形を保ち、
常に `{"series": "rules", "template": "rules"}`。群の根拠の `method` も常に `rules`。

### 第 12・13 回の追補（定期の記録・意味を保つ改変への強さ）

- **定期の記録を版違いにしない**（series.py）：名前の違いが日付・回次の印だけで、後の回に行が 1 割以上増えない組は、確かな版違い
  （group）にせず候補（`dated_record`）にする。日まである日付だけが違う組は、間隔が日（3 日以内）・週（7 の倍数）・
  月（30.44 日の倍数の前後 4 日）の刻みのときだけ（改定日の付いた版を除く）。月・週・回次の印が違えば、版の表記
  （「_確定」）が片方にあっても別の回。「#23」は回次（normalize の seq）。年・年度だけが違う組は今のまま版違い
  （正解の表でも割れる。利用者に聞く型）。
- **対象ごとの様式**（series.py）：別々の兄弟のフォルダにある同じ名前の 2 つで、本文の違いが同じ行の中の 1 語
  （対象・部署の名前）の入れ替えだけなら、フォルダ名が読めなくても版違いにしない（候補 `other_place`）。
- **相手先**（describe.py）：英字と数字に切れた英数字の名前を 1 語に（「KX2KQ様」）。法人格・「御中」・相手先の欄が
  付いた名前は辞書の 1 語・3 字以下でも取る（「医療法人社団 ○○会 御中」。法人格の後は同じ行の空白だけ越える）。
  「医療法人社団」「医療法人財団」を法人格に足した。表の列（業者・発注先・手配先…、見出しの行が 3 列以上）の値は source=`column` の
  party_hint（タグにすると整理案が動きすぎた）。
- **自分の組織**（describe.py `OWN_MARGIN`=2）：書かれ方で決める。宛名（敬称つき・宛先の欄）に出たファイルの数と、
  出した側（差出人・発行元の欄、本文の後ろ半分の終わり `SIGN_CHARS`=300 字に法人格だけで出る署名）に出たファイルの数を比べ、
  出した側が 2 件以上多く、出した文書の宛名が 2 つ以上の別々の名前なら自分の組織（件数が少なくても）。宛名が 2 件以上多ければ相手先。
  差が小さい・手がかりが無いときは一緒に出る割合で決め、差が小さい名前は相手先として強く付けない（0.3。利用者に聞く候補）。
- **書類の番号の群**（describe.py）：注文・見積などの番号の群でも、構成員の文書の種類が 2 つ以上か、3 件以上が
  最上位の 2 つ以上の置き場にまたがるなら案件（project）にする（番号の頭の英字だけで決めない）。
- **主題の語**（subject.py）：相手先として読み取った名前の範囲の語は主題の手がかりに数えない。
- **読めないフォルダ名**（orgtopics.py `unreadable`）：区切りの無い英数字で英字が数字の後にも続くもの、英字だけで母音が 2 割未満の
  もの（「dqa6zr」「dvdnzm」）は最上位・主題の名前に使わず、最上位は中身（辞書の分野・主題の多数）で名付ける。
  主題の名前では、ほかに候補（読めるフォルダ名・辞書・句）が無いときだけ最後の手段として使う（第 14 回。候補が無いとまとまりが
  主題にならず、元の分け方が消えていた）。

### 第 14 回の追補

- **置き場の下では案件を寄せない**（affinity.py）：個人・ダウンロード・作業中などの置き場（orgtopics.kind が
  personal・loose。古い控えは除く）の下にあるファイルには、同じフォルダの案件の手がかり（near:folder）を付けない。置き場は事柄の
  まとまりではない。
- **表の列の相手先**（describe.py `PARTY_COLUMNS_FEW`、既定 0＝切）：1 以上にすると、列に並ぶ業者がその数以下の文書だけ、列の相手先を
  party（source=`column_few`）にする。既定は今までどおり party_hint だけ。
- **読めない名前の判定を 1 か所に**（orgtopics.py `unreadable(s, seen=None)`）：分析と整理案の両方がこの判定を使う。
  seen（中の資料の名前・題名・見出しの句）を渡すと、英字 2 字以上と数字が混ざる名前（「dcjth3」。「PJ2026」のような英字 1〜3 字＋
  数字は除く）と、英字 1〜3 字に数字 5 桁以上（「d53706」）も読めないとする。中の資料の名前・題名に出る名前は読める。分析は最上位の
  名前の付け直しと主題の名前の候補で seen を渡す。
- **手がかりの無いファイルの最上位**：同じフォルダの兄弟の最上位の多数に付ける形を試した。dev で下がったので不採用
  （第 20 回で実装を消した）。
- **語の分け方の覚え**（jatext.py `tokens_once`）：本文の頭・終わりの相手先の読み取りでは語の分け方を
  覚えない（一度しか見ない文字列で覚えの 5 万件が埋まる。10 万件の最大メモリ）。
- **番号の無い件の候補**（affinity.py `link_cases(..., candidates=list)`）：置き場をまたぐ結び付き（設定 `project_candidates` が真で、
  分野・主題を orgtopics で作るとき）を動かした分析では、台帳の meta `case_candidates` に JSON の配列を書く（無ければ空の配列。
  前の分析の値は上書き）。結び付きを動かさなかった分析では meta を消す（前の分析の候補を残さない。第 20 回）。要素は核ごとに次の形。

  ```json
  {"core": "e:<フォルダのパス>" | "n:<件名の群の鍵>", "label": "<件の名前>", "members": [<file_id>, ...],
   "parties": ["<核の相手先>", ...], "span_days": <核の資料の時期の幅（日）>,
   "candidates": [{"file_id": <id>, "score": <点>, "party": <相手先が合う>, "time": <時期が近い>, "phrase": <事柄の名前の句が合う>}, ...]}
  ```

  - 核：番号の無い件の project の値（事柄のフォルダ `e:`・件名 `n:`）で、構成員が 2 件以上のもの。置き場をまたぐ結び付き
    （link_cases）で寄せた後の値。
  - 候補：核の外の資料を、点の高い順に `CAND_TOP`（10）件まで。点は語の近さ（文書ベクトルと核の重心の内積）＋相手先 0.1＋
    時期 0.05＋句 0.1、下限 `CAND_MIN`（0.15）。番号の確かな件（project の点 0.7 以上の番号の値）の資料・確かな定期の記録・
    手引き・定例の報告は候補にしない。ほかの核の構成員は候補にする（1 つの件が 2 か所以上に割れているとき）。
  - 候補は自動では結ばない（確かな結び付きは今までどおり link_cases が付ける project `near:link`）。利用者に聞く候補
    （same_case の型）の材料にする予定。**今は製品のコードに読み手は無い**（ask.py の same_case の出題は未実装。第 20 回に確認）。
    利用者が「1 つの件」と答えたときの受け口は整理案の側（project の行、value `u:<鍵>`、source `user`）。
- **文書の種類の呼び方を足す**形（計画・評価票・比較表・一覧・記録・受付票・お詫び…）を試した。7 つとも −0.01〜−0.05 で
  不採用（第 20 回で実装と `doctype_of` の `base` 引数を消した）。
- **相手先の別の書き方の探索のメモリ**（partyalias.resolve）：名前の区切りを一度だけ見て、鍵に当たる区切りだけを持つ
  （結果は同じ）。
- **番号の使われ方で案件**：年を含み複数の種類の文書・置き場にまたがる番号の群の外で、番号が出るだけのファイルにも案件を付ける形を
  試した。測って下がったので不採用（第 20 回で実装を消した）。
- **役所・団体の名前を読む場所を広げる**（describe.py）：
  本文を性質の根拠にしない文書（数字の多い表・PDF）の頭 200 字と、定型として除いた行（問い合わせ先の欄）でも find_orgs を見る
  （出どころは body）。名前のすぐ後ろの役職・敬称（長官・大臣・知事・殿・御中など）を外してから見る。フォルダ名そのものが
  役所・団体の名前なら名前の表に足し、その下のファイルに相手先（出どころ folder）として付く。

### 第 15 回の追補

- **資料ごとの語**（describe.py `TITLE_PHRASES`、既定 2）：名前（中身の無い名前は除く）・題名・本文の最初の行の名詞句を、
  選んだタグと重ならないものから 2 つまで、その資料の tag に足す（source `topic:title`、score 0.4）。ほかの資料に出ない句も出す。
  汎用の語・書類の呼び方だけの句・書類の語尾だけ・1 語 2 字の一般の名詞・「〜向け」・人の名前・数字やひらがなを含む句は出さない。
- **書類の語尾で種類を読む**（describe.py `doctype_by_suffix`）：名前・題名の終わりの名詞句が〜記録・〜票・〜簿・〜表・〜書・〜一覧・
  〜台帳・〜リストで終わるとき、その句を doctype にする形は、整理案の分け方が動く（d −1.19）ので不採用（第 20 回で消した）。
  `doctype_by_suffix` は書類の複合語のタグ（第 19 回）にだけ使う。
- **名前に別の番号を持つ資料**（affinity.py）：自分の名前に同じ形の別の番号があれば、同じフォルダの案件（near:folder）を付けない。
- 試して不採用（第 20 回で実装を消した）：名前・パスの番号を本文の項目名の直後で探す形、案件が 2 つ以上のとき自分のパスに出る
  番号を主にする形、辞書の主題が教師で別の最上位に偏るとき弱い最上位を替える形。

### 第 16 回の追補

- **資料ごとの語の絞り込み**（describe.py）：作業・扱いを言うだけの一般の語だけでできた句、
  「様・殿・時・別」で終わる句、カンマを含む本文の最初の行（CSV の列見出し）からの句は出さない。
- 試して不採用（orgtopics.py。第 20 回で実装を消した）：主題の辺に句の加点、最上位をならす群に句の群、句 → 教師の最上位の
  分布を弱い資料の票に（review/progress_analyze.md 第 16 回）。

## 7. 整理案（整理の担当：`digger/plan/`、設計 6 章）

対象フォルダにも整理先にも書かない（台帳にだけ書く）。どのメソッドも調査を開いていることが前提（無ければ `no_session`）。
整理案を変えるメソッド（下の表で「書く」）は、走査・分析・実行・取り消し・隔離・重複の写しの削除・答えを変えた作り直し（`plan_update_choices` のジョブ）・整理案づくり（`plan_propose`・`plan_create` のジョブ）の最中は `job_running`。

ファイルが 5,000 件を超える調査では、`plan_propose`・`plan_create`・`plan_questions`（使い回せる結果が無いとき）・`plan_update_choices` は
`use_job` を返す。同じ名前のジョブ（params は API と同じ）を `job_start` で始め、`job_status` で進み具合（`phase_label` `done` `total`）と
結果（`result`。API の戻り値と同じ形）を見る。`job_cancel` で取り消すと台帳に何も書かない。しきい値は環境変数 `DIGGER_PLAN_JOB_FILES`
（件数。0 ならいつもジョブ）で変えられる（画面の e2e で小さい調査でもジョブの経路を通すため）。CLI の `plan propose`・`plan create` は
`use_job` を受けると同じジョブをその場で動かす（進み具合は標準エラー）。
実行済みの整理案（`status=executed`）を変えるものは `plan_executed`（複製してから変える。実行をすべて取り消すと承認済みに戻る）。

### 軸

| 軸 | 表示名 | 値が無いときのフォルダ名 |
|---|---|---|
| `group` | まとまり | まとまりに入らない資料 |
| `case` | 番号・名称 | 番号・名称なし |
| `series` | 文書の系列 | 版違いのない文書 |
| `template` | 様式 | 共通の様式なし |
| `term` | 名前の語 | 名前に共通の語なし |
| `kind` | 種類 | — |
| `fy` | 年度 | 年度不明（日付が分からない） |
| `year` | 年 | 年不明（日付が分からない） |
| `orig1` | 元の第 1 階層 | — （直下のファイルは「元の直下にあったファイル」） |

「細かく分けすぎ」の修正でまとめたフォルダは「その他」。候補（`groups.status=candidate`、8.11）は採用（confirm）されるまで軸に使わない。
`orig1` は自動提案では使わない（利用者が選ぶことはできる）。

### フォルダごとに組み立てる整理案（第 2 期。`levels` = `["@work"]` / `["@case"]` / `["@year"]` / `["@dept"]`）

軸を階層ごとに並べる案（上の表）とは別の作り方。`digger/plan/compose.py`（材料は `digger/plan/materials.py`）。

- 背骨（`work`・`case`・`year`）：何についての資料か。最上位を業務の大分類（総務・人事・労務・経理・財務・営業・
  情報システムなど）、その下を主題（研修・教育、勤怠・労働時間、施設・備品、経費精算など）にする。大分類と主題は
  判定の担当の facet `function` / `subject` だけから取る（整理側は語彙を持たない。`digger/plan/topics.py` は facet を
  読むだけ）。主題は大分類と食い違わないもの（subject の値が `<function の値>_` で始まるもの）から選ぶ。大分類の点が
  0.5 未満なら要確認。大分類の点が 0.5 以上で主題の点だけが 0.5 未満（`topic_weak_fit_review` の 0.45 など）なら、置き場所は
  変えずに（主題のフォルダに置いたまま）要確認にし、理由は「「〈主題〉」の資料と見ましたが、名前や中身がこの主題のほかの資料と
  あまり似ていないため」。元の場所（部署・置き場・個人のフォルダ）は問わない。元のフォルダの資料の大分類が 1 つにまとまらない
  フォルダ（業種・組織に固有のまとまり）でも、主題が分かる資料は主題へ置く（第 9 回。以前は元を優先していた）。候補の層（project の点 0.5 未満）の案件の資料は、要確認つきで案件のフォルダへ寄せる
  （`Composer.CANDIDATE_CASES`。`mark` にすると元の場所に残して要確認の理由「「…」の案件の資料かもしれないため」だけ付ける）。
  部署のフォルダは、その資料の大分類の多数で大分類に読み替える（総務部 → 総務）。最上位で
  部署のフォルダ名が大分類の名前と重なるもの（総務部と総務）は大分類の側にまとめる。
  案件名・元のフォルダ名が語の途中で切れていれば、名詞のまとまりまでに縮めて使う（判定の担当の `jatext.tokens`）。
  `dept`（今の部署の分け方を保つ）は主題を使わず、下の骨組みだけで組む。
- 骨組み：元のフォルダのうち業務の名前が分かるもの（部署・業務・案件・相手先）。並べ替え用の数字の接頭辞（「01_」「1-2_」
  「1.2 」。4 桁の年は残す）・【】は外す。
  中身を言わない入れ物（共有・資料・その他・作業中・提出済…）、置き場（ダウンロード・デスクトップ・スキャン・
  新しいフォルダー）、控え（old・旧・バックアップ・復旧）、個人のフォルダ（個人/<名前>・OneDrive）、年・年度の
  フォルダは骨組みにしない。
  機器・取り込みの置き場（FAX 受信・複合機・メール添付など。第 22 回、`materials.INTAKE_AS_LOOSE`、既定は入）も置き場と見る。
  判定は分析の担当の組み込みの一覧（`describe._intake_dir`）をそのまま使う。分野・主題の付かない資料は未整理に置かれる。
- 本文の鍵で件に結んだ候補（第 23 回、`Composer.BODY_KEY_CASES`、既定は入。上流の確認待ち）：分析の第 26 回の候補の群
  （gkey「cand:bk:〈件の鍵〉」、根拠 type=`body_key`。`Universe.body_key_cands` に読む）の資料を、その件のフォルダへ寄せて要確認にする。
  寄せるのは、件のフォルダと同じ最上位にいる資料と、未整理・最上位の直下にいる資料だけ。別の業務の主題に置いた資料、利用者の答え、
  案件から外された資料、すでに案件にいる資料は動かさない。件が整理案でフォルダになっていなければ何もしない。
  第 24 回から：寄せ先は件の群の資料が実際に多くいるフォルダ（`BODY_KEY_MAJORITY`）。最上位の直下にいる資料は、相手先（party）が
  件の資料の相手先と同じときだけ寄せる（`BODY_KEY_BARE_PARTY`）。どちらも既定は入。
  第 26 回（Codex 第 28 回 中7）から：寄せ先の集計は件ごとに 1 回で、中身の単位（同じ中身の写しは 1 つ）で数える。いちばん多い
  場所が同数で 2 つ以上なら寄せない（候補のまま）。相手先は法人格・敬称・表記の揺れを除いて比べ（`textkit.party_key`、一方が他方を
  含めば同じ）、候補の相手先がほかの確かな件の相手先なら、どこにいても寄せない（件の相手先と違うだけの相手先＝見積の競合先などは
  前どおり）。
  第 27 回（Codex 第 29 回 中5）：寄せ先は既定で過半数のときだけ（`BODY_KEY_RULE="half"`。"most" は最多）。同じ中身は ID の小さい資料の
  置き場で 1 票。候補で足す資料は `analyze.overrides.split_additions(fids, 件, member_of, excluded)` で「add（足せる）／other（別の
  確かな件の資料）／excluded（広げる件から利用者が明示して外した資料）」に分け、採用（confirm）も整理案（`facets.body_key_targets`）も
  add だけを足す・寄せる（外した資料は採用で戻さない）。
- 件の鍵の揃え（第 24 回、既定は入）：
  - `Composer.EVENT_KEY_ONE`：project が番号の無い事柄「e:〈フォルダ〉」で、同じフォルダの事柄が確かな層の件「ev:〈フォルダ〉」
    （分析の第 27 回）になっていれば、群に入らなかった資料も「ev:」の件に置く（同じ事柄が 2 つのフォルダに割れない）。
    利用者が件を無効にした（構成員が空）・資料を件から外したときは寄せない。
    確かな群の構成員でなく、project が同じ事柄を指すだけの資料（分析が候補・near:link に残した資料）は、同じ件に置いて要確認にする
    （第 26 回、Codex 第 28 回 中6）。
  - `Composer.RECORD_KEY_CASE`：project が定期の記録の鍵「〈番号〉#r:〈名前〉」でも、同じ番号の件の群（case の値「g:〈番号〉」）に
    入る資料は件に置く。群に入らない記録はそのまま記録のフォルダ。
- 番号の家族（第 25 回、`Composer.KEY_FAMILY`、既定は入）：同じ番号で寄せる段（番号の鍵を持つ資料を件へ）で、定期の記録の件
  「〈番号〉#r:」の構成員の数に、同じ番号の件（最上位に出さない件）の構成員の数も足して「件の中の鍵か」を見る
  （RECORD_KEY_CASE で件と記録に分かれても、その番号だけを持つ請求書などが記録の件に寄る）。
  第 26 回（Codex 第 28 回 中9）から：足すのはその鍵を実際に持つ資料だけで、支持も鍵を持つ資料の数も中身の単位で数える
  （記録にだけ出る別の鍵に、件の資料を票として足さない）。
  既知の制限：RECORD_KEY_CASE は「#r:」の前の鍵が件の群の鍵と完全に一致するときだけ件へ戻す（同じ件の別番号は拾わない）。
- 記録のフォルダの名前（第 25 回、`Composer.LABEL_NO_REPEAT`、既定は入）：「〈番号〉 〈記録の名前〉」に補う名前（元のフォルダ名など）に
  同じ番号があれば除く（「K-1 明細 K-1 相手先」→「K-1 明細 相手先」）。補う名前を空白・「_」で語に分け、番号の表示の数字を含む語と
  正規化して完全に一致する語だけを除く（「K-12」で「K-123」を壊さない）。除いた残りが空なら補う名前を使わない（第 26 回、Codex 第 28 回 低2）。
- 個人の資料を残す集合（第 25 回、`Composer.PERSONAL_BY_ORIGIN`、既定は入）：`compose_personal="leave"` で残す資料を
  `digger.personal.origin` の個人由来（source が facet か path。実行の前の確認と同じ）にする。source が root（調査の対象が個人の
  置き場）のときは置き方を変えない。個人由来でないのに名前の形だけで個人の最上位に置いた資料は未整理へ。
  `Mat.origin` に source を持つ（`materials.load` が調査ごとに 1 回 `root_prefix` を取る）。
  leave の設定での点（9 データ、前の集合との差）：f −1.68（デスクトップの下の業務の資料 8 件も残す）・dev +0.59・j +0.19、ほか ±0。
  既定の separate の点は変わらない。点より、実行の前の確認が「個人の資料」と言うものと整理案が残すものを同じ集合にすることを採った。
- 相手先の定期の記録（第 22 回、`Composer.RECORDS_WITH_PARTY`。上流の確認で不採用、既定 切）：project の値が「〈番号の鍵〉#r:〈並びの名前〉」の
  記録の件が、同じ番号の鍵の案件と別の最上位に分かれたら、その案件と同じ親の下に並べる。
  判定の担当が `personal` を付けた資料で、置き場・控え・個人のフォルダの下でなく、部署の次のフォルダの名前が人の名前の形
  （漢字 2〜4 字・カタカナ・ローマ字）で業務の名前（判定の担当の大分類・主題の名前にある語）でなければ、その名前を持ち主として
  個人のフォルダの資料と同じに扱う（「営業/〈人名〉」）。
- 置き場・控え・個人のフォルダにあった資料は、同じ版違い・同じ番号・共通の語（判定の担当の term）・
  名前の語・文書の種類・フォルダ名との一致・本文の書き出し（表の見出しなど）の票で、置き場の決まった資料の
  ところへ戻す。主題の案では、こうして寄せた資料と本文にだけ主題の言葉がある資料を「要確認」（item の
  `source` = `check`、`needs_check` = true、`plan_file` の `check_reason` に理由）にする。理由は整理案の
  `options_json.unsure` に残す。票が足りなければ未整理（個人のフォルダなら個人の資料）。
  要確認の理由は最後の置き場所について書く（理由を付けたあとで別の場所へ動いたものは「置き場所の手がかりが弱いため」）。
- 見せるタグ（判定の担当の `tag`）は構成に使わない。構成に使うのは function・subject・project・doctype・period・party
  （と版違い・様式・番号の群、元のフォルダ）だけ。
- 同じ版違い（series）は最も多い場所へ、同じ様式（template）は半数を超える場所があればそこへ寄せる（要確認）。
  番号で案件に入った資料と、元のフォルダから分かった相手先のフォルダに入った資料は動かさず、寄せ先にも数えない。
- 定期の記録（判定の担当の kind=`record`。候補・無効は除く）は版違いと別の種類として扱う：最新を選ばず、古い回を旧版・
  片付けの対象にしない。版違い・様式のあとで、最も多い場所の 1 か所に集める（要確認、理由「定期の記録（「…」）の多くが
  ある場所へ寄せたため」）。ファイルの値は `record`（`g:<gkey>`。群の軸 `series` には入れない）。
  1 つの資料が 2 つ以上の記録の群に入るときは群の番号の小さい方に入れ、ほかの群に取られた資料を除いて 2 件に満たない群は
  使わない（第 10 回。Codex 第 5 回 低 2）。この割り当てを整理案の `options_json.records`（`of`：資料 → `[群の番号, 回]`、
  `groups`：群の番号 → `{name, count, places, split?}`）に保存し、プレビューはこれを読む。
  記録の一部の回が案件・相手先のフォルダに入るときの置き場所は判断 `records`（`plan_questions`・`plan_update_choices`）：
  既定 `pin` は案件・相手先のフォルダに置き、記録が分かれた理由を `split` に書く（「全 N 回のうち K 回は案件・相手先の
  フォルダの資料でもあるため、そちらに置きました（「定期の記録を 1 か所に集める」を選ぶと 1 か所にまとめます）」）。
  `gather` はその回も記録の場所（案件・相手先に入っていない回の多い場所）へ移し、移した件数を `compose_notes` に書く
  （中 9）。定期の記録が無い調査では質問を出さない（skipped）。記録の回が案件・相手先と重ならなければ出さない。
- 元のフォルダから分かった相手先（判定の担当の `party` で source=`path`、点 0.7 以上）の資料が、案件に入らず、2 種類以上の
  文書か 2 か所以上のフォルダにまたがり、2 件以上あれば、その相手先のフォルダ（軸 `party`、名前は相手先の名前）を、資料の
  多くがある分野の中に作って 1 か所に置く。相手先の名前のフォルダに無かった資料（請求書控えなど）は要確認。主題の案だけ。
  「相手先の名前のフォルダにあった」は、元のフォルダのどれかの段の名前（並べ替えの番号・「T1234_」のような番号の頭を除く）が
  相手先の名前と同じときだけ（名前を含むだけの「旧〈名前〉社向け」は当たらない）。ほかの理由で付いた要確認は消さない
  （第 10 回。Codex 第 5 回 中 8）。
- 読めない名前（第 10 回、`Composer.READABLE_NAMES`、既定は入）：元のフォルダ名から作ったフォルダの名前が英数字の羅列
  （判定の担当の `orgtopics.unreadable`、または区切りの無い英数字で英字 2 字以上と数字が混ざるもの・英字 1〜3 字に数字 5 桁以上。
  「FY2024」のような番号の形は除く）で、中の資料の名前・題名にその文字列が出ないときは、中の資料の多くに共通する分野・主題・
  文書の種類・タグから名付ける（いちばん上は分野を先に、下の段は主題を先に。兄弟・親と同じ名前にしない）。理由は
  「元のフォルダの名前（…）は読めない名前のため、中の資料の多くの「…」から名付けました」。案件・相手先・持ち主・年度・
  システムの名前は変えない。自動提案は、置ける資料の半分以上が読めない名前のいちばん上のフォルダにあるとき、今の部署の
  分け方を保つ案（dept）を既定にしない。
- 元の部署のフォルダ（2 段以上）にある資料も、主題が分かれば分野の点が低くても主題へ置く（要確認。第 10 回。
  以前は分野の点が 0.5 未満なら元のフォルダのまま）。
- 利用者の答えの受け口（第 10 回、`Composer.USER_ANSWERS`、既定は入）：判定の担当が質問（`digger/analyze/ask.py`）の答えで
  付けた分野・主題（`file_facets` の function・subject で `source`=`user`。下の「利用者への質問」）を、整理案は崩さない。
  答えの分野・主題のフォルダは、少ない資料のフォルダの吸収（1 件でも残す）・小さい分野の「その他の業務」へのまとめ・
  最上位の数の上限・1 つだけの子の畳み込み・同じ名前の主題の 1 か所へのまとめの対象にしない。部署で分ける案（dept）でも
  答えのある資料は答えの分野・主題へ置く。答えの分野・主題に置いた資料は版違い・様式・定期の記録の寄せでも動かさない
  （案件・相手先のフォルダと同じ扱い）。`why_here` は「あなたの質問への答えから「…」の資料として、ここに置きました」。
  印が 1 つも無ければ結果は今までと同じ。
  第 11 回：答えの印は 2 種類。`source`=`user` は行き先の指定（この資料をこの分類へ）、`source`=`user:name` は名前の承認
  （この名前は自分の分類、だけ）。どちらも上の受け口の対象。案件の寄せとの順は `Composer.USER_CASES`：既定 `case` は
  どちらの印でも案件の寄せを先にする（番号・件名で案件と分かった資料は案件のフォルダへ）。`answer` にすると行き先の指定
  （user）の資料は案件へ寄せず答えの分類に残し、名前の承認（user:name）の資料だけ案件へ寄せる（質問の答えで測ると b −8.8・
  dev −3.0 のため既定は case）。
- 利用者が「この束は 1 つの件」と答えた件（第 11 回）：`file_facets` の project の行で、value が `u:` で始まり（`u:<答えの鍵>`）、
  label が件の名前、`source`=`user`（点 0.9）。整理案は番号の案件と同じく案件の最上位の下に件のフォルダ（軸 `case`、名前は
  label のまま）を作り、印のある資料をどこにあっても 1 か所に集める。同じ資料にほかの project の行があっても印の行を採る。
  印が無ければ結果は今までと同じ。
- 案件の最上位の下の相手先の段：同じ相手先の案件が 2 つ以上あれば「顧客案件/相手先/件」にする（第 11 回に段を作らない形を
  試し、7 データとも下がった：b −0.30 ほか）。
- 同じ番号の資料を同じ件に（第 13 回）：案件の最上位に出す件ができたあと、件に入って
  いない資料の番号の鍵（判定の担当の project の値の全部と number の鍵。番号の無い事柄 `e:`・利用者の件 `u:`・案件名だけ
  `n:`・所属の候補 `near:*` の project は除く）が、ちょうど 1 つの件の構成員 `CASE_KEY_MIN`（2）人以上（または件の番号
  そのもの）と同じで、その鍵を持つ資料の半分以上が件の構成員なら、その件へ寄せる（要確認）。件の外に多く出る鍵（機器の
  型番・品番）と、分野の中の番号のフォルダ（機器・品番の系列）には寄せない。
- 名前に別の番号がある資料（第 13 回）：project が所属の候補（source が `near:*`）で、
  自分の名前に同じ形（英字・数字の並び）の別の番号（number の source=`name`）がある資料は、その件へ入れない。
- 案件の最上位の置き場所（第 17・18 回、`Composer.CASES_UNDER_TOP`、既定は入。利用者の設定の候補）：案件が多く独立の
  最上位にまとめる場合でも、案件の資料の `CASES_UNDER_MIN`（0.5）以上が案件に寄せる前に同じ最上位（種類が
  `CASES_UNDER_KINDS`：元のフォルダ・業務の分野）にいて、案件の資料とその最上位の資料の元の最上位のフォルダの最多が同じなら、
  案件ごとにその資料の多くがいた最上位の中に置く（ほかの部署の案件を連れて来ない）。切にすると「顧客案件」などの 1 つの
  最上位にまとめる。
- 同名の相手先のフォルダへのまとめ（第 18 回）：同じ親の下に相手先のフォルダと同じ名前の主題・業務・元のフォルダの段が
  あれば、相手先のフォルダへまとめる（同名の兄弟の「(2)」を作らない）。
- 読めない名前の広げ（第 18 回）：区切りの無い英小文字・数字 4〜16 字の名前と、既定のフォルダ名（「新しいフォルダー」
  「New folder」「無題」「untitled」・同じ字の繰り返し）も、中の資料の名前・題名に出なければ読めない名前とみる。案件・
  事柄のフォルダも対象にし、名前の一部だけが読めなければ読める語だけを残し、全部読めなければ中の資料の相手先・主題の
  多数で名付ける。名付けられなければ元の名前のまま。
- `TAG_EVENT`（既定は入。表示の設定の候補）を切ると、番号の無い事柄（project の `e:`）の名前を見せるタグに入れない。
- 試して不採用にし、第 20 回のうちにコードから消したもの：最上位の直下に残った資料を同じ最上位の中の近いフォルダへ
  付ける形と、直下の資料どうしを近さでまとめて小さなフォルダにする形（理由と数字は review/progress_plan.md 第 20 回）。
- 試して不採用にし、第 19 回でコードから消したもの（理由と数字は review/progress_plan.md の各回）：ファイル名のタグの束の
  寄せ（第 13 回）、案件の多い分野の中に案件を並べる形（第 13 回）、部署をまたぐ事柄の寄せ（第 14 回）、事柄の置き方の
  変種 3 つ（第 15 回）、性質の名前・ファイル名の区切りの語をタグに足す形（第 16 回）、案件を元の最上位に残す止め方と
  案件を生まれた部署にだけ置く形（第 17・18 回）、同じ点の案件の選び方の整理案の側の版（第 18 回。分析の側の
  同じ点の案件の選び方は第 20 回から分析の既定）、業種に固有のまとまりを残す形（第 9 回）、2 種類の手がかりの相手先（第 9 回）、
  答えの資料を同名の主題のまとめから外す形（第 10 回）。
- 見せるタグ（第 12 回。`Composer._file_tags`）：資料ごとに、案件の名前（project の label）・相手先（party。自分の組織は
  除く）・状態（メール・読取不可など）・置き先のフォルダの名前・判定の担当の tag の順に、同じ語を除いて並べ、最大
  `TAG_LIMIT`（6）個。置き先のフォルダの名前は軸が `TAG_FOLDER_AXES`（件 `case` と
  相手先 `party`）のフォルダだけ。件のフォルダの名前は番号・相手先・数字を含む語を除いた件名だけにし、読めない名前は使わ
  ない。資料の半分（`TAG_BROAD`）を超えるファイルに付く名前は付けない。判定の担当の facet（project・party）と同じ語は
  二重にしない。本文だけから取った話題のタグ（tag の source が `topic:body`）は、ほかのタグが `TAG_BODY`（1）個以上ある
  資料には付けない。年度・時期のタグ（`period:*`）は、その年がファイル名か題名に出るときだけ付ける。
  試して不採用にしたもの（第 19 回でコードから消した）：主題・分野のフォルダ名（主題の名前が利用者の語と合わず
  余分が増える）、文書の種類（判定の担当の種類が「契約書」「申請書」など広い語に寄り、余分が増える）、
  タグが 1 つも無い資料に主題・元のフォルダ名・名前の語を補う形、その 1 件にしか出ない番号を外す形。どれも評価の v1.3 で
  平均が下がった。
- 元のフォルダそのものが件（番号の無い事柄のフォルダなど、件の名前が親の元のフォルダと同じ）なら、「X／X」を作らず
  元のフォルダに件の資料を置く。
- 同じ名前の主題が複数の分野の下にあるとき（N3）、集める先は資料の数で決める。元のフォルダから分野が決まった資料
  （function の source=`folder`、置き場・控え・個人のフォルダでないもの）は 2、推した資料は 1 と数える。
- 読めないファイル（読むはずの種類なのに本文を読めなかったもの。画像・プログラムなど本文を読まない種類と空のファイルは
  除く）：名前と場所から置けたものは要確認、置けなかったものは件数を問わず「未整理/読めないファイル」。
- 相手先（party）は判定の担当の点が 0.3 を超えるものだけ使う（0.3 以下は自分の組織。相手先の階層・案件の名前に使わない）。
  相手先の名前が番号だけなら、構成員の元のフォルダ「〈番号〉_〈名前〉」から名前を補い、番号を添える（「〈名前〉（〈番号〉）」）。
- 番号なしの資料を案件へ（主題の案、要確認）：最上位の案件と同じ相手先（`party`、無ければ名前の中の相手先名）の
  資料は、主題がはっきりしていなければ、名前・件名の語・番号・期間がいちばん近い案件へ寄せる（近さ 0 か同点なら
  寄せない。相手先の案件が 1 つで、相手先名のフォルダにある資料は寄せる）。名前か元のフォルダ名に、その案件にしか
  無い件名の語（現場名など。相手先の名前は除く）を含む資料も寄せる。利用者が案件から外した資料は寄せない。
- 番号の無い事柄（判定の担当の project の値が `e:` で始まるもの）：案件の最上位には出さない。案件へ寄せられる資料を
  先に寄せ、残りを、そのフォルダの親フォルダの資料の半数以上が 1 つの案件ならその案件へ（要確認）、そうでなければ
  分野の中の事柄のフォルダにする（個人用・置き場の下のもの、親・主題と同じ名前のものは作らない）。番号の群に入って
  いる資料は番号を採る。project の点が 0.5 未満で案件に入った資料は要確認。
- 案件：案件番号（判定の担当の facet `project`）を持つもの、または相手先（`party`）があり文書の種類が 2 つ以上に
  またがるもの。案件のフォルダの親は、案件のまとまりとは別に決める：案件が `MAIN_WORK_CASES`（6）件以上か、
  3 件以上で業務の資料の `MAIN_WORK_PCT`（10）% 以上なら、その組織の主な仕事として独立の最上位にまとめる。
  名前は 8 割以上の案件に共通する元のフォルダ名（組織の言葉）、無ければ相手先のある案件が多いとき「顧客案件」、
  そうでなければ「<分野>の案件」か「案件」。そうでない案件は、案件の資料の大分類（function）の多数の下に置く。
  案件が 2 件以上ある相手先なら相手先 → 案件（「番号 件名」。件名が無く相手先の階層も無いときは「番号 相手先」）。請求・見積・注文の番号（`number` の invoice/estimate/order）は案件にしない。
  部品番号・設備番号のように 1 種類の文書だけに付く番号は、業務の分野の中に番号のフォルダを作る。
  件名は案件の名前から番号と相手先を除き、構成員の 3 分の 1 以上の名前・題名・タグに現れる語だけ残す。
- 形：`compose_min_folder`（3）件未満のフォルダは作らず親に置く（案件・相手先は例外）。判定の担当が付けた主題の
  フォルダだけは `compose_min_subject_folder`（2）件から作る（分野の直下に残るファイルを減らす）。
  同じ名前のフォルダは 1 か所にする（名前は部・課などを除いて比べる）：2 段目より下のフォルダが相手先・案件のフォルダと同じ名前ならそこへ、
  別のいちばん上のフォルダと同じ名前ならそのいちばん上へ寄せ、同じ名前の主題が複数の分野の下にあれば資料のいちばん多い分野の下に集める
  （今の部署の分け方を保つ答えと、いちばん上が年度の答えでは行わない）。子が 1 つで直下が空の
  フォルダは畳む。最上位は `compose_max_top`（15）個まで（小さい業務は「件数の少ない業務」）。直下が
  `compose_split_at`（15）件を超えるフォルダだけ、版違い・共通の語・文書の種類で割る（`Composer.SPLIT_COVER`
  ＝3 割以上がまとまるとき。第 21 回で 4 割から下げた。封印の確認を待つ条件つき）。案件のフォルダは `folder_cap` までは割らず、割るときは文書の種類（段階）を優先する。同じ親の下で
  同じ名前になるフォルダは 1 つにする。最上位に業務の大分類があるとき、大分類に読み替えられなかった元のフォルダ
  （部署・置き場）の最上位には「（元のフォルダ）」を付ける（今の部署の分け方を保つ案では付けない）。
  `folder_cap` を超えるところはさらに年度でも割る（最大 3 回）。年度は名前・本文の日付からだけ取る
  （年度の段では、更新日時から推したファイルも同じ年度のフォルダに入れ、根拠は `why_here` の括弧書き「年度はファイルの更新日時から推しました」で伝える。フォルダ名には書かない。年度と暦年のどちらで切るかは、名前・本文の日付の多い方で調査ごとに 1 つに決め、件数の少ない古い年は「N年度以前」にまとめる）。
- 未整理は最上位に 1 つ。中は「読めないファイル」（読めず、名前と場所からも帰属を決められないもの）と文書の種類で分ける。
- 開発・システム用のファイル：`compose_system` = `leave`（既定。元の場所に残す。理由 `dev_files`）／`separate`
  （最上位「システム・開発用のファイル」の下に元のフォルダの構成のまま）。個人のフォルダの資料：`compose_personal` =
  `separate`（既定）／`leave`（理由 `personal_kept`）。
- 組み立て方：`work` 業務を先／`case` 案件・相手先を最上位に／`year` 最上位を年度に／`dept` 今の部署の分け方を保つ。
  `plan_propose` は 4 つを作って
  形の点（案件・版違いのまとまり 0.35、1〜2 件のフォルダの少なさ 0.2、最上位の数 0.15、未整理の少なさ 0.15、
  年度の確かさ 0.15）で比べ、最も高いものを既定にする（`dept` は利用者が選ぶ別案なので、0.05 以上勝つときだけ既定）。
- フォルダの軸（node_out の axis）：`cases`（顧客案件）`party`（相手先）`case`（案件・番号）`area`（業務の分野）
  `unit`（業務の中のまとまり）`series` `term` `doctype` `fy` `misc`（件数の少ない業務）`unsorted` `hold`（確認が要る理由）
  `personal` `person` `system` `sysdir`。各フォルダの `basis.text` に、なぜそのまとまりかの 1 文がある。
- 確認は階層（深さ）ごと。`plan_detail.review_levels` 個の階層があり、`level_labels` はその階層に現れるフォルダの
  種類（「業務の分野・案件」など）。同じ階層でも親ごとに分け方が違う。拒否の扱い：`unclear_name` はそのフォルダの
  名前、`too_fine` はそのフォルダを親へ戻す、`same_as_other` は相手のフォルダ（親が違ってもよい。payload に
  `into_axis`・`target_key` を記録）へ寄せる、`too_coarse` はそのフォルダだけを割る、`wrong_files` の移し先は
  どの階層のフォルダでもよい（`plan_level` の `level: 0` で全階層のフォルダを返す）。

### 整理案の要約（plan_brief）

`{id, name, levels[], style（work/case/year。軸を並べる案は null）, style_label, review_levels, level_labels[],
status(draft/reviewing/approved/executed), created_at, updated_at, auto, reasons[], notes[],
nodes{pending, approved, rejected, skipped}, node_total, items{place, dup_copy, leave}, unapplied_rules[], unapplied_overrides,
stale（作った後に走査か分析が変わった）, stale_reason（`rescanned`：読み取りをやり直した／`reanalyzed`：分析をやり直した／null）,
stale_text（利用者向けの文）, built, copied_from, root_personal, root_personal_place}`。stale の案では事前確認も実行の開始もできない（`plan_stale`）

`root_personal`（第 25 回）：調査の対象そのもの（かその上）が個人の置き場（`digger.personal.root_prefix` が空でない。
デスクトップ・個人の OneDrive・「個人/〈人〉」など）なら true。中の資料はすべて、実行の前の確認で個人の資料になる。
整理案の置き方は変えない。画面が案の説明に注意を 1 つ出すための項目で、文言は画面の側で付ける。
`root_personal_place` はその置き場の見出し（`personal.place_name`。違えば null）。`sensitive_files` の `root_personal` と同じ意味。

### フォルダ（node_out）

`{id, plan_id, parent_id, level, axis, axis_label, value, value_label, name, rel_path, status(pending/approved/rejected/skipped),
reject_reason, reject, direct_files, desc_files, dup_copies, basis{text, path_text, strength, group, sources, date_sources, exts,
rules, unanalyzed_files, user_moved_files}, changed, over_cap, over_cap_text}`。`plan_tree` では `child_count` も付く。
`over_cap` はそのフォルダに**じかに**並ぶファイル（`direct_files`）が 1 フォルダの目安 `folder_cap` を超えるときだけ true（下のフォルダの分を含む `desc_files` では判定しない）。`over_cap_text` はそのときの文（「このフォルダにじかに並ぶファイルが N 件で、1 フォルダの目安（50 件）より多くなっています」）。
`changed.reason` が `new`（新しく出たフォルダ）になるのは、作り直す前に確かめたフォルダ（承認・省略・拒否）が 1 つ以上あったときだけ。答えを変えてできたフォルダの文は「分け方の答えを変えてできたフォルダです。確かめてください」。前に使った答えに戻したとき、その答えで前にあったフォルダ（鍵と名前・中のファイルが同じ）には付けない。
分野のフォルダ（axis `func`）の `basis.text` は、その分野がどう作られたかで書き分ける：元のフォルダから作った分野は「元のフォルダ「総務部」をもとにした分野です。そこにあった資料 N 件に、ほかの場所にあった資料のうち中身が近い M 件を加えました」、中身のまとまりから作った分野は「名前・題名・本文の近い資料を集めた「X」の分野です。元の部署や置き場は問いません」。
`basis.text` は画面にそのまま出せる根拠の文。`basis.sources`（軸 group のとき）は出どころの群
`[{kind, kind_label, group_id, gkey, name, status, strength, evidence[], files}]`（違う種類の群が同じ名前なら複数）。

### ファイル（plan_node_files などの item）

`{file_id, rel_path, name, ext, size, mtime, dest_name, dest_path, node_id, action(place/dup_copy/leave), source(auto/user/check/personal),
renamed, unanalyzed_reason, placed_without_text, needs_check, leave_reason, why_here}`（`check` は確からしさの低い置き方＝要確認。
`plan_file` には `check_reason` も付く）。`why_here` は place のファイルの「なぜここに置いたか」の 1 文（専門用語なし。
最後の置き場所について書く。主題・分野に置いたものは決め手を書く：同じ版違い・案件・様式の資料（「版違いの「X」と同じ資料で」）、同じフォルダのほかの資料と共通する名前・題名・本文の語（全体に散らばる語は除く）、元のフォルダ（「元のフォルダ「A/B」にあった資料で」／動かしたものは「元は「A/B」にありましたが」）。要確認は「ここに置きましたが、<理由>ので、確かめてください（手がかり：…）」の形。主題・分野へ動かしたのに同じフォルダのほかの資料と共通する手がかりが 1 つも無いものは要確認にする。利用者が移したファイルは「あなたが指定した
置き場所です」。整理案の `options_json.why_here` に文の一覧 `texts` とファイル → 番号 `of` で持つ。組み立て方の案だけ。
軸を並べる案と place 以外は null）。`dup_copy` には `dup_rep{file_id, rel_path}`、
`plan_unplaced(action=leave)` には `leave_reason_text` が付く。
`plan_node_files` の item には `tags` が付く（第 12 回）：利用者が検索・絞り込みに使う見せるタグ（文字列の配列、最大 6 個）。
組み立て方の案の place の資料だけ。整理案を作ったときに決めて `options_json.tags`（タグの文の一覧 `texts` とファイル →
番号の配列 `of`）に保存し、書き出し（`export-plan` の tags 列）も同じものを使う。ほかは `[]`（第 12 回より前の整理案の
書き出しは、今までどおりその場で作る）。中身と順は「見せるタグ」の段を見る。
`plan_node_files` の item には `record` が付く：定期の記録（kind=record）の資料なら `{group_id, name, order, count, text, split}`
（`order` は判定の担当の回の順（1 から）、`text` は「定期の記録「…」の N 回目（全 M 回）。古い回も残します」、記録の回が
別々の場所に分かれたときは `split` にその理由（`text` の後ろにも付く。無ければ null）。群・回・全件数は整理案を作ったときの
割り当て（`options_json.records`）で、ページごとに 1 度だけ読む。第 10 回より前に作った整理案は作り直すまで null）、ほかは null。
版違いと違い最新の印（latest）は無く、古い回を旧版・片付けの対象にしない。画面は版違いと別の種類として見せ、「最新を選ぶ」
「古い版を旧版へ」の操作を出さない。`sort=record` で、定期の記録を群ごとに回の順に並べ、ほかのファイルは名前の順で後ろに置く。

### メソッド

| メソッド | 書く | params | data |
|---|---|---|---|
| `plan_list` | | なし | `{items[plan_brief], total}` |
| `plan_detail` | | `plan_id` | plan_brief ＋ `cap, level_states[], rules[], executions[{id, kind, mode, dest_root, status, started_at, finished_at}]` |
| `plan_axes` | | なし | `{axes[], files, cap, unapplied_overrides}`。axes の要素：`{axis, label, coverage, folders, max_folder, evenness, score, covered_files, files, first_level_excluded}`（`first_level_excluded` は第 1 階層の候補から外した理由の文。候補なら null） |
| `plan_rules` | | `plan_id` | `{items[{id, kind, payload, created_at, applied, unapplied_reason}], total, unapplied[]}`。直しは名前の仕上げ（親と同じ名前の子を上げる・一般の語の段を作らない・同名の兄弟をまとめる）のあとのフォルダ（画面で見たもの）に当てる。「まとめすぎ」も仕上げのあとの道筋で割る。仕上げで 2 つが 1 つにまとまったフォルダへの直しは、まとまった両方の中身に当たる。当たらなかった直しは捨てず、`applied: false` と `unapplied_reason`（フォルダが今の構成に無い・分ける手がかりが無い など）を返す |
| `plan_propose` | 書く | `create`: `default`（既定の 1 案を作る。既定値）/`all`（3 つの組み立て方を全部作る）/`none` | `{axes[], suggestions[{levels[“@work” など], style, label, default, score, shape{score, cohesion, small_folders, leaves, tops, unsorted_share, period_known}, reasons[], plan_id?}], axis_suggestions[{levels[], label, default:false, reasons[], shape{…}}]（軸を並べる従来の案。作らない）, files, cap, created[], unapplied_overrides}`。配置できるファイルが無ければ `no_files`。ファイルが 5,000 件を超える調査では `use_job`：ジョブ `plan_propose`（params は同じ。進み具合は読み込み・4 つの組み立て方の比較・作成の段ごと。取り消すと整理案を作らない） |
| `plan_create` | 書く | `levels`（軸の配列か「,」区切り。または組み立て方 `["@work"]`・`["@case"]`・`["@year"]`・`["@dept"]`）, `name?`, `choices?`（組み立て方の案だけ。下の plan_questions の `{id: 値}`） | plan_brief。ファイルが 5,000 件を超える調査では、params を確かめたうえで `use_job`：ジョブ `plan_create`（params は同じ。取り消すと作らない） |
| `plan_questions` | | `plan_id?`, `style?`（plan_id が無いとき。work・case・year・dept。既定 work） | `{style, top_origin（folder＝いちばん上の分野が元の部署・業務のフォルダから作られた／content＝中身のまとまりから。folder のときは「元のフォルダにある資料を、中身に合わせて置き直しますか」と聞き、選択肢は「中身に合わせて置き直す」「元のフォルダのまま」。ほかの質問の「仕事の種類」は「いちばん上のフォルダ」と言う）, items[{id, question, description, note, files, default, current, caution, recommended, choices[{top_folders（その答えのいちばん上のフォルダ 4 個まで。置き場の名前は除く）, moved_share, value, label, description, example, example_top_folders, example_sub_folders, moved_files, same_as_current, year_files?, year_from_mtime?, year_unknown?}]}], skipped[{id, reason}]}`。正解が 1 つに決まらない判断（`top` 最上位を部署か仕事の種類か・`cases` 案件の置き場 auto/top/inside・`year` 年度の段 none/top/second・`grain` 主題まで分けるか fine/coarse・`records` 定期の記録の一部の回が案件・相手先に入るときの置き場所 pin/gather（定期の記録が無いか、案件・相手先と重なる回が無ければ出さない））。答えごとに実際に整理案を組み立てて比べ、どの答えでも置き場所の変わるファイルが 2% 未満か、いちばん上と 2 段目のフォルダ（3 件以上のもの）の顔ぶれがほとんど変わらない（いちばん上 1 個か 2 段目 2 個未満の違い）質問は出さず、skipped に理由つきで回す（案件が無い・年度が 1 つだけなど数えて分かるものも同じ）。`default` は整理案の組み立て方の既定（@year なら year=top、@dept なら top=dept）。`current` は plan_id を渡したときの今の値（無ければ null）。`example` は「この調査では、いちばん上は「A」「B」「C」「D」など。中に「X／Y」などができます（置き場所が変わるのは M 件、全体の P%）」の 1 文（いちばん上の顔ぶれが変わる答えでは「いちばん上に「E」…などができます」）で、置き場・個人のフォルダの名前（OneDrive・個人・ダウンロード）や、ほかのフォルダの中に出てきた元のいちばん上のフォルダの名前は例にしない。年度でなく暦年で分ける調査では言い方を「年」にする。grain の説明の例はこの調査の 2 段目のフォルダ、`example_top_folders`／`example_sub_folders` はその答えでだけできるいちばん上／2 段目のフォルダ（「親／子」）。`same_as_current` は今の答えとほぼ同じ構成になる選択肢。`note` はどの答えでもいちばん上の名前の多くが同じときの一言（違いは中の分け方）。年度の質問の選択肢には、年度のフォルダに入るファイル数（`year_files`）・そのうち更新日時だけから推すもの（`year_from_mtime`）・年度不明になるもの（`year_unknown`）を付け、`example` にも書く。更新日時だけのものが半分を超える（または更新日時が複製・移行でそろっている疑いがある）ときは `caution` に注意の文を入れ、説明の先頭にも書き、`recommended` を `none` にする（ほかの質問の `recommended` は既定と同じ）。結果は同じ調査（走査の世代・今あるファイル）・分析・設定・分析の直し・答え・直しの間は使い回す。使い回せる結果が無く、ファイルが 5,000 件を超える調査では `use_job`：ジョブ `plan_questions`（params は同じ。進み具合は `job_status`、`job_cancel` で取り消せる）で下調べすると、結果はジョブの `result` に入り、そのあとの `plan_questions` はすぐ返る。分析前は `not_analyzed`、軸を並べた案は `bad_params` |
| `plan_update_choices` | 書く | `plan_id, choices{id: 値か null}` | plan_brief ＋ `rebuild{…, carry{before, kept, restored, not_restored, reasons[]}}`。変えた判断だけ上書きして作り直す（null は既定に戻す）。plan_brief の `choices` に今の値（既定を含む）。変える前の確認の結果（承認・確認の省略・「その他」の拒否）を答えの組み合わせごとに覚えておき（8 組まで）、前に使った答えに戻すと、鍵と署名（名前と中のファイル）が同じフォルダの結果を戻す（`restored`）。その間に調査か分析をやり直していたら戻さず、`reasons` に理由。`before` は変える前に確認済みだったフォルダの数、`kept` は作り直したあとも確認済みのフォルダの数。ファイルが 5,000 件を超える調査では `use_job`：ジョブ `plan_update_choices`（params は同じ。取り消すと何も変えない。動いている間は整理案を書き換える API が `job_running`） |
| `plan_check_files` | | `plan_id, level?, last_level?, node_id?, offset, limit` | `{plan_id, total, items[item ＋ node_path, level, check_reason, why], by_level{階層: 件数}}`。要確認のファイル |
| `plan_rule_delete` | 書く | `plan_id, rule_id` | `{plan_id, deleted, nodes, files, unapplied_rules}`。直したことの記録を 1 件消して作り直す。拒否から作った記録なら拒否も取り下げる |
| `plan_update_levels` | 書く | `plan_id, levels` | plan_brief ＋ `rebuild{nodes, files, unapplied_rules}`。修正ルールと個別の移動は保つ |
| `plan_duplicate` | 書く | `plan_id, name?` | 新しい整理案の plan_brief（実行済みの案も複製できる） |
| `plan_delete` | 書く | `plan_id` | `{deleted}`。実行に使われた案は `plan_executed` |
| `plan_rename` | 書く | `plan_id, name` | plan_brief |
| `plan_level` | | `plan_id, level, offset, limit, sort(tree/rel_path/name/desc_files/direct_files/status/id。tree は plan_tree と同じ並び), order, status?（値か配列）` | `{plan_id, level, levels, axis, axis_label, state, total, offset, limit, items[node_out ＋ check_files（じかに置く要確認）, check_files_desc（下も含む）]}`。state は下の level_state |
| `plan_reject` | 書く | `node_id, reason, payload` | `{node_id, status, reason, rule_ids[]}`。直しの記録は、そのフォルダの道筋（親までの軸と値）で当てる：改名（`rename_node` の `node_key`）・まとめる／細かすぎ（`parent` と軸・値）・まとめすぎ（`key`）・ファイルの移動（移し先の道筋）。`node_key` の無い古い改名の記録だけは (軸, 値) で当てる（同じ値のフォルダすべて） |
| `plan_unreject` | 書く | `node_id` | `{node_id, status: "pending"}`（作った修正ルールも消す） |
| `plan_approve_level` | 書く | `plan_id, level` | `{plan_id, level, approved, rejected_left, plan_status, next(level_state)}`。上の階層に未確認があれば `level_order`（上で拒否すると作り直しで下の階層のフォルダが変わり、先に承認したものが確認し直しになるため。level_state の `approve_blocked_by_level` に先に見る階層） |
| `plan_skip_rest` | 書く | `plan_id, level` | `{plan_id, level, skipped, plan_status}`。できないときは `cannot_skip`（理由は message） |
| `plan_reproposal` | 書く | `plan_id` | `{plan_id, levels, notes[], before{}, after{}, changed_nodes, nodes, files, unapplied_rules}` |
| `plan_move_file` | 書く | `plan_id, file_id, node_id`（最も深い階層のフォルダ） | `{rule_id, file_id, node_id, dest_name, source, nodes, files, unapplied_rules}` |
| `plan_move_files` | 書く | `plan_id, file_ids[]`（1,000 件まで）と、移し先を `node_id`（今あるフォルダ）か `new_folder{name, parent_node_id?}`（新しく作るフォルダ。parent_node_id が無ければいちばん上。組み立て方の案だけ）のどちらか 1 つ | `{rule_ids[], moved, node_id, target_path, nodes, files, unapplied_rules}`。ファイルごとに移動の直しを記録し、作り直しは 1 回。新しいフォルダの理由は「ファイルを移すときに作ったフォルダです」 |
| `plan_tree` | | `plan_id, node_id?`（省略で第 1 階層）, `offset, limit` | `{plan, node, node（＋check_files, check_files_desc）, children[node_out＋child_count, check_files, check_files_desc], total, offset, limit, totals{place, dup_copy, leave}}` |
| `plan_node_files` | | `node_id, offset, limit, sort(dest_name/rel_path/name/size/mtime/id/record), order, recursive` | `{node, recursive, total, offset, limit, items[]}` |
| `plan_unplaced` | | `plan_id, action(leave/dup_copy), offset, limit` | `{plan_id, action, total, offset, limit, items[]}` |
| `plan_file` | | `plan_id, file_id` | ファイルの item ＋ `extract_reason`、配置の根拠の連なり |
| `naming_export` | 書く | `target(groups/plan), plan_id?(plan のとき), dir?（対象フォルダの外）, kinds?` | `{dir, count, files[], target, plan_id}`。書き出し先の中に日時のフォルダを作る |
| `naming_import` | 書く | `target, plan_id?, tsv_text` か `tsv_path` | `{target, plan_id, kit_size, adopted, fixed, blank, ignored, not_returned, details{adopted[], ignored[]}, rebuilt?}` |

level_state：`{level, counts{pending, approved, rejected, skipped}, total, max_desc_files, over_cap（じかに並ぶ数が cap を超えるフォルダの数）, big_folders（下のフォルダの分も含めて cap を超えるフォルダの数。下の段を省略できない理由に使う）, cap, can_approve,
approve_blocked_reason, approve_blocked_by_level, can_skip_rest, skip_blocked_reason}`。

`plan_reject` の reason と payload：

| reason | payload | 作る修正 |
|---|---|---|
| `unclear_name` | `{name}` | その値のフォルダの名前を変える |
| `too_fine` | なし | 同じ親の下で「その他」にまとめる |
| `same_as_other` | `{target_node_id}`（同じ階層の別のフォルダ） | 相手へまとめる |
| `too_coarse` | なし | 再提案で、最も深い階層ならもう 1 階層足す |
| `wrong_files` | `{moves: [{file_id, node_id}], excludes: [{file_id, group_id}]}`（どちらか 1 件以上） | 個別の移動／まとまりから外す（第 1 段階の修正 exclude も作る） |
| `other` | `{text}` | 記録だけ（フォルダは要修正のまま） |

エラーコード：`bad_params` `not_found` `no_files` `plan_executed` `level_order` `cannot_skip` `job_running` `write_failed`。

session_state の `extensions.plan`：`{plans, by_status{}}`。

## 8. 実行（整理の担当：`digger/execute/`、設計 7・8 章）

流れ：`preflight`（事前確認。操作ログを作るだけで、ディスクには書かない）→ `job_start("execute", {execution_id, execution_token})` →
必要なら `job_start("undo", {execution_id})`。中断した実行の続きも `execute` に一覧から取得した `execution_id` と `execution_token` を渡す（自動では始めない）。

### メソッド

| メソッド | params | data |
|---|---|---|
| `execution_defaults` | なし | `{root, default_dest, inside_dest, execution_blocked, root_risks[], options{dup_policy[], empty_dirs[], verify[]}, option_defaults, trash_available}` |
| `preflight` | `plan_id, mode(copy/move), dest_root?（絶対パス。省略で対象の隣の「<対象名>_Digger整理」）, options?{dup_policy(collect/keep_all), empty_dirs(keep/remove), verify(size/sha256)}, exclude_file_ids?[整数]`（整理から外すファイル。`sensitive_files` の items の file_id をそのまま渡せる） | 事前確認の結果（下記） |
| `execution_list` | なし | `{items[execution_brief], total, interrupted[]}` |
| `execution_detail` | `execution_id` | execution_brief ＋ `options, summary, counts, preflight, undos[], not_undoable` |
| `execution_sensitive` | `execution_id, cursor?, offset?, limit` | `{execution_id, total, offset, limit, items[{file_id, src, dst, status, reasons[]}], sensitive_count, sensitive_checked, sensitive_ack_required, complete, next_cursor, sensitive_ack_token}`（items には `owner_key, owner_label, personal, sensitive` も。事前確認のときの判定の値。前の版の記録では `null`）。事前確認で確定した「見られる人が限られていそうな資料」（整理先に置くもの）の明細を、最後までページ送りで読む（事前確認の結果の `sensitive_planned` は 500 件まで）。判定はやり直さず、事前確認が保存した結果と操作の記録を読むだけ。並びは `sensitive_planned` と同じ（操作の順）。件数と確認の印（`sensitive_ack_token` は全件に 1 つ）は事前確認の結果と同じ。確認の記録が無い予定では `total: 0`・`sensitive_checked: false`。`complete` はこのページで最後まで読み終えたか。中断の続きで判定し直して新しく当たったもの（`options.sensitive_check.added_on_resume`）も、items に持ち主（`owner_key`・`owner_label`）が付く。`sensitive_ack_token` は、初めのページ（`cursor` なし・`offset` 0）から `next_cursor` を `cursor` に渡して順にたどり、最後のページ（`complete: true`）に着いたときだけ返す（第 28 回 高1：サービスの側で全部のページを順に渡したことを確かめる）。`next_cursor` は確認の結果の版に結び付いていて、作り変えたもの・版が変わった後のもの（中断の続きで確認し直した後）は `bad_params`（初めから読み直す）。`offset` で飛ばして読むこともできるが、そのときは印の値も `next_cursor` も返さない。明細の末尾を越える `offset` は `bad_params` |
| `execution_discard` | `execution_id, execution_token`（整理・隔離の status=planned のもの。重複の写しでは識別子は任意） | `{deleted}` |
| `mapping_preview` | `execution_id, status?, op?, offset, limit` | `{execution_id, columns[], total, offset, limit, items[], counts}` |
| `mapping_export` | `execution_id` | `{execution_id, files[{path, size, mtime_ns, in_dest}], dir}`（`DIGGER_HOME/exports` に出し直す） |
| `quarantine_preview` | `offset, limit` | `{dest_root, count, bytes, by_ext[], total, offset, limit, items[{file_id, rel_path, size, dest_path}], notes[], execution_blocked}` |
| `quarantine_plan` | `exclude_file_ids?`（元の場所に残すファイルの番号） | 事前確認の結果（kind=quarantine）。動かすのは `job_start("quarantine", {execution_id, execution_token})`。隔離で動かすファイルに、個人の資料・見られる人が限られていそうな資料があれば、整理と同じ `sensitive_*` を返し、動かすには `ack_sensitive` が要る（第 27 回 中1。拡張子だけで隔離に入る「個人用/〈人〉/機密.db」のようなもの） |
| `trash_dups_preview` | `offset, limit` | `{groups, copies, bytes, trash_available, trash_unavailable_reason, total, offset, limit, items[{group_id, name, sha256, rep, rep_file_id, copies[], copy_items[{file_id, rel_path, size}], bytes}], notes[], execution_blocked}` |
| `trash_dups_plan` | `mode(trash/purge), verify?(既定 true), file_ids?[整数]`（写しごとの選択。`copy_items` の file_id。省略で全部の写し。残す 1 件や対象でない番号が混ざれば `bad_params`、空なら `nothing_to_do`） | 事前確認の結果 ＋ `confirm_count, target_list_files[], irreversible`。対象の一覧を先に `DIGGER_HOME/exports` へ保存する |

事前確認の結果（describe）：`{execution_id, kind, mode, dest_root, plan_id, status, options, same_volume, files_planned, bytes_planned,
dirs_to_create, dirs_to_remove, skipped{理由: 件数}, skipped_text{理由: 文}, skipped_examples{理由: [パス]}, required_bytes, free_bytes,
warnings[{code, message}], blockers[{code, message}], can_execute, total_ops, excluded_count, exclude_not_in_plan[],
renamed_count, renamed[{seq, file_id, src, dst, from_name, to_name, status}], renamed_truncated, renamed_text,
excluded_same_content_count, excluded_same_content[{file_id, src}], sensitive_count, sensitive_planned[{file_id, src, dst, reasons[], owner_key, owner_label}],
sensitive_planned_total, sensitive_planned_truncated, sensitive_ack_required, sensitive_ack_token, sensitive_checked,
sensitive_rules_current}`。

- `skipped_text` と対応表の `reason_text`・`status_text` は、まだ始めていない実行（status=planned）では「〜しません」
  「これから」「外す」、始めた後は「〜しませんでした」「完了」「除外」「まだ行っていません」。
- `excluded_by_user`：`exclude_file_ids` で外したファイル。元の場所から動かさず、対応表に理由を残す。整理案に無い番号は
  `exclude_not_in_plan` に返す（エラーにはしない）。移動で空のフォルダを消すときも、外したファイルのあるフォルダは消さない。
- `excluded_same_content`：外したファイルと中身がまったく同じファイル（写しでも残す 1 件でも）。どの設定（移動・複製、
  写しを `_重複の写し` に集める・それぞれ置く）でも一緒に外し、元の場所から動かさない（写しだけを外しても、同じ中身の
  残す 1 件も外す。中身が同じなら見せてよい相手も同じと見なす）。
- `dup_rep_not_placed`：複製で写しを置かない設定のとき、同じ中身の 1 件も別の理由（読み取りの後に変わった、など）で
  置かないため、その中身が整理先に入らない写し（「置く 1 件と同じ」とは書かない）。
- `sensitive_*`：基盤の `sensitive_files` の判定で、見られる人が限られていそうな資料のうち、この実行で整理先に置くもの。
  1 件でもあれば、整理の実行（`job_start("execute")`）に `ack_sensitive: <sensitive_ack_token>` が要る（無ければ
  `sensitive_ack_required`）。値は事前確認ごとに変わるので、前の事前確認の結果を見て付けた印は効かない。印は実行に残り、
  中断した実行の続きでは、残りに新しく当たる資料が無ければ要らない（下記）。CLI は `execute ... --ack-sensitive`。
  事前確認は、操作の予定とこの確認の結果、応答の組み立てまでを 1 つの取引で行う（途中で止まると、予定ごと残らない。
  第 27 回：確定の後に応答を作れずに失敗することもない）。判定は、置くファイルとその写しの組だけを対象にする（台帳の全件は判定しない。第 27 回 中7）。整理の実行を始めるには、
  確認が成功した記録（`sensitive_checked: true`）が要る（無ければ `sensitive_check_missing`）。
  明細（`sensitive_planned`）は 500 件まで。全件は `execution_sensitive` でページ送りで読む。
  明細が載り切らないとき（`sensitive_planned_truncated: true`、件数は `sensitive_planned_total`）は、
  `sensitive_ack_token` は `null`。値は `execution_sensitive` で最後のページまで読んだときに返す（全件を読めないまま
  確認を終えさせない。第 27 回 高3）。
  確認の結果には判定の決まりの版（`rules_version`。`digger/personal.py` の `SENSITIVE_RULES_VERSION`）を書く。版が違う
  まだ始めていない予定は始めない（`sensitive_check_missing`。前の版で「該当なし」だった結果も使わない。`sensitive_rules_current`
  が `false`）。中断した整理の続きは、これから置く操作（予定・途中）を今の決まりで判定し直し、前の確認の結果に無い資料が
  当たれば、確認の結果を保存し直して `sensitive_ack_required` で止まる（`execution_detail` の `preflight` に新しい
  `sensitive_ack_token`。続きの `execute` に `ack_sensitive` で渡す。第 27 回 高1）。判定が使えなければ
  `sensitive_check_unavailable`（続きを止める。取り消しはできる）。
  続きでは、さらに（第 28 回 高2）：今の走査の記録で確かめられない操作（今の世代に行が無い・元の道筋か照合値が違う。走査を
  途中で止めて世代だけ進んだときなど）は、「判定して当たらなかった」に混ぜず、動かさない（`skipped` / `not_judged`）。
  前の確認で当たっていた資料の理由（根拠）が変わったとき（再分析で機密の理由が足されたなど）も、確認の結果を新しい版に
  する（`options.sensitive_check.changed_on_resume`。前の印は効かない）。
- 照合値の無いファイル（走査で照合値を取らなかった、大きさが単独のものなど）を置く操作には、事前確認のときに照合値を取って
  付ける（実行の直前に比べ、事前確認の後に中身が変わったものは動かさない・写さない。第 28 回 高3）。4 GiB を超えて読まない
  ものは `skipped` / `too_large_to_verify`。読んだ量は実行の `options.baseline_hash`（`hashed, bytes, too_large, changed`）。
  費用：照合値の無いファイルを 1 回読む分（手元の SSD で 4 KB × 10 万件が 10.7 秒、1 MB × 2,000 件が 1.4 秒）。
  ファイルが多いときは、ジョブ `preflight`（下）で走らせると、進み具合を見られて中止もできる。
- 走査で照合値を取らなかったファイル（`hash_all_files` を切った設定・前の版の台帳）を置く操作は、判定に使った中身
  （抽出・分析）と、事前確認で照合値を取った中身が同じだと示せないので、確認の対象にする（理由「中身が、判定したときと同じか
  確かめられない…」。第 29 回 高3）。読み直して判定し直す方は選ばなかった：本文の抽出をやり直すと 10 万件の事前確認が
  大きく伸びる。走査の既定では全部のファイルに照合値があるので、既定の設定では当たらない。
- 隔離（`quarantine_plan`）：未抽出の隔離対象は、走査で SHA-256 を取得していても確認の対象にする。
  `exclude_file_ids` のファイルは元の場所に残し、確認の明細から外す。
  整理・隔離の事前確認はジョブ `preflight` で中止できる。隔離の場合は params に `kind: "quarantine"` を渡す。
  確定開始後かジョブ終了後の中止要求には `cancel_too_late` を返す。
- `renamed`：整理先の同じフォルダに同じ名前が重なるため、名前の後ろに番号を付けて置くファイル（最大 500 件。件数は全部）。

- warnings の code：`cross_volume`（別のドライブ。移動は複製してから元を消す）`long_path` `dest_not_empty` `move_changes_source`。
  画面は全部見せる。
- blockers の code：`no_space`。blockers があれば `can_execute: false`。

execution_brief：`{id, kind(organize/undo/quarantine/trash_dups), mode, plan_id, dest_root, status(planned/running/interrupted/done/undone),
started_at, finished_at, undo_of, by_status, files_done, dirs_done, extras_done, by_kind, can_resume, can_undo, mapping_files[],
mapping_full_files[], mapping_dest_files[], mapping_full_dir, pending_undo}`。
`mapping_full_files` は完全な対応表（実行した人の側の `DIGGER_HOME/exports`。外したファイル・置かなかったファイル・中身の指紋・
理由も含む）、`mapping_dest_files` は整理先に置いた表（置いた資料の行だけ）、`mapping_full_dir` は完全な表の置き場所（第 28 回 高6）。
`pending_undo` は終わっていない取り消しの番号。あれば元の実行は続けられない（`can_resume: false`、`execute` は `undo_pending`。
元の実行の「取り消す」で取り消しの続きを行う。第 28 回 高5）。
`execution_detail` の `options` は、確認の印の値（`sensitive_check.digest`・`sensitive_ack.digest`）を返さない（代わりに
`digest_present`。第 28 回 高1）。
`files_done` は利用者のファイルの操作（複製・移動・ごみ箱・削除・写しの削除）の完了の数、`dirs_done` はフォルダの作成・削除、
`extras_done` は Digger が付随して作ったもの（整理先の対応表のファイル・書きかけの一時ファイル）の後始末。`by_kind` は
`{files, dirs, extras}` ごとの `{planned, doing, done, failed, skipped}`（done は後で取り消したものを含む）。実行の `summary` にも同じ数。
落ちた実行（status=interrupted）は、台帳がまとめて確定する前の分が「途中」のまま残るので、`files_done` は台帳の完了
（`files_done_recorded`）に、続きの初めの調べ直しと同じ判定で実物を読んで済んでいると分かった数を足したもの。
`interrupted_check` = `{doing, done, half（整理先に確かめた写しがあり元も残る）, not_done, failed}`（読むだけで、台帳もファイルも変えない）。
`execution_detail` の `preflight` は、重複の写しの実行では `confirm_count`・`target_list_files`・`irreversible` も持つ。

対応表の行（mapping_preview の items）：`{seq, op, op_text, status, status_text, src, dst, size, sha256, basis, reason, reason_text,
file_id, op_id}`。op：`copy` `move` `mkdir` `rmdir` `remove_copy` `trash` `delete`。整理先の直下に
`_Digger対応表_<日時>.csv`（UTF-8 BOM）と `.json` を書く。完全な表（全部の行。CSV の列：連番・操作・結果・元のパス・
整理先のパス・サイズ・中身の指紋（同じなら同じ中身）・根拠・理由）は `DIGGER_HOME/exports` に置く。整理先（共有される場所）
に置く表は、置いた（複製・移動が済んだ）資料の行だけで、列は連番・操作・結果・元の場所（対象のフォルダから）・整理先の場所
（整理先から）・サイズ・根拠。外したファイル・置かなかったファイル・未実行の行、中身の指紋、理由、元の絶対パス、実行の設定は
書かない（第 28 回 高6：外した個人の資料の名前・場所・理由を共有先に出さない）。JSON の `execution` も同じ形（`note` に、完全な
表は実行した人の側にあることを書く）。取り消しは完全な表（台帳）を使う。

原本を守る決まり（実行の中のファイル操作）：

1 つの操作は、台帳に段階（`ops.phase`）を書きながら進める。段階は
`queued`（始める前。一時ファイルの名前に使う乱数を先に台帳へ書く）→ `copied_verified`（別のボリュームへの複製を
書き終え、ディスクへ書き出し、読み直して元の照合値と一致した）→ `published`（整理先の名前を付けた）→
`source_removed`（元を外した）→ `done`。途中で止まって戻したものは `rolled_back`。
台帳の版 3 で、`ops` に `phase`・`tmp_token`・`tmp_ident`（一時ファイルの実体の識別）・`src_ident`（走査や計画のときの
元の実体の識別）・`dst_ident`（作ったものの実体の識別）を足した。版 2 の台帳は開いたときに列を足して移す
（版 2 で `doing` のまま残った行は段階が無いため、元と整理先が両方あれば確かめられないものとして両方を残す）。
台帳の版 4 で、表 `sensitive_items`（`execution_id, digest, ord, op_id, file_id, reasons, owner_key, owner_label,
personal, sensitive`）を足した。事前確認（と中断した実行の判定し直し）で確定した確認の明細を、操作の順（`ord` は 0 から）に
確認の結果の版（`digest`）ごとに置く。`execution_sensitive` はこの表を範囲で読む（第 28 回 低3。10 万件の明細で
1 ページ 0.15 秒 → 0.036 秒、全 100 ページで約 3.5 秒。手元の SSD）。版 3 までの台帳で事前確認した実行は、初めて
明細を読むときに作る。

- **元を消すのは、写しが確かにディスクにあると分かってから**。別のボリュームへの移動は、一時ファイル
  （`~digger-<実行>-<乱数>.partial`）に書き、そのファイルをディスクへ書き出し、読み直して照合値を確かめ、
  `copied_verified` を台帳に確定してから整理先の名前を付ける。名前を付けた後、整理先のフォルダもディスクへ書き出し
  （macOS は装置ごとに 1 回、ディスクの書き込み順の保証を求める）、その後で元を消す。いくつかの操作をまとめて
  （台帳の 1 回の確定の単位で）この順に進める。
- **確かめたものと消すものを同じ実体に結ぶ**。照合値は開いたハンドルで読み、読む前と後でハンドルの大きさ・更新時刻・
  実体の識別（ボリュームとファイル番号）が変わらないことを確かめる（Windows は読むあいだ、ほかのアプリの書き込みを
  止める開き方で開く）。元を消す直前にも、元の大きさ・更新時刻・実体の識別が、読んだときと同じかを確かめる。
  違えば元を残し、Digger が付けた整理先の名前だけを外す（整理先も変わっていれば両方を残して `kept_both`）。
- **置き場の検証は 1 つの関数**（`platform_fs.path_problem`）で、隔離先・整理先・重複の写しの場所・対象のどれにも、
  事前確認と実行の直前（操作ごと）の両方で使う。絶対パスで、`..` `.` を含まず、文字どおり対象フォルダか整理先の中
  （大文字小文字・文字の正規化が違う書き方は中と認めない）で、そこまでの途中のフォルダにシンボリックリンク・
  ジャンクション・ファイルが無いこと（`outside_roots` / `link_in_path`）。整理先が対象フォルダの中にあると見なす判定は、
  文字だけでなく実体（ボリュームとフォルダの番号）でも比べる。対象フォルダと整理先の実体は最初の実行で台帳に
  記録し、続きや取り消しで別のフォルダに変わっていれば扱わない（`base_changed`）。隔離先がリンクなら `dest_unsafe`。
- **名前を付けるときは上書きしない**。macOS・Linux は「上書きしない改名」、Windows は上書きしない移動を使う。
  使えない場所では、ハードリンクで名前を付け、元と同じ実体だと確かめてから元の名前を外す。それもできない場所では
  普通の改名には落とさず、その操作を止める（`no_safe_rename`）。
- **一時ファイルは、台帳が Digger の作ったものと示すときだけ消す**（台帳の乱数の名前と実体の識別が合うもの）。
  ほかの名前の `.partial` や、識別の合わないものには触らない。
- 移動・削除の直前に、元の大きさと更新時刻と実体の識別が台帳と同じかを確かめる（違えば `changed_since_scan`）。
  同じボリュームでの移動（改名）の直前にも、台帳に照合値（SHA-256）があるファイルは元を読み、台帳の照合値と比べる
  （違えば `changed_since_scan` で動かさない）。既定の `size` でも行う（Codex 第 27 回 高7：事前確認の後に、大きさも
  更新時刻も同じまま中身だけが変わったものを、確かめた資料として動かさないため）。`verify: sha256` のときは、
  台帳に照合値が無いものも読み、照合値を記録する。同じボリュームの移動での `size` と `sha256` の違いは、
  照合値の無いファイルを読むかどうかだけになった。費用：同じボリュームの移動は元を 1 回読む分だけ増える（手元の SSD で、
  4 KB のファイル 10 万件が改名だけの 11.5 秒から 23 秒。大きいファイルは読む速さで決まり、読む量はファイルの合計の大きさ）。
- 中断した実行の続き（`execute`）は、操作の段階と実物を突き合わせる。`queued` で整理先に同じ名前のものがあっても、
  Digger の一時ファイルから作ったと示せなければ自分のものと見なさない（`dest_exists`。上書きしない）。`copied_verified` 以降で
  整理先が一時ファイルの実体と同じなら、元を読み直して照合値を確かめてから元を消す。確かめられなければ両方を残して
  `failed`（`unproven_copy`）。元が無くなっていて、整理先の実体が元の実体と合わないものも `done` にしない。
- 取り消し（`undo`）の準備はファイルに触らない（読むだけ）。移動の途中で両方が残っていたものは、元を残して
  （元の操作は `interrupted_kept_source`）整理先の複製を消す操作を取り消しに入れる。台帳が示す一時ファイルを消す操作も入れる。
  同じボリュームの移動を戻すときは、移動の後に直されたファイル（大きさか更新時刻が違う）に古い照合値を使わない。
  元の実行の `verify` を引き継ぐ。
- 複製の取り消し（`remove_copy`）は、写しが作ったときの実体のままで、読み直した照合値が記録と同じで、元が残っていて
  中身が同じときだけ消す（元が無ければ `original_missing`、元と違えば `original_changed`）。元と写しが同じ実体なら、
  別のフォルダか別の名前の 2 つ目の名前（ハードリンク）と確かめられるときだけ写しの名前を外し、そうでなければ残す（`same_file`）。
- 取り消しで消す対応表のファイルは、書いたときの照合値と同じで、`DIGGER_HOME/exports` に完全な表が残っていて、消す計画の
  ときに読み直したその表の中身が記録と同じときだけ消す（第 28 回 中2）。
- 移動を戻すとき、識別で確かめられないもの（識別の無い前の版の履歴・識別の取れない場所）は、記録した照合値と今の中身が
  同じときだけ戻す。照合値も無いか違えば戻さず `skipped`（`unverified_in_dest`。第 28 回 高4）。中断した操作を照合して
  「済んだ」と分かったものは、照合で得た整理先の識別と照合値を元の操作に残す。
- 取り消しの予定（`kind=undo`、status=planned）は `execution_discard` で消せない（取り消しの準備で元の実行の記録も変えて
  いるため）。取り消しの結果の元の実行への反映と、取り消しの完了は 1 つの取引で確定する。取り消しの操作と元の操作は
  番号で結ぶ（取り消しの `options.op_links`）。同じ取り消しの結果は元の実行の `summary.undo` に重ねない（第 28 回 高5）。
  Digger が作ったフォルダは、作ったときの実体と同じで空のときだけ消す（違えば `replaced_dir`。リンクは消さない）。
  消せずに残ったものがあれば、取り消しは「取り消し済み」にしない。
- 移動を戻すとき、整理先の同じ場所にあるのが移動したときの実体（識別）と違えば、元の場所へ戻さず `skipped`
  （`replaced_in_dest`）。元の実行の操作は完了のまま（第 27 回 高4）。
- 途中で止めた取り消し（`interrupted`、落ちて `running` のまま残ったものも）があるとき、元の実行をもう一度取り消すと、
  新しい取り消しを作らずに止まった取り消しの続きを行う（応答の `execution_id` はその取り消し。第 27 回 高5）。
- 失敗のときに整理先から外すのは、元が残っていて、整理先が Digger の付けた実体のまま（大きさ・更新時刻・識別が同じ）の
  ときだけ。元が無くなっていれば整理先を残す（`kept_both`）。
- 重複の写しのごみ箱送り・完全削除は、`verify` によらず、写しごとに代表を読み直し、写しも読み直して照合値を確かめる。
  代表と写しが同じ実体（大文字小文字違いの別名やハードリンク）なら消さない（`same_file`）。ごみ箱が使えるかは写しの
  場所ごとに確かめる（`trash_unavailable`）。写しが既に無いときは代表を確かめられたときだけ `done`
  （確かめられなければ `removed_rep_unverified`）。
- **完全削除は件数の確認と対象一覧の確定を通ったものだけ**。`trash_dups_plan` は対象の一覧（CSV・JSON）を
  `DIGGER_HOME/exports` に書けなければ実行を作らない（`target_list_failed`）。`trash_dups` で件数を確かめるとき、
  一覧のファイルが残っていて中身が台帳と同じかを確かめる（`target_list_missing` / `target_list_changed`）。
  確かめた結果（件数・一覧の照合値・連番）は台帳に残し、`execute` など**どの入口から始めても、続きでも**、
  これと台帳の対象が同じかを確かめる（無ければ `confirm_required`、違えば `target_list_changed`）。
- Windows で読み取り専用の属性を外して消すのに失敗したら、読み取り専用に戻す。

残る危険（この版で防げないもの。実機での確かめ方は `docs/WINDOWS_CHECKLIST.md`）：

- 消す直前に確かめてから実際に消すまでのごく短いあいだに、ほかのアプリが同じ名前のファイルを差し替えると防げない
  （名前で消すため。Windows のハンドルで消す方法は使っていない）。
- macOS・Linux には、読むあいだほかのアプリの書き込みを止める方法が無い（読む前と後の状態を比べて見つけるだけ）。
- ネットワークのドライブ（SMB）・FAT・exFAT では、実体の識別が無いか、つなぎ直すと変わることがある。そのときは
  大きさ・更新時刻・照合値だけで確かめる。フォルダのディスクへの書き出しは、Windows とネットワークのドライブでは
  効かないことがある（効かなかった数は `summary.dir_sync_failed`）。
- 更新時刻の細かさが粗いボリューム（FAT は 2 秒、HFS+ は 1 秒）へ移動すると、更新時刻の端数は失われる。
- 別のボリュームへの移動では、アクセス権（ACL）・代替データストリーム（ADS）・暗号化（EFS）・拡張属性は複製しない
  （中身と更新時刻だけ）。確かめもしない。
- 停電（ディスクのキャッシュに残った書き込みが失われる）は、このテストでは再現できない。プロセスを強制終了する
  試験と、各境界で止める試験だけをしている。

### 予定の番号と識別子（第 30 回 高5）

- 実行の予定の番号（`execution_id`）は使い回さない。消した予定の番号を新しい予定に当てない（台帳の meta
  `execution_id_high` に、これまでで一番大きな番号を残す）。古い画面が消えた予定の番号で確定・破棄すると `not_found`。
- 予定ごとに、使い回さない識別子 `execution_token`（32 桁の 16 進）を付ける。返すところは、事前確認の結果
  （`preflight`・`quarantine_plan`）・`execution_detail` の `preflight`・`execution_list` / `execution_brief` の各行。
- 整理・隔離の開始と再開（`execute`・`quarantine` の params）および `execution_discard` では、`execution_id` と
  `execution_token` が必須。識別子の省略・`null`・不一致は `execution_changed`。古いクライアントは一覧や事前確認の
  応答から識別子を取得して渡す。隔離の実行番号を省略する旧形式は `bad_params`。先に `quarantine_plan` を呼ぶ。
- `trash_dups`・重複の写しの予定の破棄・`execution_sensitive` の識別子は任意。渡した値は台帳と照合する。
- 実行の開始・予定の破棄は、読み取った状態と識別子を条件にして台帳を更新する。
- 識別子が無い旧台帳の整理・隔離には、台帳を開くときに識別子を一度だけ補う。中断した実行は一覧を読み直して続ける。
  旧形式の事前確認は `preflight_stale`、旧版の機密確認は `sensitive_check_missing` で止まる。未開始の予定を破棄し、事前確認をやり直す。
  CLI の `--execution` は保存済みの識別子を取得する。

古い台帳の明細を生成する場合も、予定の識別子と明細の版が一致するときだけ保存する。ページを返すまでに版が
変わった場合は `execution_changed` を返すので、初めのページから読み直す。

### 既知の限り：確かめてから動かすまでのあいだ（第 28 回 中1・中2）

Digger は「中身を確かめる」と「改名・削除する」を、別々の呼び出しで行う。改名と削除はパスに対して行うので、
そのあいだに別のアプリが同じパスを別のファイルに差し替えると、確かめたものと別のものに触る余地が残る。
間隔は 1 件あたりミリ秒の単位。媒体ごとの起こりやすさは測っていない。

- **同じボリュームの移動**
  - 改名の直前に、書き込みを止めたハンドル（Windows）で中身を確かめ、ハンドルを閉じてから改名する。
    閉じた後は書き込みの拒否が効かない。POSIX は読んでいるあいだも書き込みを止めない。
  - 改名の後に、整理先の実体（識別・大きさ・日時）が確かめたものと同じかを見る。違えば、上書きしない改名で
    元の場所へ戻し、`skipped` / `changed_since_scan` にする。戻せなければ整理先に置いたまま、識別を記録してログに
    残す（取り消しで戻せる）。
  - 戻すあいだにも、同じ種類の隙間がある。
- **別のボリュームの移動**
  - 写しを公開した後、元を消す直前に、元をもう一度確かめる。確かめてから消すまでのあいだの差し替えは、
    Windows の削除の共有・POSIX の unlink がパスで行うため、防げない。
- **複製の一時ファイル**
  - 一時ファイルは自分だけが読める形（0o600）で作る。
  - 元の権限・日時を写すのは、読んだ中身が確かめた照合値と同じと分かった後。違えば、権限を写さずに消す
    （`changed_since_scan`）。
  - 照合値の無いファイルも、事前確認で照合値を付けるので同じ扱い（`too_large_to_verify` は動かさない）。
  - 整理先の親フォルダの権限（ほかの利用者が一覧できるか）は Digger では変えない。共有の媒体
    （SMB・NFS など）では、0o600 が保たれるかは媒体の実装による。
- **ハンドルに結び付けた改名をしない理由**
  - Windows の `SetFileInformationByHandle(FileRenameInfo)`、Linux の `renameat2` と親フォルダのハンドルでは
    狭められる。ただ、ネットワークの媒体・FAT/exFAT で効き方がそろわない。
  - 製品の版では、改名の後の確かめと戻しで扱う。

### ジョブ

| kind | params | result |
|---|---|---|
| `preflight` | `preflight` メソッドと同じ（`plan_id, mode, dest_root?, options?, exclude_file_ids?`） | `preflight` メソッドと同じ。進み具合の `phase` は `preflight_plan`（予定づくり）→ `baseline_hash`（照合値取り。`done/total` は件数、`current` は読んでいるファイル）→ `preflight_check`（資料の確かめ）。中止・失敗なら予定ごと残さない。同期の `preflight` メソッドもそのまま使える。ジョブが動いている間、同期の `preflight` は `job_running` |
| `execute` | `execution_id` | `{execution_id, status, summary{by_op, by_status, reasons, bytes_done, files_done, total, reconciled, mapping_files[]}}`。done/undone の実行なら `already: true` で何もしない |
| `undo` | `execution_id`（取り消す実行） | `execute` と同じ ＋ `undo_of`。`summary.undo_result` = `{undone, not_undone, left, target_id, plan_id?, plan_reopened?, plan_kept_reason?}` |
| `quarantine` | `execution_id`（`quarantine_plan` で作ったもの。省略で作って動かす）、`ack_sensitive?` | `execute` と同じ。確認が要る資料があるのに印が無ければ `sensitive_ack_required`（省略して作った場合も、印が無いので動かさない。`quarantine_plan` の結果を見て印を付ける） |
| `trash_dups` | `execution_id` と、ごみ箱なら `confirm: true`、完全削除なら `confirm_count`（対象の件数） | `execute` と同じ |

- 実行の前に、整理案が事前確認の後に変わっていれば `plan_changed`、blockers があれば `blocked`、空きが足りなければ `no_space`、
  整理先が危ない場所に変わっていれば `dest_*`。
- 整理の実行を始めると整理案は `executed`。取り消しで、その整理案の実行に完了のまま残った操作が無くなれば `approved` に戻り
  （`plan_reopened: true`）、同じ案で事前確認からやり直せる。残れば戻さず `plan_kept_reason` に理由の文。
- ごみ箱へ送ったもの・完全に削除したものは取り消せない（`not_undoable`）。

エラーコード：`bad_params` `not_found` `execution_blocked` `root_missing` `plan_not_approved` `plan_changed` `blocked` `no_space`
`dest_inside_root` `dest_contains_root` `dest_unsafe` `dest_not_dir` `dest_parent_missing` `execution_locked`（同じ場所へ別の窓・
別の調査から実行中） `job_running` `confirm_required` `confirm_mismatch` `trash_unavailable` `nothing_to_do` `already_undone`
`not_undoable` `nothing_to_undo` `not_started` `outside_root` `target_list_failed`（対象の一覧を保存できない）
`target_list_missing`（確かめた一覧のファイルが無い） `target_list_changed`（一覧と台帳の対象が違う）
`sensitive_ack_required`（見られる人が限られていそうな資料を置く実行に、確認の印が無い）
`sensitive_check_missing`（事前確認の結果に、見られる人が限られていそうな資料の確認が成功した記録が無い。前の版の台帳の予定・事前確認の途中で止まった予定。判定の決まりの版が違う予定も。事前確認をやり直す。始まった実行の続きでは、残りを今の決まりで判定し直す）
`undo_pending`（この実行の取り消しが途中。元の実行の「取り消す」で取り消しの続きを行う。第 28 回 高5）
`execution_changed`（渡した `execution_token` が台帳の予定と違う（第 30 回 高5）、または実行を始める直前に、その実行の状態が読んだときから変わった：別の接続で始まった・予定が消された。
一覧を読み直す。`execution_discard` も、読んでから消すまでに始まったものは消さない（`bad_params`）。実行のジョブが
動いている間は `job_running`。第 29 回 中2）
`preflight_stale`（始まっていない整理・隔離の予定が、前の版の事前確認で作ったもの（`options.preflight_version` が今の
`PREFLIGHT_VERSION`＝29 と違う。版 3 の台帳の予定など）。事前確認をやり直す。`execution_brief` の `preflight_stale: true`・
`can_resume: false`、事前確認の結果の `preflight_stale: true`・`can_execute: false` で先に分かる。中断した実行の続きは止めず、
残りの照合値を取り直して確認の結果を新しい版にする（前の印は効かない）。第 29 回 高1）
`sensitive_check_unavailable`（事前確認で、その確認ができない。判定のメソッドが無いときも、判定の途中で台帳の読み取りなどに失敗したときも、このコードにそろえる。予定を残さない。第 27 回）
`plan_stale`（整理案を作った後に読み取りか分析をやり直した。メッセージは「…やり直しました。調査結果が更新されたので、整理案を
作り直してください…」。事前確認と、実行を始めるときに確かめる。始まった実行の続きと取り消しでは確かめない）。

session_state の `extensions.execute`：`{interrupted[], running[], execution_blocked, planned[]}`。`interrupted` があれば、
「続きを実行」と「取り消す」を選ばせる。

### CLI

```
python -m digger plan propose|create|list|show|level|approve|reject|repropose|skip-rest|tree|move-file|naming-export|naming-import --session S ...
python -m digger plan create --session S --levels @work     # 組み立て方で作る（@case / @year / @dept も）
python -m digger export-plan --session S --plan P --out FILE.csv [--overwrite]
    # 評価用の CSV（列 path, dest_folder, tags）。path は対象ルートからの相対、dest_folder は整理後の相対フォルダ
    # （整理案に入れないファイルは空）、tags は | 区切り（整理案に保存した見せるタグ＝plan_node_files の item の tags と同じ。第 12 回より前の整理案は
    # 判定の担当の project・party（自分の組織は除く）・state・tag をこの順にその場で並べる。最大 6 個）。
    # 書き出し先は対象フォルダの外だけ。既にあれば上書きしない
python -m digger execute --session S --plan P --mode copy|move [--dest D] [--dup-policy ...] [--empty-dirs ...] [--verify ...] [--yes]
python -m digger execute --session S --execution E          # 事前確認済みの実行を始める／中断した実行の続き
python -m digger undo --session S --execution E
python -m digger executions --session S
python -m digger mapping --session S --execution E [--export]
python -m digger quarantine --session S [--run]
python -m digger trash-dups --session S [--mode trash|purge] [--run --yes | --run --confirm-count N]
```

### 分析の追記（第 17 回）

- 事柄のフォルダの中の定期の記録を「案件の資料」に数えない形・記録も事柄に含める形、相手先＋表題の句＋時期の近さで番号の無い件の
  核を作る形を試した。どれも不採用で、第 20 回で実装を消した（数字は review/progress_analyze.md 第 17 回）。

### 分析の追記（第 18 回、頑健性）

- `orgtopics._split_containers`（第 20 回から切り替えなし）：最上位の鍵（元フォルダの最初の意味のある段）のうち、教師の `CONTAINER_SHARE`（0.3）以上を持つものを、1 段下の名前で分けたときの「1 件ずつ抜いた kNN の κ」が `CONTAINER_GAIN`（0.15）以上上がるなら、入れ物の段（年度・共有の根）とみて 1 段下ろす。名前の形（「R6年度」）では見分けない。`info.container_split` に下ろした数。
- `orgtopics.KEY_MIN_LIFT`（既定 1.0）と `_incoherent_keys`：最上位の鍵の教師で、近い教師の多数がその鍵になる割合が、その鍵の割合（偶然）の 1.0 倍未満のものは教師にしない（いろいろな業務の資料が混ざる置き場）。0 で切。`info.incoherent_keys` に外した数。
- `describe._break_project_ties`：同じ点の案件が 2 つ以上付いた資料で、名前・フォルダ名に出る資料の多い番号を主にする（1 位だけ点を 0.01 上げる）。番号の文字の並びで選ばれる案件が変わる問題への手当て。第 18 回は d で −0.41 のため切だったが、整理案の第 18 回の新しい既定（案件をその資料の多くがいた最上位の中に置く）と組むと 7 データで平均 +0.10・最小 −0.03 になり、第 20 回から既定（切り替えなし）。

### 分析の追記（第 19 回、名前・題名のタグ）

- 書類の複合語のタグ（`describe._name_tags`。第 20 回から切り替えなし）：名前・題名の終わりの書類の語尾の句（`doctype_by_suffix`。「業務手順書」「資産台帳」「備品貸出記録」）を書類のタグにする。今の書類のタグ（「手順書」）がその句の終わりなら置き換える。ひらがなを含む句と「等・及・並・各・又」で始まる句は出さない。
- 「第 N 回」のタグ（同じ）：名前・題名の「第 N 回」を tag にする（`第3回`。source は `number:fact`）。
- `describe.okurigana_word`（第 20 回から切り替えなし）：送り仮名だけのひらがなを含む句（「問い合わせ対応」「引継ぎ」「振り返り」）も名前・表題の句にする。助詞でつないだもの・〜方（「使い方」）・文の切れ端は出さない。
- タグの 1 つも無い資料に、名前・題名・本文の最初の行の句を 1 つ出す形は、f だけ +0.09 のため不採用（第 20 回で実装を消した）。

### 分析の追記（第 21 回）

- 学習した組の判定を外した（上の「学習」）。設定 `pair_model` は読み捨て（`rules_get` の `retired`、分析のログに警告）。
- 書類の種類の名前の主題を相手先で分ける（`orgtopics.SPLIT_DOCTYPE_PARTY`、既定 入。`_split_doctype_by_party`）：
  主題のまとまりの名前の 1 位の候補が書類の種類の語だけ（textkit.DOCTYPES の表記。「見積書」「稟議・報告書」）で、
  構成員の相手先（party。8 割を超える構成員に出るもの＝自分の組織のようなものは除く）が 2 つ以上・それぞれ 2 件以上に分かれるとき、
  相手先ごとのまとまりに分け、相手先の無い資料は残りのまとまりにする。名前は分けた後のまとまりごとに付け直す。
  同じ種類の書類が別々の相手先・主題から 1 つの主題に集まる型（上流の「誤りの型」2）への手当て。定期の記録（series）には効かない。

### 分析の追記（第 23 回）

切り替えは置かない（どれも既定で入る）。

- 番号（`identifiers.find`）：「MS」＋数字も番号にする（物件の番号など）。文字コードの名前（MS874・MS932・MS936・MS949・MS950）だけは除く。
- 番号の付け替えの対応表（`features._alias_rows`／`_apply_aliases`）：一覧のファイル（形の同じ番号が `case_listing_min_identifiers`
  以上ある）で、行に頭の英字の違う番号がちょうど 2 つあるものを対応の行とする（先頭 `ALIAS_MAX_ROWS`＝2000 行まで）。どちらの番号も
  1 つの行にだけ出る組だけを使い、名前・パスに少なく出るほうを旧番号として、多く出るほうに寄せる（枝番つきの「旧-枝番」も「新-枝番」に）。
  同じ数のときと、どちらかが名前・パスに出ないときは寄せない。数字だけの旧番号（「041」）は寄せない（同じ相手の別の件のフォルダに
  出ることがあるため）。
- 枝番の書き方の揺れ（`features._join_subnums`）：名前の「番号_枝番」（`AB007_203`）は、同じ頭の英字・同じ桁の枝番で「番号-枝番」の形が
  名前・パスに 1 つでもあるときだけ、「番号-枝番」に寄せる。
- 番号の案件のまとまり（`case.detect`。引数 `records` に確かな定期の記録のファイルを渡す）：
  - 定期の記録だけのまとまり（確かな kind=record か、名前から日付・数字・番号を除いた表記が同じで名前の日付がみな違うものが
    `RUN_MIN`＝3 件以上）は案件にしない。
  - フォルダ名で同じ名前と対になる番号（「〈番号〉_〈名前〉」。相手先・物件）では、中の定期の記録を外す。外した記録の置き場の
    フォルダ名を名前に含むファイル（同じ定期の手配の請求）も外す。番号を名前に持つファイルの 2 件以上に共通する語があるときは、
    番号がフォルダにしか無いファイルを、名前か相手先のフォルダより下のフォルダ名にその語を含むものだけ残す（共通の語が無いときは残す）。
  - 工事番号の日報のように、対になる名前の無い番号の中の定期の記録は外さない。

### 分析の追記（第 24 回）

- 相手先・物件の番号の定期の記録の事柄（`describe._paired_records`。切り替えなし）：フォルダ名で同じ名前と対になる番号
  （`case.paired_codes`。「〈番号〉_〈名前〉」で、その名前は他の番号と対にならない。年の部分・期間は問わない）について、
  その番号を名前・パス・題名・本文の項目に持つファイルのうち定期の記録（確かな kind=record か、`case.run_stem` が同じ 3 件以上の並び）
  が 2 件以上あれば、それらに `project` を足す：値 `〈番号の鍵〉#r:〈並びの名前〉`、見せる名前「〈番号〉 〈並びの名前〉」、点 0.7、source=`group`。
  第 23 回でこれらの記録を番号の案件のまとまりから外したため、整理案で相手先の区別が失われ、別々の相手先の記録が 1 つの葉に
  まとまることがあった。相手先の事柄（番号の案件）と同じ値にはしない（記録が案件の葉に混ざる）。予測 CSV の案件の列は変わらない。
  記録だけの番号（対になる名前の無い番号）の記録には付けない。

### 分析の追記（第 25 回）

- facet `owner`（新設。`describe.personal_owner`）：個人の置き場（personal=private）の資料に、持ち主の名前を付ける（value・label＝フォルダ名の NFKC、点 0.7、source=path）。
  - 部署の下の個人の置き場（T4）は、いちばん浅いそのフォルダの名前（「営業/〈人〉/memo」でも〈人〉）。
  - 「個人」「私用」「デスクトップ」（半角カナも NFKC でそろえる）などの直下のフォルダ名。ただし OS・クラウドの既定の名前
    （デスクトップ・ドキュメント・ダウンロード・ピクチャ・OneDrive・Dropbox・Google Drive・iCloud・新しいフォルダー など）は持ち主にしない。
  - 組織の OneDrive（「OneDrive - 〈組織名〉」）の中は、組織名を持ち主にしない（付けない）。
  - 決まらないファイルには付けない。
- 機器・取り込みが付けた名前（`describe._device_name`。日付・番号を除くと scan・fax・img・dsc・スキャン などの語と数字だけが残る名前）：
  名前の語を分野・主題の語と名前の句（`DocVectors` の name）に入れない。タグには残す。
- 手がかりの無いファイル（`describe._blank_intake`）：機器の名前で、題名も読める本文も無く、取り込みの置き場（スキャン・FAX 受信・
  メール添付・ダウンロードなどの小さな組み込みの一覧）か最上位にあるものは、分野・主題（function・subject）を付けない（近くのファイルから推さない）。

### 分析の追記（研究 2026-12-10：相手先が主軸の置き場の最上位）

- `orgtopics.AXIS_TOPS`（既定 入）：元のフォルダの最初の意味のある段の型を `_axis_kinds` で判定します。
  - 型は field（分野）／doctype（書類の種類：textkit の辞書）／person（担当の語＋人名らしい名前）／device（FAX・スキャン・複合機）／party（相手先の入れ物）です。
  - 相手先の入れ物は `_party_containers` で判定します。子のフォルダの半分以上（2 つ以上）が、その下の資料の半分以上の相手先（facet party）の名前を含むフォルダです。
- 次の 2 つを満たすとき、元のフォルダを分野の手本にしません（`info.axis_share`・`info.axis_kinds`）。
  - 鍵のある資料のうち、分野でない型の割合が `AXIS_SHARE`（0.5）以上
  - party の割合が `AXIS_PARTY_SHARE`（0.2）以上
- そのとき `_axis_tops` で最上位を作ります。
  - 次の条件を満たす相手先は、その相手先を最上位にします。その中の主題は `_subjects` で作ります。
    - 資料が `AXIS_PARTY_MIN`（3）件以上
    - その相手先が出る資料の `AXIS_PARTY_PATH`（0.5）以上で、名前かフォルダ名にもその相手先が出る
  - 残りの資料は、中身だけの最上位（`_content_tops`）にします。
  - `info.axis_party_tops` に、相手先の最上位の数を残します。
- `orgtopics.CONTENT_TOP_CAP`（既定 0.3）：中身だけの最上位（`_content_tops`）で、主題の重心を平均連結で近い順に併合するときの上限です（`_labels_capped`）。
  - 1 つの最上位の資料の割合がこれを超える併合は飛ばします。まとまりが目標の数になったら止めます。
  - 0 で切（前のしきい値の走査に戻る）。
  - 併合の計算の誤り（Codex 第 26 回レビュー 中5）を直した後の値です。直した後の dev は 0.25 で 71.83、0.3 で 72.26、0.35 で 71.46、0.4 で 72.17 と、値の小さな違いで 1 点近く動きます。0.3 は dev と j で決めた値で、ほかの組織のフォルダで同じように効くかは確かめていません。
- 点（quality v1.3、参照 2 つの最大。同じ時点の切／入）：

| データ | 切 | 入 | 差 |
|---|---|---|---|
| j | 65.85 | 70.57 | +4.72 |
| dev | 72.24 | 72.52 | +0.28 |
| a〜f・k・folder の改変版・封印 | — | — | ±0（切り替わらない） |

  - 確かな層の適合率と再現率は変わりません。
- 10 万件：`_axis_kinds` は 1.0 秒です。
- 試して不採用（実装は消しました）：分野でない型の鍵を教師にしない形です。人・機器を外すと k −1.9 でした。書類の種類のフォルダが業務の区分とかなり重なるためです。

### 分析の追記（第 26 回）

- 件の固有の鍵（本文。`affinity.body_key_links`、`affinity.BODY_KEYS` 既定 入）：番号の確かな件（case の auto の群。2〜40 件）ごとに、
  - 鍵の語：構成員の半分以上（2 件以上）の文書の語（`orgtopics.DocVectors.ids`：名前・題名・見出し・本文の語と 2 語のつなぎ）で、
    全体では「件の大きさ×2＋3」件以下にしか出ないもの。
  - 件の固有名詞：構成員の名前・パス・題名・本文の頭（2000 字）の固有名詞（地名・組織名など）と、その前後とつないだ 2 語のうち、構成員の 2 件以上にあるもの。
  - 番号の確かな件に入っていない資料で、鍵の語が 3 つ以上一致し、その中か資料の語に件の固有名詞が 1 つ以上あり、ほかの件の鍵の語が
    3 つ以上一致せず、名前に件の語に無い固有名詞が無く、更新時刻が件の期間の前後（60 日か期間の長さ）に入るものを、その件の候補にする。
  - 手引き・日付だけの名前・汎用の名前・定期の記録は付けない。
  - 候補の群（kind=case、status=candidate、gkey `cand:bk:〈件の鍵〉`、構成員は件の資料＋足す資料、足す資料の根拠 type=`body_key`）。
    確かな層・整理案（project）は変えない。

### 分析の追記（第 27 回）

- 事柄のフォルダの件（`case.event_groups`、`case.EVENT_CASES` 既定 入）：番号も名前の件も無い件に、事柄のフォルダ
  （`affinity.folder_events` の project `e:〈フォルダ〉`。3〜40 件・意味のある名前・120 日以内・種類 2 つ以上・定期の記録を除く）を核として使う。
  - 群にするのは、フォルダの中の資料（source `near:event`）のうち、書類の種類（doctype）の分かる資料が 2 件以上あり
    （`EVENT_DOC_MIN`。手引き・掲示・研修資料の置き場は種類の無い資料ばかり）、半分以上がすでに確かな件にいないもの。
  - 確かな層（gkey `ev:〈フォルダ〉`、status auto、根拠 type `event_folder`）：`EVENT_CERTAIN` が入で、フォルダ名に数字（番号・年）か
    固有名詞（人の名前だけの名前は除く）があり、持ち主（owner）の名前でなく、構成員がどの確かな件にもいないもの。
    ほかの置き場から寄せた資料（source `near:link`）は、パスにフォルダ名の固有名詞があるものだけ入れる。
    （この 2 つの条件は第 29 回で締めた。下の「分析の追記（第 29 回）」）
  - それ以外は候補（gkey `cand:ev:〈フォルダ〉`、status candidate）。寄せた資料のうち固有名詞の裏づけの無いもの（根拠 type `event_link`）も候補にだけ入る。
- 完全重複の広げ方（`pipeline.propagate_dups`）：写しが `DUP_PROPAGATE_MAX`（50）件を超える内容は群に広げない（完全重複の群には出る）。
- 件の固有の鍵（第 26 回）の直し（Codex 第 26 回）：完全重複は 1 文書に数える（核の大きさ・語の支持・語の多さ）／更新時刻の無い資料は
  期間に入れず候補にもしない（有効な時刻が 2 つ無い核は使わない。前後の幅は 365 日まで）／名前の矛盾は固有名詞そのもの
  （`affinity.proper_words`）で比べる／2 つの件に属する資料の固有名詞はどちらの件にも配る（`describe.core_anchors`）／
  足した資料の根拠の source は `name_title_body`（名前・題名・本文を合わせた語。以前は `body_text`）。
- 分析の結果（`analysis_runs.summary_json` と analyze の戻り値）に `diagnostics`（配列。`{code, text}`）を足した。
  形態素の辞書が開けず件の固有の鍵を使えないときに `body_keys_off` を出す。

### 分析の追記（第 28 回：時間とメモリ）

- 結果は変えない（9 データの plan.csv・全部の層と確かな層の P/R が同じ）。語の判定の覚え（`textkit.fold`・`doctype_of` の短い文字列、
  `describe` のタグの候補の判定）を足し、タグの計算の後に放す（`describe.clear_tag_caches`）。API の形は変わらない。

### 分析の追記（第 29 回：Codex 第 27 回の再点検）

- 事柄の件の群の鍵と、資料の project の値の対応（`case.event_group_key`・`case.event_project_value` の 2 つの関数だけで決める）：
  - 資料の project の値：`e:〈フォルダ〉`（`affinity.folder_events`。source `near:event` はフォルダの中、`near:link` はほかの置き場から寄せた資料）
  - 確かな層の件の群の鍵：`ev:〈フォルダ〉`（`e:` を `ev:` に替えた文字列）。候補は `cand:ev:〈フォルダ〉`
  - 群の根拠（evidence）と extra に `project`（`e:〈フォルダ〉`）を持つ。
  - 利用者が `ev:〈フォルダ〉`（か `cand:ev:〈フォルダ〉`）の群を却下すると、`facet_sync.sync` が `e:〈フォルダ〉` の project を、
    群に入らなかった資料も含めて、その値を持つ資料すべてから外す（取り消せば戻る）。群から外した資料・群へ入れた資料の project も
    `e:〈フォルダ〉` で外す・付ける（以前は群の鍵 `ev:…` をそのまま値にしていた）。
- 事柄の件の確かな層の条件を締めた（`case.event_groups`）：
  - フォルダ名の数字は、設定の番号の決まりで取れた番号（source path の識別子）がフォルダ名にあるときだけ数える（年・1 文字の数字は数えない）。
  - 祖先のフォルダ・構成員が個人の置き場（`digger.personal.is_personal_file`、性質 personal=private）なら確かな層にしない。
    祖先に掲示・お知らせ・回覧・様式・書式・雛形・テンプレート・マニュアル・手引きの置き場があっても同じ。
  - 固有名詞は、同じ親の別のフォルダ名に出ないものだけ数える（物件・地名の並びのフォルダは、その事柄だけの名前でない）。
  - ほかの置き場から寄せた資料は、ファイル名か題名にフォルダ名の固有名詞があるときだけ確かな層に入れる（道筋のどこかにあるだけでは入れない）。
  - 件数（3 件以上・種類の分かる書類 2 件以上・確かな件にいる割合）は中身の単位で数える（完全重複は 1 件）。
- 件の固有の鍵（`affinity.body_key_links`）：核の完全重複は、写しの語を合わせて 1 文書に数える（どの写しを代表にしても同じ結果）。
  名前の固有名詞の矛盾は、構成員の名前・題名・本文の頭の固有名詞（`describe.core_anchors`）とも比べる。
  候補の群（`cand:bk:〈件の鍵〉`）の根拠に `core`（広げる元の件の鍵）を足した。
- タグの文書頻度（`describe._tags`）：完全重複は、写しの名前・題名の語を合わせて 1 文書に数える（並びに依らない）。
- 完全重複の広げ方：写しが `DUP_PROPAGATE_MAX`（50）件を超える内容は群に広げず、群の根拠に
  `dup_copies_skipped`（配列。`{file_id: 群の構成員, copies: 広げなかった写しの数}`）を残す。
- 取り込みの置き場の判定（`describe._blank_intake`）：括弧・番号の頭を外したフォルダ名（「【ＦＡＸ受信】」）でも見る。
- 定期の記録の事柄（project `〈番号の鍵〉#r:〈並びの名前〉`）は、同じフォルダの資料へ広げる種にしない（`affinity.candidates`。
  記録でない資料に記録の値が付いていた）。

### 分析の追記（第 30 回：Codex 第 28 回の点検）

- 候補の元の核と、採用で足す資料（分析・利用者の採用・整理案で共通の決まり）：
  - 既存の件を広げる候補の根拠（evidence）に `core`（広げる元の件の gkey）がある。本文の鍵の候補 `cand:bk:〈件〉` と、
    確かな件のある事柄の候補 `cand:ev:〈フォルダ〉`（core は `ev:〈フォルダ〉`）。`core` のある候補は、重なりの多い別の件でなく
    必ず `core` の件を広げる（`extends` = `core`）。
  - 広げる候補の根拠の `add`（ファイル ID の配列）が、採用で足す資料。`added` はその数。採用（confirm）は `add` の資料だけを
    `extends` の件に足す（核の資料を別の件に足さない・利用者が外した資料を戻さない）。`add` の無い古い結果は以前どおり
    （候補の構成員のうち広げる件に無いもの）。整理案も、候補がどの件のものかは `core` で読む。
- 事柄の件の却下の同期（`facet_sync`）は、内部で status dismissed になる 3 つを分ける：
  - 利用者の却下：確かな件 `ev:〈フォルダ〉`、または確かな件の無い事柄の候補 `cand:ev:〈フォルダ〉` → `e:〈フォルダ〉` を持つ資料すべてから外す。
    確かな件のある事柄の候補だけの却下 → 広げる分の却下：候補の構成員のうち確かな件にいない資料からだけ外す。
  - 候補の採用で合流した候補（根拠 type `adopted`）・ほかの件にまとめた件（type `merged`・`merged_into`）は却下ではない（外さない）。
- 事柄の件の確かな層の条件（`case.event_groups`）：個人の置き場の資料は、名前・題名に固有名詞があっても確かな群に寄せない／
  最上位のフォルダどうしも兄弟として、同じ固有名詞の並びを抑える／フォルダ名の番号は識別子の完全一致（前後が英数字でない）／
  事柄のフォルダの「種類が 2 つ以上」（`affinity.folder_events`）は中身の単位で数える（写しは ID の小さいものを代表に）。
- 完全重複の広げ方：1 つの群に 1 つの内容から広げる写しは `DUP_PROPAGATE_MAX`（50）件まで（ID の順の先頭から）。
  超えた分は群の根拠 `dup_copies_skipped` に `{file_id, copies: 写しの総数, added: 広げた数}` を残す（以前は 51 件で全部を広げなかった）。

### 分析の追記（第 31 回）

- 分析の中で特徴（features の表）を書く時期を、describe の前（まとまりの判定の後）に移した。名前の語（terms_json の term）だけは
  最後に書き直す。書き込みは同じ 1 つの取引の中なので、分析が中止・失敗したときは何も残らない（ATOMIC_KINDS）。表の中身・API の形は変わらない。
