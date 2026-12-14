/** API の戻り値の型（docs/API.md と実装に合わせた、画面で使う部分）。 */

export interface Paged<T> {
  total: number;
  offset: number;
  limit: number;
  items: T[];
}

export interface JobState {
  id: string;
  kind: string;
  state: "running" | "done" | "failed" | "cancelled";
  started_at: string;
  finished_at: string | null;
  result: Record<string, unknown> | null;
  error: { code: string; message: string } | string | null;
  phase: string;
  phase_label: string;
  done: number;
  total: number | null;
  current: string;
  failed: number;
  elapsed_sec: number;
}

export interface RootRisk {
  code: string;
  message: string;
}

export interface SessionState {
  open: boolean;
  session_id?: string;
  root?: string;
  root_exists?: boolean;
  db_path?: string;
  created_at?: string;
  phase?: string;
  scan_generation?: number;
  scan_completed?: boolean;
  duplicates_only?: boolean;
  scan_started_at?: string | null;
  scan_finished_at?: string | null;
  scan_interrupted?: boolean;
  file_count?: number;
  root_risks?: RootRisk[];
  execution_blocked?: boolean;
  migration?: { from: number; to: number; backup: string | null };
  running_job: JobState | null;
  extensions?: {
    analyze?: {
      analyzed: boolean;
      last_run_id: number | null;
      finished_at: string | null;
      stale_reason: string | null;
      unapplied_overrides: number;
    };
    plan?: { plans: number; by_status: Record<string, number>; first_id?: number | null };
    execute?: { interrupted: number[]; running: number[]; execution_blocked: boolean; planned: number[] };
  };
}

export interface SessionItem {
  id: string;
  db_path: string;
  db_bytes: number;
  root: string;
  created_at: string;
  phase: string;
  scan_generation: number;
  scan_completed: boolean;
  duplicates_only?: boolean;
  scan_finished_at: string | null;
  file_count: number;
  in_use: boolean;
  error?: string;
  /** 整理案の状態ごとの数（draft / reviewing / approved / executed） */
  plans?: Record<string, number>;
  /** 実行の「種類:状態」ごとの数 */
  executions?: Record<string, number>;
  /** 取り消せる実行（整理・隔離で、取り消していないもの）の数 */
  undoable?: number;
}

export interface CountBytes {
  count: number;
  bytes: number;
}

export interface InventorySummary {
  scan: { session_id: string; root: string; scan_generation: number; completed: boolean; started_at: string; finished_at: string };
  totals: {
    file_count: number;
    total_bytes: number;
    folder_count: number;
    empty_folder_count: number;
    verified_count: number;
    failed_count: number;
    skipped_count: number;
    pending_count: number;
    zero_byte_count: number;
    duplicate_group_count: number;
    duplicate_file_count: number;
    reclaimable_bytes: number;
    unreadable_count: number;
    unanalyzed_count: number;
    unclassified_count: number | null;
    term_only_count: number | null;
    noise_count: number;
    missing_count: number;
  };
  by_ext: ({ ext: string } & CountBytes)[];
  by_top: ({ name: string } & CountBytes)[];
  by_year: ({ year: string } & CountBytes)[];
  by_state: Record<string, number>;
  by_reason: Record<string, number>;
  noise: Record<"system" | "temp", CountBytes & { by_ext: ({ ext: string } & CountBytes)[] }>;
  extract: { by_status: Record<string, number>; by_warning: Record<string, number> };
  unanalyzed: { total: number; by_reason: Record<string, number> };
  groups: Record<string, { groups: number; files: number }>;
}

export interface FileItem {
  id: number;
  rel_path: string;
  name: string;
  ext: string;
  size: number;
  mtime: string | null;
  state: string;
  reason: string | null;
  noise: string | null;
  hash_state: string;
  sha256: string | null;
  dup_group_id: number | null;
  extract_status: string | null;
  warnings: string[];
  title: string | null;
  unanalyzed_reason: string | null;
  missing: boolean;
  /** 検索のとき：場所で一致（path）か、題名・本文で一致（text）か */
  match?: "path" | "text";
}

