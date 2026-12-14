import {
  Badge,
  Button,
  Checkbox,
  Divider,
  Dropdown,
  Field,
  Input,
  Option,
  Radio,
  RadioGroup,
  Spinner,
  Tab,
  TabList,
  Table,
  TableBody,
  TableCell,
  TableHeader,
  TableHeaderCell,
  TableRow,
  Text,
  makeStyles,
  tokens,
} from "@fluentui/react-components";
import {
  ArrowUndoRegular,
  DeleteRegular,
  DocumentTableRegular,
  FolderOpenRegular,
  LockClosedRegular,
  PlayRegular,
  ShieldRegular,
} from "@fluentui/react-icons";
import { useCallback, useEffect, useRef, useState } from "react";
import type { Dispatch, SetStateAction } from "react";
import { ApiError, call, canDownloadZip, downloadZip, userMessage } from "../api/client";
import type {
  ExecBrief,
  ExecDefaults,
  ExecDetail,
  MappingPage,
  MappingRow,
  PlanBrief,
  Preflight,
  QuarantinePreview,
  Paged,
  ExecSensitiveItem,
  ExecSensitivePage,
  JobState,
  SensitiveIds,
  SensitiveItem,
  SensitiveOwners,
  SensitivePage,
  TrashDupsPreview,
} from "../api/types";
import {
  ConfirmDialog,
  ErrorBar,
  InfoBar,
  ListState,
  revealSoon,
  useAction,
  useCommon,
} from "../components/common";
import { usePaged } from "../components/usePaged";
import { OutputRatio, planTotal } from "../components/OutputRatio";
import { VirtualTable } from "../components/VirtualTable";
import {
  cleanPathInput,
  EXEC_MODE_LABEL,
  EXEC_STATUS_LABEL,
  OP_LABEL,
  OP_STATUS_LABEL,
  execTitle,
  planShape,
  bytes,
  dt,
  n,
  plain,
  rootPersonalText,
} from "../lib/format";
import { ACK_PAGE, ACK_SHOW, SENSITIVE_MAX } from "../lib/limits";
import {
  type OwnerGroup,
  type OwnerSummary,
  applyDiff,
  claimIds,
  exclusionKey,
  newExclusionOrder,
  nextSeq,
  resetOrder,
  groupByOwner,
  ownerActions,
  ownerStuckNote,
  ownerKey,
  sortOwners,
} from "../lib/owner";
import { jobErrorText, useApp } from "../store";

const useStyles = makeStyles({
  big: {
    fontSize: tokens.fontSizeBase400,
    fontWeight: tokens.fontWeightSemibold,
  },
  dangerBtn: {
    backgroundColor: tokens.colorPaletteRedBackground3,
    ":hover": { backgroundColor: tokens.colorPaletteRedForeground1 },
  },
});


/**
 * 実行前の確認の明細（execution_sensitive）を最後まで読み、理由ごとのまとまりの件数を先に見せる（r27 高3）。
 * 明細はまとまりごとに折りたたみ、「続きを表示」で最後までたどれる。全件を読み終え、件数が事前確認と合うまで、
 * まとめて承認する欄は有効にしない（onReady で知らせる）。
 */
const ADDED_LABEL = "前の確認の後で新しく確認の対象になった資料";

/** 走査で中身の指紋を取らなかったため、判定した中身と同じと示せない（本体の理由の文の書き出し。r29 高3） */
const UNPROVEN_HEAD = "中身が、判定したときと同じか確かめられない";
const isUnproven = (r: string) => r.startsWith(UNPROVEN_HEAD);
/** 見出しやまとめに使う理由の短い形（長い理由は初めの文だけ。全文は行に出す） */
function reasonHead(r: string): string {
  if (isUnproven(r)) return "判定した中身と同じだと示せない（読み取りで中身の指紋を取らない設定）";
  const i = r.indexOf("。");
  return i > 0 && i < r.length - 1 ? r.slice(0, i) : r;
}

/** まとまりの中を理由（先頭）ごとに数えた短い文（多い順に 5 つまで） */
function byReason(g: ExecSensitiveItem[]): string {
  const m = new Map<string, number>();
  for (const x of g) {
    const k = reasonHead(x.reasons[0] ?? "理由の記録なし");
    m.set(k, (m.get(k) ?? 0) + 1);
  }
  const top = [...m.entries()].sort((a, b) => b[1] - a[1]);
  return (
    top.slice(0, 5).map(([k, v]) => `${k} ${n(v)} 件`).join("・") +
    (top.length > 5 ? `・ほか ${n(top.slice(5).reduce((a, [, v]) => a + v, 0))} 件` : "")
  );
}

