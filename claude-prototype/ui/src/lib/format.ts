/** 数・容量・日時の書き方と、処理側のコードを利用者の言葉に直す表。 */

const nf = new Intl.NumberFormat("ja-JP");

export function n(v: number | null | undefined): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  return nf.format(v);
}

/** 「1,204 件中 87 件」 */
export function of(part: number | null | undefined, whole: number | null | undefined): string {
  return `${n(whole)} 件中 ${n(part)} 件`;
}

export function pct(part: number, whole: number): string {
  if (!whole) return "0%";
  const p = (part / whole) * 100;
  if (p > 0 && p < 1) return "1% 未満";
  return `${Math.round(p)}%`;
}

export function bytes(v: number | null | undefined): string {
  if (v === null || v === undefined) return "—";
  if (v === 0) return "0 KB";
  if (v < 1024) return `${Math.max(0.1, v / 1024).toFixed(1)} KB`;
  const units = ["KB", "MB", "GB", "TB"];
  let x = v / 1024;
  let i = 0;
  while (x >= 1024 && i < units.length - 1) {
    x /= 1024;
    i++;
  }
  return `${x >= 100 ? Math.round(x) : x.toFixed(1)} ${units[i]}`;
}

export function dt(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const p = (x: number) => String(x).padStart(2, "0");
  return `${d.getFullYear()}/${p(d.getMonth() + 1)}/${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

export function day(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return `${d.getFullYear()}/${String(d.getMonth() + 1).padStart(2, "0")}/${String(d.getDate()).padStart(2, "0")}`;
}

export function secs(s: number | null | undefined): string {
  if (s === null || s === undefined) return "—";
  if (s < 1) return "1 秒未満";
  if (s < 60) return `${Math.round(s)} 秒`;
  const m = Math.floor(s / 60);
  return `${m} 分 ${Math.round(s - m * 60)} 秒`;
}

/** 読めなかった・対象外にした理由（走査と抽出の理由コード）。 */
export const UNANALYZED_LABEL: Record<string, string> = {
  access_denied: "アクセスが拒否された",
  sharing_violation: "ほかのアプリが使用中",
  timeout: "読み取りに時間がかかりすぎた",
  encrypted: "パスワードで保護されている",
  corrupted: "ファイルが壊れている",
  cloud_placeholder: "クラウドにだけあり手元に無い",
  reparse_point: "ショートカット・リンク",
  out_of_scope: "Digger が作ったフォルダ",
  not_found_during_scan: "読み取っている間に見つからなくなった",
  zero_byte: "中身が空（0 バイト）",
  too_large: "大きすぎる",
  unsupported: "中身を読めない形式",
  changed_during_scan: "読み取っている間に変更された",
  empty: "読めたが文字が無い",
  error: "読み取り中にエラー",
  pending: "まだ読んでいない",
  not_extracted: "本文をまだ読んでいない",
  failed: "読めなかった",
  skipped: "対象外",
};

export function unanalyzedLabel(code: string | null | undefined): string {
  if (!code) return "";
  return UNANALYZED_LABEL[code] ?? "読めなかった";
}

/** 拡張子を種類の名前つきで（L16）。 */
const EXT_NAME: Record<string, string> = {
  ".docx": "Word 文書", ".doc": "Word 文書（古い形式）", ".xlsx": "Excel", ".xls": "Excel（古い形式）", ".xlsm": "Excel（マクロ付き）",
  ".pptx": "PowerPoint", ".ppt": "PowerPoint（古い形式）", ".pdf": "PDF", ".txt": "テキスト", ".csv": "表（CSV）",
  ".md": "テキスト（Markdown）", ".json": "データ（JSON）", ".xml": "データ（XML）", ".html": "Web ページ", ".htm": "Web ページ",
  ".jpg": "写真", ".jpeg": "写真", ".png": "画像", ".gif": "画像", ".bmp": "画像", ".tif": "画像", ".tiff": "画像", ".heic": "写真",
  ".zip": "圧縮ファイル", ".lzh": "圧縮ファイル", ".7z": "圧縮ファイル", ".msg": "メール（Outlook）", ".eml": "メール",
  ".asd": "Word の自動保存の一時ファイル", ".tmp": "一時ファイル", ".db": "画像の目録など（Thumbs.db）", ".lnk": "ショートカット",
  ".ini": "設定ファイル", ".log": "記録（ログ）", ".bat": "プログラム（バッチ）", ".exe": "プログラム", ".dll": "プログラムの部品",
  ".rtf": "文書（RTF）", ".odt": "文書", ".ods": "表計算", ".mp4": "動画", ".mov": "動画", ".mp3": "音声", ".wav": "音声",
  ".jtd": "一太郎", ".dxf": "図面", ".dwg": "図面",
};

export function extLabel(ext: string): string {
  if (!ext || ext === "（なし）") return "拡張子なし（Mac の .DS_Store など）";
  const k = ext.toLowerCase();
  const nm = EXT_NAME[k];
  if (nm) return `${nm}（${ext}）`;
  // 「.docx#」「.xlsx~」など、知っている拡張子の後ろに記号が付いたもの（保存の途中の一時ファイル。N18）
  const base = k.replace(/[^a-z0-9]+$/, "");
  if (base !== k && EXT_NAME[base]) return `${EXT_NAME[base]}の一時ファイルらしいもの（${ext}）`;
  return `拡張子「${ext}」のファイル`;
}

/** 本文の疑い（警告）。 */
export const WARNING_LABEL: Record<string, string> = {
  mojibake: "文字化けの疑い",
  fragments_only: "断片しか読めなかった",
  formula_no_cache: "計算式の結果が保存されていない",
  image_only: "画像だけで文字が無い",
  truncated: "長いため途中まで読んだ",
  too_short: "本文が短い",
  encoding_guess: "文字コードを推定して読んだ",
};

/** 判定の確かさ（L6）。「弱い」は「低い（目で確かめて）」と言う。 */
export const STRENGTH_LABEL: Record<string, string> = {
  certain: "確か",
  strong: "高い",
  medium: "ふつう",
  weak: "低い（目で確かめて）",
};

/** 一覧の狭い列に出す短い言い方 */
export const STRENGTH_SHORT: Record<string, string> = {
  certain: "確か",
  strong: "高い",
  medium: "ふつう",
  weak: "低い",
};

export const KIND_LABEL: Record<string, string> = {
  dup: "中身がまったく同じ",
  series: "版違い",
  record: "定期の記録",
  case: "同じ番号・名前",
  template: "同じ様式",
  term: "共通の語",
};

/** タブに出す短い名前（D2：幅 1280 で折り返さない） */
export const KIND_SHORT: Record<string, string> = {
  dup: "同じ中身",
  series: "版違い",
  record: "定期の記録",
  case: "同じ番号・名前",
  template: "同じ様式",
  term: "共通の語",
};

/** 種類を選ばせるときの 1 行の説明（F9） */
export const KIND_ONE_LINE: Record<string, string> = {
  series: "同じ文書の改訂（v1・v2・最終など）。いちばん新しい版に印を付けます",
  record: "月報・日報・週次の記録のように、回ごとに 1 件ずつ増えるもの。古い回も残します",
  case: "同じ案件番号・工事名・品番などを持つ資料",
  template: "同じ書式（同じ記入欄）で中身が違う文書",
};

export const KIND_HELP: Record<string, string> = {
  dup: "中身が 1 文字も違わないファイルの組です。事実なので、外したりまとめたりはできません。",
  series: "同じ文書の改訂（v1・v2・最終など）の組です。いちばん新しい版に印を付けます。",
  record: "月報・日報・週次の記録のように、回ごとに 1 件ずつ増える記録です。どの回も要る記録なので、いちばん新しいものを選んだり古い回を片付けたりはしません。回の順に並べます。",
  case: "同じ番号・名称（案件番号・工事名・部品番号・設備番号・型番など）を持つ資料です。1 つのファイルが複数に入ることがあります。",
  template: "同じ書式（表の見出しや記入欄が同じ）で中身が違う文書です。",
  term: "名前や本文の書き出しに共通して出てくる語です。確かさは低いので、ほかの手がかりが無いファイルの置き場所を決めるときだけ使います。",
};

export const GROUP_STATUS_LABEL: Record<string, string> = {
  auto: "Digger が見つけた",
  confirmed: "あなたが確かめた",
  dismissed: "使わない",
  candidate: "候補（確認が要ります）",
};

/** まとまりの修正の種類（修正の履歴。L9）。処理側の action のコードから画面の言葉にする。 */
export const OVERRIDE_LABEL: Record<string, string> = {
  exclude: "まとまりから外した",
  include: "まとまりに入れた",
  merge: "まとまりをまとめた",
  dismiss: "使わないことにした",
  confirm: "正しいと確かめた",
  rename: "名前を変えた",
  adopt: "候補を採用した",
  reject: "候補を「違う」にした",
  create: "まとまりを作った",
};

/** 整理案の分け方の呼び名（画面の言葉にそろえる）。 */
export function axisLabels(p: { levels: string[]; level_labels: string[]; style?: string | null }): string[] {
  if (p.style) return p.level_labels;
  return p.level_labels.map((l, i) => AXIS_LABEL[p.levels[i]] ?? l);
}

/** 確認する階層の数（フォルダごとに組み立てる案は深さ、軸を並べる案は軸の数） */
export function depthOf(p: { levels: string[]; review_levels?: number }): number {
  return p.review_levels ?? p.levels.length;
}

export const STYLE_LABEL: Record<string, string> = {
  work: "業務を先にした構成",
  case: "案件・相手先を先にした構成",
  year: "年度を先にした構成",
  dept: "今の部署の分け方を保つ構成",
};

/** 整理案の分け方を 1 行で */
export function planShape(p: { levels: string[]; level_labels: string[]; style?: string | null; style_label?: string | null }): string {
  if (p.style) return p.style_label ?? STYLE_LABEL[p.style] ?? p.style;
  return axisLabels(p).join(" → ");
}

export const AXIS_LABEL: Record<string, string> = {
  group: "まとまり",
  case: "番号・名称",
  series: "文書の系列",
  template: "様式",
  term: "名前の語",
  kind: "種類",
  fy: "年度",
  year: "年",
  orig1: "元のいちばん上のフォルダ",
};

export const PLAN_STATUS_LABEL: Record<string, string> = {
  draft: "未確認",
  reviewing: "確認中",
  approved: "承認済み",
  executed: "実行に使用済み",
};

export const NODE_STATUS_LABEL: Record<string, string> = {
  pending: "まだ見ていない",
  approved: "承認",
  rejected: "直す予定",
  skipped: "確認を省略",
};

/** 整理案の階層の呼び名（L10・L12）。「第 1 階層」と言わない。 */
export function levelName(level: number): string {
  if (level <= 1) return "いちばん上のフォルダ";
  if (level === 2) return "その下のフォルダ";
  if (level === 3) return "さらに下のフォルダ";
  return `上から ${level} 段目のフォルダ`;
}

/** 組み立て方ごとの 1 行の例（L13・B7） */
export const STYLE_EXAMPLE: Record<string, { example: string; help: string }> = {
  work: {
    example: "例：総務\\研修・教育\\…、経理・財務\\請求\\…",
    help: "何の業務の資料かで分けます。元の部署や置き場所（デスクトップ・ダウンロードなど）を問わず、同じ業務の資料を 1 か所に集めます。",
  },
  case: {
    example: "例：（案件のフォルダ）\\汐見電機\\PJ-2026-0347\\…",
    help: "案件の番号や取引先ごとに分けます。見積・契約・請求など書類の種類を問わず、同じ案件の資料を 1 か所に集めます。",
  },
  year: {
    example: "例：2026年度\\総務\\…",
    help: "まず年度で分け、その中を業務で分けます。年度ごとに保管・廃棄するときに向きます。",
  },
  dept: {
    example: "例：総務部\\資料\\…（今の部署の分け方）",
    help: "今の部署のフォルダの形をできるだけ残し、置き場所に散らばった資料だけを部署のフォルダへ戻します。",
  },
};

/** フォルダの直し方（L18）。「拒否」とは言わず、したいことで選ぶ。 */
export const REJECT_REASONS: { key: string; label: string; help: string }[] = [
  { key: "unclear_name", label: "名前を変える", help: "新しい名前を入れると、すぐにその名前にします。" },
  { key: "wrong_files", label: "ファイルを入れ替える", help: "違うファイルを選んで、別のフォルダへ移します。" },
  { key: "same_as_other", label: "ほかのフォルダとまとめる", help: "同じ段のフォルダを選び、2 つを 1 つにします。" },
  { key: "too_fine", label: "このフォルダは要らない（上にまとめる）", help: "このフォルダを作らず、中のファイルを 1 つ上のフォルダの「その他」へ入れます。" },
  { key: "too_coarse", label: "もっと分ける", help: "このフォルダの中を、もう 1 段細かく分けます。" },
  { key: "other", label: "そのほか（メモを残す）", help: "直したいことをメモに残します。フォルダは「直す予定」のまま残ります。" },
];

export const PLAN_RULE_LABEL: Record<string, string> = {
  rename_node: "名前を変えた",
  collapse_value: "作らずに 1 つ上の「その他」へ入れた",
  merge_values: "ほかのフォルダとまとめた",
  force_split: "もっと分けた",
  move_file: "ファイルを別のフォルダへ移した",
  move_branch: "フォルダごと配置を変更",
  exclude: "ファイルをまとまりから外した",
  note: "メモ",
};

export const EXEC_KIND_LABEL: Record<string, string> = {
  organize: "整理",
  quarantine: "プログラムや設定のファイルの隔離",
  trash_dups: "重複の写しの片付け",
  undo: "取り消し",
};

export const EXEC_MODE_LABEL: Record<string, string> = {
  copy: "複製",
  move: "移動",
  trash: "ごみ箱へ",
  purge: "完全削除",
  undo: "取り消し",
};

/** 実行の呼び名。取り消しは「#1 の取り消し」。 */
export function execTitle(x: { kind: string; mode: string; undo_of?: number | null }): string {
  if (x.kind === "undo") return x.undo_of ? `#${x.undo_of} の取り消し` : "取り消し";
  if (x.mode === "zip") return "ZIP 保存";
  const m = EXEC_MODE_LABEL[x.mode];
  return m && m !== EXEC_KIND_LABEL[x.kind] ? `${EXEC_KIND_LABEL[x.kind] ?? x.kind}（${m}）` : EXEC_KIND_LABEL[x.kind] ?? x.kind;
}

