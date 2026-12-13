/**
 * 個人の置き場の資料を、持ち主ごとにまとめる鍵・見出し・並べ順。
 * - 鍵は本体の owner_key（owner:〈名前〉／place:〈置き場〉。表示名と別）。古い応答で無ければ、
 *   owner があれば「owner:〈owner〉」、無ければ「label:〈owner_label か「持ち主不明」〉」（表示名と持ち主の名前がぶつからないよう前置きを分ける）。
 * - 見出しは owner_label。無ければ owner、それも無ければ「持ち主不明」。
 * - 持ち主不明かどうかは owner_known。無い古い応答では owner が無いもの。
 * - 組に入れるのは personal === true（古い応答では kind === "personal"）。見られる人が限られていそうな個人の資料も入る。
 * （このファイルは単体の試験から node で直接読むので、実行時の import を持たない）
 */
export const OWNER_UNKNOWN = "持ち主不明";

export type OwnerFields = {
  owner?: string | null;
  owner_label?: string | null;
  owner_key?: string | null;
  owner_known?: boolean;
  kind?: string;
  personal?: boolean;
};

export function ownerKey(x: OwnerFields): string {
  if (x.owner_key) return x.owner_key;
  if (x.owner) return `owner:${x.owner}`;
  return `label:${x.owner_label || OWNER_UNKNOWN}`;
}

export function ownerLabel(x: OwnerFields): string {
  return x.owner_label || x.owner || OWNER_UNKNOWN;
}

export function ownerKnown(x: OwnerFields): boolean {
  return x.owner_known ?? Boolean(x.owner);
}

/** 個人の置き場の資料か（持ち主の組に入るか） */
export function isPersonalOrigin(x: OwnerFields): boolean {
  return x.personal ?? x.kind === "personal";
}

export type OwnerGroup<T> = { key: string; label: string; known: boolean; items: T[] };

/** 並べる順：持ち主の分かる組を見出しの順に先、持ち主不明の組を後ろ。 */
export function compareGroups(a: { label: string; known: boolean; key: string }, b: { label: string; known: boolean; key: string }): number {
  if (a.known !== b.known) return a.known ? -1 : 1;
  return a.label.localeCompare(b.label, "ja") || a.key.localeCompare(b.key);
}

/** 個人の置き場の資料を、1 回の走査で持ち主ごとにまとめる（並べた順）。個人の資料でないものは入れない。 */
export function groupByOwner<T extends OwnerFields>(items: T[]): OwnerGroup<T>[] {
  const m = new Map<string, OwnerGroup<T>>();
  for (const x of items) {
    if (!isPersonalOrigin(x)) continue;
    const k = ownerKey(x);
    const g = m.get(k);
    if (g) g.items.push(x);
    else m.set(k, { key: k, label: ownerLabel(x), known: ownerKnown(x), items: [x] });
  }
  return [...m.values()].sort(compareGroups);
}

/* ---------------------------------------------------------------- 持ち主のボタン（sensitive_owners。r27 中6） */

/** sensitive_owners の持ち主 1 組（全件から数えた件数と状態） */
export type OwnerSummary = {
  owner_key: string;
  owner_label: string;
  owner_known?: boolean;
  owner_place?: string | null;
  owner_place_path?: string | null;
  total: number;
  sensitive: number;
  excluded: number;
  excluded_by_content: number;
  /** 一緒に外れているもののうち、起点がすべてほかの持ち主（または持ち主の無いもの）にあるもの（r28 中4） */
  excluded_by_other_owner?: number;
  /** この持ち主の分の除外をやめたら戻る件数（ほかの持ち主の除外で同じ中身が外れているものは戻らない。r28 中4） */
  returns_if_released?: number;
  remaining: number;
  state: "none" | "some" | "all";
};

/**
 * 応答を結び付ける鍵：整理案の番号と、今外しているファイルの集合。
 * これが今の鍵と違う応答（古い呼び出しが後から届いたもの）は当てない。
 */
export function exclusionKey(planId: number | null | undefined, excluded: Iterable<number>): string {
  return `${planId ?? "-"}|${[...excluded].sort((a, b) => a - b).join(",")}`;
}

const num = (v: number) => v.toLocaleString("ja-JP");

export type OwnerAction = { on: boolean; label: string; primary: boolean };

/**
 * 持ち主のボタン（押したときに外すか戻すかと、その文言）。読み込んだ一覧ではなく、本体の state と件数だけで決める。
 * - none：すべて外す
 * - all：外すのをやめる
 * - some：一部だけ外れている → 残りも外す／外すのをやめる の 2 つ
 * 「外すのをやめる」は、戻るものが 1 件以上あるときだけ出す（returns_if_released。r28 中4）。
 * 一部しか戻らないときは、戻る件数をボタンに書く。項目の無い前の版の応答では、今までどおり出す。
 */