export interface Evidence {
  type?: string;
  strength?: string;
  strength_label?: string;
  text?: string;
}

export interface FileDetail extends Omit<FileItem, "warnings" | "extract_status" | "title" | "unanalyzed_reason"> {
  ctime: string | null;
  file_key: string;
  folder: { id: number; rel_path: string } | null;
  extract: {
    status: string;
    reason: string;
    method: string;
    title: string;
    title_source: string;
    text: string | null;
    char_count: number;
    truncated: boolean;
    segments: { loc: string; start: number; end: number }[];
    warnings?: string[];
    meta?: Record<string, unknown>;
  } | null;
  groups?: { id?: number; group_id?: number; kind: string; name: string; status: string; role: string; evidence?: Evidence | Evidence[] }[];
  unanalyzed_reason?: string | null;
  facets?: FacetItem[];
  /** 見られる人が限られていそうな理由（無ければ空） */
  sensitive?: string[];
}

export interface GroupRep {
  file_id: number;
  rel_path: string;
  name: string;
}

export interface GroupItem {
  id: number;
  kind: string;
  kind_label: string;
  gkey: string;
  name: string;
  auto_name: string;
  user_name: string | null;
  status: "auto" | "confirmed" | "dismissed" | "candidate";
  layer?: "group" | "candidate";
  status_label: string;
  file_count: number;
  total_bytes: number;
  strength: string;
  strength_label: string;
  evidence_text: string;
  reps: GroupRep[];
  reclaimable_bytes?: number;
  output_mode?: "all" | "latest" | "keep";
  latest_path?: string;
  /** 既存のまとまりを広げる候補（採用するとそのまとまりに合流する） */
  extends?: { gkey: string; name: string; added?: number } | null;
}

export interface GroupMember {
  file_id: number;
  rel_path: string;
  name: string;
  ext: string;
  size: number;
  mtime: string | null;
  file_key: string;
  role: string;
  source: string;
  evidence_text: string;
  /** 根拠（版違いのいちばん新しい版には latest: true） */
  evidence?: { latest?: boolean; order?: number } | null;
  strength: string;
  strength_label: string;
  extract_status: string | null;
  warnings: string[];
  unanalyzed_reason: string | null;
  excerpt: string | null;
  excerpt_missing_reason: string | null;
}

export interface OverrideItem {
  id: number;
  action: string;
  action_label: string;
  kind: string;
  gkey: string;
  group_name: string | null;
  file_key: string | null;
  file_path: string | null;
  payload: Record<string, unknown> | null;
  created_at: string;
  active: boolean;
  unapplied_reason: string | null;
}

export interface GroupDetail extends GroupItem {
  output?: {
    mode: "pending" | "keep" | "latest" | "all";
    token: string;
    reason: string | null;
    latest_path: string | null;
    older_count: number;
  } | null;
  evidence: unknown;
  members: GroupMember[];
  member_total: number;
  overrides: OverrideItem[];
  allowed_actions: string[];
}

export interface KindSummary {
  label: string;
  first_id?: number | null;
  groups: number;
  files: number;
  confirmed: number;
  dismissed: number;
  /** 候補（手がかりが 1 つだけ。設計 8.11）の数と、候補に入っているファイルの数 */
  candidates?: number;
  candidate_files?: number;
}

export interface GroupSummary {
  output?: Record<"dup" | "series", {
    token: string;
    total: number;
    eligible: number;
    chosen: number;
    older_count: number;
  }>;
  output_estimate?: number;
  kinds: Record<string, KindSummary>;
  file_count: number;
  noise_count: number;
  analyzable_count: number;
  unanalyzed: { total: number; by_reason: Record<string, number> };
  unclassified_count: number | null;
  term_only_count: number | null;
  analysis: {
    run_id: number | null;
    finished_at: string | null;
    stale_reason: string | null;
    unapplied_overrides: number;
    model?: Record<string, string>;
  };
}