export const EXEC_STATUS_LABEL: Record<string, string> = {
  planned: "事前確認だけ（まだ動かしていない）",
  running: "実行中",
  interrupted: "途中で止まった",
  done: "終わった",
  undone: "取り消した",
};

/** 対応表の 1 行の結果（L20）。事前確認では「これから」。 */
export const OP_STATUS_LABEL: Record<string, string> = {
  planned: "これから",
  doing: "途中で止まった",
  done: "済み",
  failed: "できなかった",
  skipped: "しない",
  undone: "取り消した",
};

export const OP_LABEL: Record<string, string> = {
  copy: "複製",
  move: "移動",
  mkdir: "フォルダを作る",
  rmdir: "空のフォルダを消す",
  remove_copy: "写しを消す",
  trash: "ごみ箱へ",
  delete: "完全に削除",
};

/** 実行の件数をファイル・フォルダに分けて数える（S5・S6）。 */
export function opCounts(byOp: Record<string, Record<string, number>> | undefined, status: string): { files: number; dirs: number; other: number } {
  const g = (op: string) => byOp?.[op]?.[status] ?? 0;
  const files = g("copy") + g("move") + g("trash") + g("delete") + g("remove_copy");
  const dirs = g("mkdir") + g("rmdir");
  let all = 0;
  for (const v of Object.values(byOp ?? {})) all += v[status] ?? 0;
  return { files, dirs, other: all - files - dirs };
}