export function ownerActions(o: OwnerSummary): OwnerAction[] {
  const out = o.excluded + o.excluded_by_content;
  const ret = o.returns_if_released;
  const canRelease = out > 0 && (ret === undefined || ret > 0);
  const partly = ret !== undefined && ret > 0 && ret < out ? `（戻るのは ${num(ret)} 件）` : "";
  if (o.state === "all")
    return canRelease
      ? [{ on: false, label: `${o.owner_label} の分を外すのをやめる（${partly ? `${num(o.total)} 件のうち戻るのは ${num(ret ?? 0)} 件` : num(o.total)}）`, primary: true }]
      : [];
  if (o.state === "some") {
    return [
      { on: true, label: `${o.owner_label} の分は一部だけ外れています（${num(out)} / ${num(o.total)}）。残り ${num(o.remaining)} 件も外す`, primary: false },
      ...(canRelease ? [{ on: false, label: `${o.owner_label} の分を外すのをやめる${partly}`, primary: false }] : []),
    ];
  }
  return [{ on: true, label: `${o.owner_label} の分をすべて外す（${num(o.total)}）`, primary: false }];
}

/**
 * 「外すのをやめる」を押しても戻らない資料があるときの説明（r28 中4）。
 * ほかの持ち主（または持ち主の無い資料）の分として外した資料と中身がまったく同じため外れているもの。無ければ null。
 */
export function ownerStuckNote(o: OwnerSummary): string | null {
  const out = o.excluded + o.excluded_by_content;
  const ret = o.returns_if_released;
  if (ret === undefined || out === 0 || ret >= out) return null;
  const stuck = out - ret;
  return (
    `${o.owner_label} の分のうち ${num(stuck)} 件は、ほかの持ち主（または持ち主の無い資料）の分として外した資料と中身がまったく同じため外れています。` +
    (ret === 0
      ? `${o.owner_label} の分を外すのをやめても戻らないため、「外すのをやめる」は出していません。`
      : `${o.owner_label} の分を外すのをやめても、この ${num(stuck)} 件は戻りません。`) +
    "戻すには、中身が同じ資料を外した側の持ち主の分を戻してください。"
  );
}

/** 持ち主のボタンの並べ順：持ち主の分かる組を見出しの順に先、持ち主不明の組を後ろ（一覧の見出しと同じ） */
export function sortOwners(list: OwnerSummary[]): OwnerSummary[] {
  return [...list].sort((a, b) =>
    compareGroups(
      { label: a.owner_label, known: a.owner_known ?? true, key: a.owner_key },
      { label: b.owner_label, known: b.owner_known ?? true, key: b.owner_key },
    ),
  );
}

/**
 * 除外の集合へ差分を当てる（r28 中3）。持ち主・行の操作は、要求を出した時点の集合からではなく、
 * 応答が届いた時点の最新の集合に「足す番号・外す番号」を当てる（待つ間に別の行で選んだものを消さない）。
 */
export function applyDiff(prev: ReadonlySet<number>, add: Iterable<number>, remove: Iterable<number> = []): Set<number> {
  const nx = new Set(prev);
  for (const id of remove) nx.delete(id);
  for (const id of add) nx.add(id);
  return nx;
}

/**
 * 除外の操作の順（r29 中4）。ID ごとに、最後に触れた操作の番号を持つ。応答を待つ操作（持ち主・組）の差分は、
 * 後から出した操作がすでに触れた ID には当てない（先に出した要求の遅い応答で、後の選択を消さない）。
 * 「外すのをすべてやめる」は floor を上げ、それより前に出した操作の応答を当てない。
 */
export type ExclusionOrder = { seq: number; floor: number; touched: Map<number, number> };

export function newExclusionOrder(): ExclusionOrder {
  return { seq: 0, floor: 0, touched: new Map() };
}

/** 新しい操作の番号を取る（操作を始めたとき＝利用者が押したときに取る） */
export function nextSeq(o: ExclusionOrder): number {
  o.seq += 1;
  return o.seq;
}

/** 操作 seq の差分のうち、当ててよい ID だけを返し、その ID に seq を記す */
export function claimIds(o: ExclusionOrder, seq: number, ids: Iterable<number>): number[] {
  if (seq < o.floor) return [];
  const out: number[] = [];
  for (const id of ids) {
    if ((o.touched.get(id) ?? 0) > seq) continue;
    o.touched.set(id, seq);
    out.push(id);
  }
  return out;
}

/** すべてやめる：これより前に出した操作の応答は当てない */
export function resetOrder(o: ExclusionOrder, seq: number): void {
  o.floor = seq;
  o.touched.clear();
}