export interface DiffKind {
  label: string;
  added_members: number;
  removed_members: number;
  new_groups: number;
  removed_groups: number;
  examples?: { change: string; change_label: string; gkey: string; group: string; file_id?: number; path?: string }[];
}

export interface AnalysisRun {
  id: number;
  started_at: string;
  finished_at: string | null;
  groups: Record<string, { groups: number; files: number }>;
  unclassified_count: number | null;
  unanalyzed: { total: number; by_reason: Record<string, number> };
  changed: boolean;
}

export interface RulesState {
  rules: Record<string, unknown>;
  defaults: Record<string, unknown>;
  effective: Record<string, unknown>;
  ignored: unknown[];
  stale_reason: string | null;
  needs_reanalysis?: boolean;
}

/* ---------------- 整理案 ---------------- */

export interface AxisInfo {
  axis: string;
  label: string;
  coverage: number;
  folders: number;
  max_folder: number;
  evenness: number;
  score: number;
  covered_files: number;
  files: number;
  first_level_excluded: string | null;
}

export interface PlanBrief {
  id: number;
  name: string;
  levels: string[];
  level_labels: string[];
  /** フォルダごとに組み立てる案なら組み立て方（work / case / year / dept / external）。軸を並べる案なら null */
  style: string | null;
  style_label: string | null;
  /** 確認する階層（深さ）の数 */
  review_levels: number;
  status: "draft" | "reviewing" | "approved" | "executed";
  created_at: string;
  updated_at: string;
  auto: boolean;
  reasons: string[];
  notes: string[];
  nodes: Record<"pending" | "approved" | "rejected" | "skipped", number>;
  node_total: number;
  items: Record<"place" | "dup_copy" | "leave", number>;
  unapplied_rules: unknown[];
  unapplied_overrides: number;
  stale: boolean;
  /** 作った後に読み取り（rescanned）か分析（reanalyzed）をやり直した。null なら最新 */
  stale_reason?: string | null;
  /** 古い案であることの利用者向けの文（そのまま出す） */
  stale_text?: string | null;
  copied_from: number | null;
  /** 分け方の質問への今の答え（既定を含む）。組み立て方の案だけ */
  choices?: Record<string, string> | null;
  /** 調査の対象そのものが個人の置き場か（古い応答では無い）と、その置き場の見出し */
  root_personal?: boolean;
  root_personal_place?: string | null;
}

export interface LevelState {
  level: number;
  counts: Record<"pending" | "approved" | "rejected" | "skipped", number>;
  total: number;
  max_desc_files: number;
  /** じかに並ぶファイルが目安（cap）より多いフォルダの数 */
  over_cap: number;
  /** 下のフォルダの分も含めて cap を超えるフォルダの数（下の段を省略できない理由） */
  big_folders?: number;
  cap: number;
  can_approve: boolean;
  approve_blocked_reason: string | null;
  /** 承認できないとき、先に見る段 */
  approve_blocked_by_level?: number | null;
  can_skip_rest: boolean;
  skip_blocked_reason: string | null;
}

export interface PlanRule {
  id: number;
  kind: string;
  payload: Record<string, unknown>;
  created_at: string;
  applied?: boolean;
  /** 当たらなかった直しの理由（plan_rules だけが返す。当たっていれば null） */
  unapplied_reason?: string | null;
}

export interface PlanDetail extends PlanBrief {
  attention: { checks: number; relocated: number; renamed: number; edited: number; unsorted: number };
  cap: number;
  level_states: LevelState[];
  rules: PlanRule[];
  executions: { id: number; kind: string; mode: string; dest_root: string; status: string }[];
}

export interface GroupSource {
  kind: string;
  kind_label: string;
  group_id: number;
  gkey: string;
  name: string;
}