export const SESSION_PHASE_LABEL: Record<string, string> = {
  created: "まだ読み取っていない",
  enumerate: "読み取りの途中",
  hash: "読み取りの途中",
  hash_full: "読み取りの途中",
  extract: "読み取りの途中",
  scanned: "読み取り済み",
  analyzed: "まとまりまで済み",
};

/** ホームの「どこまで進んだか」（F21）：整理案・実行まで見る。 */
export function progressLabel(it: { phase: string; scan_completed: boolean; plans?: Record<string, number>; executions?: Record<string, number> }): string {
  const ex = it.executions ?? {};
  const has = (k: string) => Object.entries(ex).some(([key, v]) => key.startsWith(k) && v > 0);
  if (has("organize:done") || has("organize:interrupted")) return has("organize:interrupted") ? "整理を実行（途中で止まった）" : "整理を実行済み";
  if (has("organize:undone")) return "整理を実行して取り消した";
  const p = it.plans ?? {};
  if ((p.approved ?? 0) > 0) return "整理案を承認済み（まだ実行していない）";
  if ((p.draft ?? 0) + (p.reviewing ?? 0) > 0) return "整理案を確かめている途中";
  return SESSION_PHASE_LABEL[it.phase] ?? (it.scan_completed ? "読み取り済み" : "読み取りの途中");
}