export function AckDetail({
  executionId,
  execToken,
  expected,
  short,
  onReady,
  added,
  changed,
}: {
  executionId: number;
  /** 予定の識別子（r30 高5） */
  execToken?: string | null;
  /** 事前確認の置く件数（合うかを確かめる）。続きのときなど、比べる数が無ければ省く */
  expected?: number;
  short: (p: string) => string;
  /** 全件を読み、件数が合えば、最後のページが返す確認の印の値（sensitive_ack_token）。読み終えるまでは null */
  onReady: (token: string | null) => void;
  /** 中断した整理の続きで、新しく確認の対象になったファイルの番号（options.sensitive_check.added_on_resume） */
  added?: number[];
  /** 続きの前に、確認の理由が変わった資料の番号（options.sensitive_check.changed_on_resume。r28 高2） */
  changed?: number[];
}) {
  const s = useCommon();
  const [items, setItems] = useState<ExecSensitiveItem[]>([]);
  const [total, setTotal] = useState<number | null>(null);
  // 全件を読み終え、件数・重なりの確かめまで済んだか（読み終えるまで・合わないときは「読んでいます」のまま止めない）
  const [loaded, setLoaded] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [tries, setTries] = useState(0);
  const [shown, setShown] = useState<Map<string, number>>(new Map());
  const [by, setBy] = useState<"owner" | "reason">("owner");
  useEffect(() => {
    let live = true;
    onReady(null);
    setItems([]);
    setTotal(null);
    setLoaded(false);
    setErr(null);
    (async () => {
      const got: ExecSensitiveItem[] = [];
      let all = 0;
      let last: ExecSensitivePage | null = null;
      try {
        // 印の値は、最後のページ（complete: true）でだけ返る（r27 高3。500 件を超えると事前確認の結果には無い）。
        // 初めのページ（offset 0）から、応答の next_cursor をそのまま渡して順にたどる（r28 高1。印の値はこのときだけ返る）。
        // next_cursor を返さない前の版の本体では、応答の offset + 返った件数で進める。
        // 決めた件数ずつ進めると、本体が上限より少なく返したときに飛ばしてしまう（r28 低1）
        let off = 0;
        let cursor: string | null = null;
        for (;;) {
          const r: ExecSensitivePage = await call<ExecSensitivePage>("execution_sensitive", {
            execution_id: executionId,
            ...(execToken ? { execution_token: execToken } : {}),
            ...(cursor ? { cursor } : { offset: off }),
            limit: ACK_PAGE,
          });
          if (!live) return;
          all = r.total;
          got.push(...r.items);
          setItems([...got]);
          setTotal(all);
          last = r;
          if (r.complete) break;
          const next = r.offset + r.items.length;
          cursor = r.next_cursor ?? null;
          if (!r.items.length || !(next > off)) {
            // 終わりと言わないまま進まない：待ち続けず、理由を出してやり直せるようにする
            setErr(`明細の読み込みが ${n(got.length)} / ${n(all)} 件で進まなくなりました`);
            return;
          }
          off = next;
        }
        const uniq = new Set(got.map((x) => x.file_id)).size;
        if (uniq !== got.length || uniq !== all) {
          setErr(
            uniq !== got.length
              ? `明細に同じファイルが重なって返りました（${n(got.length)} 件のうち別のファイルは ${n(uniq)} 件）`
              : `読んだ明細 ${n(uniq)} 件が、明細の総数 ${n(all)} 件と合いません`,
          );
          return;
        }
        setLoaded(true);
        const ok = expected === undefined || all === expected;
        onReady(ok ? (last?.sensitive_ack_token ?? null) : null);
        if (ok && !last?.sensitive_ack_token)
          setErr("確認の印の値を受け取れませんでした");
      } catch (e) {
        if (live) setErr(userMessage(e));
      }
    })();
    return () => {
      live = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [executionId, execToken, tries]);
  // 理由ごとのまとまり（1 回の走査）。理由が無いものは「理由の記録なし」。続きで新しく当たったものは別のまとまりで先に
  // 持ち主ごと（既定）：個人の資料は持ち主ごと、持ち主の無い資料（業務の側）は理由ごと。持ち主に断るかを決めるのは
  // 人ごとなので、承認の判断はこちらがしやすい。前の版の記録（owner_key が null）では理由ごとだけ（r27 中・明細の持ち主）
  const addedSet = new Set(added ?? []);
  const changedSet = new Set(changed ?? []);
  const hasOwner = items.some((x) => x.owner_key);
  const byOwner = hasOwner && by === "owner";
  const groups = new Map<string, ExecSensitiveItem[]>();
  const labels = new Map<string, string>();
  for (const x of items) {
    let k: string;
    // 持ち主の分かる記録では、続きで新しく当たったものも持ち主のまとまりに入れ、行の印で見分ける。
    // 持ち主の無い前の版の記録では、別のまとまりにする
    if (addedSet.has(x.file_id) && !byOwner) {
      k = ADDED_LABEL;
      labels.set(k, ADDED_LABEL);
    } else if (byOwner && x.owner_key) {
      k = `o:${x.owner_key}`;
      if (!labels.has(k)) labels.set(k, `持ち主：${x.owner_label ?? "持ち主不明"}`);
    } else {
      const r = reasonHead(x.reasons[0] ?? "理由の記録なし");
      k = `r:${r}`;
      if (!labels.has(k)) labels.set(k, r);
    }
    const g = groups.get(k);
    if (g) g.push(x);
    else groups.set(k, [x]);
  }
  const list = [...groups.entries()]
    .map(([k, g]) => [k, g, labels.get(k) ?? k] as const)
    .sort(
      (a, b) =>
        Number(b[0] === ADDED_LABEL) - Number(a[0] === ADDED_LABEL) ||
        Number(b[0].startsWith("o:")) - Number(a[0].startsWith("o:")) ||
        b[1].length - a[1].length ||
        a[2].localeCompare(b[2], "ja"),
    );
  const done = loaded;
  const unproven = items.filter((x) => x.reasons.some(isUnproven)).length;
  const sum = list.reduce((a, [, g]) => a + g.length, 0);
  return (
    <div className={s.col} style={{ gap: 4 }} role="region" aria-label="整理先に置く見られる人が限られていそうな資料">
      {err ? (
        <InfoBar intent="error" title="明細を読み込めませんでした">
          {err}。読み終えるまで実行できません。{" "}
          <Button size="small" onClick={() => setTries((x) => x + 1)}>
            もう一度読み込む
          </Button>
        </InfoBar>
      ) : !done ? (
        <Spinner
          size="tiny"
          labelPosition="after"
          label={`明細を読んでいます… ${n(items.length)} / ${total === null ? "?" : n(total)} 件`}
        />
      ) : (
        <Text size={200} role="status">
          明細を全件読みました：{byOwner ? "持ち主・理由ごと" : "理由ごと"}のまとまり {n(list.length)} 個の合計 {n(sum)} 件
          {expected === undefined
            ? `＝ 確認の対象 ${n(total)} 件`
            : sum === expected
              ? `＝ 置く ${n(expected)} 件`
              : `（置く件数 ${n(expected)} 件と合いません。事前確認をやり直してください）`}
        </Text>
      )}
      {done && unproven > 0 && (
        <InfoBar intent="warning" title={`判定した中身と同じだと示せない資料 ${n(unproven)} 件`}>
          読み取りで中身の指紋を取らない設定だったため、事前確認のときの中身が、見られる人が限られていそうかを判定したときの中身と同じだとは示せません。名前・場所・前に読んだ中身では当たらなくても、今の中身は確かめていません。
          次にできること：気になる資料は開いて中身を確かめ、置かないものは「整理から外す」で外してください。読み取りの設定で中身の指紋を取るようにして読み取り直すと、この確認は出なくなります。
        </InfoBar>
      )}
      {done && hasOwner && (
        <div className={s.row} role="group" aria-label="明細のまとめ方">
          <Text size={200}>まとめ方：</Text>
          <Button size="small" appearance={byOwner ? "primary" : "secondary"} aria-pressed={byOwner} onClick={() => setBy("owner")}>
            持ち主ごと
          </Button>
          <Button size="small" appearance={!byOwner ? "primary" : "secondary"} aria-pressed={!byOwner} onClick={() => setBy("reason")}>
            理由ごと
          </Button>
        </div>
      )}
      {list.map(([gk, g, label]) => {
        // 持ち主・新しく当たったもののまとまりでは、行ごとに理由をすべて出す（理由のまとまりでは先頭の理由は見出しにある）
        const full = gk === ADDED_LABEL || gk.startsWith("o:");
        const k = shown.get(gk) ?? ACK_SHOW;
        return (
          <details key={gk}>
            <summary style={{ cursor: "pointer" }}>
              <Text size={200}>
                {label}：{n(g.length)} 件
                {full && `（${byReason(g)}）`}
                {gk !== ADDED_LABEL && addedSet.size > 0 && g.some((x) => addedSet.has(x.file_id))
                  ? `・うち続きで新しく当たったもの ${n(g.filter((x) => addedSet.has(x.file_id)).length)} 件`
                  : ""}
                {changedSet.size > 0 && g.some((x) => changedSet.has(x.file_id))
                  ? `・うち理由が変わったもの ${n(g.filter((x) => changedSet.has(x.file_id)).length)} 件`
                  : ""}
              </Text>
            </summary>
            <div style={{ display: "flex", flexDirection: "column", gap: 2, paddingLeft: 12 }}>
              {g.slice(0, k).map((x) => (
                <div key={x.file_id} style={{ fontSize: 12 }} title={`${x.src}\n→ ${x.dst}`}>
                  <span className={s.path} style={{ display: "block" }}>
                    {gk !== ADDED_LABEL && addedSet.has(x.file_id) && (
                      <Badge size="small" appearance="tint" color="danger" style={{ marginRight: 4 }}>
                        続きで新しく当たったもの
                      </Badge>
                    )}
                    {changedSet.has(x.file_id) && (
                      <Badge size="small" appearance="tint" color="warning" style={{ marginRight: 4 }}>
                        理由が変わったもの
                      </Badge>
                    )}
                    {short(x.src)} → {short(x.dst)}
                  </span>
                  {(full ? x.reasons.length > 0 : x.reasons.length > 1) && (
                    <span style={{ color: tokens.colorNeutralForeground3 }}>
                      {(full ? x.reasons : x.reasons.slice(1)).join("・")}
                    </span>
                  )}
                </div>
              ))}
              {g.length > k && (
                <div>
                  <Text size={200}>
                    {n(k)} 件を表示（{n(g.length)} 件中）{" "}
                  </Text>
                  <Button
                    size="small"
                    onClick={() => setShown(new Map(shown).set(gk, k + ACK_SHOW * 5))}
                  >
                    続きを表示（あと {n(g.length - k)} 件）
                  </Button>
                </div>
              )}
            </div>
          </details>
        );
      })}
    </div>
  );
}

/** 実行を始める前に止まったときのエラーで、本体の文をそのまま出すもの（何も動いていない） */
const STOP_CODES = new Set(["undo_pending"]);

/**
 * 予定の識別子（execution_token。r30 高5）。事前確認の結果・予定の概要から持ち、開始・破棄・明細の読み取りに渡す。
 * 本体は、渡した値が台帳の予定と違えば execution_changed で何もしない。識別子の無い前の版の予定では渡さない。
 */
const tokOf = (x?: { execution_token?: string | null } | null) =>
  x?.execution_token ? { execution_token: x.execution_token } : {};

/** 予定を破棄する。既に無い・差し替わっていた（別の窓で消した・作り直した）ときは { changed: true } */
async function discardExec(x: { execution_id: number; execution_token?: string | null }): Promise<{ changed?: boolean }> {
  try {
    await call("execution_discard", { execution_id: x.execution_id, ...tokOf(x) });
    return {};
  } catch (e) {
    if (e instanceof ApiError && (e.code === "execution_changed" || e.code === "not_found")) return { changed: true };
    throw e;
  }
}

/** 実行を始める直前に止まり、何も動かしていないときの案内（r29：事前確認の取り直し・一覧の読み直し） */
const REDO_TEXT: Record<string, string> = {
  preflight_stale:
    "何も動かしていません。この予定は前の版の事前確認で作ったもので、このままでは動かせません。もう一度「4. 事前確認をする」から始めてください。",
  execution_changed:
    "何も動かしていません。読んだ後に、この実行の状態が変わりました（予定が消された・別の窓で始まったなど）。一覧を読み直しました。今の状態を確かめてから、もう一度選んでください。",
};

/** 機密の資料の確認が済んでいない・できないときのエラー（事前確認のやり直しへ案内する） */
const SENS_CHECK_CODES = new Set(["sensitive_check_missing", "sensitive_check_unavailable"]);

/** 実行（ジョブ）を動かして結果の文を返す。 */
export async function runExec(
  kind: string,
  params: Record<string, unknown>,
): Promise<{ ok: boolean; text: string | null; stale?: boolean; code?: string }> {
  let j;
  try {
    j = await useApp.getState().runJob(kind, params);
  } catch (e) {
    if (kind !== "undo" && e instanceof ApiError && (e.code === "execution_changed" || e.code === "not_found"))
      return { ok: false, text: REDO_TEXT.execution_changed, code: "execution_changed" };
    throw e;
  }
  if (j.state === "done") return { ok: true, text: null };
  if (kind !== "undo" && j.error && typeof j.error !== "string" && j.error.code === "not_found")
    return { ok: false, text: REDO_TEXT.execution_changed, code: "execution_changed" };
  // 事前確認で機密の確認ができていない（やり直しが要る）。本体の文をそのまま出す
  if (
    j.error &&
    typeof j.error !== "string" &&
    (SENS_CHECK_CODES.has(j.error.code) ||
      j.error.code === "sensitive_ack_required" ||
      STOP_CODES.has(j.error.code))
  )
    return { ok: false, text: j.error.message, code: j.error.code };
  if (j.error && typeof j.error !== "string" && REDO_TEXT[j.error.code])
    return { ok: false, text: REDO_TEXT[j.error.code], code: j.error.code };
  // 整理案・隔離の予定を作った後に読み取りか分析をやり直した（古い予定）。始める前に止まり、何も動かしていない
  if (j.error && typeof j.error !== "string" && j.error.code === "plan_stale")
    return { ok: false, text: j.error.message, stale: true, code: "plan_stale" };
  if (j.state === "cancelled")
    return {
      ok: false,
      text: "止めました。途中までの操作は記録してあります。「続きを実行」か「取り消す」を選べます（自動では再開しません）。",
    };
  return { ok: false, text: jobErrorText(j) || "実行が終わりませんでした。" };
}

/**
 * 事前確認をジョブ（preflight）で走らせる（r28。照合値の無いファイルの中身を読むので時間がかかることがある）。
 * 進み具合と「止める」は上の帯（JobBar）で出す。結果は同期の preflight と同じ形。止めたら null（予定は残らない）。
 * ジョブの無い前の版の本体（unknown_job）では、同期の preflight を呼ぶ。失敗は ApiError で投げる（plan_stale なども）。
 */
export async function runPreflight(params: Record<string, unknown>): Promise<Preflight | null> {
  let started: JobState;
  try {
    started = await call<JobState>("job_start", { kind: "preflight", params });
  } catch (e) {
    if (e instanceof ApiError && e.code === "unknown_job")
      return call<Preflight>(params.kind === "quarantine" ? "quarantine_plan" : "preflight", params);
    throw e;
  }
  const j = await useApp.getState().resumeJob(started);
  if (j.state === "done") return j.result as unknown as Preflight;
  if (j.state === "cancelled") return null;
  const code = j.error && typeof j.error === "object" ? j.error.code : "job_failed";
  throw new ApiError(code, jobErrorText(j) || "事前確認が途中で止まりました");
}

/* ------------------------------------------------------------------ 対応表 */

export function MappingTable({
  executionId,
  initialStatus,
  height = 320,
  destRoot,
  before = false,
}: {
  executionId: number;
  initialStatus?: string;
  height?: number;
  destRoot?: string | null;
  /** まだ実行していない（事前確認の）対応表 */
  before?: boolean;
}) {
  const s = useCommon();
  const root = useApp((x) => x.session?.root);
  const short = (p: string) => {
    if (!p) return "—";
    const cut = (base: string | null | undefined, label: string) =>
      base &&
      (p === base || p.startsWith(base + "/") || p.startsWith(base + "\\"))
        ? `${label}${p.slice(base.length)}`
        : null;
    return cut(destRoot, "〔整理先〕") ?? cut(root, "〔対象〕") ?? p;
  };
  const version = useApp((x) => x.version);
  const [status, setStatus] = useState(initialStatus ?? "");
  const [counts, setCounts] = useState<MappingPage["counts"] | null>(null);
  const list = usePaged<MappingRow>(
    async (offset, limit) => {
      const r = await call<MappingPage>("mapping_preview", {
        execution_id: executionId,
        status: status || undefined,
        offset,
        limit,
      });
      setCounts(r.counts);
      return r;
    },
    [executionId, status, version],
  );
  const bs = counts?.by_status ?? {};
  return (
    <div className={s.col}>
      <TabList
        size="small"
        selectedValue={status}
        onTabSelect={(_, d) => setStatus(String(d.value))}
        aria-label="対応表を状態で絞る"
      >
        <Tab value="">すべて（{n(counts?.total)}）</Tab>
        {Object.entries(bs)
          .filter(([, v]) => v > 0)
          .map(([k, v]) => (
            <Tab key={k} value={k}>
              {OP_STATUS_LABEL[k] ?? k}（{n(v)}）
            </Tab>
          ))}
      </TabList>
      <Text size={200} className={s.muted}>
        〔対象〕は調べたフォルダ{root ? `（${root}）` : ""}
        、〔整理先〕は整理先のフォルダ{destRoot ? `（${destRoot}）` : ""}
        です。行を指すと場所の全体が出ます。
      </Text>
      <VirtualTable
        ariaLabel="対応表"
        list={list}
        getKey={(r) => r.op_id}
        rowHeight={48}
        height={height}
        emptyText="この条件の行はありません。"
        columns={[
          {
            key: "q",
            header: "順番",
            width: "52px",
            align: "end",
            render: (r) => r.seq,
          },
          {
            key: "o",
            header: "すること",
            width: "110px",
            render: (r) => OP_LABEL[r.op] ?? r.op_text,
          },
          {
            key: "t",
            header: before ? "予定" : "結果",
            width: "96px",
            render: (r) => OP_STATUS_LABEL[r.status] ?? r.status_text,
          },
          {
            key: "p",
            header: "元の場所 → 整理先の場所",
            width: "minmax(0, 2fr)",
            render: (r) => (
              <div
                style={{
                  display: "flex",
                  flexDirection: "column",
                  minWidth: 0,
                  lineHeight: "18px",
                }}
                title={`${r.src}\n→ ${r.dst}`}
              >
                <span className={s.path}>{short(r.src)}</span>
                <span
                  className={s.path}
                  style={{
                    fontSize: 12,
                    color: tokens.colorNeutralForeground3,
                  }}
                >
                  → {short(r.dst)}
                </span>
              </div>
            ),
          },
          {
            key: "r",
            header: "なぜ",
            width: "minmax(0, 1fr)",
            render: (r) => {
              // 理由の文は対応表の側（mapping）のもの。事前確認では「〜しません」の時制で返る（L20）
              const why = plain(r.reason_text) || plain(r.basis);
              return <span title={`${plain(r.basis)}\n${why}`}>{why}</span>;
            },
          },
        ]}
      />
    </div>
  );
}

/* ------------------------------------------------------------------ 事前確認の結果 */

/* ------------------------------------------------------------------ 見られる人が限られていそうな資料（S7） */

export const SENSITIVE_TEXT =
  "整理先のフォルダを見られる人は、元のフォルダと同じとは限りません。人事・給与・契約など、見せる相手が限られる資料が含まれていないか確かめてください";

/** 整理案で整理先に置くファイル（と中身が同じ写し）のうち、見られる人が限られていそうなもの・個人のフォルダにあったもの。
 * 読み込み中・失敗は「まだ確かめられていない」として扱う（M2：実行のボタンを止める）。 */
export type SensitiveState = {
  page: SensitivePage | null;
  loading: boolean;
  error: string | null;
  reload: () => void;
};

export function useSensitive(
  planId: number | null | undefined,
): SensitiveState {
  const version = useApp((x) => x.version);
  const [page, setPage] = useState<SensitivePage | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  useEffect(() => {
    if (!planId) {
      setPage(null);
      setLoading(false);
      setError(null);
      return;
    }
    let alive = true;
    setLoading(true);
    setError(null);
    (async () => {
      // 「まとめて外す」に全部の番号が要るので、全件を読む（ふつうは数十件）
      const step = Math.min(1000, SENSITIVE_MAX);
      const first = await call<SensitivePage>("sensitive_files", {
        plan_id: planId,
        limit: step,
      });
      const items = [...first.items];
      while (items.length < first.total && items.length < SENSITIVE_MAX) {
        const more = (
          await call<SensitivePage>("sensitive_files", {
            plan_id: planId,
            offset: items.length,
            limit: Math.min(step, SENSITIVE_MAX - items.length),
          })
        ).items;
        if (!more.length) break;
        items.push(...more);
      }
      if (alive) {
        // 読み込める上限で切れたら、画面に「読み終えていない」と出す（持ち主ごとに外すは本体で全件を決める）
        setPage({ ...first, items, truncated: items.length < first.total });
        setLoading(false);
      }
    })().catch((e) => {
      if (!alive) return;
      setPage(null);
      setLoading(false);
      setError(userMessage(e));
    });
    return () => {
      alive = false;
    };
  }, [planId, version, tick]);
  return { page, loading, error, reload: () => setTick((t) => t + 1) };
}

const isPersonal = (x: SensitiveItem) => x.kind === "personal";

/** 写し（dup_copy）の行の文。「中身がまったく同じ写し」の設定ごと（N11）。 */
export const DUP_NOTE: Record<string, string> = {
  collect: "この写しは整理先に置きません（中身が同じ 1 件を置きます）",
  collect_move:
    "整理先の「_重複の写し」へ、元のフォルダの形のまま集めます（中身が同じ 1 件は整理先に置きます）",
  keep_all: "写しも、それぞれの置き場所に置きます",
};

/** 外すと一緒に外れる同じ中身のファイル（中9）。事前確認は中身ごと外すので、業務のフォルダの側も外れる。先頭の数件を見られる。 */
function TogetherNote({ item }: { item: SensitiveItem }) {
  const [open, setOpen] = useState(false);
  const [paths, setPaths] = useState<string[] | null>(null);
  const ids = item.excluded_together ?? [];
  const count = item.excluded_together_count ?? ids.length;
  const toggle = async () => {
    setOpen(!open);
    if (open || paths !== null || !ids.length) return;
    const got = await Promise.all(
      ids.slice(0, 5).map((id) =>
        call<{ rel_path?: string; name?: string }>("file_detail", { id })
          .then((d) => d.rel_path ?? d.name ?? `番号 ${id}`)
          .catch(() => `番号 ${id}（読めませんでした）`),
      ),
    );
    setPaths(got);
  };
  return (
    <span style={{ color: tokens.colorPaletteDarkOrangeForeground1 }}>
      {item.same_in_work
        ? `外すと、業務のフォルダにある同じ中身のファイルも一緒に外れます（${n(count)} 件）`
        : `外すと、同じ中身のファイルも一緒に外れます（${n(count)} 件）`}
      {ids.length > 0 && (
        <>
          {" "}
          <Button
            size="small"
            appearance="transparent"
            style={{ padding: 0, minWidth: 0, height: 20 }}
            aria-expanded={open}
            aria-label={`${item.name} と一緒に外れるファイルを見る`}
            onClick={() => void toggle()}
          >
            {open ? "閉じる" : "一緒に外れるものを見る"}
          </Button>
          {open && (
            <span style={{ display: "block", color: tokens.colorNeutralForeground2, overflowWrap: "anywhere" }}>
              {paths === null
                ? "読んでいます…"
                : paths.join("、") + (count > paths.length ? ` ほか ${n(count - paths.length)} 件` : "")}
            </span>
          )}
        </>
      )}
    </span>
  );
}

/** 一覧の行で、本文の冒頭を見る（N10）。押したときだけ読む。 */
function HeadPeek({ fileId, name }: { fileId: number; name: string }) {
  const [text, setText] = useState<string | null>(null);
  const [open, setOpen] = useState(false);
  const toggle = async () => {
    setOpen(!open);
    if (text !== null || open) return;
    try {
      const d = await call<{
        extract?: { text?: string | null } | null;
        text?: string | null;
      }>("file_detail", { id: fileId });
      const t = (d.extract?.text ?? d.text ?? "").replace(/\s+/g, " ").trim();
      setText(
        t
          ? t.length > 240
            ? `${t.slice(0, 240)}…`
            : t
          : "（本文を読めないファイルです）",
      );
    } catch (e) {
      setText(userMessage(e));
    }
  };
  return (
    <>
      <Button
        size="small"
        appearance="transparent"
        style={{ alignSelf: "flex-start", padding: 0, minWidth: 0, height: 20 }}
        aria-expanded={open}
        aria-label={`${name} の本文の冒頭を見る`}
        onClick={() => void toggle()}
      >
        {open ? "冒頭を閉じる" : "冒頭を見る"}
      </Button>
      {open && (
        <span
          style={{
            fontSize: 12,
            color: tokens.colorNeutralForeground2,
            whiteSpace: "normal",
            overflowWrap: "anywhere",
          }}
        >
          {text ?? "読んでいます…"}
        </span>
      )}
    </>
  );
}

export function SensitiveList({
  items,
  height = 220,
  excluded,
  onToggle,
  label = "見られる人が限られていそうな資料の一覧",
  copyNote = DUP_NOTE.collect,
  owners,
  ownerTotals,
}: {
  items: SensitiveItem[];
  /** 渡すと、持ち主ごとの見出しを出す（items は持ち主の順に並べておく）。件数は組（個人の置き場の資料すべて）から 1 回で数えたもの */
  owners?: Map<string, OwnerGroup<SensitiveItem>>;
  /** 持ち主ごとの全件数（sensitive_owners）。一覧が上限で切れているとき、見出しに全部の件数も出す */
  ownerTotals?: Map<string, number>;
  /** 写し（dup_copy）の行に出す文。今の「中身がまったく同じ写し」の設定に合わせる（N11） */
  copyNote?: string;
  height?: number;
  /** 整理から外すと選んだファイル（S7） */
  excluded?: Set<number>;
  /** 渡すと、行ごとに「整理から外す」を選べる（同じ中身の組は一緒に外れる） */
  onToggle?: (x: SensitiveItem, on: boolean) => void;
  label?: string;
}) {
  const s = useCommon();
  const pick = Boolean(onToggle);
  const cols =
    (pick ? "112px " : "") + "minmax(0, 4fr) minmax(0, 3fr) minmax(0, 3fr)";
  const cell = {
    display: "flex",
    flexDirection: "column",
    minWidth: 0,
    padding: "4px 6px",
  } as const;
  const sub = { fontSize: 12, color: tokens.colorNeutralForeground3 } as const;
  return (
    <div
      style={{
        maxHeight: height,
        overflow: "auto",
        border: `1px solid ${tokens.colorNeutralStroke2}`,
        borderRadius: 4,
        background: tokens.colorNeutralBackground1,
      }}
      tabIndex={0}
      role="region"
      aria-label={label}
    >
      <div
        role="table"
        style={{ display: "grid", gridTemplateColumns: cols, fontSize: 13 }}
      >
        <div role="row" style={{ display: "contents" }}>
          {[
            ...(pick ? ["整理から外す"] : []),
            "ファイル（いまの場所）",
            "整理先で置くフォルダ",
            "気になる点",
          ].map((h) => (
            <span
              key={h}
              role="columnheader"
              style={{
                ...cell,
                fontWeight: 600,
                borderBottom: `1px solid ${tokens.colorNeutralStroke2}`,
              }}
            >
              {h}
            </span>
          ))}
        </div>
        {items.map((x, i) => {
          const out = excluded?.has(x.file_id) ?? false;
          const lowStart = x.tier === "low" && items[i - 1]?.tier !== "low";
          const og = owners?.get(ownerKey(x));
          const ownerStart =
            Boolean(og) && (i === 0 || ownerKey(items[i - 1]) !== ownerKey(x));
          // 見出しの行でだけ数える（組ごとに 1 回。行ごとに組を数え直さない）
          const ogSens =
            ownerStart && og ? og.items.filter((y) => y.kind !== "personal").length : 0;
          // 個人のフォルダの資料と同じ中身の、業務のフォルダのファイル（持ち主の組の後ろにまとめて出す。r27 高6）
          const sapStart =
            Boolean(owners) && x.same_as_personal && !items[i - 1]?.same_as_personal;
          const groupStart = x.same && items[i - 1]?.same !== x.same;
          const inGroup = Boolean(x.same);
          const band = inGroup
            ? { background: tokens.colorNeutralBackground2 }
            : {};
          return (
            <div role="row" key={x.file_id} style={{ display: "contents" }}>
              {lowStart && (
                <span
                  role="cell"
                  style={{
                    gridColumn: "1 / -1",
                    padding: "8px 6px 2px",
                    fontWeight: 600,
                    borderTop: `1px solid ${tokens.colorNeutralStroke2}`,
                  }}
                >
                  案件の契約書など（案件のフォルダへ置きます。見る人が案件の関係者だけなら、外さなくてかまいません）
                </span>
              )}
              {ownerStart && (
                <span
                  role="cell"
                  style={{
                    gridColumn: "1 / -1",
                    padding: "8px 6px 2px",
                    fontWeight: 600,
                    borderTop: `1px solid ${tokens.colorNeutralStroke2}`,
                  }}
                >
                  持ち主：{og?.label}（{n(og?.items.length ?? 0)} 件
                  {ogSens
                    ? `。うち ${n(ogSens)} 件は「見られる人が限られていそうな資料」の欄に出ています`
                    : ""}
                  {ownerStart && og && (ownerTotals?.get(og.key) ?? og.items.length) > og.items.length
                    ? `。全部で ${n(ownerTotals?.get(og.key))} 件（この一覧に読み込んだのは ${n(og.items.length)} 件）`
                    : ""}
                  ）
                </span>
              )}
              {sapStart && (
                <span
                  role="cell"
                  style={{
                    gridColumn: "1 / -1",
                    padding: "8px 6px 2px",
                    fontWeight: 600,
                    borderTop: `1px solid ${tokens.colorNeutralStroke2}`,
                  }}
                >
                  個人のフォルダの資料と同じ中身（業務のフォルダにあるもの。
                  {n(items.filter((y) => y.same_as_personal).length)} 件）
                </span>
              )}
              {groupStart && (
                <span
                  role="cell"
                  style={{
                    gridColumn: "1 / -1",
                    ...sub,
                    padding: "6px 6px 0",
                    ...band,
                    fontWeight: 600,
                  }}
                >
                  中身がまったく同じ {n(x.same_count)} 件
                  {pick ? "（外すと一緒に外れます）" : ""}
                </span>
              )}
              {pick && (
                <span
                  role="cell"
                  style={{ ...cell, justifyContent: "center", ...band }}
                >
                  <Checkbox
                    checked={out}
                    onChange={(_, d) => onToggle?.(x, Boolean(d.checked))}
                    aria-label={`${x.name} を整理から外す`}
                    label="外す"
                  />
                </span>
              )}
              <span
                role="cell"
                style={{ ...cell, ...band, ...(out ? { opacity: 0.6 } : {}) }}
                title={x.rel_path}
              >
                <span className={s.path} style={{ fontWeight: 600 }}>
                  {x.name}
                </span>
                <span className={s.path} style={sub}>
                  {x.rel_path}
                </span>
                <HeadPeek fileId={x.file_id} name={x.name} />
              </span>
              <span
                role="cell"
                style={{ ...cell, ...band }}
                title={x.dest_path ?? ""}
              >
                {out ? (
                  <span
                    style={{
                      color: tokens.colorPaletteGreenForeground1,
                      fontWeight: 600,
                    }}
                  >
                    外す（元の場所に残します）
                  </span>
                ) : x.action === "dup_copy" ? (
                  <span style={sub}>{copyNote}</span>
                ) : (
                  <span className={s.path}>
                    {x.dest_path
                      ? x.dest_path.split("/").slice(0, -1).join("/") ||
                        "（いちばん上）"
                      : "—"}
                  </span>
                )}
              </span>
              <span role="cell" style={{ ...cell, fontSize: 12, ...band }}>
                {x.reasons.join("・")}
                {x.found_in
                  ? `${x.reasons.length ? "・" : ""}${x.found_in}に当たりました`
                  : ""}
                {(x.same_in_work || (x.excluded_together_count ?? 0) > 0) && (
                  <TogetherNote item={x} />
                )}
              </span>
            </div>
          );
        })}
      </div>
    </div>
  );
}

/** 見られる人が限られていそうな資料（個人のフォルダのものは別に数える）のうち、外したもの・残したものの数。 */
export function sensitiveSplit(
  page: SensitivePage | null | undefined,
  excluded: Set<number>,
) {
  const items = page?.items ?? [];
  const sens = items.filter((x) => !isPersonal(x));
  const pers = items.filter(isPersonal);
  const out = sens.filter((x) => excluded.has(x.file_id)).length;
  const pout = pers.filter((x) => excluded.has(x.file_id)).length;
  return {
    total: sens.length,
    out,
    kept: sens.length - out,
    ptotal: pers.length,
    pout,
    pkept: pers.length - pout,
  };
}

type KindCount = {
  total: number;
  out: number;
  place: number;
  notPlaced: number;
};

/**
 * 見られる人の資料・個人のフォルダの資料の「全体・外した・置く」（N9）。事前確認の結果（pf）があれば、置くのは
 * 実行で実際に整理先へ置くもの（sensitive_planned）で数え、残したのに置かないもの（同じ中身の写しなど）を分ける。
 * 事前確認の結果・確認のダイアログ・整理から外す欄で、同じ数え方・同じ言い方にする。
 */
export function sensitiveCounts(
  page: SensitivePage | null | undefined,
  excluded: Set<number>,
  pf?: Preflight | null,
) {
  const items = page?.items ?? [];
  const planned = pf?.sensitive_planned;
  const placed =
    planned && planned.length >= (pf?.sensitive_count ?? 0)
      ? new Set(planned.map((x) => x.file_id))
      : null;
  const one = (list: SensitiveItem[]): KindCount => {
    const kept = list.filter((x) => !excluded.has(x.file_id));
    const place = placed
      ? kept.filter((x) => placed.has(x.file_id)).length
      : kept.length;
    return {
      total: list.length,
      out: list.length - kept.length,
      place,
      notPlaced: kept.length - place,
    };
  };
  return {
    sens: one(items.filter((x) => !isPersonal(x))),
    pers: one(items.filter(isPersonal)),
    exact: Boolean(placed),
  };
}

export function countText(label: string, c: KindCount, exact: boolean): string {
  const parts: string[] = [];
  if (c.out)
    parts.push(
      c.out === c.total ? "すべて外しました" : `${n(c.out)} 件は外しました`,
    );
  if (c.notPlaced)
    parts.push(
      `${n(c.notPlaced)} 件は中身が同じ 1 件を置くため、整理先に置きません`,
    );
  const tail = parts.length ? `（${parts.join("・")}）` : "";
  return exact
    ? `${label}：${n(c.total)} 件中 ${n(c.place)} 件を整理先に置きます${tail}`
    : `${label}：${n(c.total)} 件中 ${n(c.place)} 件を外さずに残しています${tail}`;
}

export const SENS_LABEL = "見られる人が限られていそうな資料";
export const PERS_LABEL = "個人のフォルダにあった資料";

function SensitiveCard({
  st,
  excluded,
  pf,
}: {
  st: SensitiveState;
  excluded: Set<number>;
  pf?: Preflight | null;
}) {
  const [open, setOpen] = useState(false);
  const page = st.page;
  if (!page) return null;
  const sp = sensitiveSplit(page, excluded);
  const cc = sensitiveCounts(page, excluded, pf);
  const sens = page.items.filter((x) => !isPersonal(x));
  return (
    <>
      {sp.total > 0 && (
        <InfoBar
          intent={cc.sens.place > 0 ? "error" : "success"}
          title={countText(SENS_LABEL, cc.sens, cc.exact)}
        >
          <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
            {sp.kept > 0 ? (
              <Text>{SENSITIVE_TEXT}。</Text>
            ) : (
              <Text>
                外したファイル（中身が同じ写しを含む）は整理先に置かず、元の場所から動かしません。
              </Text>
            )}
            <Text size={200}>
              見分け方：{page.basis}。{page.limits ?? ""}
            </Text>
            <div>
              <Button
                size="small"
                icon={<LockClosedRegular />}
                onClick={() => setOpen(!open)}
                aria-expanded={open}
              >
                {open ? "一覧を閉じる" : `${n(sp.total)} 件の一覧を見る`}
              </Button>
            </div>
            {open && <SensitiveList items={sens} excluded={excluded} />}
          </div>
        </InfoBar>
      )}
      {sp.ptotal > 0 && (
        <InfoBar
          intent={cc.pers.place > 0 ? "warning" : "success"}
          title={countText(PERS_LABEL, cc.pers, cc.exact)}
        >
          {sp.pkept > 0
            ? "業務のフォルダへ置きます（個人のメールを含みます）。持ち主に断ってから整理するか、整理から外してください。"
            : "すべて整理から外しました。元の場所から動かしません。"}
        </InfoBar>
      )}
      <Text size={200}>
        外すものを変えるときは、上の「整理から外す」の欄で選び直し、事前確認をやり直してください。
      </Text>
    </>
  );
}

/* ------------------------------------------------------------------ 名前を変えて置くファイル（S8） */

function RenamedNote({ pf }: { pf: Preflight }) {
  const s = useCommon();
  const [open, setOpen] = useState(false);
  const total = pf.renamed_count ?? 0;
  if (!total) return null;
  const items = pf.renamed ?? [];
  return (
    <InfoBar intent="warning" title={`名前を変えて置くファイル ${n(total)} 件`}>
      <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
        <Text size={200}>
          {plain(pf.renamed_text ?? "")}
          。元のファイルの名前は変わりません。ほかの資料からのリンクで名前を指している場合は、整理先では開けないことがあります。
        </Text>
        <div>
          <Button
            size="small"
            onClick={() => setOpen(!open)}
            aria-expanded={open}
          >
            {open ? "閉じる" : "一覧を見る"}
          </Button>
        </div>
        {open && (
          <div
            style={{ maxHeight: 180, overflow: "auto" }}
            tabIndex={0}
            aria-label="名前を変えて置くファイル"
          >
            {items.map((x) => (
              <div
                key={x.seq}
                style={{ fontSize: 12 }}
                className={s.path}
                title={`${x.src}\n→ ${x.dst}`}
              >
                {x.from_name} → <b>{x.to_name}</b>
              </div>
            ))}
            {pf.renamed_truncated && (
              <Text size={200}>
                ほか {n(total - items.length)} 件（全部は対応表で見られます）
              </Text>
            )}
          </div>
        )}
      </div>
    </InfoBar>
  );
}

/* ------------------------------------------------------------------ 事前確認の結果 */

function PreflightView({
  pf,
  sensitive,
  excluded,
}: {
  pf: Preflight;
  sensitive?: SensitiveState | null;
  excluded?: Set<number>;
}) {
  const s = useCommon();
  const root = useApp((x) => x.session?.root) ?? "";
  const rel = (p: string) =>
    root && (p.startsWith(root + "/") || p.startsWith(root + "\\"))
      ? p.slice(root.length + 1)
      : p;
  const skippedTotal = Object.values(pf.skipped).reduce((a, b) => a + b, 0);
  const before = pf.status === "planned";
  return (
    <div className={s.col}>
      {pf.kind === "organize" && before && pf.scope_total != null && (
        <OutputRatio label="事前確認の結果" total={pf.scope_total} included={pf.files_planned} />
      )}
      <div className={s.grid4}>
        <div className={s.col} style={{ gap: 0 }}>
          <Text size={200} className={s.muted}>
            {{
              copy: "複製するファイル",
              move: "移すファイル",
              trash: "ごみ箱へ送るファイル",
              purge: "完全に削除するファイル",
              undo: "取り消すファイル",
            }[pf.mode] ?? `${EXEC_MODE_LABEL[pf.mode] ?? pf.mode}するファイル`}
          </Text>
          <span className={s.stat}>{n(pf.files_planned)} 件</span>
          <Text size={200}>合わせて {bytes(pf.bytes_planned)}</Text>
        </div>
        <div className={s.col} style={{ gap: 0 }}>
          <Text size={200} className={s.muted}>
            {pf.kind === "organize"
              ? "整理に入れないファイル"
              : "対象から外すファイル"}
          </Text>
          <span className={s.stat}>{n(skippedTotal)} 件</span>
          <Text size={200}>
            {skippedTotal ? "元の場所に残ります。理由は下に" : ""}
          </Text>
        </div>
        {/* ごみ箱送り・完全削除では、作るフォルダと容量は関係が無いので出さない（N19） */}
        {pf.mode !== "trash" && pf.mode !== "purge" && (
          <>
            <div className={s.col} style={{ gap: 0 }}>
              <Text size={200} className={s.muted}>
                {pf.dirs_to_remove
                  ? "作るフォルダ／消す空のフォルダ"
                  : "作るフォルダ"}
              </Text>
              <span className={s.stat}>
                {n(pf.dirs_to_create)} 個
                {pf.dirs_to_remove ? ` ／ ${n(pf.dirs_to_remove)} 個` : ""}
              </span>
            </div>
            <div className={s.col} style={{ gap: 0 }}>
              <Text size={200} className={s.muted}>
                要る容量／いまの空き
              </Text>
              <span className={s.stat} style={{ fontSize: 18 }}>
                {bytes(pf.required_bytes)} ／ {bytes(pf.free_bytes)}
              </span>
              <Text size={200}>
                {pf.same_volume === false
                  ? "整理先は別のドライブ"
                  : pf.same_volume
                    ? "同じドライブ"
                    : ""}
              </Text>
            </div>
          </>
        )}
        {(pf.mode === "trash" || pf.mode === "purge") && (
          <div className={s.col} style={{ gap: 0 }}>
            <Text size={200} className={s.muted}>
              残すもの
            </Text>
            <Text>同じ中身の組ごとに 1 件を残し、そのままにします。</Text>
          </div>
        )}
      </div>
      {pf.dest_root && (
        <Text>
          置く先：<b className={s.mono}>{pf.dest_root}</b>
        </Text>
      )}
      {(pf.excluded_count ?? 0) > 0 && (
        <InfoBar
          intent="info"
          title={`整理から外したファイル ${n(pf.excluded_count)} 件`}
        >
          あなたが「整理から外す」を選んだファイルです。整理先に置かず、元の場所から動かしません（対応表には「外す」として理由を残します）。
        </InfoBar>
      )}
      {(pf.excluded_same_content_count ?? 0) > 0 && (
        <InfoBar
          intent="info"
          title={`中身が同じため一緒に外したファイル ${n(pf.excluded_same_content_count)} 件`}
        >
          <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
            <Text>
              外したファイルと中身がまったく同じファイルも、整理先に置かず、元の場所から動かしません（同じ中身が整理先に入らないようにするためです）。
            </Text>
            <details>
              <summary style={{ cursor: "pointer" }}>
                <Text size={200}>
                  {n(pf.excluded_same_content_count)} 件の一覧を見る
                </Text>
              </summary>
              <div
                style={{ maxHeight: 160, overflow: "auto" }}
                tabIndex={0}
                role="region"
                aria-label="中身が同じため一緒に外したファイル"
              >
                {(pf.excluded_same_content ?? []).map((x) => (
                  <div
                    key={x.file_id}
                    className={s.path}
                    style={{ fontSize: 12 }}
                    title={x.src}
                  >
                    {rel(x.src)}
                  </div>
                ))}
              </div>
            </details>
          </div>
        </InfoBar>
      )}
      {pf.kind === "organize" && pf.sensitive_checked === false && (
        <InfoBar
          intent="error"
          title="見られる人が限られていそうな資料を確かめられませんでした"
        >
          事前確認の中で一覧を作れなかったため、この事前確認では実行できません。「この事前確認を破棄する」を押し、もう一度事前確認をしてください。
        </InfoBar>
      )}
      {(pf.exclude_not_in_plan?.length ?? 0) > 0 && (
        <InfoBar intent="warning">
          外すと選んだファイルのうち {n(pf.exclude_not_in_plan?.length)}{" "}
          件は、この整理案で整理先に置くファイルではありませんでした（もともと動かしません）。
        </InfoBar>
      )}
      {sensitive && (
        <SensitiveCard
          st={sensitive}
          excluded={excluded ?? new Set()}
          pf={pf}
        />
      )}
      {before && (pf.kind === "organize" || pf.kind === "quarantine") && (
        <RenamedNote pf={pf} />
      )}
      {pf.blockers.map((b) => (
        <InfoBar key={b.code} intent="error" title="実行できません">
          {b.message}
        </InfoBar>
      ))}
      {pf.warnings.map((w) => (
        <InfoBar key={w.code} intent="warning" title="注意">
          {w.message}
        </InfoBar>
      ))}
      {pf.preflight_stale && (
        <InfoBar intent="warning" title="前の版の事前確認で作った予定です">
          このままでは動かせません。もう一度事前確認をしてください。
        </InfoBar>
      )}
      {!pf.can_execute &&
        !pf.preflight_stale &&
        pf.blockers.length === 0 &&
        pf.files_planned === 0 && (
          <InfoBar intent="warning" title="実行できません">
            動かすファイルがありません（すべて外れたか、対象がありません）。
          </InfoBar>
        )}
      {skippedTotal > 0 && (
        <div className={s.col} style={{ gap: 4 }}>
          <Text weight="semibold">
            {pf.kind === "organize"
              ? "整理に入れないファイル（元の場所に残ります。対応表に理由を残します）"
              : "対象から外すファイル（対応表に理由を残します）"}
          </Text>
          <Table
            size="extra-small"
            aria-label="整理に入れないファイルの理由"
            style={{ tableLayout: "fixed", width: "100%" }}
          >
            <TableHeader>
              <TableRow>
                <TableHeaderCell style={{ width: "40%" }}>理由</TableHeaderCell>
                <TableHeaderCell style={{ width: 70 }}>件数</TableHeaderCell>
                <TableHeaderCell>例（いまの場所）</TableHeaderCell>
              </TableRow>
            </TableHeader>
            <TableBody>
              {Object.entries(pf.skipped).map(([k, v]) => (
                <TableRow key={k}>
                  <TableCell>
                    {plain(pf.skipped_text[k] ?? reasonText(k))}
                  </TableCell>
                  <TableCell>{n(v)} 件</TableCell>
                  <TableCell>
                    <div
                      style={{
                        display: "flex",
                        flexDirection: "column",
                        minWidth: 0,
                      }}
                      title={(pf.skipped_examples[k] ?? []).map(rel).join("\n")}
                    >
                      {(pf.skipped_examples[k] ?? []).slice(0, 3).map((x) => (
                        <span
                          key={x}
                          className={s.path}
                          style={{ fontSize: 12 }}
                        >
                          {rel(x)}
                        </span>
                      ))}
                      {(pf.skipped_examples[k] ?? []).length > 3 && (
                        <span style={{ fontSize: 12 }}>ほか</span>
                      )}
                    </div>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      )}
    </div>
  );
}

/* ------------------------------------------------------------------ 実行 1 件の詳細・結果 */

function undoExplain(d: ExecBrief): string {
  if (d.kind === "quarantine")
    return "隔離したファイルを、元の場所へ戻します。元の場所に別のファイルができていたら上書きせず、戻せなかったものとして残します。";
  if (d.mode === "copy")
    return "Digger が整理先に作った写しを消します。写しを作った後に誰かが書き換えたものは、消さずに残します。元のファイルはそのままです。";
  return "整理先へ移したファイルを元の場所へ戻します。元のフォルダが無ければ作り、消した空のフォルダも作り直します。元の場所に別のファイルができていたら上書きせず、戻せなかったものとして残します。";
}

/** 実行の結果を、ファイルとフォルダに分けて一文にする（S5・S6）。 */
function resultLine(d: ExecDetail): string {
  // 件数は実行の担当の数（files・dirs・extras に分けたもの）を正とする（S5）。done は後で取り消したものを含む
  const k = d.counts.by_kind ?? d.by_kind;
  const bo = d.counts.by_op;
  // files_done は、落ちた実行では実物で済んでいると分かったものも含む（L3）
  const files = d.files_done ?? k?.files.done ?? 0;
  const ic = d.interrupted_check;
  const dirs = k?.dirs.done ?? d.dirs_done ?? 0;
  const extras = k?.extras.done ?? d.extras_done ?? 0;
  const failed = k?.files.failed ?? 0;
  const skipped = k?.files.skipped ?? 0;
  const doing = k?.files.doing ?? 0;
  const midway = ic ? Math.max(0, ic.doing - ic.done) : 0;
  const left =
    (k?.files.planned ?? 0) + (ic ? Math.max(0, doing - ic.doing) : doing);
  const verb = d.mode === "zip" ? "ZIP に保存しました" :
    d.kind === "trash_dups"
      ? d.mode === "purge"
        ? "完全に削除しました"
        : "ごみ箱へ送りました"
      : d.kind === "quarantine"
        ? "隔離フォルダへ移しました"
        : d.mode === "move"
          ? "移しました"
          : "複製しました";
  const parts: string[] = [];
  if (d.kind === "undo") {
    const back = Math.min(files, (bo.move?.done ?? 0) + (bo.move?.undone ?? 0));
    const copies = files - back;
    if (copies) parts.push(`写し ${n(copies)} 件を消しました`);
    if (back) parts.push(`ファイル ${n(back)} 件を元の場所へ戻しました`);
    if (dirs) parts.push(`作ったフォルダ ${n(dirs)} 個を消しました`);
    if (extras) parts.push(`対応表のファイルなど ${n(extras)} 件を消しました`);
    if (!parts.length) parts.push("元に戻すものはありませんでした");
  } else {
    parts.push(`ファイル ${n(files)} 件を${verb}`);
    if (dirs)
      parts.push(
        d.mode === "move"
          ? `フォルダ ${n(dirs)} 個を作ったり消したりしました`
          : `フォルダ ${n(dirs)} 個を作りました`,
      );
  }
  if (skipped)
    parts.push(
      `${d.kind === "undo" ? "残したもの" : "入れなかったもの"} ${n(skipped)} 件`,
    );
  if (failed) parts.push(`できなかったもの ${n(failed)} 件`);
  if (midway) parts.push(`途中（続きで確かめます）${n(midway)} 件`);
  if (left) parts.push(`まだ行っていないもの ${n(left)} 件`);
  return (
    parts.join("・") +
    (d.counts.bytes_done && d.kind !== "undo"
      ? `（${bytes(d.counts.bytes_done)}）`
      : "")
  );
}

export function ExecutionDetailView({
  id,
  onChanged,
  onUndone,
}: {
  id: number;
  onChanged: () => void;
  onUndone?: () => void;
}) {
  const s = useCommon();
  const version = useApp((x) => x.version);
  const runningJob = useApp((x) => Boolean(x.job));
  const blocked = Boolean(useApp((x) => x.session?.execution_blocked));
  const [d, setD] = useState<ExecDetail | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [ask, setAsk] = useState<"resume" | "undo" | null>(null);
  const [undoDetail, setUndoDetail] = useState<ExecDetail | null>(null);
  // 中断した整理の続きが、新しく当たった資料の確認を求めて止まったとき（sensitive_ack_required。r27 高1）
  const [resumeAck, setResumeAck] = useState<{ added: number[]; changed: number[]; text: string } | null>(null);
  const [resumeToken, setResumeToken] = useState<string | null>(null);
  const [resumeOk, setResumeOk] = useState(false);
  const [res, setRes] = useState<string | null>(null);
  // 始める前に止まった（取り消しが途中など）ときは、結果の帯を注意の色にする
  const [resWarn, setResWarn] = useState(false);
  const [exported, setExported] = useState<{
    files: { path: string }[];
  } | null>(null);
  const [opened, setOpened] = useState<string | null>(null);
  const act = useAction();
  // 選び直した後に届いた古い応答は捨てる（読み込みごとに番号を振り、最新の番号の応答だけ使う。r28 中3）
  const seqRef = useRef(0);
  const load = useCallback(() => {
    const my = ++seqRef.current;
    const live = () => seqRef.current === my;
    call<ExecDetail>("execution_detail", { id })
      .then(async (r) => {
        if (!live()) return;
        // 取り消しの記録も読んでから一緒に出す（先に出すと、止まった取り消しがあるのに一瞬「この実行を取り消す」が出る）
        const last = r.undos[r.undos.length - 1];
        const u = last
          ? await call<ExecDetail>("execution_detail", { id: last })
          : null;
        if (!live()) return;
        setD(r);
        setUndoDetail(u);
        setErr(null);
      })
      .catch((e) => {
        if (live()) setErr(userMessage(e));
      });
  }, [id]);
  useEffect(load, [load, version]);
  // 別の実行を選んだら、前の実行の内容を出したままにしない
  useEffect(() => {
    setD(null);
    setErr(null);
    setUndoDetail(null);
    setRes(null);
    setResWarn(false);
    setResumeAck(null);
    setResumeToken(null);
    setResumeOk(false);
    setAsk(null);
  }, [id]);
  if (err) return <ErrorBar text={err} />;
  if (!d) return <Spinner size="tiny" label="読み込んでいます…" />;
  const bs = d.counts.by_status;
  const reasons = Object.entries(d.counts.reasons);
  const undoRes = d.summary.undo?.[d.summary.undo.length - 1];
  const undone = d.status === "undone";
  const filesDone = d.files_done ?? 0;
  const excludedCount = d.preflight?.excluded_count ?? 0;
  const renamedCount =
    d.kind === "organize" ? (d.preflight?.renamed_count ?? 0) : 0;
  const leftOps = (bs.planned ?? 0) + (bs.doing ?? 0);
  const canOpen =
    d.kind !== "undo" &&
    d.kind !== "trash_dups" && d.mode !== "zip" &&
    !undone &&
    Boolean(d.dest_root) &&
    (bs.done ?? 0) > 0;
  // 取り消した後は、整理先に置いていた対応表のパスは出さない（F18）
  const mappingFiles =
    undone && d.dest_root
      ? d.mapping_files.filter(
          (p) =>
            !(
              p.startsWith(d.dest_root + "/") ||
              p.startsWith(d.dest_root + "\\")
            ),
        )
      : d.mapping_files;
  // 対応表の 2 つの置き場（r28 高6）：整理先に置いた表（共有される・置いた資料の行だけ）と、完全な表（この PC の中だけ）
  const splitMaps = d.mapping_full_files !== undefined && d.mapping_dest_files !== undefined;
  const destMaps = splitMaps && !undone ? (d.mapping_dest_files ?? []) : [];
  const fullMaps = splitMaps ? (d.mapping_full_files ?? []) : [];

  // 途中で止まった取り消し（元の実行からもう一度取り消すと、その続きになる。r27 高5）
  const undoTarget = d.kind === "undo" ? d.undo_of : d.id;
  // 本体の pending_undo（r28 高5）を正とし、前の版の応答では取り消しの記録の状態で決める
  const pendingUndo =
    d.kind === "undo"
      ? ["planned", "running", "interrupted"].includes(d.status)
      : d.pending_undo != null ||
        Boolean(
          undoDetail &&
            ["planned", "running", "interrupted"].includes(undoDetail.status),
        );
  const pendingUndoId =
    d.kind === "undo" ? d.id : (d.pending_undo ?? (pendingUndo ? undoDetail?.id : null) ?? null);
  const go = async (kind: "execute" | "undo", ack?: string) => {
    setAsk(null);
    setRes(null);
    setResWarn(false);
    const target = kind === "undo" ? (undoTarget ?? d.id) : d.id;
    const r = await act.run(() =>
      runExec(kind, {
        execution_id: target,
        ...(kind === "execute" ? tokOf(d) : {}),
        ...(ack ? { ack_sensitive: ack } : {}),
      }),
    );
    if (r?.code && (STOP_CODES.has(r.code) || REDO_TEXT[r.code])) {
      // 取り消しが途中（undo_pending）：元の実行の続きは始まっていない。取り消しの続きへ案内する。
      // 前の版の事前確認の予定・状態が変わった（r29）も、何も動かさずに読み直す
      setRes(r.text);
      setResWarn(true);
      load();
      onChanged();
      return;
    }
    if (r?.code === "sensitive_ack_required") {
      // 続きの前に、今の決まりで判定し直した明細を見せ、新しい印の値で続きを始める
      const fresh = await act.run(() => call<ExecDetail>("execution_detail", { id: d.id }));
      const chk = (fresh?.options?.sensitive_check ?? {}) as {
        added_on_resume?: number[];
        changed_on_resume?: number[];
      };
      setResumeToken(null);
      setResumeOk(false);
      setResumeAck({
        added: chk.added_on_resume ?? [],
        changed: chk.changed_on_resume ?? [],
        text: r.text ?? "",
      });
      load();
      return;
    }
    if (r) {
      setResumeAck(null);
      // 取り消しで戻さなかったもの（置き換わっていた・空でないフォルダなど）があれば、「すべて戻した」とは言わない
      const after =
        kind === "undo" && !r.text
          ? await call<ExecDetail>("execution_detail", { id: undoTarget ?? d.id }).catch(() => null)
          : null;
      const ur = after?.summary.undo?.[after.summary.undo.length - 1];
      setRes(
        r.text ??
          (ur && ur.not_undone > 0
            ? `取り消しました。ただし、元に戻さずに残したものが ${n(ur.not_undone)} 件あります（理由は下の「取り消しの結果」で見られます）。`
            : null) ??
          (kind === "undo"
            ? d.kind === "quarantine"
              ? "取り消しました。隔離したファイルを元の場所へ戻しました。"
              : d.mode === "move"
                ? "取り消しました。移したファイルを元の場所へ戻しました。"
                : "取り消しました。整理先に作った写しはすべて消しました。元のファイルはそのままです。"
            : "実行が終わりました。"),
      );
      if (kind === "undo") onUndone?.();
      onChanged();
      load();
    }
  };
  const openIt = async (what: "dest" | "mapping") => {
    setOpened(null);
    const r = await act.run(() =>
      call<{ opened: boolean; path: string }>("open_result", {
        execution_id: d.id,
        what,
      }),
    );
    if (r) setOpened(r.opened ? `開きました：${r.path}` : `場所：${r.path}`);
  };

  return (
    <div className={s.col}>
      <div className={s.row}>
        <Text className={s.h3}>
          {execTitle(d)} #{d.id}
        </Text>
        <Badge
          appearance="tint"
          color={
            d.status === "done"
              ? "success"
              : d.status === "interrupted"
                ? "warning"
                : d.status === "undone"
                  ? "subtle"
                  : "informative"
          }
        >
          {EXEC_STATUS_LABEL[d.status]}
        </Badge>
        <Text size={200} className={s.muted}>
          始めた日時 {dt(d.started_at)}・終わった日時 {dt(d.finished_at)}
        </Text>
      </div>
      {d.kind === "organize" && !undone && d.scope_total != null && d.files_done != null &&
        (d.status === "done" || d.status === "interrupted") &&
        <OutputRatio label={d.status === "done" ? "出力結果" : "中断時点の出力結果"}
          total={d.scope_total} included={d.files_done} done />}
      {res && (
        <InfoBar
          intent={
            resWarn || res.includes("止めました") || res.includes("終わりませんでした") || res.includes("ただし")
              ? "warning"
              : "success"
          }
        >
          {res}
        </InfoBar>
      )}
      <Text weight="semibold" style={{ fontSize: 16 }}>
        {resultLine(d)}
      </Text>
      {d.kind === "organize" && excludedCount > 0 && (
        <Text size={200}>
          あなたが整理から外したファイル {n(excludedCount)} 件は、
          {d.status === "planned"
            ? "元の場所から動かしません"
            : "元の場所から動かしていません"}
          。
        </Text>
      )}
      {renamedCount > 0 && d.status !== "planned" && (
        <Text size={200}>
          {plain(d.preflight.renamed_text ?? "")}（{n(renamedCount)}{" "}
          件。対応表で 1 件ずつ見られます）。
        </Text>
      )}
      {undone && d.kind === "organize" && !res && (
        <Text size={200}>
          この実行は取り消し済みです。
          {d.mode === "move"
            ? "移したファイルは元の場所へ戻しました。"
            : "整理先に作った写しは消しました。元のファイルはそのままです。"}
        </Text>
      )}
      {d.dest_root && !undone && (
        <Text size={200}>
          {d.kind === "undo" ? "取り消した整理先" : "置いた先"}：
          <span className={s.mono}>{d.dest_root}</span>
        </Text>
      )}
      {d.mode === "zip" && d.status === "done" && canDownloadZip && d.execution_token &&
        <Button onClick={() => downloadZip(d.id, d.execution_token!, setErr)}>ZIP をダウンロード</Button>}
      {canOpen && (
        <div className={s.row}>
          <Button
            appearance="primary"
            size="large"
            icon={<FolderOpenRegular />}
            disabled={act.busy}
            onClick={() => void openIt("dest")}
          >
            整理先のフォルダを開く
          </Button>
          {d.mapping_files.some((p) => p.toLowerCase().endsWith(".csv")) && (
            <Button
              size="large"
              icon={<DocumentTableRegular />}
              disabled={act.busy}
              onClick={() => void openIt("mapping")}
            >
              {splitMaps && destMaps.length > 0 ? "整理先に置いた対応表を Excel で開く" : "対応表を Excel で開く"}
            </Button>
          )}
        </div>
      )}
      {opened && (
        <Text size={200} role="status">
          {opened}
        </Text>
      )}
      {typeof d.summary.dir_sync_failed === "number" &&
        d.summary.dir_sync_failed > 0 && (
          <InfoBar intent="warning">
            フォルダの変更をディスクへ書き込み終えたと確かめられなかった箇所が{" "}
            {n(d.summary.dir_sync_failed)} 件あります（USB
            メモリ・ネットワーク上のフォルダなどで起きます）。この直後に電源が切れた場合に備え、整理先と元のフォルダの中身を一度確かめてください。
          </InfoBar>
        )}
      {reasons.length > 0 && (
        <div className={s.col} style={{ gap: 2 }}>
          <Text weight="semibold" size={300}>
            {d.kind === "undo"
              ? "取り消しで残したもの・外したものの理由"
              : "置かなかったファイル・できなかったものの理由"}
          </Text>
          {reasons.map(([k, v]) => (
            <Text key={k} size={200}>
              ・{reasonText(k)}：{n(v)} 件
            </Text>
          ))}
        </div>
      )}
      {(d.kind === "undo"
        ? ["replaced_in_dest", "unverified_in_dest", "mapping_backup_changed"]
        : ["not_judged", "too_large_to_verify"]
      ).map((k) =>
        (d.counts.reasons[k] ?? 0) > 0 && d.status !== "planned" ? (
          <ReasonRows key={k} executionId={d.id} reason={k} count={d.counts.reasons[k]} />
        ) : null,
      )}
      {d.preflight_stale && d.status === "planned" && (
        <InfoBar intent="warning" title="前の版の事前確認で作った予定です">
          このままでは動かせません。破棄してから、もう一度事前確認をしてください。
        </InfoBar>
      )}
      {d.not_undoable > 0 && (
        <InfoBar intent="warning">
          ごみ箱へ送ったもの・完全に削除したもの {n(d.not_undoable)}{" "}
          件は、Digger
          からは戻せません。ごみ箱へ送ったものは、ごみ箱から元に戻してください。
        </InfoBar>
      )}
      {pendingUndo && d.kind !== "undo" && (
        <InfoBar intent="warning" title={`この実行の取り消し${pendingUndoId ? `（#${pendingUndoId}）` : ""}が途中で止まっています`}>
          取り消しを始めた実行は、続きを行えません。「取り消しの続きをする」で、止まったところから元に戻してください（済んだものはもう一度行いません）。取り消しの予定は破棄できません。
        </InfoBar>
      )}
      <div className={s.row}>
        {d.can_resume && !pendingUndo && d.status !== "planned" && d.kind !== "undo" && (
          <Button
            appearance="primary"
            icon={<PlayRegular />}
            disabled={runningJob || act.busy || blocked}
            onClick={() => setAsk("resume")}
          >
            続きを実行
          </Button>
        )}
        {(d.can_undo || pendingUndo) && (
          <Button
            appearance={pendingUndo ? "primary" : undefined}
            icon={<ArrowUndoRegular />}
            disabled={runningJob || act.busy || blocked}
            onClick={() => setAsk("undo")}
          >
            {pendingUndo ? "取り消しの続きをする" : "この実行を取り消す"}
          </Button>
        )}
        <Button
          icon={<DocumentTableRegular />}
          disabled={act.busy}
          onClick={async () => {
            const r = await act.run(() =>
              call<{ files: { path: string }[] }>("mapping_export", {
                execution_id: d.id,
              }),
            );
            if (r) setExported(r);
          }}
        >
          対応表をもう一度書き出す
        </Button>
      </div>
      {exported && (
        <Text size={200} role="status">
          書き出しました：{exported.files.map((f) => f.path).join("、")}
        </Text>
      )}
      <ErrorBar text={act.error} title="できませんでした" />
      {splitMaps && (destMaps.length > 0 || fullMaps.length > 0) && (
        <div className={s.col} style={{ gap: 6 }} role="region" aria-label="対応表の置き場所">
          {destMaps.length > 0 && (
            <div className={s.col} style={{ gap: 2 }}>
              <Text weight="semibold" size={300}>
                整理先に置いた対応表（整理先を見られる人と共有されます）
              </Text>
              <Text size={200}>
                置いた資料の行だけです。あなたが外した資料・置かなかった資料、その理由、中身の指紋は入れていません。
              </Text>
              {destMaps.map((p) => (
                <Text key={p} size={200} className={s.mono} style={{ overflowWrap: "anywhere" }}>
                  {p}
                </Text>
              ))}
            </div>
          )}
          {fullMaps.length > 0 && (
            <div className={s.col} style={{ gap: 2 }}>
              <Text weight="semibold" size={300}>
                完全な対応表（この PC の中だけ）
              </Text>
              <Text size={200}>
                外した資料・置かなかった資料とその理由、中身の指紋も入っています。整理先には置いていません。人に渡すときは中身を確かめてください。
              </Text>
              {d.mapping_full_dir && (
                <Text size={200}>
                  置き場所：<span className={s.mono} style={{ overflowWrap: "anywhere" }}>{d.mapping_full_dir}</span>
                </Text>
              )}
              {fullMaps.map((p) => (
                <Text key={p} size={200} className={s.mono} style={{ overflowWrap: "anywhere" }}>
                  {p}
                </Text>
              ))}
            </div>
          )}
        </div>
      )}
      {!splitMaps && mappingFiles.length > 0 && (
        <details>
          <summary style={{ cursor: "pointer" }}>
            <Text size={200}>
              詳しく：記録のファイルの場所（{n(mappingFiles.length)} 個）
            </Text>
          </summary>
          <div className={s.col} style={{ gap: 2, marginTop: 4 }}>
            <Text size={200} className={s.muted}>
              .csv は Excel で開ける対応表、.json
              はほかのシステムへ渡す形式です。同じものを Digger
              の保存場所にも控えています。
            </Text>
            {mappingFiles.map((p) => (
              <Text key={p} size={200} className={s.mono}>
                {p}
              </Text>
            ))}
          </div>
        </details>
      )}
      {undoDetail && (
        <div
          className={s.card}
          style={{ background: tokens.colorNeutralBackground2 }}
        >
          <Text weight="semibold">
            取り消しの結果（#{undoDetail.id}・
            {EXEC_STATUS_LABEL[undoDetail.status]}）
          </Text>
          <Text>{resultLine(undoDetail)}</Text>
          {undoRes && undoRes.not_undone > 0 && (
            <Text>
              戻せなかったもの {n(undoRes.not_undone)} 件（理由は下の表）
            </Text>
          )}
          {(["replaced_in_dest", "unverified_in_dest", "mapping_backup_changed"] as const).map((k) =>
            (undoDetail.counts.reasons[k] ?? 0) > 0 ? (
              <ReasonRows key={k} executionId={undoDetail.id} reason={k} count={undoDetail.counts.reasons[k]} />
            ) : null,
          )}
          {(undoDetail.counts.by_status.skipped ?? 0) +
            (undoDetail.counts.by_status.failed ?? 0) >
          0 ? (
            <>
              <Text size={200}>取り消しで残したもの（理由つき）：</Text>
              <MappingTable
                executionId={undoDetail.id}
                initialStatus="skipped"
                height={200}
                destRoot={undoDetail.dest_root ?? d.dest_root}
              />
            </>
          ) : (
            <Text size={200}>取り消せなかったファイルはありません。</Text>
          )}
          <Text size={200}>
            整理先に置いた対応表のファイルも、変わっていなければ消しました。対応表の記録は、この調査の記録と
            Digger
            の保存場所の「exports」に残っています（出力の画面から書き出せます）。
          </Text>
        </div>
      )}
      <details open={!undone && d.kind !== "undo"}>
        <summary style={{ cursor: "pointer" }}>
          <Text weight="semibold">
            対応表（1 件ずつ、どこからどこへ動かしたか）
          </Text>
        </summary>
        <div style={{ marginTop: 6 }}>
          <MappingTable executionId={d.id} destRoot={d.dest_root} />
        </div>
      </details>
      <ConfirmDialog
        open={ask === "resume"}
        title="止まった実行の続きを行いますか"
        confirmLabel="残りを続ける"
        busy={act.busy}
        onCancel={() => setAsk(null)}
        onConfirm={() => void go("execute")}
      >
        <Text>
          #{d.id}（{execTitle(d)}）の残り {n(leftOps)} 件を、{d.dest_root ?? ""}{" "}
          で行います。途中だったものは、整理先の様子を調べ直してから続けます（同じファイルを
          2 つ作ることはありません）。
        </Text>
        {d.mode === "move" && (
          <Text weight="semibold">
            移動なので、元の場所からファイルが無くなります。
          </Text>
        )}
      </ConfirmDialog>
      <ConfirmDialog
        open={ask === "undo"}
        title={pendingUndo ? "途中で止まった取り消しの続きをしますか" : "この実行を取り消しますか"}
        confirmLabel={
          pendingUndo
            ? `#${undoTarget ?? d.id} の取り消しの続きをする`
            : `#${d.id} を取り消す（ファイル ${n(filesDone)} 件）`
        }
        busy={act.busy}
        onCancel={() => setAsk(null)}
        onConfirm={() => void go("undo")}
      >
        {pendingUndo && (
          <Text weight="semibold">
            前に始めた取り消しが途中で止まっています。新しい取り消しは作らず、止まったところから続けます（済んだものはもう一度行いません）。
          </Text>
        )}
        <Text>
          {undoExplain(
            d.kind === "undo"
              ? ({
                  ...d,
                  kind: (d.options?.of_kind as ExecBrief["kind"]) ?? "organize",
                  mode: (d.options?.of_mode as ExecBrief["mode"]) ?? d.mode,
                } as ExecBrief)
              : d,
          )}
        </Text>
        <Text>
          {pendingUndo ? "残りのファイル" : `ファイル ${n(filesDone)} 件`}のほか、Digger
          が作ったフォルダ（空になれば消します）と、整理先に置いた対応表も消します（対応表は
          Digger の保存場所に残ります）。取り消しの結果も対応表として残します。
        </Text>
        {d.not_undoable > 0 && (
          <Text weight="semibold">
            ごみ箱へ送ったもの・完全に削除したものは戻せません。
          </Text>
        )}
      </ConfirmDialog>
      <ConfirmDialog
        open={Boolean(resumeAck)}
        title="続きの前に、見られる人が限られていそうな資料を確かめてください"
        confirmLabel="確かめて残りを続ける"
        danger={d.mode === "move"}
        busy={act.busy}
        disabled={!resumeToken || !resumeOk}
        onCancel={() => setResumeAck(null)}
        onConfirm={() => void go("execute", resumeToken ?? undefined)}
      >
        <Text>{resumeAck?.text}</Text>
        {(resumeAck?.added.length ?? 0) > 0 && (
          <Text weight="semibold" className={s.danger}>
            {ADDED_LABEL}：{n(resumeAck?.added.length)} 件（前の確認では対象でなかったものです。下の明細では「続きで新しく当たったもの」の印と、まとまりごとの件数で見分けられます）
          </Text>
        )}
        {(resumeAck?.changed.length ?? 0) > 0 && (
          <Text weight="semibold" className={s.danger}>
            前の確認の後で、確認の理由が変わった資料：{n(resumeAck?.changed.length)} 件（読み取り・分析をやり直して理由が足されたものなどです。前の判断は使えないので、もう一度確かめてください。下の明細では「理由が変わったもの」の印で見分けられます）
          </Text>
        )}
        <Text size={200}>
          今の決まりで、これから置く残りを確かめ直しました。理由ごとのまとまりの件数を確かめてください。明細はまとまりを開くと最後までたどれます。
        </Text>
        <div style={{ maxHeight: 260, overflow: "auto" }} tabIndex={0}>
          {resumeAck && (
            <AckDetail
              executionId={d.id}
              execToken={d.execution_token}
              short={(p) => p}
              onReady={setResumeToken}
              added={resumeAck.added}
              changed={resumeAck.changed}
            />
          )}
        </div>
        <Checkbox
          checked={resumeOk && Boolean(resumeToken)}
          disabled={!resumeToken}
          onChange={(_, v) => setResumeOk(Boolean(v.checked))}
          label={
            resumeToken
              ? "理由ごとの件数を確かめ、残りを整理先に置いてよいと判断しました"
              : "明細を全件読み終えると、ここで判断を記せます"
          }
        />
      </ConfirmDialog>
    </div>
  );
}

/**
 * 理由ごとに、動かさなかった・戻さなかったものの件数・一覧・次にできることを出す（r27 高4・r28 高2〜4）。
 * 説明は本体が行ごとに返す文（reason_text）を使い、無いときだけ画面の文を使う。
 */
const REASON_NOTES: Record<string, { title: string; next: string; undo?: boolean; table?: boolean; list: string }> = {
  mapping_backup_changed: {
    title: "整理先の対応表を消さずに残したもの",
    next: "手元の表を元に戻してから、もう一度「この実行を取り消す」を押すと片付けます（手元の表の場所は上の「対応表の置き場所」にあります）。この実行は、まだ取り消し済みにしていません。",
    table: true,
    list: "消さずに残した整理先の対応表",
  },
  replaced_in_dest: {
    title: "整理先で別のファイルに置き換わっていたため、元の場所へ戻さなかったもの",
    next: "整理先の次のファイルを開いて中身を確かめ、元の資料であれば、自分で元の場所へ戻してください（元の場所は右に出しています）。",
    undo: true,
    list: "整理先で置き換わっていたため戻さなかったファイル",
  },
  unverified_in_dest: {
    title: "移したときの資料だと確かめられないため、元の場所へ戻さなかったもの",
    next: "整理先の次のファイルを開いて中身を確かめ、元の資料であれば、自分で元の場所へ戻してください（元の場所は右に出しています）。",
    undo: true,
    list: "確かめられないため戻さなかったファイル",
  },
  not_judged: {
    title: "今の読み取りの記録で確かめられないため、動かさなかったもの",
    next: "「調査」でもう一度読み取ってから、整理案を作り直して整理してください。これらは元の場所に残っています。",
    list: "確かめられないため動かさなかったファイル",
  },
  too_large_to_verify: {
    title: "大きすぎて中身を確かめられないため、動かさなかったもの（4 GiB 超）",
    next: "これらは元の場所に残っています。必要なら、中身を確かめながら自分で整理先へ複製・移動してください。",
    list: "大きすぎて動かさなかったファイル",
  },
};

function ReasonRows({ executionId, reason, count }: { executionId: number; reason: string; count: number }) {
  const s = useCommon();
  const note = REASON_NOTES[reason];
  const [rows, setRows] = useState<MappingRow[] | null>(null);
  useEffect(() => {
    let live = true;
    (async () => {
      // 動かさなかったもの（skipped）を最後まで読み、この理由の行だけ残す
      const got: MappingRow[] = [];
      for (let off = 0; off < 200000; ) {
        const r = await call<MappingPage>("mapping_preview", {
          execution_id: executionId,
          status: "skipped",
          offset: off,
          limit: 1000,
        });
        got.push(...r.items.filter((x) => x.reason === reason));
        if (r.items.length < 1000) break;
        off += r.items.length;
      }
      if (live) setRows(got);
    })().catch(() => {
      if (live) setRows([]);
    });
    return () => {
      live = false;
    };
  }, [executionId, reason]);
  if (!note) return null;
  const why = rows?.find((x) => x.reason_text)?.reason_text || reasonText(reason);
  return (
    <InfoBar intent="warning" title={`${note.title} ${n(count)} 件`}>
      <span style={{ display: "block" }}>{plain(why)}</span>
      <span style={{ display: "block" }}>次にできること：{note.next}</span>
      {rows === null ? (
        <Spinner size="tiny" label="一覧を読んでいます…" labelPosition="after" />
      ) : (
        <span
          role="list"
          aria-label={note.list}
          style={{ display: "flex", flexDirection: "column", gap: 2, marginTop: 4 }}
        >
          {rows.slice(0, 50).map((r) => (
            <span
              role="listitem"
              key={r.op_id}
              className={s.mono}
              style={{ fontSize: 12, whiteSpace: "normal", overflowWrap: "anywhere" }}
            >
              {note.table ? r.src : note.undo ? `${r.src} → 元の場所 ${r.dst}` : r.src}
            </span>
          ))}
          {rows.length > 50 && <span>ほか {n(rows.length - 50)} 件（下の表で全部見られます）</span>}
        </span>
      )}
    </InfoBar>
  );
}

/** 操作の理由（execute/mapping.py の REASON_TEXT と同じ。実行した後の言い方。実行の前は API の skipped_text・reason_text を使う）。 */
const REASON_TEXT: Record<string, string> = {
  noise_system: "プログラムや設定のファイルのため整理に入れず、元の場所に残しました",
  noise_temp: "一時ファイル・自動生成のファイルのため、元の場所に残しました",
  link: "ショートカットやリンクのため扱いません",
  cloud_placeholder:
    "クラウドにだけあるファイルのため扱いません（開くとダウンロードが起きます）",
  dup_not_copied:
    "整理先に置く 1 件と中身がまったく同じ写しのため、複製しませんでした",
  no_folder: "整理案にフォルダがありません",
  source_missing: "読み取りの後に元のファイルが無くなりました",
  changed_since_scan:
    "読み取りの後にファイルが変わりました（大きさ・更新日時・中身のどれかが違うか、別のファイルに置き換わっています）",
  changed_during_copy: "複製しているあいだに元のファイルが変わりました",
  not_a_file: "ファイルではありません",
  dest_exists: "整理先に同じ名前のものが既にあります（上書きしません）",
  dest_duplicate: "整理先の同じ場所に別のファイルが割り当てられています",
  dest_conflict:
    "整理先に、Digger が作ったものではないファイルがあります（手を付けません）",
  dest_dir_missing: "整理先のフォルダが無くなっていました",
  name_too_long: "名前が長すぎます（255 文字超）",
  existed: "既にあったフォルダです（取り消しでも消しません）",
  not_a_dir: "フォルダではありません",
  missing: "既にありません",
  not_empty: "フォルダが空でないため残しました",
  verify_size: "複製した大きさが元と合わないため、複製を消しました",
  verify_hash: "複製した中身が元と一致しないため、複製を消しました",
  lost: "元にも整理先にも見つかりません（実行中に別の操作があった可能性があります）",
  outside_roots: "対象フォルダと整理先の外を指しているため扱いません",
  access_denied: "アクセスが拒否されました",
  sharing_violation: "ほかのアプリが使用中です",
  timeout: "時間内に終わりませんでした",
  changed_after_copy: "複製の後に変更されているため消さずに残しました",
  source_occupied:
    "元の場所に別のファイルができているため戻せませんでした（上書きしません）",
  rep_missing: "残す 1 件のファイルが見つからないため、消しませんでした",
  rep_mismatch:
    "残す 1 件と中身が同じだと確かめられなかったため、消しませんでした",
  hash_mismatch: "読み取りの後に中身が変わったため、消しませんでした",
  trash_failed: "ごみ箱へ送れませんでした",
  not_run: "実行の途中で取り消したため、行っていません",
  not_undoable:
    "ごみ箱へ送ったもの・完全に削除したものは Digger からは戻せません",
  unproven_copy:
    "中断した操作で、整理先のファイルが元と同じ中身だと確かめられないため、元と整理先の両方を残しました（どちらが正しいか確かめてください）",
  interrupted_kept_source:
    "移動の途中で止まったため元を残しました（取り消しで整理先の複製を消します）",
  original_missing:
    "元のファイルが無くなっているため、複製を消さずに残しました（これが唯一の写しです）",
  original_changed: "元のファイルと中身が違うため、複製を消さずに残しました",
  source_unreadable: "元のファイルを読めなかったため動かしていません",
  dev_files:
    "プログラム・開発用のファイルのため、フォルダの構成ごと元の場所に残しました",
  older_version: "「最新だけ残す」で旧版を出力から外し、元の場所に残しました",
  personal_kept: "個人のフォルダの資料のため、設定により元の場所に残しました",
  unknown_op: "知らない操作です",
  no_safe_rename:
    "この場所では、同じ名前のものを上書きしない名前の付け方ができないため、動かしませんでした",
  kept_both:
    "元を消す直前に確かめられなかったため、元と整理先の両方を残しました（どちらが正しいか確かめてください）",
  link_in_path:
    "途中のフォルダがショートカットやリンクになっているため扱いません",
  base_changed:
    "対象フォルダか整理先が、実行の初めと別のフォルダに変わっているため扱いません",
  same_file:
    "残す 1 件と消す写しが同じファイルを指しているため、消しませんでした",
  replaced_dir: "Digger が作ったフォルダではなくなっているため残しました",
  removed_rep_unverified:
    "写しは既にありませんが、残す 1 件の中身を確かめられませんでした（残す 1 件を開いて確かめてください）",
  trash_unavailable: "この場所ではごみ箱が使えないため送りませんでした",
  excluded_by_user:
    "あなたが整理から外したため、元の場所から動かしませんでした",
    published_content_changed: "置いた後に整理先のファイルの中身が変わりました",
    published_content_unverified: "置いた記録はありますが、現在の中身は確認できません",
  temp_cleanup_pending:
    "中断時の一時ファイルを片付けられなかったため、元の資料を動かしていません。「取り消す」で後始末を試せます。",
  dest_not_synced:
    "整理先のフォルダを媒体へ書き出せたと確かめられなかったため、元を消さずに残しました（元と整理先の写しが両方あります）。取り消すと整理先の写しを片付けます",
  mapping_backup_changed:
    "手元に残した完全な対応表が書き換わっていて、整理先の対応表と同じ記録だと確かめられないため、整理先の対応表を消さずに残しました",
  replaced_in_dest:
    "整理先の同じ場所のファイルが、移したときとは別のものに置き換わっていたため、元の場所へ戻しませんでした",
  excluded_same_content:
    "整理から外したファイルと中身がまったく同じため、一緒に外して元の場所から動かしませんでした",
  not_judged:
    "続きを行うときに、今の読み取りの記録でこのファイルを確かめられなかったため、動かしませんでした（読み取り直してから整理し直してください）",
  too_large_to_verify:
    "大きすぎて事前確認のときに中身の指紋を取れず、実行の直前に中身を確かめられないため、動かしませんでした",
  unverified_in_dest:
    "整理先の同じ場所にあるのが移動したときの資料だと確かめられない（ファイルの識別も中身の指紋も合わない）ため、元の場所へ戻さずに残しました",
  dup_rep_not_placed:
    "中身がまったく同じ写しのため複製しない予定でしたが、同じ中身の 1 件も整理先に置かなかったため、この中身は整理先にありません（元の場所に残っています）",
};
function reasonText(k: string): string {
  return REASON_TEXT[k] ?? "そのほかの理由（対応表を見てください）";
}

/* ------------------------------------------------------------------ 整理から外すファイルを選ぶ（S7・H1・H2・M1） */

type PickTab = "sensitive" | "personal" | "search" | "chosen";

function ExcludePanel({
  planId,
  st,
  excluded,
  setExcluded,
  extra,
  setExtra,
  tab,
  setTab,
  copyNote,
  mode,
  dup,
  rootPlace,
}: {
  planId: number;
  /** 調査の対象が個人の置き場のときの見出し（plan_brief の root_personal_place） */
  rootPlace?: string | null;
  copyNote: string;
  /** 今の実行の設定（写しの予告を、その設定で一緒に外れるものにする。r27 中5） */
  mode?: "copy" | "move";
  dup?: string;
  st: SensitiveState;
  excluded: Set<number>;
  /** 応答が届いた時点の最新の集合に差分を当てるため、関数の形で更新する（r28 中3） */
  setExcluded: Dispatch<SetStateAction<Set<number>>>;
  extra: Map<number, SensitiveItem>;
  setExtra: (x: Map<number, SensitiveItem>) => void;
  tab: PickTab;
  setTab: (t: PickTab) => void;
}) {
  const s = useCommon();
  const [q, setQ] = useState("");
  const [found, setFound] = useState<Paged<SensitiveItem> | null>(null);
  const act = useAction();
  const items = st.page?.items ?? [];
  const sens = items.filter((x) => !isPersonal(x));
  // 持ち主ごとの組は、個人の置き場の資料（personal。見られる人が限られていそうな個人の資料も入る）から 1 回でまとめる。
  // 鍵は owner_key（表示名と別）、見出しは owner_label。件数とボタンの対象は同じ組から出す（中7・低6）
  const owners = groupByOwner(items);
  const ownerMap = new Map(owners.map((g) => [g.key, g]));
  const ownerRank = new Map(owners.map((g, i) => [g.key, i]));
  // 個人のフォルダの一覧（kind=personal）は持ち主の順に並べる（N10）
  const pers = items
    .filter(isPersonal)
    .sort(
      (a, b) =>
        Number(Boolean(a.same_as_personal)) - Number(Boolean(b.same_as_personal)) ||
        (ownerRank.get(ownerKey(a)) ?? 1e9) - (ownerRank.get(ownerKey(b)) ?? 1e9) ||
        (a.same ?? "").localeCompare(b.same ?? "") ||
        a.rel_path.localeCompare(b.rel_path),
    );
  // 持ち主のボタンは、読み込んだ一覧ではなく sensitive_owners（全件から数えた件数と state）から作る（r27 中6）。
  // 応答は、そのときの整理案と除外の集合に結び付け、今の集合と違う（古い）応答は当てない
  const exKey = exclusionKey(planId, excluded);
  const [ownersRes, setOwnersRes] = useState<{ key: string; data: SensitiveOwners } | null>(null);
  const [ownersErr, setOwnersErr] = useState<string | null>(null);
  const [ownersTick, setOwnersTick] = useState(0);
  useEffect(() => {
    let live = true;
    const key = exKey;
    setOwnersErr(null);
    call<SensitiveOwners>("sensitive_owners", {
      plan_id: planId,
      exclude_file_ids: [...excluded],
    })
      .then((r) => {
        if (live) setOwnersRes({ key, data: r });
      })
      .catch((e) => {
        if (live) setOwnersErr(userMessage(e));
      });
    return () => {
      live = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [exKey, ownersTick]);
  const ownersNow = ownersRes?.key === exKey ? ownersRes.data : null;
  const ownerList = ownersNow ? sortOwners(ownersNow.owners) : [];
  const [ownerNote, setOwnerNote] = useState<string | null>(null);
  const ownerAct = useAction();
  // 応答が届いたときに整理案が変わっていたら当てない（r28 中3）
  const planRef = useRef(planId);
  planRef.current = planId;
  // ID ごとの最後の操作の順（r29 中4）：先に出した要求の遅い応答で、後から選んだ同じ ID を上書きしない
  const orderRef = useRef(newExclusionOrder());
  const toggleOwner = async (o: OwnerSummary, on: boolean) => {
    setOwnerNote(null);
    const reqPlan = planId;
    const my = nextSeq(orderRef.current);
    const r = await ownerAct.run(() =>
      call<SensitiveIds>("sensitive_file_ids", {
        plan_id: planId,
        owner_key: o.owner_key,
        personal: true,
        ...(mode ? { mode, options: { dup_policy: dup ?? "collect" } } : {}),
      }),
    );
    if (!r || planRef.current !== reqPlan) return;
    const okIds = claimIds(orderRef.current, my, r.ids);
    setExcluded((prev) => (on ? applyDiff(prev, okIds) : applyDiff(prev, [], okIds)));
    const same =
      r.same_content_basis === "execution"
        ? r.same_content_ids.length
          ? `今の設定（${mode === "move" ? "移動" : "複製"}・${dup === "keep_all" ? "写しもそれぞれ置く" : "写しは 1 件だけ置く"}）では、中身が同じため事前確認で一緒に外れるファイルが ${n(r.same_content_ids.length)} 件あります。`
          : ""
        : (r.same_content_candidate_count ?? r.same_content_ids.length)
          ? `同じ中身の候補が ${n(r.same_content_candidate_count ?? r.same_content_ids.length)} 件あります（一緒に外れるかは、事前確認の設定で決まります）。`
          : "";
    setOwnerNote(
      on
        ? `「${o.owner_label}」の分 ${n(r.ids.length)} 件を外すと選びました。${same}`
        : `「${o.owner_label}」の分 ${n(r.ids.length)} 件を外すのをやめました。`,
    );
  };
  const known = new Map(items.map((x) => [x.file_id, x]));
  const chosen = [...excluded]
    .map((id) => known.get(id) ?? extra.get(id))
    .filter((x): x is SensitiveItem => Boolean(x));
  // 同じ中身の組は一緒に外す・一緒に戻す（H1）。戻すときは、一覧に読み込んでいない同じ中身の番号
  // （excluded_together。外すと一緒に外れるもの）も外す集合から除く。残すと事前確認で中身が同じため一緒に外れ、戻らない
  // 組を戻すと、別の持ち主の分として明示で外したものも戻るとき、確かめてから戻す（r28 中4）
  const excludedRef = useRef(excluded);
  excludedRef.current = excluded;
  const [returnAsk, setReturnAsk] = useState<{
    x: SensitiveItem;
    ids: number[];
    plan: number | null;
    seq: number;
    members: NonNullable<SensitiveIds["members"]>;
    others: { label: string; count: number }[];
  } | null>(null);
  // 組の中で、別の持ち主の分として今外しているもの（持ち主ごとの件数）
  const othersOf = (x: SensitiveItem, members: NonNullable<SensitiveIds["members"]>) => {
    const mine = x.owner_key ?? null;
    const byOwner = new Map<string, number>();
    for (const m of members) {
      if ((m.owner_key ?? null) === mine || m.file_id === x.file_id) continue;
      if (!excludedRef.current.has(m.file_id)) continue;
      const label = m.owner_key ? `「${m.owner_label ?? "持ち主不明"}」さん` : "持ち主の無い資料（業務の側）";
      byOwner.set(label, (byOwner.get(label) ?? 0) + 1);
    }
    return [...byOwner.entries()].map(([label, count]) => ({ label, count }));
  };
  const toggle = async (x: SensitiveItem, on: boolean) => {
    const my = nextSeq(orderRef.current);
    const ids = x.same
      ? items.filter((y) => y.same === x.same).map((y) => y.file_id)
      : [x.file_id];
    if (!on && (x.same || (x.excluded_together_count ?? 0) > 0)) {
      // 戻すときは、同じ中身の組の番号を本体から全部取る（same_as_file_id。51 件以上の組でも、一覧に無い分を残さない）
      const reqPlan = planId;
      const r = await ownerAct.run(() =>
        call<SensitiveIds>("sensitive_file_ids", { plan_id: planId, same_as_file_id: x.file_id }),
      );
      if (!r || planRef.current !== reqPlan) return;
      ids.push(...r.ids);
      // 組の中に、別の持ち主の分として外したもの（今の除外の集合にあるもの）があれば、戻す前に見せる
      const others = othersOf(x, r.members ?? []);
      if (others.length) {
        setReturnAsk({ x, ids, plan: reqPlan, seq: my, members: r.members ?? [], others });
        return;
      }
    }
    applyToggle(x, on, ids, my);
  };
  const applyToggle = (x: SensitiveItem, on: boolean, allIds: number[], my: number) => {
    const ids = claimIds(orderRef.current, my, allIds);
    if (!known.has(x.file_id)) {
      const ex = new Map(extra);
      if (on) ex.set(x.file_id, x);
      else ex.delete(x.file_id);
      setExtra(ex);
    }
    setExcluded((prev) => (on ? applyDiff(prev, ids) : applyDiff(prev, [], ids)));
  };
  const setAll = (list: SensitiveItem[], on: boolean) => {
    const ids = claimIds(orderRef.current, nextSeq(orderRef.current), list.map((x) => x.file_id));
    setExcluded((prev) => (on ? applyDiff(prev, ids) : applyDiff(prev, [], ids)));
  };
  // 探した結果は、出したときの整理案と、最後に出した検索のものだけ出す（r29 中4）
  const searchSeq = useRef(0);
  const search = async () => {
    const my = ++searchSeq.current;
    const reqPlan = planId;
    const r = await act.run(() =>
      call<Paged<SensitiveItem>>("plan_place_search", {
        plan_id: planId,
        q,
        limit: 200,
      }),
    );
    if (r && searchSeq.current === my && planRef.current === reqPlan) setFound(r);
  };
  const sp = sensitiveSplit(st.page, excluded);
  return (
    <section
      className={s.card}
      aria-label="整理から外すファイルを選ぶ"
      style={{ background: tokens.colorNeutralBackground2 }}
    >
      <h3 className={s.h3}>整理から外すファイルを選ぶ</h3>
      <Text size={200}>
        外したファイルは整理先に置かず、元の場所から動かしません（中身がまったく同じ写しも一緒に外れます）。選び直したら、事前確認をやり直します。
      </Text>
      {st.loading && (
        <Spinner
          size="tiny"
          label="見られる人が限られていそうな資料を調べています…"
          labelPosition="after"
        />
      )}
      {st.error && (
        <InfoBar intent="error" title="資料の一覧を読み込めませんでした">
          {st.error}。読み込めるまで実行できません。{" "}
          <Button size="small" onClick={st.reload}>
            もう一度読み込む
          </Button>
        </InfoBar>
      )}
      {st.page?.truncated && (
        <InfoBar intent="warning" title="一覧は読み終えていません">
          一覧は先頭の {n(items.length)} 件までを読み込みました（全部で{" "}
          {n(st.page.total)} 件）。残りは一覧に出ていません。「〈持ち主〉の分をすべて外す」は、読み込んでいない分も含めてその持ち主の分をすべて外します。
        </InfoBar>
      )}
      <TabList
        size="small"
        selectedValue={tab}
        onTabSelect={(_, d) => setTab(d.value as PickTab)}
        aria-label="外すファイルの選び方"
      >
        <Tab value="sensitive">
          見られる人が限られていそうな資料（{n(sens.length)}）
        </Tab>
        <Tab value="personal">
          個人のフォルダにあった資料（{n(pers.length)}）
        </Tab>
        <Tab value="search">ほかのファイルを探して外す</Tab>
        <Tab value="chosen">外すと選んだもの（{n(excluded.size)}）</Tab>
      </TabList>
      {tab === "sensitive" && (
        <div className={s.col} style={{ gap: 6 }}>
          {st.page && (
            <Text size={200} className={s.muted}>
              見分け方：{st.page.basis}。{st.page.limits ?? ""}
            </Text>
          )}
          <div className={s.row}>
            <Button
              size="small"
              disabled={!sens.length}
              onClick={() => setAll(sens, true)}
            >
              {n(sens.length)} 件すべて外す
            </Button>
            <Button
              size="small"
              disabled={!sp.out}
              onClick={() => setAll(sens, false)}
            >
              この一覧の分を外すのをやめる
            </Button>
          </div>
          {sens.length ? (
            <SensitiveList
              items={sens}
              excluded={excluded}
              onToggle={toggle}
              height={320}
              copyNote={copyNote}
            />
          ) : (
            !st.loading && (
              <Text size={200}>
                名前・フォルダ名からは見つかりませんでした。心配な資料は「ほかのファイルを探して外す」で外せます。
              </Text>
            )
          )}
        </div>
      )}
      {tab === "personal" && (
        <div className={s.col} style={{ gap: 6 }}>
          <Text size={200} className={s.muted}>
            個人のフォルダ（デスクトップ・ドキュメント・ダウンロード・個人のメールなど）にあった資料のうち、業務のフォルダへ置くものです。持ち主に断ってから整理するか、外してください。
          </Text>
          {(st.page?.counts?.same_as_personal ?? 0) > 0 && (
            <Text size={200}>
              うち {n(st.page?.counts?.same_as_personal)}{" "}
              件は、業務のフォルダにあるファイルで、個人のフォルダの資料と中身がまったく同じものです（一覧の最後に「個人のフォルダの資料と同じ中身」としてまとめています。持ち主ごとの組には入りません）。
            </Text>
          )}
          {st.page?.root_personal && (
            <Text size={200} weight="semibold">
              {rootPersonalText(rootPlace)}
            </Text>
          )}
          <div className={s.row}>
            <Button
              size="small"
              disabled={!pers.length}
              onClick={() => setAll(pers, true)}
            >
              {n(pers.length)} 件すべて外す
            </Button>
            <Button
              size="small"
              disabled={
                !pers.some((x) => x.reasons.some((r) => r.includes("メール")))
              }
              onClick={() =>
                setAll(
                  pers.filter((x) =>
                    x.reasons.some((r) => r.includes("メール")),
                  ),
                  true,
                )
              }
            >
              個人のメールだけ外す
            </Button>
            <Button
              size="small"
              disabled={!sp.pout}
              onClick={() => setAll(pers, false)}
            >
              この一覧の分を外すのをやめる
            </Button>
            {pers.some((x) => x.same_in_work) && (
              <Button
                size="small"
                onClick={() =>
                  setAll(
                    pers.filter((x) => x.same_in_work),
                    true,
                  )
                }
              >
                業務のフォルダに同じ中身があるものを外す（
                {n(pers.filter((x) => x.same_in_work).length)}）
              </Button>
            )}
          </div>
          {ownerList.length > 0 && (
            <div className={s.row} role="group" aria-label="持ち主ごとに外す">
              <Text size={200}>持ち主ごとに：</Text>
              {ownerList.map((o) =>
                ownerActions(o).map((a) => (
                  <Button
                    key={`${o.owner_key}|${a.on}`}
                    size="small"
                    appearance={a.primary ? "primary" : "secondary"}
                    aria-pressed={o.state === "some" ? undefined : o.state === "all"}
                    disabled={ownerAct.busy || !ownersNow}
                    onClick={() => void toggleOwner(o, a.on)}
                  >
                    {a.label}
                  </Button>
                )),
              )}
            </div>
          )}
          {ownerList.some((o) => ownerStuckNote(o)) && (
            <div className={s.col} style={{ gap: 2 }} role="group" aria-label="外すのをやめても戻らないもの">
              {ownerList.map((o) => {
                const t = ownerStuckNote(o);
                return t ? (
                  <Text key={o.owner_key} size={200} style={{ color: tokens.colorPaletteDarkOrangeForeground1 }}>
                    {t}
                  </Text>
                ) : null;
              })}
            </div>
          )}
          {!ownersNow && !ownersErr && (
            <Spinner size="tiny" label="持ち主ごとの件数を数えています…" labelPosition="after" />
          )}
          {ownersErr && (
            <InfoBar intent="error" title="持ち主ごとの件数を読み込めませんでした">
              {ownersErr}{" "}
              <Button size="small" onClick={() => setOwnersTick((x) => x + 1)}>
                もう一度読み込む
              </Button>
            </InfoBar>
          )}
          {ownerAct.error && (
            <InfoBar intent="error" title="持ち主の分を外せませんでした">
              {ownerAct.error}
            </InfoBar>
          )}
          {ownerNote && (
            <Text size={200} role="status">
              {ownerNote}
            </Text>
          )}
          {pers.length ? (
            <SensitiveList
              items={pers}
              excluded={excluded}
              onToggle={toggle}
              height={320}
              label="個人のフォルダにあった資料の一覧"
              copyNote={copyNote}
              owners={ownerMap}
              ownerTotals={new Map(ownerList.map((o) => [o.owner_key, o.total]))}
            />
          ) : (
            !st.loading && (
              <Text size={200}>
                個人のフォルダから業務のフォルダへ置く資料はありません。
              </Text>
            )
          )}
        </div>
      )}
      {tab === "search" && (
        <div className={s.col} style={{ gap: 6 }}>
          <Text size={200} className={s.muted}>
            一覧に無くても心配な資料は、名前・場所・題名・本文・タグの言葉で探して外せます（調査の画面の「探す」と同じ探し方です。この整理案で整理先に置くファイルから探します）。
          </Text>
          <div className={s.row}>
            <Input
              value={q}
              onChange={(_, d) => setQ(d.value)}
              placeholder="例：名簿　氏名　給与　山田"
              aria-label="外すファイルを名前・本文の言葉で探す"
              onKeyDown={(e) => e.key === "Enter" && void search()}
              style={{ minWidth: 280 }}
            />
            <Button
              size="small"
              disabled={!q.trim() || act.busy}
              onClick={() => void search()}
            >
              探す
            </Button>
          </div>
          <ErrorBar text={act.error} />
          {found &&
            (found.items.length ? (
              <>
                <Text size={200}>
                  {n(found.total)} 件
                  {found.total > found.items.length
                    ? `（先頭の ${n(found.items.length)} 件を出しています）`
                    : ""}
                </Text>
                <SensitiveList
                  items={found.items.map((x) => ({
                    ...x,
                    reasons: x.action === "dup_copy" ? ["中身が同じ写し"] : [],
                    ...(known.get(x.file_id) ?? {}),
                  }))}
                  excluded={excluded}
                  onToggle={toggle}
                  height={260}
                  label="探したファイルの一覧"
                  copyNote={copyNote}
                />
              </>
            ) : (
              <Text size={200}>当てはまるファイルはありません。</Text>
            ))}
        </div>
      )}
      {tab === "chosen" &&
        (excluded.size ? (
          <div className={s.col} style={{ gap: 6 }}>
            <div className={s.row}>
              <Button
                size="small"
                onClick={() => {
                  resetOrder(orderRef.current, nextSeq(orderRef.current));
                  setExcluded(new Set());
                }}
              >
                外すのをすべてやめる
              </Button>
            </div>
            <SensitiveList
              items={chosen}
              excluded={excluded}
              onToggle={toggle}
              height={260}
              label="外すと選んだファイルの一覧"
              copyNote={copyNote}
            />
            {excluded.size > chosen.length && (
              <Text size={200} className={s.muted}>
                ほか {n(excluded.size - chosen.length)}{" "}
                件は、一覧に読み込んでいない分です（持ち主の分としてまとめて外しました）。
              </Text>
            )}
          </div>
        ) : (
          <Text size={200}>まだ選んでいません。</Text>
        ))}
      <ConfirmDialog
        open={Boolean(returnAsk)}
        title="中身が同じ組を、まとめて戻しますか"
        confirmLabel={`組の ${n(returnAsk?.ids.length ? new Set(returnAsk.ids).size : 0)} 件を戻す`}
        onCancel={() => setReturnAsk(null)}
        onConfirm={() => {
          const a = returnAsk;
          if (!a || planRef.current !== a.plan) {
            setReturnAsk(null);
            return;
          }
          // 確定の時点の除外と比べ直す。知らせた影響が変わっていれば、新しい内容で出し直す（r29 中4）
          const now = othersOf(a.x, a.members);
          if (JSON.stringify(now) !== JSON.stringify(a.others) && now.length) {
            setReturnAsk({ ...a, others: now });
            return;
          }
          setReturnAsk(null);
          applyToggle(a.x, false, a.ids, a.seq);
        }}
      >
        <Text>
          「{returnAsk?.x.name}」と中身がまったく同じファイルは、1 件だけ戻すことはできません（戻すと、組の全部を整理先に置きます）。
        </Text>
        {returnAsk?.others.map((o) => (
          <Text key={o.label} weight="semibold" className={s.danger}>
            {o.label}の分として外した {n(o.count)} 件も戻ります。
          </Text>
        ))}
        <Text size={200}>
          戻してよいか、その持ち主に確かめてから戻してください。戻さないときは「やめる」を押してください（何も変わりません）。
        </Text>
      </ConfirmDialog>
    </section>
  );
}

/* ------------------------------------------------------------------ 整理の実行 */

/** 同じ内容の写しも含む除外は、事前確認と同じ計算に任せる。異なる選択の古い結果は表示しない。 */
function OutputEstimate({ plan, mode, dup, excluded }: {
  plan: PlanBrief; mode: string; dup: string; excluded: Set<number>;
}) {
  const [result, setResult] = useState<{ excluded: Set<number>; plan: PlanBrief; mode: string; dup: string;
    included?: number; error?: string }>();
  useEffect(() => {
    if (!excluded.size) return;
    let ignore = false;
    const timer = window.setTimeout(() => {
      call<{ included: number }>("output_count", {
        plan_id: plan.id, plan_version: plan.updated_at, mode, options: { dup_policy: dup },
        exclude_file_ids: Array.from(excluded),
      }).then(r => {
        if (!ignore) setResult({ plan, mode, dup, excluded, included: r.included });
      }, e => {
        if (!ignore) setResult({ plan, mode, dup, excluded, error: userMessage(e) });
      });
    }, 120);
    return () => { ignore = true; window.clearTimeout(timer); };
  }, [plan, mode, dup, excluded]);
  if (!excluded.size) return <OutputRatio label="出力の見込み" total={planTotal(plan)}
    included={plan.items.place + (mode === "move" || dup === "keep_all" ? plan.items.dup_copy : 0)} />;
  if (result?.plan !== plan || result.excluded !== excluded || result.mode !== mode || result.dup !== dup)
    return <Text size={200} role="status">出力件数を計算中…</Text>;
  if (result.included == null) return <ErrorBar text={result.error ?? "出力件数を取得できませんでした"} />;
  return <OutputRatio label="除外後の出力の見込み" total={planTotal(plan)} included={result.included} />;
}

function OrganizeSection({
  blocked,
  onChanged,
}: {
  blocked: boolean;
  onChanged: (id?: number) => void;
}) {
  const s = useCommon();
  const st = useStyles();
  const runningJob = useApp((x) => Boolean(x.job));
  const setStage = useApp((x) => x.setStage);
  const version = useApp((x) => x.version);
  const [plans, setPlans] = useState<PlanBrief[] | null>(null);
  const [defs, setDefs] = useState<ExecDefaults | null>(null);
  const [planId, setPlanId] = useState<number | null>(null);
  const [mode, setMode] = useState<"copy" | "move">("copy");
  const [destKind, setDestKind] = useState<"default" | "inside" | "custom">(
    "default",
  );
  const [sensOk, setSensOk] = useState(false);
  // 確認の明細（execution_sensitive）を全件読み終え、件数が合ったか（r27 高3）
  // 最後のページが返した確認の印の値（全件を読み、件数が合ったときだけ。r27 高3）
  const [ackToken, setAckToken] = useState<string | null>(null);
  const ackReady = Boolean(ackToken);
  const [excluded, setExcluded] = useState<Set<number>>(new Set());
  const [extra, setExtra] = useState<Map<number, SensitiveItem>>(new Map());
  const [pickOpen, setPickOpen] = useState(false);
  const [pickTab, setPickTab] = useState<PickTab>("sensitive");
  const [custom, setCustom] = useState("");
  const [dup, setDup] = useState("collect");
  const [empty, setEmpty] = useState("keep");
  const [verify, setVerify] = useState("size");
  const [pf, setPf] = useState<Preflight | null>(null);
  const [ask, setAsk] = useState(false);
  const [done, setDone] = useState<number | null>(null);
  const [res, setRes] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  // 古い整理案で事前確認・実行を始めようとして止められたときの文（本体の文をそのまま出す）
  const [staleMsg, setStaleMsg] = useState<string | null>(null);
  // 機密の資料の確認が済んでいない・できないときの文（sensitive_check_missing / _unavailable。本体の文をそのまま出す）
  const [sensMsg, setSensMsg] = useState<string | null>(null);
  const [reload, setReload] = useState(0);
  const act = useAction();
  const guardStale = async <T,>(fn: () => Promise<T>): Promise<T> => {
    try {
      return await fn();
    } catch (e) {
      if (e instanceof ApiError && e.code === "plan_stale") {
        setStaleMsg(e.message);
        setReload((x) => x + 1);
      }
      if (e instanceof ApiError && SENS_CHECK_CODES.has(e.code)) {
        setSensMsg(e.message);
        setPf(null);
      }
      throw e;
    }
  };
  const sessionId = useApp((x) => x.session?.session_id ?? null);
  const planVer = plans?.find((p) => p.id === planId)?.updated_at ?? null;
  useEffect(() => {
    Promise.all([
      call<{ items: PlanBrief[] }>("plan_list"),
      call<ExecDefaults>("execution_defaults"),
    ])
      .then(([p, d]) => {
        setPlans(p.items);
        setDefs(d);
        setPlanId(
          (cur) =>
            cur ?? p.items.find((x) => x.status === "approved")?.id ?? null,
        );
      })
      .catch((e) => setErr(userMessage(e)));
  }, [version, reload]);
  useEffect(() => {
    setStaleMsg(null);
    setSensMsg(null);
  }, [planId]);
  // 条件を変えたら事前確認はやり直し
  useEffect(
    () => setPf(null),
    [sessionId, planVer, planId, mode, destKind, custom, dup, empty, verify, excluded],
  );
  useEffect(() => {
    setExcluded(new Set());
    setExtra(new Map());
  }, [planId]);
  const sensitive = useSensitive(planId);
  // 事前確認の要求を、出した時点の条件（整理案・やり方・整理先・方針・外すもの）に結び付ける。
  // 応答が届くまでに条件が変わっていたら、その応答は使わず本体の予定も破棄する（r28 中3）
  // 調査と整理案の版も入れる（r29 中4：別の調査・作り直した案の結果を使わない・別の調査の予定を破棄しない）
  const sessionRef = useRef(sessionId);
  sessionRef.current = sessionId;
  const pfKeyRef = useRef<string | null>(null);
  const condKey = JSON.stringify([
    sessionId,
    planVer,
    planId,
    mode,
    destKind,
    custom,
    dup,
    empty,
    verify,
    [...excluded].sort((a, b) => a - b),
  ]);
  const condRef = useRef(condKey);
  condRef.current = condKey;
  // 事前確認の最中か（照合値の無いファイルの中身を読むので時間がかかることがある。二重に始めない。r28 高3）
  const [pfBusy, setPfBusy] = useState(false);
  const pfBusyRef = useRef(false);
  if (err) return <ErrorBar text={err} />;
  if (!plans || !defs) return <Spinner size="tiny" label="読み込んでいます…" />;
  const usable = plans.filter((p) => p.status === "approved");
  const dest =
    destKind === "default"
      ? defs.default_dest
      : destKind === "inside"
        ? defs.inside_dest
        : cleanPathInput(custom);
  const plan = plans.find((p) => p.id === planId);
  // 確認の文・ボタンのやり方と整理先は、確定した事前確認の応答から出す（r28 中3）
  const pfMove = (pf?.mode ?? mode) === "move";
  const modeWord = pfMove ? "移動" : "複製";

  const preflight = async () => {
    if (pfBusyRef.current) return;
    pfBusyRef.current = true;
    setPfBusy(true);
    try {
      await preflightOnce();
    } finally {
      pfBusyRef.current = false;
      setPfBusy(false);
    }
  };
  const preflightOnce = async () => {
    setRes(null);
    setDone(null);
    setStaleMsg(null);
    setSensMsg(null);
    const reqKey = condKey;
    const reqSession = sessionId;
    const r = await act.run(() => guardStale(() =>
      runPreflight({
        plan_id: planId,
        mode,
        dest_root: dest,
        options: {
          dup_policy: dup,
          empty_dirs: mode === "move" ? empty : "keep",
          verify,
        },
        exclude_file_ids: excluded.size ? [...excluded] : undefined,
      })),
    );
    if (r === null) {
      // 止めた（予定は残っていない）
      setRes("事前確認を止めました。予定は作っていません。");
      return;
    }
    if (r && condRef.current !== reqKey) {
      // 条件が変わった後に届いた結果（ジョブの結果も同じ）：表示せず、本体に残った予定も破棄する。
      // 調査が替わっていたら、番号が別の調査の実行を指すので破棄しない
      if (sessionRef.current === reqSession)
        void call("execution_discard", { execution_id: r.execution_id, ...tokOf(r) }).catch(() => undefined);
      return;
    }
    if (r) {
      pfKeyRef.current = reqKey;
      setPf(r);
      revealSoon("preflight-result");
    }
  };
  const execute = async () => {
    if (!pf) return;
    setAsk(false);
    // 確定の時点で、表示中の結果が今の調査・案の版・設定のものかを照らす（r29 中4）
    if (pfKeyRef.current !== condRef.current) {
      setPf(null);
      setRes("事前確認の後に、調査・整理案・設定のどれかが変わりました。事前確認をやり直してください。");
      return;
    }
    const r = await act.run(() => guardStale(() =>
      runExec("execute", {
        execution_id: pf.execution_id,
        ...tokOf(pf),
        ...(needAck && sensOk && ackToken ? { ack_sensitive: ackToken } : {}),
      })),
    );
    if (r?.stale) {
      setStaleMsg(r.text);
      setPf(null);
      setReload((x) => x + 1);
      return;
    }
    if (r?.code && SENS_CHECK_CODES.has(r.code)) {
      setSensMsg(r.text);
      setPf(null);
      return;
    }
    if (r?.code && STOP_CODES.has(r.code)) {
      // 始める前に止まった（何も動いていない）。本体の文を出す
      setRes(r.text);
      return;
    }
    if (r?.code && REDO_TEXT[r.code]) {
      // 前の版の事前確認の予定・状態が変わった（r29）：表示中の結果は使えないので消し、一覧を読み直す
      setPf(null);
      setRes(r.text);
      onChanged();
      return;
    }
    if (r) {
      setDone(pf.execution_id);
      setPf(null);
      setRes(r.text);
      onChanged(pf.execution_id);
    }
  };
  const discard = async () => {
    if (!pf) return;
    const r = await act.run(() => discardExec(pf));
    if (r) {
      setPf(null);
      if (r.changed) {
        setRes(REDO_TEXT.execution_changed);
        onChanged();
      }
    }
  };

  const sp = sensitiveSplit(sensitive.page, excluded);
  const cc = sensitiveCounts(sensitive.page, excluded, pf);
  const rootPath = useApp.getState().session?.root ?? "";
  const short = (p: string) =>
    pf?.dest_root && p.startsWith(pf.dest_root)
      ? `〔整理先〕${p.slice(pf.dest_root.length)}`
      : rootPath && p.startsWith(rootPath)
        ? `〔対象〕${p.slice(rootPath.length)}`
        : p;
  // M2：一覧を確かめられるまで（読み込み中・失敗）は実行させない
  const sensReady =
    Boolean(sensitive.page) && !sensitive.loading && !sensitive.error;
  // 確認の印は、事前確認の結果（この実行で実際に置く資料。写しを含む）を正とする（L5）
  const needAck = Boolean(pf?.sensitive_ack_required);
  const pfChecked =
    !pf ||
    pf.kind !== "organize" ||
    (pf.sensitive_checked !== false && pf.sensitive_rules_current !== false);
  // 実行の確認を開く前に、事前確認の記録を読み直す（前の版の決まりで確かめた予定なら、実行させずにやり直しへ。r27 高1）
  const openAsk = async () => {
    if (!pf) return;
    const fresh = await act.run(() =>
      call<ExecDetail>("execution_detail", { id: pf.execution_id }),
    );
    if (!fresh) return;
    const p = fresh.preflight;
    if (p && (p.sensitive_rules_current === false || p.sensitive_checked === false)) {
      setPf(null);
      setSensMsg(
        p.sensitive_rules_current === false
          ? "この事前確認は、前の版の決まりで見られる人が限られていそうな資料を確かめたものです。今の決まりで確かめ直すため、事前確認をやり直してください。"
          : "この事前確認の結果には、見られる人が限られていそうな資料の確認の記録がありません。事前確認をやり直してください。",
      );
      return;
    }
    setSensOk(false);
    setAsk(true);
  };
  const openPick = (t: PickTab) => {
    setPickTab(t);
    setPickOpen(true);
    revealSoon("exclude-panel");
  };
  return (
    <div className={s.col}>
      {res && <InfoBar intent="warning">{res}</InfoBar>}
      {done && (
        <div
          className={s.card}
          id="exec-result"
          style={{
            borderColor: tokens.colorPaletteGreenBorder2,
            borderWidth: 2,
          }}
        >
          <ExecutionDetailView
            id={done}
            onChanged={() => onChanged()}
            onUndone={() => setRes(null)}
          />
        </div>
      )}
      {usable.length === 0 ? (
        done ? (
          <Text size={200} className={s.muted}>
            この整理案はもう実行しました（同じ案はもう一度は実行できません）。別の整理をするには、整理案の画面で案を複製するか新しく作ってください。
          </Text>
        ) : (
          <InfoBar intent="info" title="実行できる整理案がありません">
            {plans.some((p) => p.status === "executed")
              ? "承認した整理案は実行に使いました（同じ案はもう一度は実行できません）。別の整理をするときは、整理案の画面で案を複製するか新しく作り、確認を終えてください。"
              : "整理案の画面で、すべての段を確かめる（承認するか確認を省く）と、ここで実行できます。"}{" "}
            <Button size="small" onClick={() => setStage("plans")}>
              整理案へ
            </Button>
          </InfoBar>
        )
      ) : (
        <>
          <div className={s.grid2}>
            <div className={s.col}>
              <Field label="整理案">
                <Dropdown
                  value={plan ? `${plan.name}（${planShape(plan)}）` : ""}
                  selectedOptions={planId !== null ? [String(planId)] : []}
                  onOptionSelect={(_, d) => setPlanId(Number(d.optionValue))}
                >
                  {usable.map((p) => (
                    <Option
                      key={p.id}
                      value={String(p.id)}
                      text={`${p.name}（${planShape(p)}）`}
                    >
                      {p.name}（{planShape(p)}、置くファイル {n(p.items.place)}{" "}
                      件{p.stale ? "・作り直しが必要" : ""}）
                    </Option>
                  ))}
                </Dropdown>
              </Field>
              {plan?.root_personal === true && (
                <Text size={200} role="note" style={{ color: tokens.colorPaletteDarkOrangeForeground1 }}>
                  {rootPersonalText(plan.root_personal_place)}
                </Text>
              )}
              {plan?.stale && !staleMsg && (
                <InfoBar intent="warning" title="この整理案は作り直しが必要です">
                  {(plan.stale_text || "整理案を作った後に、読み取りか分析をやり直しました").replace(/。$/, "")}。作り直すまで、事前確認と実行はできません。
                  {plan.style === "external"
                    ? "整理案の「新しい案」から最新の資料を書き出し、外部 AI の案を取り込み直してください。"
                    : "整理案の画面で「直したところを反映する」を押して作り直し、確かめ直してください。"}{" "}
                  <Button size="small" appearance="primary" onClick={() => setStage("plans")}>
                    整理案の画面で作り直す
                  </Button>
                </InfoBar>
              )}
              {plan && !plan.stale && !pf && <OutputEstimate plan={plan} mode={mode} dup={dup} excluded={excluded} />}
              <Field label="操作">
                <RadioGroup
                  value={mode}
                  onChange={(_, d) => setMode(d.value as "copy" | "move")}
                >
                  <Radio
                    value="copy"
                    label="複製（原本を残す）"
                  />
                  <Radio
                    value="move"
                    label="移動"
                  />
                </RadioGroup>
              </Field>
              {sensitive.loading && (
                <Spinner
                  size="tiny"
                  label="見られる人が限られていそうな資料を調べています（終わるまで実行できません）…"
                  labelPosition="after"
                />
              )}
              {sensitive.error && (
                <InfoBar
                  intent="error"
                  title="見られる人が限られていそうな資料の一覧を読み込めませんでした"
                >
                  {sensitive.error}。読み込めるまで実行できません。{" "}
                  <Button size="small" onClick={sensitive.reload}>
                    もう一度読み込む
                  </Button>
                </InfoBar>
              )}
              {sensitive.page && (
                <InfoBar
                  intent={
                    sp.kept > 0 ? "error" : sp.pkept > 0 ? "warning" : "success"
                  }
                  title={`${countText(SENS_LABEL, sensitiveCounts(sensitive.page, excluded).sens, false)}。${countText(PERS_LABEL, sensitiveCounts(sensitive.page, excluded).pers, false)}`}
                >
                  <div
                    style={{ display: "flex", flexDirection: "column", gap: 6 }}
                  >
                    <Text>
                      {SENSITIVE_TEXT}
                      。整理先に置きたくないものは「外す」を選んでください。外したファイルは元の場所から動かしません。
                    </Text>
                    <Text size={200}>{sensitive.page.limits}</Text>
                    <div className={s.row}>
                      <Button
                        size="small"
                        icon={<LockClosedRegular />}
                        aria-expanded={pickOpen}
                        onClick={() =>
                          pickOpen ? setPickOpen(false) : openPick("sensitive")
                        }
                      >
                        {pickOpen
                          ? "選ぶ欄を閉じる"
                          : "整理から外すファイルを選ぶ"}
                      </Button>
                      {excluded.size > 0 && (
                        <Text size={200}>
                          外すと選んだもの {n(excluded.size)} 件
                        </Text>
                      )}
                    </div>
                  </div>
                </InfoBar>
              )}
            </div>
            <div className={s.col}>
              <Field label="整理先">
                <RadioGroup
                  value={destKind}
                  onChange={(_, d) =>
                    setDestKind(d.value as "default" | "inside" | "custom")
                  }
                >
                  <Radio
                    value="default"
                    label={`調べたフォルダの隣（おすすめ）：${defs.default_dest}`}
                  />
                  <Radio value="custom" label="ほかの場所を指定する" />
                  <Radio
                    value="inside"
                    label={`調べたフォルダの中の「_Digger整理」：${defs.inside_dest}`}
                  />
                </RadioGroup>
                {destKind === "custom" && (
                  <div className={s.row}>
                    <Input
                      value={custom}
                      onChange={(_, d) => setCustom(d.value)}
                      onBlur={() => setCustom(cleanPathInput)}
                      style={{ flex: 1, minWidth: 190 }}
                      placeholder="例：D:\整理後\営業部"
                      aria-label="整理先のフォルダの場所"
                    />
                    {!canDownloadZip && (
                      <Button icon={<FolderOpenRegular />} disabled={act.busy} onClick={async () => {
                        const r = await act.run(() => call<{ path: string | null }>("pick_folder"));
                        if (r?.path) setCustom(r.path);
                      }}>参照</Button>
                    )}
                  </div>
                )}
                {destKind === "inside" && (
                  <InfoBar
                    intent="warning"
                    title="調べたフォルダの中に置きます"
                  >
                    {mode === "copy"
                      ? `調べたフォルダの中に、写し ${plan ? n(plan.items.place) : ""} 件が増えます。共有フォルダなら、ほかの人にも同じファイルが 2 つずつ見えます。次にこのフォルダを Digger で調べると、写しも数えます。おすすめは「調べたフォルダの隣」です。`
                      : "調べたフォルダの中の「_Digger整理」へ移します。次にこのフォルダを Digger で調べると、整理したものも数えます。"}
                  </InfoBar>
                )}
              </Field>
              <details className="digger-evidence"><summary>詳細設定</summary>
              <Field label="重複ファイル">
                <RadioGroup value={dup} onChange={(_, d) => setDup(d.value)}>
                  <Radio
                    value="collect"
                    label={
                      mode === "copy"
                        ? "同じ中身のものは 1 件だけ整理先に置き、ほかの写しは置かない（既定）"
                        : "同じ中身のものは 1 件だけ置き、ほかの写しは整理先の「_重複の写し」へ元のフォルダの形のまま集める（既定）"
                    }
                  />
                  <Radio
                    value="keep_all"
                    label="写しもそれぞれの置き場所に置く"
                  />
                </RadioGroup>
              </Field>
              {mode === "move" && (
                <Field label="移動で空になったフォルダ">
                  <RadioGroup
                    value={empty}
                    onChange={(_, d) => setEmpty(d.value)}
                  >
                    <Radio value="keep" label="残す（既定）" />
                    <Radio
                      value="remove"
                      label="消す（取り消すと作り直します）"
                    />
                  </RadioGroup>
                </Field>
              )}
              <Field
                label="置いた後の確かめ方"
                hint="どちらでも、読み取りのときに中身の照合値を記録したファイルは、動かす直前に中身を読んで読み取りのときと同じか比べます（違えば動かしません）。違いは、照合値を記録していないファイルも読んで確かめるかどうかです。"
              >
                <RadioGroup
                  value={verify}
                  onChange={(_, d) => setVerify(d.value)}
                >
                  <Radio
                    value="size"
                    label="大きさで確かめる（既定）：照合値のあるファイルは動かす直前に中身も比べます。照合値の無いファイルは大きさと更新日時で確かめます"
                  />
                  <Radio
                    value="sha256"
                    label="中身まで確かめる：照合値の無いファイルも読んで中身を確かめ、置いた後にも読み直します（遅いが確実）"
                  />
                </RadioGroup>
              </Field>
              </details>
            </div>
          </div>
          {pickOpen && planId !== null && (
            <div id="exclude-panel">
              <ExcludePanel
                planId={planId}
                copyNote={
                  dup === "keep_all"
                    ? DUP_NOTE.keep_all
                    : mode === "move"
                      ? DUP_NOTE.collect_move
                      : DUP_NOTE.collect
                }
                st={sensitive}
                mode={mode}
                dup={dup}
                rootPlace={plan?.root_personal_place}
                excluded={excluded}
                setExcluded={setExcluded}
                extra={extra}
                setExtra={setExtra}
                tab={pickTab}
                setTab={setPickTab}
              />
            </div>
          )}
          <div className={s.row}>
            <Button
              appearance="primary"
              disabled={!planId || !dest || act.busy || pfBusy || runningJob || blocked}
              onClick={() => void preflight()}
            >
              事前確認
            </Button>
            {pfBusy && !runningJob && (
              <Spinner
                size="tiny"
                labelPosition="after"
                label="事前確認をしています。ファイルの中身を確かめています（中身の指紋が無いファイルが多いと、数十秒かかることがあります）…"
              />
            )}

          </div>
        </>
      )}
      {staleMsg && (
        <InfoBar intent="warning" title="この整理案では事前確認・実行を始められません">
          {staleMsg}{" "}
          <Button size="small" appearance="primary" onClick={() => setStage("plans")}>
            整理案の画面で作り直す
          </Button>
        </InfoBar>
      )}
      {sensMsg && (
        <InfoBar intent="warning" title="見られる人が限られていそうな資料の確認が済んでいません">
          {sensMsg}{" "}
          <Button
            size="small"
            appearance="primary"
            disabled={act.busy || pfBusy || runningJob}
            onClick={() => void preflight()}
          >
            事前確認をやり直す
          </Button>
        </InfoBar>
      )}
      <ErrorBar
        text={
          (staleMsg && act.error === staleMsg) || (sensMsg && act.error === sensMsg)
            ? null
            : act.error
        }
        title="できませんでした"
      />
      {pf && (
        <div
          className={s.card}
          style={{ borderColor: tokens.colorBrandStroke1 }}
          id="preflight-result"
        >
          <h3 className={s.h3}>
            事前確認の結果（ファイルはまだ動かしていません）
          </h3>
          <PreflightView pf={pf} sensitive={sensitive} excluded={excluded} />
          <Text weight="semibold">
            対応表（実行すると、このとおりに置きます）
          </Text>
          <MappingTable
            executionId={pf.execution_id}
            height={260}
            destRoot={pf.dest_root}
            before
          />
          <Divider />
          <div className={s.row}>
            <Button
              appearance="primary"
              className={pfMove ? st.dangerBtn : undefined}
              icon={<PlayRegular />}
              disabled={
                !pf.can_execute ||
                !sensReady ||
                !pfChecked ||
                act.busy ||
                runningJob ||
                blocked
              }
              onClick={() => void openAsk()}
            >
              {n(pf.files_planned)} 件を整理先へ{modeWord}する
            </Button>
            {!sensReady && (
              <Text size={200} className={s.danger}>
                {sensitive.error
                  ? "見られる人が限られていそうな資料の一覧を読み込めていないため、実行できません。上の「もう一度読み込む」を押してください。"
                  : "見られる人が限られていそうな資料を調べ終わるまで、実行できません。"}
              </Text>
            )}
            <Button disabled={act.busy} onClick={() => void discard()}>
              この事前確認を破棄する
            </Button>
          </div>
        </div>
      )}
      <ConfirmDialog
        open={ask && Boolean(pf)}
        title={`${modeWord}を実行しますか`}
        confirmLabel={`${n(pf?.files_planned)} 件を${modeWord}する`}
        danger={pfMove}
        busy={act.busy}
        disabled={!sensReady || !pfChecked || (needAck && !(sensOk && ackReady))}
        onCancel={() => setAsk(false)}
        onConfirm={() => void execute()}
      >
        <Text className={st.big}>
          {n(pf?.files_planned)} 件（{bytes(pf?.bytes_planned)}）を、
          {pf?.dest_root} へ{modeWord}します。
        </Text>
        {!pfMove ? (
          <Text>
            元のファイルはそのまま残ります。整理先にフォルダ{" "}
            {n(pf?.dirs_to_create)} 個を作ります。
          </Text>
        ) : (
          <Text weight="semibold">
            元の場所からファイルが無くなります。ほかの人やアプリが元の場所を使っている場合、使えなくなります。
            {pf?.dirs_to_remove
              ? `空になるフォルダ ${n(pf.dirs_to_remove)} 個を消します。`
              : ""}
          </Text>
        )}
        {pf && Object.values(pf.skipped).reduce((a, b) => a + b, 0) > 0 && (
          <Text>
            整理に入れないファイル{" "}
            {n(Object.values(pf.skipped).reduce((a, b) => a + b, 0))}{" "}
            件は動かしません（元の場所に残ります。理由は対応表に残します）。
          </Text>
        )}
        {(pf?.excluded_count ?? 0) > 0 && (
          <Text weight="semibold">
            あなたが整理から外したファイル {n(pf?.excluded_count)}{" "}
            件は、整理先に置かず、元の場所から動かしません。
          </Text>
        )}
        {!sensReady && (
          <Text className={s.danger}>
            見られる人が限られていそうな資料の一覧を確かめられていないため、実行できません。
          </Text>
        )}
        {(cc.sens.total > 0 || cc.pers.total > 0) && (
          <div
            role="group"
            aria-label="見られる人の資料と個人のフォルダの資料の数"
            style={{ display: "flex", flexDirection: "column", gap: 2 }}
          >
            {cc.sens.total > 0 && (
              <Text>{countText(SENS_LABEL, cc.sens, cc.exact)}。</Text>
            )}
            {cc.pers.total > 0 && (
              <Text>{countText(PERS_LABEL, cc.pers, cc.exact)}。</Text>
            )}
          </div>
        )}
        {(pf?.excluded_same_content_count ?? 0) > 0 && (
          <Text>
            中身が同じため一緒に外したファイル{" "}
            {n(pf?.excluded_same_content_count)}{" "}
            件も、元の場所から動かしません。
          </Text>
        )}
        {needAck && (
          <div
            style={{
              border: `2px solid ${tokens.colorPaletteRedBorder2}`,
              borderRadius: 4,
              padding: 8,
              display: "flex",
              flexDirection: "column",
              gap: 6,
            }}
          >
            <Text weight="semibold" className={s.danger}>
              上の 2 つの一覧から、合わせて {n(pf?.sensitive_count)}{" "}
              件を整理先に置きます
              {cc.exact &&
              cc.sens.place + cc.pers.place === (pf?.sensitive_count ?? 0) &&
              cc.sens.place &&
              cc.pers.place
                ? `（${n(cc.sens.place)} 件＋${n(cc.pers.place)} 件。2 つの一覧は重なりません）`
                : ""}
            </Text>
            <Text>{SENSITIVE_TEXT}。</Text>
            <Text size={200}>
              理由ごとのまとまりの件数を確かめてください。明細はまとまりを開くと最後までたどれます（1 件ずつ開かなくてもかまいません）。
            </Text>
            <div style={{ maxHeight: 240, overflow: "auto" }} tabIndex={0}>
              {ask && pf && (
                <AckDetail
                  executionId={pf.execution_id}
                  execToken={pf.execution_token}
                  expected={pf.sensitive_count ?? 0}
                  short={short}
                  onReady={setAckToken}
                />
              )}
            </div>
            <Checkbox
              checked={sensOk && ackReady}
              disabled={!ackReady}
              onChange={(_, d) => setSensOk(Boolean(d.checked))}
              label={
                ackReady
                  ? `理由ごとの件数（合計 ${n(pf?.sensitive_count)} 件）を確かめ、外さずに残したものは整理先に置いてよいと判断しました`
                  : "明細を全件読み終えると、ここで判断を記せます"
              }
            />
          </div>
        )}
        {pf?.warnings.map((w) => (
          <Text key={w.code} size={200}>
            ・{w.message}
          </Text>
        ))}
        <Text>
          1
          件ずつの予定を先に記録し、整理先に対応表（_Digger対応表_日時.csv。Excel
          で開けます）を置きます。整理先の表は置いた資料の行だけで、外した資料・置かなかった資料とその理由は、この PC の中だけの完全な対応表に残します。途中で止まっても、後から「続きを実行」か「取り消す」を選べます。終わった後も取り消せます。
        </Text>
      </ConfirmDialog>
    </div>
  );
}

/* ------------------------------------------------------------------ 隔離 */

function QuarantineSection({
  blocked,
  onChanged,
}: {
  blocked: boolean;
  onChanged: (id?: number) => void;
}) {
  const s = useCommon();
  const runningJob = useApp((x) => Boolean(x.job));
  const version = useApp((x) => x.version);
  const [pv, setPv] = useState<QuarantinePreview | null>(null);
  const [pf, setPf] = useState<Preflight | null>(null);
  const [ask, setAsk] = useState(false);
  const [done, setDone] = useState<number | null>(null);
  const [res, setRes] = useState<string | null>(null);
  const act = useAction();
  const [err, setErr] = useState<string | null>(null);
  // 隔離でも、個人の資料・見られる人が限られていそうな資料を動かすときは、明細を最後まで読んで承認する（r27 中1）
  const [qToken, setQToken] = useState<string | null>(null);
  const [qOk, setQOk] = useState(false);
  const qNeedAck = Boolean(pf?.sensitive_ack_required);
  // 隔離の予定を作った後に読み取りか分析をやり直した（plan_stale。r28 高3）：古い予定は動かさず、作り直しへ案内する
  const [qStale, setQStale] = useState<{ text: string; executionId: number; token?: string | null } | null>(null);
  const [pvTick, setPvTick] = useState(0);
  const [offset, setOffset] = useState(0);
  const [excluded, setExcluded] = useState<Set<number>>(() => new Set());
  const pageSize = 200;
  useEffect(() => {
    let current = true;
    call<QuarantinePreview>("quarantine_preview", { limit: pageSize, offset }).then(
      (result) => { if (current) setPv(result); },
      (e) => { if (current) setErr(userMessage(e)); },
    );
    return () => { current = false; };
  }, [version, pvTick, offset]);
  const makePlan = async () => {
    setRes(null);
    const r = await act.run(() => runPreflight({ kind: "quarantine", exclude_file_ids: [...excluded] }));
    if (r) setPf(r);
    return r;
  };
  const remake = async () => {
    if (!qStale) return;
    // 古い予定を破棄してから、今の調査結果で隔離の予定を作り直す
    const old = qStale.executionId;
    const ok = await act.run(() =>
      call("execution_discard", { execution_id: old, ...(qStale.token ? { execution_token: qStale.token } : {}) }).catch((e) => {
        // 既に無い（別の窓で消したなど）なら、そのまま作り直す
        if (e instanceof ApiError && (e.code === "not_found" || e.code === "execution_changed")) return null;
        throw e;
      }),
    );
    if (ok === undefined) return;
    setPvTick((x) => x + 1);
    const r = await makePlan();
    if (r) setQStale(null);
  };
  if (err) return <ErrorBar text={err} />;
  if (!pv) return <Spinner size="tiny" />;
  return (
    <div className={s.col}>
      <Text>
        プログラムや設定のファイル（.bat .exe .dll など）<b>{n(pv.count)} 件</b>（
        {bytes(pv.bytes)}
        ）を、調べたフォルダの中の「_Digger隔離」へ元のフォルダの形のまま移せます。押さなければ何もしません。
      </Text>
      <ul style={{ margin: 0, paddingLeft: 18 }}>
        {pv.notes.map((x) => (
          <li key={x}>
            <Text size={200}>{x}</Text>
          </li>
        ))}
      </ul>
      <ListState
        loading={false}
        error={null}
        empty={pv.count === 0}
        emptyText="隔離の対象になるファイルはありません。"
      >
        <Text size={200}>
          内訳：{pv.by_ext.map((e) => `${e.ext} ${n(e.count)} 件`).join("、")}
        </Text>
        <div
          style={{ maxHeight: 160, overflow: "auto" }}
          tabIndex={0}
          aria-label="隔離の対象"
        >
          {pv.items.map((it) => (
            <Checkbox
              key={it.file_id}
              className={s.path}
              label={`隔離から外す · ${it.rel_path}`}
              title={`${it.rel_path} → ${it.dest_path}`}
              checked={excluded.has(it.file_id)}
              disabled={act.busy || runningJob}
              onChange={(_, data) => {
                setExcluded((previous) => {
                  const next = new Set(previous);
                  if (data.checked === true) next.add(it.file_id);
                  else next.delete(it.file_id);
                  return next;
                });
                setAsk(false);
                setPf(null);
              }}
            />
          ))}
        </div>
        {pv.total > pageSize && (
          <div className={s.row}>
            <Button disabled={offset === 0} onClick={() => setOffset(offset - pageSize)}>前のページ</Button>
            <Text>{n(pv.offset + 1)}–{n(pv.offset + pv.items.length)} / {n(pv.total)} 件</Text>
            <Button disabled={offset + pageSize >= pv.total} onClick={() => setOffset(offset + pageSize)}>次のページ</Button>
          </div>
        )}
        {excluded.size > 0 && <Text size={200}>隔離から外すファイル {n(excluded.size)} 件</Text>}
        <div className={s.row}>
          <Button
            icon={<ShieldRegular />}
            disabled={act.busy || runningJob || blocked || Boolean(qStale)}
            onClick={() => void makePlan()}
          >
            隔離の事前確認をする（まだ動かしません）
          </Button>
        </div>
      </ListState>
      <ErrorBar text={act.error} />
      {qStale && (
        <InfoBar intent="warning" title="隔離の予定が古くなりました（何も動かしていません）">
          <span style={{ display: "block" }}>{qStale.text}</span>
          <span style={{ display: "block" }}>
            次にできること：今の調査結果で隔離の予定を作り直し、もう一度確かめてから移してください。
          </span>
          <Button
            size="small"
            appearance="primary"
            disabled={act.busy || runningJob || blocked}
            onClick={() => void remake()}
          >
            隔離の予定を作り直す
          </Button>
        </InfoBar>
      )}
      {pf && (
        <div className={s.card}>
          <PreflightView pf={pf} />
          {(pf.sensitive_count ?? 0) > 0 && (
            <InfoBar intent="warning" title={`個人の資料・見られる人が限られていそうな資料が ${n(pf.sensitive_count)} 件含まれます`}>
              拡張子でプログラムや設定のファイルと見なしたものの中に、個人のフォルダの資料や、見る人が限られていそうな資料があります。中身を読み取っていないファイルは、照合値があっても確認の対象にしています。移したくない資料は上の一覧で隔離から外せます。隔離フォルダは調べたフォルダの中にできるため、見られる人が変わることがあります。移す前の確認で、明細を確かめてください。
            </InfoBar>
          )}
          {pf.sensitive_checked === false && (
            <InfoBar intent="warning" title="見られる人が限られていそうな資料の確認が済んでいません">
              この事前確認の結果には、確認の記録がありません。隔離の事前確認をやり直してください。
            </InfoBar>
          )}
          <div className={s.row}>
            <Button
              appearance="primary"
              disabled={!pf.can_execute || pf.sensitive_checked === false || act.busy || runningJob || blocked}
              onClick={() => {
                setQOk(false);
                setQToken(null);
                setAsk(true);
              }}
            >
              {n(pf.files_planned)} 件を {pf.dest_root} へ移す
            </Button>
            <Button
              disabled={act.busy}
              onClick={async () => {
                const r = await act.run(() => discardExec(pf));
                if (r) {
                  setPf(null);
                  if (r.changed) {
                    setRes(REDO_TEXT.execution_changed);
                    onChanged();
                  }
                }
              }}
            >
              この事前確認を破棄する
            </Button>
          </div>
        </div>
      )}
      {res && <InfoBar intent="info">{res}</InfoBar>}
      {done && (
        <ExecutionDetailView
          id={done}
          onChanged={() => onChanged()}
          onUndone={() => setRes(null)}
        />
      )}
      <ConfirmDialog
        open={ask && Boolean(pf)}
        title="プログラムや設定のファイルを隔離しますか"
        confirmLabel={`${n(pf?.files_planned)} 件を隔離フォルダへ移す`}
        busy={act.busy}
        disabled={qNeedAck && !(qOk && qToken)}
        onCancel={() => setAsk(false)}
        onConfirm={async () => {
          if (!pf) return;
          setAsk(false);
          const r = await act.run(() =>
            runExec("quarantine", {
              execution_id: pf.execution_id,
              ...tokOf(pf),
              ...(qNeedAck && qToken ? { ack_sensitive: qToken } : {}),
            }),
          );
          if (r?.code === "plan_stale") {
            setQStale({ text: r.text ?? "", executionId: pf.execution_id, token: pf.execution_token });
            setPf(null);
            return;
          }
          if (r && !r.ok && r.code) {
            // 確認が要る・確認が無い／できない：隔離は始まっていない。本体の文を出し、事前確認からやり直す
            setRes(r.text);
            setPf(null);
            return;
          }
          if (r) {
            setDone(pf.execution_id);
            setPf(null);
            setRes(
              r.text ?? "隔離が終わりました。取り消すと元の場所へ戻せます。",
            );
            onChanged(pf.execution_id);
          }
        }}
      >
        <Text>
          {n(pf?.files_planned)} 件を {pf?.dest_root}{" "}
          へ移します。削除はしません。元の場所からは無くなるため、これらを使う手順やアプリが動かなくなることがあります。取り消すと元の場所へ戻せます。
        </Text>
        {qNeedAck && pf && (
          <div
            style={{
              border: `2px solid ${tokens.colorPaletteRedBorder2}`,
              borderRadius: 4,
              padding: 8,
              display: "flex",
              flexDirection: "column",
              gap: 6,
            }}
          >
            <Text weight="semibold" className={s.danger}>
              個人の資料・見られる人が限られていそうな資料 {n(pf.sensitive_count)} 件を隔離フォルダへ移します
            </Text>
            <Text size={200}>
              持ち主・理由ごとの件数を確かめてください。明細はまとまりを開くと最後までたどれます。
            </Text>
            <div style={{ maxHeight: 240, overflow: "auto" }} tabIndex={0}>
              {ask && (
                <AckDetail
                  executionId={pf.execution_id}
                  execToken={pf.execution_token}
                  expected={pf.sensitive_count ?? 0}
                  short={(p) => p}
                  onReady={setQToken}
                />
              )}
            </div>
            <Checkbox
              checked={qOk && Boolean(qToken)}
              disabled={!qToken}
              onChange={(_, d) => setQOk(Boolean(d.checked))}
              label={
                qToken
                  ? `件数（合計 ${n(pf.sensitive_count)} 件）を確かめ、隔離フォルダへ移してよいと判断しました`
                  : "明細を全件読み終えると、ここで判断を記せます"
              }
            />
          </div>
        )}
      </ConfirmDialog>
    </div>
  );
}

/* ------------------------------------------------------------------ 重複の写し */

/** 片付ける前に持ち主に断ったほうがよい写し（S9）。 */
function cautionOf(p: string): string | null {
  const x = p.replace(/\\/g, "/").toLowerCase();
  if (/(^|\/)(個人|personal|users?|home|ユーザー|onedrive[^/]*|デスクトップ|desktop)\//.test(x))
    return "個人のフォルダ";
  if (/(^|\/)[^/]*(バックアップ|backup|bak)[^/]*\//.test(x))
    return "バックアップ";
  return null;
}

function TrashDupsSection({
  blocked,
  onChanged,
}: {
  blocked: boolean;
  onChanged: (id?: number) => void;
}) {
  const s = useCommon();
  const st = useStyles();
  const runningJob = useApp((x) => Boolean(x.job));
  const version = useApp((x) => x.version);
  const [pv, setPv] = useState<TrashDupsPreview | null>(null);
  const [mode, setMode] = useState<"trash" | "purge" | "">("");
  const [pf, setPf] = useState<Preflight | null>(null);
  const [ask, setAsk] = useState(false);
  const [typed, setTyped] = useState("");
  const [done, setDone] = useState<number | null>(null);
  const [res, setRes] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  // 片付ける写し（S9）。既定は全部オフで、利用者が 1 件ずつ選ぶ
  const [sel, setSel] = useState<Set<number>>(new Set());
  const act = useAction();
  // 見られる人が限られていそうな資料の印（実行の画面の一覧と同じ判定。N24）
  const [sens, setSens] = useState<Map<number, string>>(new Map());
  useEffect(() => {
    call<SensitivePage>("sensitive_files", { kind: "sensitive", limit: 1000 }).then(
      (r) => setSens(new Map(r.items.map((x) => [x.file_id, x.reasons[0] ?? ""]))),
      () => setSens(new Map()),
    );
  }, [version]);
  useEffect(() => {
    call<TrashDupsPreview>("trash_dups_preview", { limit: 1000 }).then(
      (r) => {
        setPv(r);
        setSel(new Set());
      },
      (e) => setErr(userMessage(e)),
    );
  }, [version]);
  useEffect(() => setPf(null), [mode, sel]);
  if (err) return <ErrorBar text={err} />;
  if (!pv) return <Spinner size="tiny" />;
  const word = mode === "trash" ? "ごみ箱へ送る" : "完全に削除する";
  const allCopies = pv.items.flatMap((g) => g.copy_items ?? []);
  const selBytes = allCopies
    .filter((c) => sel.has(c.file_id))
    .reduce((a, c) => a + (c.size ?? 0), 0);
  return (
    <div className={s.col}>
      <Text>
        中身がまったく同じファイル <b>{n(pv.groups)} 組</b>のうち、残す 1
        件以外の写し <b>{n(pv.copies)} 件</b>（{bytes(pv.bytes)}
        ）から、片付けるものを選べます。はじめは何も選んでいません。残す 1
        件は保護されるので、ここでは選べません。
      </Text>
      <ul style={{ margin: 0, paddingLeft: 18 }}>
        {pv.notes.map((x) => (
          <li key={x}>
            <Text size={200}>{x}</Text>
          </li>
        ))}
      </ul>
      {!pv.trash_available && (
        <InfoBar intent="warning">
          この場所ではごみ箱が使えません（{pv.trash_unavailable_reason}
          ）。ごみ箱へ送る操作はできません。
        </InfoBar>
      )}
      <ListState
        loading={false}
        error={null}
        empty={pv.copies === 0}
        emptyText="片付けられる写しはありません。"
      >
        <div className={s.row}>
          <Text weight="semibold">
            片付ける写しを選んでください（{n(sel.size)} 件を選択中・
            {bytes(selBytes)}）
          </Text>
          <Button
            size="small"
            onClick={() =>
              setSel(
                new Set(
                  allCopies
                    .filter((c) => !cautionOf(c.rel_path))
                    .map((c) => c.file_id),
                ),
              )
            }
          >
            注意の無い写しをすべて選ぶ
          </Button>
          <Button
            size="small"
            onClick={() => setSel(new Set(allCopies.map((c) => c.file_id)))}
          >
            すべて選ぶ
          </Button>
          <Button
            size="small"
            disabled={!sel.size}
            onClick={() => setSel(new Set())}
          >
            選ぶのをやめる
          </Button>
        </div>
        <div
          style={{
            maxHeight: 320,
            overflow: "auto",
            border: `1px solid ${tokens.colorNeutralStroke2}`,
            borderRadius: 4,
            padding: "4px 8px",
          }}
          tabIndex={0}
          role="region"
          aria-label="写しの一覧"
        >
          {pv.items.map((g) => (
            <div
              key={g.group_id}
              role="group"
              aria-label={`中身が同じファイル：${g.name}`}
              style={{
                padding: "6px 0",
                borderBottom: `1px solid ${tokens.colorNeutralStroke3}`,
              }}
            >
              <div
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: 6,
                  fontSize: 13,
                  minHeight: 32,
                }}
                title={g.rep}
              >
                <LockClosedRegular
                  aria-hidden
                  style={{ flexShrink: 0, margin: "0 9px" }}
                />
                <Badge appearance="tint" color="success" size="small">
                  残す 1 件（選べません）
                </Badge>
                <span className={s.path}>{g.rep}</span>
              </div>
              {(
                g.copy_items ??
                g.copies.map((c) => ({ file_id: -1, rel_path: c, size: 0 }))
              ).map((c) => (
                <div
                  key={c.rel_path}
                  style={{
                    display: "flex",
                    alignItems: "center",
                    gap: 4,
                    fontSize: 13,
                  }}
                  title={c.rel_path}
                >
                  <Checkbox
                    checked={sel.has(c.file_id)}
                    disabled={c.file_id < 0}
                    onChange={(_, d) => {
                      const nx = new Set(sel);
                      if (d.checked) nx.add(c.file_id);
                      else nx.delete(c.file_id);
                      setSel(nx);
                    }}
                    aria-label={`写し ${c.rel_path} を片付ける`}
                  />
                  <span className={s.path} style={{ flex: 1, minWidth: 0 }}>
                    写し：{c.rel_path}
                  </span>
                  {sens.has(c.file_id) && (
                    <b className={s.danger} style={{ whiteSpace: "nowrap" }} title={sens.get(c.file_id)}>
                      注意：見られる人が限られていそう
                    </b>
                  )}
                  {cautionOf(c.rel_path) && (
                    <b className={s.danger} style={{ whiteSpace: "nowrap" }}>
                      注意：{cautionOf(c.rel_path)}
                    </b>
                  )}
                  <span
                    style={{
                      color: tokens.colorNeutralForeground3,
                      whiteSpace: "nowrap",
                    }}
                  >
                    {c.size ? bytes(c.size) : ""}
                  </span>
                </div>
              ))}
            </div>
          ))}
          {pv.total > pv.items.length && (
            <Text size={200}>
              ほか {n(pv.total - pv.items.length)}{" "}
              組（先に表示中のものを片付けてから、もう一度選んでください）
            </Text>
          )}
        </div>
        {pv.items.some((g) => g.copies.some((c) => cautionOf(c))) && (
          <InfoBar
            intent="warning"
            title="ほかの人の個人フォルダやバックアップの写しが含まれています"
          >
            「注意」の付いた写しは、持ち主に断ってから選んでください。「注意の無い写しをすべて選ぶ」で、それ以外だけを選べます。
          </InfoBar>
        )}
        <RadioGroup
          value={mode}
          onChange={(_, d) => setMode(d.value as "trash" | "purge")}
          aria-label="片付け方（選んでください）"
        >
          <Radio
            value="trash"
            disabled={!pv.trash_available}
            label="ごみ箱へ送る（ごみ箱から元に戻せます。Digger の取り消しでは戻せません）"
          />
          <Radio
            value="purge"
            label="完全に削除する（取り消せません。対象の件数を入力して確かめます）"
          />
        </RadioGroup>
        <div className={s.row}>
          <Button
            icon={<DeleteRegular />}
            disabled={
              !mode ||
              !sel.size ||
              act.busy ||
              runningJob ||
              blocked ||
              (mode === "trash" && !pv.trash_available)
            }
            onClick={async () => {
              setRes(null);
              const r = await act.run(() =>
                call<Preflight>("trash_dups_plan", {
                  mode,
                  verify: true,
                  file_ids: [...sel],
                }),
              );
              if (r) setPf(r);
            }}
          >
            選んだ写し {n(sel.size)}{" "}
            件の準備をする（対象の一覧を保存。まだ消しません）
          </Button>
        </div>
      </ListState>
      <ErrorBar text={act.error} />
      {pf && (
        <div
          className={s.card}
          style={{
            borderColor:
              mode === "purge" ? tokens.colorPaletteRedBorder2 : undefined,
          }}
        >
          <PreflightView pf={pf} />
          <Text weight="semibold">
            対象はあなたが選んだ写し {n(pf.confirm_count)}{" "}
            件だけです。選ばなかった写しと、残す 1 件はそのまま残ります。
          </Text>
          {pf.target_list_files && pf.target_list_files.length > 0 && (
            <Text size={200}>
              対象の一覧を保存しました：
              <span className={s.mono}>
                {pf.target_list_files.map((f) => f.path).join("、")}
              </span>
            </Text>
          )}
          <div className={s.row}>
            <Button
              appearance="primary"
              className={st.dangerBtn}
              disabled={!pf.can_execute || act.busy || runningJob || blocked}
              onClick={() => {
                setTyped("");
                setAsk(true);
              }}
            >
              写し {n(pf.confirm_count)} 件を{word}
            </Button>
            <Button
              disabled={act.busy}
              onClick={async () => {
                const r = await act.run(() => discardExec(pf));
                if (r) {
                  setPf(null);
                  if (r.changed) {
                    setRes(REDO_TEXT.execution_changed);
                    onChanged();
                  }
                }
              }}
            >
              やめる（準備を破棄）
            </Button>
          </div>
        </div>
      )}
      {res && <InfoBar intent="info">{res}</InfoBar>}
      {done && <ExecutionDetailView id={done} onChanged={() => onChanged()} />}
      <ConfirmDialog
        open={ask && Boolean(pf)}
        title={
          mode === "trash"
            ? "写しをごみ箱へ送りますか"
            : "写しを完全に削除しますか（取り消せません）"
        }
        confirmLabel={`写し ${n(pf?.confirm_count)} 件を${word}`}
        danger
        busy={act.busy}
        disabled={mode === "purge" && Number(typed) !== pf?.confirm_count}
        onCancel={() => setAsk(false)}
        onConfirm={async () => {
          if (!pf) return;
          setAsk(false);
          const params =
            mode === "trash"
              ? { execution_id: pf.execution_id, ...tokOf(pf), confirm: true }
              : { execution_id: pf.execution_id, ...tokOf(pf), confirm_count: Number(typed) };
          const r = await act.run(() => runExec("trash_dups", params));
          if (r?.code && REDO_TEXT[r.code]) {
            // 状態が変わった（r29 中2）：何も動かしていない。結果を消して一覧を読み直す
            setPf(null);
            setRes(r.text);
            onChanged();
            return;
          }
          if (r) {
            setDone(pf.execution_id);
            setPf(null);
            setRes(
              r.text ??
                (mode === "trash"
                  ? "ごみ箱へ送りました。戻すときはごみ箱から元に戻してください。"
                  : "完全に削除しました。"),
            );
            onChanged(pf.execution_id);
          }
        }}
      >
        <Text>
          残す 1 件と中身がまったく同じ写し {n(pf?.confirm_count)} 件を
          {mode === "trash" ? "ごみ箱へ送ります" : "完全に削除します"}。残す 1
          件はそのままです。直前に中身をもう一度照らし合わせ、一致しないものは
          {mode === "trash" ? "送りません" : "消しません"}。
        </Text>
        {mode === "trash" ? (
          <Text weight="semibold">
            ごみ箱へ送ったものは、Digger
            の「取り消し」では戻せません。ごみ箱から元に戻してください。
          </Text>
        ) : (
          <>
            <Text weight="semibold" className={s.danger}>
              完全削除は取り消せません。ごみ箱にも入りません。
            </Text>
            <Field
              label={`確かめのため、対象の件数（${n(pf?.confirm_count)}）を数字で入力してください`}
            >
              <Input
                value={typed}
                onChange={(_, d) => setTyped(d.value)}
                inputMode="numeric"
              />
            </Field>
          </>
        )}
      </ConfirmDialog>
    </div>
  );
}

/* ------------------------------------------------------------------ 画面 */

export function ExecuteScreen() {
  const s = useCommon();
  const session = useApp((x) => x.session);
  const version = useApp((x) => x.version);
  const refresh = useApp((x) => x.refresh);
  const [list, setList] = useState<{
    items: ExecBrief[];
    interrupted: number[];
  } | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [tab, setTab] = useState("organize");
  const [open, setOpen] = useState<number | null>(null);
  const load = useCallback(() => {
    call<{ items: ExecBrief[]; interrupted: number[] }>("execution_list")
      .then((r) => {
        setList(r);
        setErr(null);
      })
      .catch((e) => setErr(userMessage(e)));
  }, []);
  useEffect(load, [load, version]);
  const blocked = Boolean(session?.execution_blocked);
  const changed = () => {
    load();
    void refresh();
  };
  const interrupted = (list?.items ?? []).filter(
    (x) => x.status === "interrupted",
  );
  const history = (list?.items ?? []).filter((x) => x.status !== "planned");
  return (
    <div className={s.page + " dg-execute"}>
      <div className="dg-page-heading">
        <h1 className={s.h2}>実行</h1>
        <Text className={s.muted} size={200}>ファイルを操作する前に事前確認を行います。</Text>
      </div>
      {blocked && (
        <InfoBar intent="error" title="この対象フォルダでは実行できません">
          {(session?.root_risks ?? []).map((r) => r.message).join("。")}
          。もっと下のフォルダを調べた調査で実行してください。
        </InfoBar>
      )}
      {interrupted.map((x) => (
        <div
          key={x.id}
          className={s.card}
          style={{
            borderColor: tokens.colorPaletteDarkOrangeBorder2,
            borderWidth: 2,
          }}
        >
          <Text weight="semibold">
            途中で止まった実行があります：#{x.id} {execTitle(x)}
          </Text>
          <Text size={200}>
            {x.kind !== "undo" && x.pending_undo != null
              ? `途中で止まったため、一部だけが行われた状態です。この実行の取り消し（#${x.pending_undo}）も途中で止まっているため、続きは行えません。「取り消しの続きをする」で元に戻してください。自動では再開しません。`
              : "途中で止まったため、一部だけが行われた状態です。「続きを実行」か「取り消す」を選んでください。自動では再開しません。"}
          </Text>
          <ExecutionDetailView id={x.id} onChanged={changed} />
        </div>
      ))}
      <ErrorBar text={err} />
      <TabList
        selectedValue={tab}
        onTabSelect={(_, d) => setTab(String(d.value))}
        aria-label="実行の種類"
      >
        <Tab value="organize">整理</Tab>
        <Tab value="quarantine">隔離</Tab>
        <Tab value="dups">重複</Tab>
        <Tab value="history">実行履歴（{n(history.length)}）</Tab>
      </TabList>
      <div className={s.col}>
        {tab === "organize" && (
          <OrganizeSection blocked={blocked} onChanged={changed} />
        )}
        {tab === "quarantine" && (
          <QuarantineSection blocked={blocked} onChanged={changed} />
        )}
        {tab === "dups" && (
          <TrashDupsSection blocked={blocked} onChanged={changed} />
        )}
        {tab === "history" && (
          <ListState
            loading={list === null && !err}
            error={null}
            empty={history.length === 0}
            emptyText="まだ実行していません。"
          >
            <Table size="small" aria-label="過去の実行" style={{ tableLayout: "fixed" }}>
              <TableHeader>
                <TableRow>
                  <TableHeaderCell style={{ width: 50 }}>番号</TableHeaderCell>
                  <TableHeaderCell style={{ width: 200 }}>種類</TableHeaderCell>
                  <TableHeaderCell>置いた先</TableHeaderCell>
                  <TableHeaderCell style={{ width: 130 }}>状態</TableHeaderCell>
                  <TableHeaderCell style={{ width: 100 }}>
                    ファイル
                  </TableHeaderCell>
                  <TableHeaderCell style={{ width: 160 }}>
                    始めた日時
                  </TableHeaderCell>
                  <TableHeaderCell style={{ width: 90 }}>詳細</TableHeaderCell>
                </TableRow>
              </TableHeader>
              <TableBody>
                {history.map((x) => (
                  <TableRow key={x.id} aria-selected={open === x.id}>
                    <TableCell>#{x.id}</TableCell>
                    <TableCell>{execTitle(x)}</TableCell>
                    <TableCell style={{ overflow: "hidden" }}>
                      {/* 長い場所は切って、全体はツールチップで（列が重ならないように） */}
                      <span
                        className={s.path}
                        title={x.dest_root ?? ""}
                        style={{ display: "block", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}
                      >
                        {x.dest_root ?? "—"}
                      </span>
                    </TableCell>
                    <TableCell>{EXEC_STATUS_LABEL[x.status]}</TableCell>
                    <TableCell>{n(x.files_done)} 件</TableCell>
                    <TableCell>{dt(x.started_at)}</TableCell>
                    <TableCell>
                      <Button
                        size="small"
                        onClick={() => setOpen(open === x.id ? null : x.id)}
                        aria-label={`実行 #${x.id} の詳細`}
                      >
                        {open === x.id ? "閉じる" : "開く"}
                      </Button>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
            {open && (
              <div className={s.card} style={{ marginTop: 8 }}>
                <ExecutionDetailView id={open} onChanged={changed} />
              </div>
            )}
          </ListState>
        )}
      </div>
    </div>
  );
}