export interface PlanNode {
  child_examples?: string[];
  id: number;
  plan_id: number;
  parent_id: number | null;
  level: number;
  axis: string;
  axis_label: string;
  value: string;
  value_label: string | null;
  name: string;
  rel_path: string;
  status: "pending" | "approved" | "rejected" | "skipped";
  reject_reason: string | null;
  reject: { reason: string; label: string; name?: string; text?: string; target?: { node_id: number; rel_path: string } } | null;
  direct_files: number;
  desc_files: number;
  dup_copies: number;
  basis: {
    text: string | null;
    path_text: string | null;
    strength: string | null;
    group: { name: string; sources?: GroupSource[] } | null;
    unanalyzed_files: number | null;
    user_moved_files: number | null;
    [k: string]: unknown;
  };
  changed: { reason: string; text: string; prev?: string } | null;
  /** じかに並ぶファイル（direct_files）が 1 フォルダの目安より多い */
  over_cap: boolean;
  over_cap_text?: string | null;
  child_count?: number;
  /** plan_level だけ：じかに置く要確認のファイルの数・下のフォルダも含めた数 */
  check_files?: number;
  check_files_desc?: number;
}

export interface PlanLevel extends Paged<PlanNode> {
  plan_id: number;
  level: number;
  levels: number;
  axis: string;
  axis_label: string;
  state: LevelState;
}

export interface PlanItem {
  tags?: string[];
  file_id: number;
  rel_path: string;
  name: string;
  ext: string;
  size: number;
  mtime: string | null;
  dest_name: string;
  dest_path: string | null;
  node_id: number | null;
  action: "place" | "dup_copy" | "leave";
  source: string;
  renamed: boolean;
  unanalyzed_reason: string | null;
  placed_without_text: boolean;
  /** 確からしさの低い置き方（近い資料に寄せた・本文にだけ主題の言葉がある）。画面で「要確認」と出す */
  needs_check?: boolean;
  check_reason?: string;
  leave_reason: string | null;
  leave_reason_text?: string;
  dup_rep?: { file_id: number; rel_path: string } | null;
  /** 「なぜここに置いたか」の 1 文（整理の担当。組み立て方の案の place だけ） */
  why_here?: string | null;
  /** 定期の記録（月報・日報など回ごとに増える記録）の資料なら、その記録と回の順。ほかは null */
  record?: { group_id: number; name: string; order: number; count: number; text: string } | null;
}

export interface PlanFile extends PlanItem {
  extract_reason: string | null;
  path_nodes: PlanNode[];
  groups: { group_id: number; kind: string; name: string; status: string; role: string; evidence: unknown }[];
  user_moves: PlanRule[];
}

/* ---------------- 実行 ---------------- */

export interface ExecDefaults {
  root: string;
  default_dest: string;
  default_zip: string;
  inside_dest: string;
  execution_blocked: boolean;
  root_risks: RootRisk[];
  options: Record<string, string[]>;
  option_defaults: Record<string, string>;
  trash_available: boolean;
}

export interface Preflight {
  scope_total?: number | null;
  selected_folders?: string[];
  execution_id: number;
  kind: string;
  mode: string;
  dest_root: string | null;
  plan_id: number | null;
  status: string;
  options: Record<string, string | undefined>;
  same_volume: boolean | null;
  files_planned: number;
  bytes_planned: number;
  dirs_to_create: number;
  dirs_to_remove: number;
  skipped: Record<string, number>;
  skipped_text: Record<string, string>;
  skipped_examples: Record<string, string[]>;
  required_bytes: number | null;
  free_bytes: number | null;
  warnings: { code: string; message: string }[];
  blockers: { code: string; message: string }[];
  can_execute: boolean;
  /** 予定の識別子（r30 高5。前の版の台帳の予定は null） */
  execution_token?: string | null;
  /** 前の版の事前確認で作った予定（r29 高1。can_execute は false） */
  preflight_stale?: boolean;
  total_ops: number;
  confirm_count?: number;
  target_list_files?: { path: string; size: number }[];
  irreversible?: boolean;
  /** 整理先で名前を変えて置くファイル（S8） */
  renamed_count?: number;
  renamed?: { seq: number; file_id: number | null; src: string; dst: string; from_name: string; to_name: string; status: string }[];
  renamed_truncated?: boolean;
  renamed_text?: string;
  /** 利用者が整理から外したファイル（S7） */
  excluded_count?: number;
  exclude_not_in_plan?: number[];
  /** 外したファイルと中身が同じため一緒に外したもの（H1） */
  excluded_same_content_count?: number;
  excluded_same_content?: { file_id: number; src: string }[];
  /** この実行で整理先に置く、見られる人が限られていそうな資料（写しを含む。L5） */
  sensitive_count?: number;
  sensitive_planned?: { file_id: number; src: string; dst: string; reasons: string[] }[];
  sensitive_ack_required?: boolean;
  sensitive_ack_token?: string | null;
  sensitive_checked?: boolean;
  /** 明細（sensitive_planned）が 500 件で切れたか。切れたときは sensitive_ack_token が null */
  sensitive_planned_truncated?: boolean;
  sensitive_planned_total?: number;
  /** 今の判定の決まりで確かめた事前確認か（false なら事前確認のやり直し） */
  sensitive_rules_current?: boolean;
}