/** ジョブの工程を利用者の言葉に。 */
export function phaseLabel(kind: string, phase: string, fallback: string): string {
  const m: Record<string, string> = {
    enumerate: "ファイルとフォルダを数えています",
    hash: "中身が同じファイルの候補を探しています",
    hash_full: "中身がまったく同じか確かめています",
    extract: "文書の文字を読み取っています",
    finish: "仕上げています",
    export: "書き出しています",
    analyze_features: "名前と本文の手がかりを調べています",
    analyze_sketch: "本文の似ているところを調べています",
    analyze_groups: "まとまりを作っています",
    analyze_write: "結果を保存しています",
    plan_questions: "答えごとに整理案を組み立てて比べています",
    plan_update_choices: "整理案を組み立て直しています",
    plan_move_branch: "フォルダごと配置を変更しています",
    plan_move_files: "ファイルの配置を変更しています",
    plan_rule_delete: "修正を取り消して整理案を作り直しています",
    naming_import: "新しい名前を整理案に反映しています",
    preflight_plan: "1 件ずつの予定を作っています",
    baseline_hash: "ファイルの中身を確かめています（中身の指紋を取っています）",
    preflight_check: "見られる人が限られていそうな資料を確かめています",
  };
  if (m[phase]) return m[phase];
  if (phase === "execute") {
    return (
      { execute: "整理を実行しています", undo: "取り消しています", quarantine: "隔離しています", trash_dups: "重複の写しを片付けています" }[
        kind
      ] ?? (fallback || "実行しています")
    );
  }
  return fallback || "準備しています";
}