/** execution_sensitive：事前確認で確定した、整理先に置く見られる人が限られていそうな資料の明細（ページ送り） */
export interface ExecSensitiveItem {
  file_id: number;
  src: string;
  dst: string;
  status?: string;
  reasons: string[];
  /** 事前確認のときの判定の持ち主（前の版の記録では null） */
  owner_key?: string | null;
  owner_label?: string | null;
  personal?: boolean | null;
  sensitive?: boolean | null;
}
export interface ExecSensitivePage {
  execution_id: number;
  total: number;
  offset: number;
  limit: number;
  items: ExecSensitiveItem[];
  sensitive_count: number;
  sensitive_checked: boolean;
  sensitive_ack_required: boolean;
  /** このページで最後まで読み終えたか。印の値（sensitive_ack_token）はこのときだけ返る */
  complete?: boolean;
  sensitive_ack_token?: string | null;
  /** 次のページの印（r28 高1）。初めのページから順にこれをたどったときだけ、最後のページで印の値が返る */
  next_cursor?: string | null;
}

export interface MappingRow {
  seq: number;
  op: string;
  op_text: string;
  status: string;
  status_text: string;
  src: string;
  dst: string;
  size: number | null;
  sha256: string;
  basis: string;
  reason: string | null;
  reason_text: string;
  file_id: number | null;
  op_id: number;
}

export interface ExecCounts {
  by_op: Record<string, Record<string, number>>;
  by_status: Record<string, number>;
  reasons: Record<string, number>;
  bytes_done: number;
  files_done: number;
  dirs_done?: number;
  extras_done?: number;
  by_kind?: ByKind;
  total: number;
}

/** 操作を利用者のファイル・フォルダ・Digger が付随して作ったものに分けた数（S5）。done は取り消したものを含む。 */
export type KindCounts = { planned: number; doing: number; done: number; failed: number; skipped: number };
export type ByKind = { files: KindCounts; dirs: KindCounts; extras: KindCounts };

export interface MappingPage extends Paged<MappingRow> {
  execution_id: number;
  columns: string[];
  counts: ExecCounts;
}