export const JOB_KIND_LABEL: Record<string, string> = {
  scan: "読み取り",
  analyze: "まとまりの分析",
  preflight: "事前確認",
  execute: "整理の実行",
  undo: "取り消し",
  quarantine: "隔離",
  trash_dups: "重複の写しの片付け",
  export: "書き出し",
  plan_questions: "分け方の質問の下調べ",
  plan_update_choices: "分け方を変えた整理案の作り直し",
  plan_move_branch: "フォルダの配置変更",
  plan_move_files: "ファイルの配置変更",
  plan_rule_delete: "修正の取り消し",
  naming_import: "名前の取り込み",
  plan_propose: "整理案づくり",
  plan_create: "整理案づくり",
  plan_ai_export: "外部 AI 用の書き出し",
  plan_ai_import: "外部 AI の案の検査",
};

/** エクスプローラーの「パスのコピー」も受け付ける。パス内部の空白、UNC の先頭は残す。 */
export function cleanPathInput(v: string): string {
  const lines = v.replace(/\r/g, "\n").split("\n").filter((x) => x.trim());
  let s = lines[0] ?? "";
  const q = "\"'“”‘’「」『』`";
  for (let i = 0; i < 5; i++) {
    const t = s.trim().replace(/^\u3000+|\u3000+$/g, "");
    let u = t;
    if (u.length >= 2 && q.includes(u[0]) && q.includes(u[u.length - 1])) u = u.slice(1, -1);
    if (u === s) break;
    s = u;
  }
  return s;
}

export function basename(p: string): string {
  const s = p.replace(/[\\/]+$/, "");
  const i = Math.max(s.lastIndexOf("/"), s.lastIndexOf("\\"));
  return i >= 0 ? s.slice(i + 1) : s;
}

export function dirname(p: string): string {
  const i = p.lastIndexOf("/");
  return i >= 0 ? p.slice(0, i) : "";
}

/** 処理側の文に残る専門用語を、利用者の言葉に置き換える。 */
export function plain(text: string | null | undefined): string {
  if (!text) return "";
  return text
    .replace(/SHA-256 が代表と一致/g, "中身が代表と完全に同じ")
    .replace(/内容（SHA-256）が/g, "中身が")
    .replace(/内容（SHA-256）/g, "中身")
    .replace(/（SHA-256）/g, "")
    .replace(/SHA-256/g, "中身の照合")
    .replace(/識別子/g, "番号")
    .replace(/（案件から）/g, "（同じ番号・名称から）")
    .replace(/同一案件/g, "同じ番号・名称")
    // 画面の言葉（N18）にそろえる。整理・実行の担当の文（対応表の理由など）が「システム系」のままのため
    .replace(/システム系のファイル/g, "プログラムや設定のファイル");
}

/** 調査の対象そのものが個人の置き場のときの注意（整理案の画面・実行の画面で同じ言い方。plan_brief の root_personal・root_personal_place） */
export function rootPersonalText(place?: string | null): string {
  return `調査の対象が個人の置き場${place ? `（${place}）` : ""}です。中の資料はすべて、実行の前に確認の対象になります。`;
}