export interface ExecBrief {
  id: number;
  kind: "organize" | "quarantine" | "trash_dups" | "undo";
  mode: string;
  plan_id: number | null;
  dest_root: string | null;
  status: "planned" | "running" | "interrupted" | "done" | "undone";
  started_at: string | null;
  finished_at: string | null;
  undo_of: number | null;
  by_status: Record<string, number> | null;
  files_done: number | null;
  scope_total?: number | null;
  files_done_recorded?: number | null;
  /** 落ちた実行の「途中」の操作が実物でどこまで進んでいるか（L3） */
  interrupted_check?: { doing: number; done: number; half: number; not_done: number; failed: number } | null;
  dirs_done?: number | null;
  extras_done?: number | null;
  by_kind?: ByKind;
  can_resume: boolean;
  can_undo: boolean;
  /** 予定の識別子（r30 高5。前の版の台帳の予定は null） */
  execution_token?: string | null;
  /** 前の版の事前確認で作った始まっていない予定（r29 高1。can_resume は false） */
  preflight_stale?: boolean;
  mapping_files: string[];
  /** 完全な対応表（この PC の DIGGER_HOME/exports。外した資料・置かなかった資料・理由・中身の指紋も入る。r28 高6） */
  mapping_full_files?: string[];
  /** 整理先に置いた対応表（置いた資料の行だけ。理由・中身の指紋なし。整理先を見られる人と共有される） */
  mapping_dest_files?: string[];
  /** 完全な対応表の置き場所 */
  mapping_full_dir?: string;
  /** 終わっていない取り消しの番号（あれば元の実行は続けられない。r28 高5） */
  pending_undo?: number | null;
}

export interface ExecDetail extends ExecBrief {
  options: Record<string, unknown>;
  summary: Record<string, unknown> & {
    undo?: { undo_execution_id: number; at: string; undone: number; not_undone: number; left: number }[];
    undo_result?: { undone: number; not_undone: number; left: number; target_id: number };
    /** フォルダの変更の書き込みを確かめられなかった数（exFAT・ネットワークなど） */
    dir_sync_failed?: number;
  };
  counts: ExecCounts;
  preflight: Preflight;
  undos: number[];
  not_undoable: number;
}

export interface QuarantinePreview extends Paged<{ file_id: number; rel_path: string; size: number; dest_path: string }> {
  dest_root: string;
  count: number;
  bytes: number;
  by_ext: ({ ext: string } & CountBytes)[];
  notes: string[];
  execution_blocked: boolean;
}

export interface TrashDupsPreview
  extends Paged<{
    group_id: number;
    name: string;
    sha256: string;
    rep: string;
    rep_file_id?: number;
    latest_protected?: boolean;
    rep_mtime?: string | null;
    copies: string[];
    copy_items?: { file_id: number; rel_path: string; size: number; mtime?: string | null }[];
    bytes: number;
  }> {
  groups: number;
  copies: number;
  bytes: number;
  generation: number;
  trash_available: boolean;
  trash_unavailable_reason: string | null;
  notes: string[];
  execution_blocked: boolean;
}

export interface AppInfo {
  name: string;
  version: string;
  mode: string;
  home: string;
  sessions_dir: string;
  log_dir: string;
  pick_folder_supported: boolean;
  methods: string[];
  jobs: string[];
  extension_errors: Record<string, string>;
  platform: string;
}

export interface FacetItem {
  facet: string;
  value: string;
  label: string | null;
  score: number | null;
  source: string | null;
}

export interface SensitiveItem {
  file_id: number;
  rel_path: string;
  name: string;
  size: number;
  reasons: string[];
  dest_path?: string | null;
  /** sensitive：見られる人が限られていそう／personal：個人のフォルダにあった資料（M1） */
  kind?: "sensitive" | "personal";
  /** place：整理先に置く／dup_copy：置く 1 件と中身が同じ写し（H1） */
  action?: "place" | "dup_copy";
  /** 中身がまったく同じものの組の印（外すと一緒に外れる） */
  same?: string | null;
  same_count?: number;
  /** high：ふつう／low：案件の契約書・NDA など、案件のフォルダへ置くもの（注意の度合いが低い。N8） */
  tier?: "high" | "low";
  /** 個人のフォルダの持ち主の名前。分からなければ null（N10） */
  owner?: string | null;
  /** 持ち主の見出し（表示用）：名前か「持ち主不明（〈置き場の見出し〉）」。古い応答には無い */
  owner_label?: string | null;
  /** 持ち主ごとにまとめる鍵（表示名と別）：owner:〈名前〉か place:〈置き場〉。古い応答には無い */
  owner_key?: string | null;
  /** 持ち主が分かるか。古い応答には無い */
  owner_known?: boolean;
  /** 置き場の見出し（デスクトップ・OneDrive・個人など） */
  owner_place?: string | null;
  owner_source?: string | null;
  /** 見られる人が限られていそうか（kind と別。中身が同じ写しで当たったものも真） */
  sensitive?: boolean;
  /** 個人の置き場の資料か（kind と別。持ち主ごとの組はこれで集める） */
  personal?: boolean;
  /** このファイルを外すと、事前確認で一緒に外れる中身が同じファイルの番号（50 件まで）と件数 */
  excluded_together?: number[];
  excluded_together_count?: number;
  /** 業務のフォルダの資料で、個人のフォルダの資料と中身がまったく同じ（kind: personal・personal: false。持ち主の組には入らない） */
  same_as_personal?: boolean;
  /** 個人のフォルダの資料で、業務のフォルダに同じ中身があるもの（外しても困らない。N10） */
  same_in_work?: boolean;
  /** 探したときに当たった所（名前・場所／題名／本文・タグ。N7） */
  found_in?: string;
}

export interface SensitivePage extends Paged<SensitiveItem> {
  plan_id: number | null;
  used_facets: boolean;
  basis: string;
  limits?: string;
  counts?: { sensitive: number; personal: number; sensitive_low?: number; personal_origin?: number; same_as_personal?: number };
  /** 調査の対象そのものが個人の置き場（中の資料はすべて個人の資料） */
  root_personal?: boolean;
  /** 画面の側：読み込める上限で一覧が切れた（total より少ない件数しか読んでいない） */
  truncated?: boolean;
}

/** sensitive_file_ids の応答 */
export interface SensitiveIds {
  ids: number[];
  count: number;
  same_content_ids: number[];
  plan_id: number | null;
  /** execution：mode と dup_policy を渡した、その設定で一緒に外れるもの／candidates：候補の全部 */
  same_content_basis?: "execution" | "candidates" | "group";
  same_content_candidate_count?: number;
  /** same_as_file_id のとき：組の構成員ごとの持ち主（r28 中4。組を戻すと別の持ち主の明示の除外も消えるかを示すため） */
  members?: { file_id: number; owner_key: string | null; owner_label: string | null }[];
}

/** sensitive_owners：持ち主ごとの全件数と外している件数（r27 中6） */
export interface SensitiveOwners {
  plan_id: number | null;
  owners: import("../lib/owner").OwnerSummary[];
  owner_count: number;
  others: { total: number; sensitive: number; excluded: number; excluded_by_content: number; remaining: number };
  total: number;
  excluded: number;
  excluded_by_content: number;
  exclude_not_listed?: number[];
}

export interface CheckFile {
  file_id: number;
  node_id: number;
  rel_path: string;
  name: string;
  dest_path: string;
  node_path: string;
  level: number;
  why: string | null;
}

export interface CheckPage extends Paged<CheckFile> {
  by_level: Record<string, number>;
}

export interface PlanChoice {
  value: string;
  label: string;
  description: string;
  /** この調査での具体例の 1 文（年度の質問では、更新日時から推す件数も書いてある） */
  example?: string;
  example_top_folders?: string[];
  example_sub_folders?: string[];
  moved_files?: number;
  same_as_current?: boolean;
  /** 年度の質問だけ：年度のフォルダに入るファイル数・そのうち更新日時だけから推すもの・年度不明になるもの */
  year_files?: number;
  year_from_mtime?: number;
  year_unknown?: number;
}

export interface PlanQuestion {
  id: string;
  question: string;
  description: string;
  choices: PlanChoice[];
  default: string;
  current: string | null;
  /** どの答えでもいちばん上の名前の多くが同じときの一言 */
  note?: string | null;
  files?: number;
  /** 年度の質問：更新日時だけが根拠のファイルが過半のときの注意（description の先頭にも入っている） */
  caution?: string | null;
  /** おすすめの答え（年度で caution があるときは none。ほかは default と同じ） */
  recommended?: string;
}

export interface PlanQuestions {
  items: PlanQuestion[];
  skipped: { id: string; reason: string }[];
}
