import {
  Badge,
  Button,
  Checkbox,
  Dialog,
  DialogBody, DialogActions, Input,
  DialogContent,
  DialogSurface,
  DialogTitle,
  Dropdown,
  Field,
  Menu,
  MenuItem,
  MenuList,
  MenuPopover,
  MenuTrigger,
  Option,
  Radio,
  RadioGroup,
  Spinner,
  Tab,
  TabList,
  Text,
  makeStyles,
  tokens,
} from "@fluentui/react-components";
import {
  AddRegular, SearchRegular, SettingsRegular, InfoRegular, DismissRegular,
  TextBulletListSquareRegular, ListRegular,
  ArrowExportRegular,
  ArrowMaximizeRegular,
  ArrowMinimizeRegular,
  ArrowSyncRegular,
  CheckmarkCircleRegular,
  ChevronDownRegular,
  ChevronRightRegular,
  CopyRegular,
  DeleteRegular,
  DocumentRegular,
  EditRegular,
  FolderRegular,
  MoreHorizontalRegular,
  SkipForwardTabRegular,
  SplitVerticalRegular,
  ArrowUndoRegular,
  ArrowMoveRegular,
  ArrowRightRegular,
  WarningRegular,
} from "@fluentui/react-icons";
import { type ReactNode, type CSSProperties, useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { FileIcon, FolderIcon } from "../components/FileIcons";
import { ApiError, call, readView, userMessage, viewPage, views } from "../api/client";
import type { CheckFile, CheckPage, Paged, PlanBrief, PlanDetail, PlanFile, PlanItem, PlanLevel, PlanNode, PlanQuestion, PlanQuestions, PlanRule } from "../api/types";
import { ConfirmDialog, ErrorBar, InfoBar, ListState, useAction, useCommon } from "../components/common";
import { usePreference } from "../components/DisplaySettings";
import { NameAndFolder } from "../components/FileBrowser";
import { FilePanel } from "../components/FilePanel";
import { type PagedList, usePaged } from "../components/usePaged";
import { type TableNavigation, VirtualTable } from "../components/VirtualTable";
import { JOB_KIND_LABEL, KIND_LABEL, NODE_STATUS_LABEL, levelName, depthOf, planShape, PLAN_RULE_LABEL, PLAN_STATUS_LABEL, bytes, dt, n, plain, rootPersonalText, unanalyzedLabel } from "../lib/format";
import { PLAN_BLOCKING_JOBS, callOrJob, samePlan, useApp } from "../store";
import { RenameDialog } from "./groupDialogs";
import { AxesEditor, NamingKit, NodePicker, RejectDialog } from "./planParts";

import { AiPlanDialog } from "./AiPlanDialog";
import { FolderOutput } from "./FolderOutput";
import { OutputRatio, planTotal } from "../components/OutputRatio";
import { PlanMethod, PlanStart } from "./PlanStart";
import { DuplicateReview } from "./DuplicateReview";
import { scanAndAnalyze } from "./Survey";

function folderOf(path?: string | null) {
  return path?.includes("/") ? path.slice(0, path.lastIndexOf("/")) : "直下";
}

const useStyles = makeStyles({
  split: { display: "grid", gridTemplateColumns: "minmax(0, 1.3fr) minmax(360px, 1fr)", gap: "12px", alignItems: "start" },
  panel: {
    backgroundColor: tokens.colorNeutralBackground1,
    border: `1px solid ${tokens.colorNeutralStroke2}`,
    borderRadius: tokens.borderRadiusMedium,
    padding: "12px 14px",
    display: "flex",
    flexDirection: "column",
    gap: "8px",
    minWidth: 0,
  },
  two: { display: "flex", flexDirection: "column", minWidth: 0, lineHeight: "18px" },
  sub: { fontSize: tokens.fontSizeBase200, color: tokens.colorNeutralForeground3, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" },
  strong: { fontWeight: tokens.fontWeightSemibold, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" },
  tree: {
    border: `1px solid ${tokens.colorNeutralStroke2}`,
    borderRadius: tokens.borderRadiusMedium,
    backgroundColor: tokens.colorNeutralBackground1,
    padding: "6px",
    overflow: "auto",
    maxHeight: "560px",
    minWidth: 0,
  },
  treeBtn: {
    display: "flex",
    boxSizing: "border-box",
    width: "100%",
    alignItems: "center",
    gap: "7px",
    border: "none",
    background: "transparent",
    textAlign: "start",
    padding: "7px 8px",
    borderRadius: tokens.borderRadiusSmall,
    cursor: "pointer",
    fontFamily: "inherit",
    fontSize: tokens.fontSizeBase300,
    color: tokens.colorNeutralForeground1,
    ":hover": { backgroundColor: tokens.colorNeutralBackground1Hover },
    ":focus-visible": { outline: `2px solid ${tokens.colorStrokeFocus2}` },
  },
  treeSel: { backgroundColor: tokens.colorBrandBackground2, boxShadow: `inset 2px 0 ${tokens.colorCompoundBrandStroke}` },
  statusPending: { color: tokens.colorNeutralForeground2 },
});

const statusColor: Record<string, "informative" | "success" | "danger" | "subtle"> = {
  pending: "informative",
  approved: "success",
  rejected: "danger",
  skipped: "subtle",
};

function NodeStatus({ node }: { node: PlanNode }) {
  return (
    <Badge appearance={node.status === "pending" ? "outline" : "tint"} color={statusColor[node.status]} size="small">
      {NODE_STATUS_LABEL[node.status]}
      {node.status === "rejected" && node.reject ? `：${node.reject.label}` : ""}
    </Badge>
  );
}

/** 直したところをすぐ反映する（F13：名前の変更などのたびに「再提案」を押させない）。 */
/**
 * ファイルを今あるフォルダ（node_id）か新しく作るフォルダ（new_folder）へまとめて移す（N23。整理の担当の plan_move_files）。
 * まだ plan_move_files が無い版では、今あるフォルダへは 1 件ずつ plan_move_file で移す。
 */
async function moveFiles(
  planId: number,
  ids: number[],
  target: { node_id: number } | { new_folder: { name: string; parent_node_id?: number } },
): Promise<{ moved: number; target_path: string }> {
  try {
    return await call<{ moved: number; target_path: string }>("plan_move_files", { plan_id: planId, file_ids: ids, ...target });
  } catch (e) {
    if (!(e instanceof ApiError) || e.code !== "unknown_method") throw e;
    if (!("node_id" in target)) throw new ApiError("unknown_method", "この版では、新しいフォルダを作って移すことはまだできません。今あるフォルダを選んでください");
    for (const id of ids) await call("plan_move_file", { plan_id: planId, file_id: id, node_id: target.node_id });
    return { moved: ids.length, target_path: "" };
  }
}

async function applyFixNow(planId: number): Promise<void> {
  await call("plan_reproposal", { plan_id: planId });
}

/* ------------------------------------------------------------------ フォルダを直す操作（L18） */

const FIX_ACTIONS: { reason: string; label: string; icon?: JSX.Element }[] = [
  { reason: "unclear_name", label: "名前を変える", icon: <EditRegular /> },
  { reason: "wrong_files", label: "ファイルを入れ替える", icon: <ArrowMoveRegular /> },
  { reason: "same_as_other", label: "ほかのフォルダとまとめる" },
  { reason: "too_fine", label: "このフォルダは要らない（上にまとめる）" },
  { reason: "too_coarse", label: "もっと分ける" },
  { reason: "other", label: "そのほか（メモを残す）" },
];

/** 定期の記録（月報・日報など回ごとに増える記録）の回の印。古い版の扱いはしない（いちばん新しいものの印も出さない） */
function RecordMark({ r }: { r?: PlanItem["record"] }) {
  if (!r) return null;
  return (
    <span title={r.text} style={{ fontWeight: 400, color: tokens.colorNeutralForeground3 }}>
      （定期の記録・{n(r.order)} 回目／全 {n(r.count)} 回）
    </span>
  );
}

/* ------------------------------------------------------------------ ファイル 1 件：なぜここか・移す・開く */

/** 「なぜここに置くか」を 1 件ずつ文にする（Q12。材料は整理の担当の check_reason・フォルダの理由と、まとまり・中身の分類）。 */
function whyLines(f: PlanFile): string[] {
  const out: string[] = [];
  // 整理の担当が付けた 1 文があれば、それを先に（最後の置き場所について書いてある）
  if (f.why_here) {
    out.push(/[。）]$/.test(f.why_here) ? f.why_here : `${f.why_here}。`);
    if (f.record?.text && !f.why_here.includes(f.record.text)) out.push(/[。）]$/.test(f.record.text) ? f.record.text : `${f.record.text}。`);
    const groups = (f.groups ?? []).filter((g) => g.status !== "dismissed" && g.status !== "candidate" && g.kind !== "term");
    for (const g of groups.slice(0, 2)) out.push(`${KIND_LABEL[g.kind] ?? g.kind}のまとまり「${g.name}」の仲間です。`);
    return out;
  }
  if (f.source === "user") out.push("あなたがこのフォルダへ移しました。");
  if (f.action === "dup_copy") out.push("ほかのファイルと中身がまったく同じなので、整理先には 1 件だけ置きます。");
  if (f.leave_reason_text) out.push(f.leave_reason_text);
  const groups = (f.groups ?? []).filter((g) => g.status !== "dismissed" && g.status !== "candidate" && g.kind !== "term");
  for (const g of groups.slice(0, 2)) out.push(`${KIND_LABEL[g.kind] ?? g.kind}のまとまり「${g.name}」の仲間です。`);
  const last = f.path_nodes[f.path_nodes.length - 1];
  if (last?.basis?.text) out.push(`置くフォルダ「${last.name}」：${plain(last.basis.text)}`);
  if (f.placed_without_text) out.push(`中身を読めなかったため（${unanalyzedLabel(f.unanalyzed_reason)}）、名前・日付・種類だけで置き場所を決めました。`);
  return out;
}

export function PlanFileDetail({
  planId,
  fileId,
  editable,
  deepest,
  onMoved,
  showBody = true,
}: {
  planId: number;
  fileId: number;
  editable: boolean;
  deepest: number;
  onMoved: (m: string) => void;
  showBody?: boolean;
}) {
  const s = useCommon();
  const [f, setF] = useState<PlanFile | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [pick, setPick] = useState(false);
  const act = useAction();
  useEffect(() => {
    let current = true;
    setF(null);
    setErr(null);
    call<PlanFile>("plan_file", { plan_id: planId, file_id: fileId }).then(
      data => { if (current) setF(data); },
      e => { if (current) setErr(userMessage(e)); },
    );
    return () => { current = false; };
  }, [planId, fileId]);
  if (err) return <ErrorBar text={err} title="このファイルの置き場所を読めませんでした" />;
  if (!f) return <Spinner size="tiny" label="読み込んでいます…" labelPosition="after" />;
  const why = whyLines(f);
  return (
    <div className={s.col} aria-label={`「${f.name}」の置き場所`}>
      <div className="dg-detail-name">
        <strong>{f.name}</strong>
        {editable && f.action === "place" && (
          <Button size="small" icon={<ArrowMoveRegular />} onClick={() => setPick(true)}>別のフォルダへ移す…</Button>
        )}
      </div>
      <div className="dg-paths">
        <span>いまの場所</span><div>{f.rel_path}</div>
        <span>整理後の場所</span>
        <div className="dg-after">{f.action === "place" ? f.dest_path : f.action === "dup_copy" ? "重複の写しとして元の場所に残す" : "元の場所に残す"}</div>
      </div>
      {f.renamed && <Text size={200}>同じフォルダに同じ名前のファイルがあるため、名前を「{f.dest_name}」にして置きます。</Text>}
      {f.action === "dup_copy" && f.dup_rep && <Text size={200}>「{f.dup_rep.rel_path}」と中身がまったく同じです。</Text>}
      {f.needs_check && (
        <InfoBar intent="warning" title="要確認：置き場所に自信がありません">
          {f.why_here ? "下の「なぜここに置くか」を読み、" : `${plain(f.check_reason).replace(/^要確認：/, "").replace(/。$/, "") || "近い資料に寄せた、確かさの低い置き方です"}。`}違っていたら「別のフォルダへ移す」で直せます。
        </InfoBar>
      )}
      <div className="dg-detail-why">
        <strong>なぜここに置くか</strong>
        <div>{why[0] || "理由の記録がありません。"}</div>
        {why.length > 1 && <details>
          <summary>関連するまとまり・手がかり（{n(why.length - 1)}）</summary>
          <ul>{why.slice(1).map((line, i) => <li key={i}>{line}</li>)}</ul>
        </details>}
      </div>
      <ErrorBar text={act.error} />
      {showBody && <FilePanel fileId={f.file_id} showGroups={false} showPath={false} />}
      <NodePicker
        open={pick}
        planId={planId}
        level={deepest}
        title={`「${f.name}」の移し先のフォルダ`}
        confirmLabel="ここへ移す"
        busy={act.busy}
        error={act.error}
        onCancel={() => setPick(false)}
        onPick={async (x) => {
          const r = await act.run(() => call("plan_move_file", { plan_id: planId, file_id: f.file_id, node_id: x.id }));
          if (r) {
            setPick(false);
            onMoved(`「${f.name}」を「${x.rel_path}」へ移しました（この整理案だけの変更です。ファイルはまだ動かしていません）。`);
          }
        }}
        onNewFolder={
          deepest === 0
            ? async (name, parent) => {
                const r = await act.run(() => moveFiles(planId, [f.file_id], { new_folder: { name, ...(parent ? { parent_node_id: parent.id } : {}) } }));
                if (r) {
                  setPick(false);
                  onMoved(`新しいフォルダ「${r.target_path || name}」を作り、「${f.name}」を移しました（この整理案だけの変更です。ファイルはまだ動かしていません）。`);
                }
              }
            : undefined
        }
      />
    </div>
  );
}

/** フォルダ構成と承認画面のどちらでも、開いた一覧の順で前後の文書を確認する。 */
function usePlanFileDialog(
  plan: PlanBrief, files: PagedList<PlanItem>, editable: boolean, onChanged?: (message: string) => void,
) {
  const [file, setFile] = useState<number | null>(null);
  const [position, setPosition] = useState(0);
  const closeFile = useCallback(() => setFile(null), []);
  const openFile = (item: PlanItem, index: number) => {
    setPosition(index);
    setFile(item.file_id);
    files.ensure(Math.max(0, index - 1), Math.min((files.total ?? 1) - 1, index + 1));
  };
  const step = (delta: number) => {
    const item = files.get(position + delta);
    if (item) openFile(item, position + delta);
  };
  const fileTable = useRef<TableNavigation>(null);
  const backToList = () => {
    closeFile();
    requestAnimationFrame(() => fileTable.current?.focusRow(position));
  };
  const dialog = file !== null && <Dialog open onOpenChange={(_, d) => { if (!d.open) backToList(); }}>
    <DialogSurface style={{ maxWidth: 820, width: "94vw" }}><DialogBody>
      <DialogTitle>ファイルの詳細</DialogTitle>
      <DialogContent key={file}><PlanFileDetail planId={plan.id} fileId={file} editable={editable} deepest={plan.style ? 0 : depthOf(plan)}
        onMoved={m => { closeFile(); onChanged?.(m); }} /></DialogContent>
      <DialogActions className="dg-footer" style={{ gridColumn: "1 / -1" }}>
        <Button size="small" disabled={!files.get(position - 1)} onClick={() => step(-1)}>前のファイル</Button>
        <span aria-live="polite">{n(position + 1)} / {n(files.total ?? 0)}</span>
        <Button size="small" disabled={!files.get(position + 1)} onClick={() => step(1)}>次のファイル</Button>
        <div className="dg-spacer" />
        <Button onClick={backToList}>閉じる</Button>
      </DialogActions>
    </DialogBody></DialogSurface>
  </Dialog>;
  return { file, fileTable, openFile, closeFile, dialog };
}

/* ------------------------------------------------------------------ フォルダ 1 つの詳細 */

function NodeDetail(props: { node: PlanNode; plan: PlanDetail; editable: boolean; onFix: (reason: string) => void; onUnreject: () => void; onChanged: (m: string) => void; busy: boolean }) {
  const s = useCommon();
  const st = useStyles();
  const nd = props.node;
  const [checks, setChecks] = useState<number | null>(null);
  // まとめて移す（N23）：チェックを付けたファイル → 「選んだ N 件を別のフォルダへ移す」→ 移し先を選ぶ
  const [picked, setPicked] = useState<Map<number, string>>(new Map());
  const [movePick, setMovePick] = useState(false);
  const moveAct = useAction();
  const files = usePaged<PlanItem>(
    (offset, limit) => call<Paged<PlanItem>>("plan_node_files", { node_id: nd.id, recursive: true, sort: "record", offset, limit }),
    [nd.id, props.plan.updated_at],
  );
  const { file, fileTable, openFile, closeFile, dialog } = usePlanFileDialog(props.plan, files, props.editable, props.onChanged);
  useEffect(() => {
    closeFile();
    setPicked(new Map());
    if (typeof nd.check_files_desc === "number") {
      setChecks(nd.check_files_desc);
      return;
    }
    setChecks(null);
    call<CheckPage>("plan_check_files", { plan_id: nd.plan_id, node_id: nd.id, limit: 1 })
      .then((r) => setChecks(r.total))
      .catch(() => setChecks(null));
  }, [nd.id, nd.plan_id, nd.check_files_desc, props.plan.updated_at, closeFile]);
  return (
    <div className={st.panel} aria-label="選んだフォルダの詳細">
      <div className={s.row + " dg-approval-title"}>
        <FolderIcon open />
        <h3 className={s.h3} title={levelName(nd.level)}>{nd.rel_path}</h3>
        <NodeStatus node={nd} />
        {checks !== null && checks > 0 && (
          <Badge appearance="tint" color="warning" icon={<WarningRegular />}>
            要確認のファイル {n(checks)} 件
          </Badge>
        )}
        {nd.over_cap && (
          <Badge appearance="outline" color="warning">
            じかに並ぶファイルが多い
          </Badge>
        )}
      </div>
      {nd.over_cap && nd.over_cap_text && <InfoBar intent="warning">{nd.over_cap_text}。</InfoBar>}
      <div className="dg-group-evidence" aria-label="このフォルダの理由">{plain(nd.basis.text)}</div>
      <div className={s.kv}>
        <Text size={200} className={s.muted}>
          中のファイル
        </Text>
        <Text size={200}>
          {n(nd.desc_files)} 件（下のフォルダの分も含む。このフォルダにじかに置くのは {n(nd.direct_files)} 件）
        </Text>
        {Boolean(nd.dup_copies) && (
          <>
            <Text size={200} className={s.muted}>
              置かない写し
            </Text>
            <Text size={200}>{n(nd.dup_copies)} 件（ほかと中身がまったく同じ。1 件だけ置きます）</Text>
          </>
        )}
        {Boolean(nd.basis.unanalyzed_files) && (
          <>
            <Text size={200} className={s.muted}>
              中身を読めずに置くもの
            </Text>
            <Text size={200}>{n(nd.basis.unanalyzed_files)} 件（名前・日付・種類で置きます）</Text>
          </>
        )}
        {Boolean(nd.basis.user_moved_files) && (
          <>
            <Text size={200} className={s.muted}>
              あなたが移したファイル
            </Text>
            <Text size={200}>{n(nd.basis.user_moved_files)} 件</Text>
          </>
        )}
      </div>
      {nd.basis.group?.sources && nd.basis.group.sources.length > 0 && (
        <Text size={200}>もとのまとまり：{nd.basis.group.sources.map((x) => `${KIND_LABEL[x.kind] ?? x.kind_label}「${x.name}」`).join("、")}</Text>
      )}
      {nd.changed && <InfoBar intent="warning">{nd.changed.text}</InfoBar>}
      {nd.reject && (
        <InfoBar intent="warning" title={`直す予定：${nd.reject.label}`}>
          {nd.reject.name ? `新しい名前「${nd.reject.name}」。` : ""}
          {nd.reject.target ? `相手「${nd.reject.target.rel_path}」。` : ""}
          {nd.reject.text ?? ""}
          {nd.reject.reason === "other" ? "このフォルダは「直す予定」のまま残ります。" : "上の「直したところを反映する」で反映します。"}
        </InfoBar>
      )}
      {props.editable && (
        <div className={s.col} style={{ gap: 4 }}>
          <div className={s.row} role="group" aria-label="このフォルダを直す">
            {nd.status === "rejected" ? (
              <Button size="small" icon={<ArrowUndoRegular />} disabled={props.busy} onClick={props.onUnreject}>
                直す予定を取り下げる
              </Button>
            ) : (
              FIX_ACTIONS.filter((a) => !(a.reason === "too_fine" && nd.value === "_other")).map((a) => (
                <Button key={a.reason} size="small" icon={a.icon} onClick={() => props.onFix(a.reason)}>
                  {a.label}
                </Button>
              ))
            )}
          </div>
        </div>
      )}
      <Text size={200} weight="semibold">
        中のファイル（{n(nd.desc_files)} 件）
      </Text>
      {props.editable && picked.size > 0 && (
        <div className={s.row + " dg-node-actions"}>
          <Button size="small" icon={<ArrowMoveRegular />} disabled={moveAct.busy} onClick={() => setMovePick(true)}>
            選んだ {n(picked.size)} 件を別のフォルダへ移す…
          </Button>
          <Button size="small" appearance="subtle" onClick={() => setPicked(new Map())}>
            選ぶのをやめる
          </Button>
        </div>
      )}
      {moveAct.busy && <Spinner size="tiny" label="移しています…" labelPosition="after" />}
      <ErrorBar text={moveAct.error} />
      <VirtualTable
        ariaLabel="このフォルダに置くファイル"
        list={files}
        getKey={(f) => f.file_id}
        activeKey={file}
        rowHeight={44}
        height={300}
        emptyText="このフォルダに置くファイルはありません。"
        onOpen={openFile} navigationRef={fileTable}
        columns={[
          ...(props.editable
            ? [
                {
                  key: "pick",
                  header: "選ぶ",
                  width: "44px",
                  render: (f: PlanItem) =>
                    f.action === "place" ? (
                      <Checkbox
                        checked={picked.has(f.file_id)}
                        aria-label={`${f.dest_name} を選ぶ`}
                        onClick={(e) => e.stopPropagation()}
                        onChange={(_, d) => {
                          const nx = new Map(picked);
                          if (d.checked) nx.set(f.file_id, f.dest_name);
                          else nx.delete(f.file_id);
                          setPicked(nx);
                        }}
                      />
                    ) : null,
                },
              ]
            : []),
          {
            key: "d",
            header: "置く名前／いまの場所",
            width: "minmax(0, 1fr)",
            render: (f) => (
              <div className={st.two} title={`${f.dest_path ?? ""}\nいまの場所：${f.rel_path}`}>
                <span className={st.strong}>
                  {f.dest_name}
                  <RecordMark r={f.record} />
                  {f.needs_check ? <span style={{ color: tokens.colorPaletteDarkOrangeForeground1 }}>（要確認）</span> : null}
                </span>
                <span className={st.sub}>{f.why_here ? f.why_here : `いま：${f.rel_path}`}</span>
              </div>
            ),
          },
        ]}
      />
      {dialog}
      <NodePicker
        open={movePick}
        planId={nd.plan_id}
        level={props.plan.style ? 0 : depthOf(props.plan)}
        title={`選んだ ${n(picked.size)} 件の移し先のフォルダ`}
        excludeId={nd.id}
        confirmLabel={`${n(picked.size)} 件をここへ移す`}
        busy={moveAct.busy}
        error={moveAct.error}
        onCancel={() => setMovePick(false)}
        onPick={async (x) => {
          const r = await moveAct.run(() => moveFiles(nd.plan_id, [...picked.keys()], { node_id: x.id }));
          if (r) {
            setMovePick(false);
            setPicked(new Map());
            props.onChanged(`${n(r.moved)} 件を「${x.rel_path}」へ移しました（この整理案だけの変更です。ファイルはまだ動かしていません）。`);
          }
        }}
        onNewFolder={
          props.plan.style
            ? async (name, parent) => {
                const r = await moveAct.run(() => moveFiles(nd.plan_id, [...picked.keys()], { new_folder: { name, ...(parent ? { parent_node_id: parent.id } : {}) } }));
                if (r) {
                  setMovePick(false);
                  setPicked(new Map());
                  props.onChanged(`新しいフォルダ「${r.target_path || name}」を作り、${n(r.moved)} 件を移しました（この整理案だけの変更です。ファイルはまだ動かしていません）。`);
                }
              }
            : undefined
        }
      >
        <Text size={200}>移すファイル：{[...picked.values()].slice(0, 5).join("、")}{picked.size > 5 ? ` ほか ${n(picked.size - 5)} 件` : ""}</Text>
      </NodePicker>
    </div>
  );
}

/* ------------------------------------------------------------------ 要確認のファイルの一覧（F12） */

function CheckList({ planId, level, lastLevel, plan, onChanged }: { planId: number; level: number; lastLevel: number; plan: PlanDetail; onChanged: (m: string) => void }) {
  const s = useCommon();
  const st = useStyles();
  const [sel, setSel] = useState<number | null>(null);
  const list = usePaged<CheckFile>(
    (offset, limit) => call<CheckPage>("plan_check_files", { plan_id: planId, level, last_level: lastLevel, offset, limit }),
    [planId, level, plan.updated_at],
  );
  return (
    <div className={st.split}>
      <div className={s.col}>
        <Text size={200}>
          置き場所に自信がないファイルです。1 件ずつ選んで「なぜここか」を読み、違っていれば「別のフォルダへ移す」で直してください。合っていれば、そのままで構いません。
        </Text>
        <VirtualTable
          ariaLabel="要確認のファイル"
          list={list}
          getKey={(x) => x.file_id}
          activeKey={sel}
          rowHeight={64}
          height={480}
          emptyText="この段に要確認のファイルはありません。"
          onOpen={(x) => setSel(x.file_id)}
          columns={[
            {
              key: "f",
              header: "ファイル／整理後の場所",
              width: "minmax(0, 1fr)",
              render: (x) => (
                <div style={{ display: "flex", flexDirection: "column", minWidth: 0 }}>
                  <NameAndFolder name={x.name} relPath={x.dest_path} />
                  {x.why && (
                    <span style={{ fontSize: 12, color: tokens.colorPaletteDarkOrangeForeground1, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }} title={x.why}>
                      {x.why}
                    </span>
                  )}
                </div>
              ),
            },
          ]}
        />
      </div>
      <div className={st.panel}>
        {sel !== null ? (
          <PlanFileDetail
            planId={planId}
            fileId={sel}
            editable={plan.status !== "executed"}
            deepest={plan.style ? 0 : depthOf(plan)}
            onMoved={(m) => {
              setSel(null);
              onChanged(m);
            }}
          />
        ) : (
          <Text className={s.muted}>左の一覧からファイルを選ぶ（クリックか Enter）と、なぜここに置くかと本文の冒頭を出します。</Text>
        )}
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ 1 段ずつの確認 */

function LevelReview({ plan, onChanged }: { plan: PlanDetail; onChanged: (msg?: string) => void }) {
  const s = useCommon();
  const st = useStyles();
  const version = useApp((x) => x.version);
  const firstOpen = Math.max(
    1,
    plan.level_states.findIndex((l) => l.counts.pending > 0 || l.counts.rejected > 0) + 1 || depthOf(plan),
  );
  const [level, setLevel] = useState(firstOpen);
  const [status, setStatus] = useState("any");
  const [sort, setSort] = useState("tree");
  const [sel, setSel] = useState<PlanNode | null>(null);
  const [fix, setFix] = useState<string | null>(null);
  const [skipAsk, setSkipAsk] = useState(false);
  const [checkAsk, setCheckAsk] = useState(false);
  const [view, setView] = useState<"folders" | "checks">("folders");
  const [checks, setChecks] = useState<number | null>(null);
  const [seen, setSeen] = useState<Record<string, boolean>>({});
  const act = useAction();
  const editable = plan.status !== "executed" && !(plan.style === "external" && plan.stale);
  const deepest = depthOf(plan);
  useEffect(() => {
    if (level > deepest) setLevel(deepest);
  }, [plan, level, deepest]);
  const list = usePaged<PlanNode>(
    (offset, limit) =>
      call<PlanLevel>("plan_level", {
        plan_id: plan.id,
        level,
        offset,
        limit,
        sort,
        order: sort === "desc_files" ? "desc" : "asc",
        status: status === "any" ? undefined : status,
      }),
    [plan.id, level, status, sort, version, plan.updated_at],
  );
  useEffect(() => {
    setSel(null);
    setView("folders");
  }, [plan.id, level]);
  useEffect(() => {
    setChecks(null);
    call<CheckPage>("plan_check_files", { plan_id: plan.id, level, last_level: deepest, limit: 1 })
      .then((r) => setChecks(r.total))
      .catch(() => setChecks(null));
  }, [plan.id, level, deepest, plan.updated_at]);
  // 選んだ行の最新を反映
  useEffect(() => {
    if (!sel) return;
    const cur = list.loaded().find((x) => x.id === sel.id);
    if (cur && cur !== sel) setSel(cur);
  });
  const active = list.total ? (sel?.level === level ? sel : list.get(0) ?? null) : null;
  const ls = plan.level_states[level - 1];
  const deeperNodes = plan.level_states.slice(level).reduce((a, l) => a + l.counts.pending, 0);
  const seenKey = `${plan.id}:${level}:${plan.updated_at}`;
  const firstPending = plan.level_states.find((l) => l.counts.pending > 0)?.level ?? null;
  const blockedBy = ls?.approve_blocked_by_level ?? firstPending;

  const approve = async () => {
    setCheckAsk(false);
    const r = await act.run(() => call<{ approved: number; rejected_left: number; plan_status: string }>("plan_approve_level", { plan_id: plan.id, level }));
    if (r) {
      onChanged(
        `${levelName(level)}の ${n(r.approved)} 個を承認しました。` +
          (r.rejected_left ? `「直す予定」の ${n(r.rejected_left)} 個は承認していません。` : "") +
          (r.plan_status === "approved" ? "すべてのフォルダを確かめ終わりました。実行へ進めます。" : ""),
      );
      if (level < deepest && r.plan_status !== "approved") setLevel(level + 1);
    }
  };
  const askApprove = () => {
    if (checks && checks > 0 && !seen[seenKey]) setCheckAsk(true);
    else void approve();
  };
  const skip = async () => {
    const r = await act.run(() => call<{ skipped: number; plan_status: string }>("plan_skip_rest", { plan_id: plan.id, level }));
    setSkipAsk(false);
    if (r) onChanged(`${levelName(level + 1)}から下の ${n(r.skipped)} 個のフォルダの確認を省略しました（承認として記録します）。`);
  };
  const unreject = async (nd: PlanNode) => {
    const r = await act.run(() => call("plan_unreject", { node_id: nd.id }));
    if (r) onChanged("「直す予定」を取り下げました。");
  };

  return (
    <div className={s.col + " dg-approval"}>
      <TabList className="dg-tabs dg-level-tabs" size="small" selectedValue={level} onTabSelect={(_, d) => setLevel(Number(d.value))} aria-label="フォルダの段">
        {plan.level_states.map((l) => (
          <Tab key={l.level} value={l.level} aria-label={`${levelName(l.level)}（${n(l.total)} 個・${l.counts.pending ? `まだ見ていない ${n(l.counts.pending)}` : l.counts.rejected ? `直す予定 ${n(l.counts.rejected)}` : "確かめ済み"}）`}>
            <span className="dg-level-name">{levelName(l.level)}</span>
            <span className="dg-level-short">{n(l.level)} 段目</span>
            <span className="dg-level-count">{n(l.total)} 個</span>
            {l.counts.rejected > 0 && <span className="dg-attention">直す予定 {n(l.counts.rejected)}</span>}
            {!l.counts.rejected && !l.counts.pending && <CheckmarkCircleRegular aria-label="確かめ済み" />}
          </Tab>
        ))}
      </TabList>
      {ls && (
        <div className="dg-review">
          <div className="dg-command">
            <strong>承認 {n(ls.counts.approved)} / {n(ls.total)}</strong>
            <progress max={Math.max(1, ls.total)} value={ls.counts.approved + ls.counts.skipped} aria-label="承認と省略の進み具合" />
            <small>未確認 {n(ls.counts.pending)}　直す予定 {n(ls.counts.rejected)}
              {!!ls.counts.skipped && `　省略 ${n(ls.counts.skipped)}`}</small>
            {!!ls.over_cap && <small className="dg-attention">目安（{n(ls.cap)} 件）を超えるフォルダ {n(ls.over_cap)} 個</small>}
          </div>
          {editable && (ls.counts.pending > 0 || level < deepest) && (
            <div className="dg-review-actions">
              {/* 全部確かめた段では、0 個の承認ボタンは出さない（N15） */}
              {ls.counts.pending > 0 && (
                <Button appearance="primary" icon={<CheckmarkCircleRegular />} disabled={!ls.can_approve || act.busy} onClick={askApprove}
                  aria-label={`この段のまだ見ていない ${n(ls.counts.pending)} 個を承認`}>
                  未確認の {n(ls.counts.pending)} 個を承認
                </Button>
              )}
              {level < deepest && <Button size="small" icon={<SkipForwardTabRegular />} title={ls.skip_blocked_reason ? levelPlain(ls.skip_blocked_reason) : undefined}
                disabled={!ls.can_skip_rest || act.busy} onClick={() => setSkipAsk(true)}>
                これより下の段の確認を省略
              </Button>}
              <Text size={200} className={s.muted}>
                {ls.approve_blocked_reason && ls.counts.pending
                  ? blockedBy !== null && blockedBy !== level
                    ? `まだ承認できません：${levelName(blockedBy)}に、まだ見ていないフォルダがあります。上から順に承認してください。`
                    : `まだ承認できません：${levelPlain(ls.approve_blocked_reason)}。`
                  : ""}
                {level < deepest && !ls.counts.pending && ls.skip_blocked_reason && levelPlain(ls.skip_blocked_reason)}
              </Text>
              {ls.approve_blocked_reason && ls.counts.pending > 0 && blockedBy !== null && blockedBy !== level && (
                <Button size="small" appearance="primary" onClick={() => setLevel(blockedBy)}>
                  先に{levelName(blockedBy)}を見る
                </Button>
              )}
            </div>
          )}
          <ErrorBar text={act.error} />
        </div>
      )}
      <div className="dg-level-tools">
        <TabList size="small" selectedValue={view} onTabSelect={(_, d) => setView(d.value as "folders" | "checks")} aria-label="見るもの">
          <Tab value="folders">フォルダ（{n(ls?.total)} 個）</Tab>
          <Tab value="checks" onClick={() => setSeen({ ...seen, [seenKey]: true })}>
            要確認のファイル（{checks === null ? "…" : `${n(checks)} 件`}）
          </Tab>
        </TabList>
        {view === "folders" && (
          <div className="dg-level-filters">
            <Dropdown
              size="small"
              aria-label="状態で絞る"
              value={{ any: "すべての状態", pending: "まだ見ていない", approved: "承認", rejected: "直す予定", skipped: "確認を省略" }[status]}
              selectedOptions={[status]}
              onOptionSelect={(_, d) => { setStatus(String(d.optionValue)); setSel(null); }}
            >
              <Option value="any">すべての状態</Option>
              <Option value="pending">まだ見ていない</Option>
              <Option value="approved">承認</Option>
              <Option value="rejected">直す予定</Option>
              <Option value="skipped">確認を省略</Option>
            </Dropdown>
            <Dropdown
              size="small"
              aria-label="並べ方"
              value={{ tree: "整理後の形の順", rel_path: "名前の順", desc_files: "ファイルの多い順", status: "状態の順" }[sort]}
              selectedOptions={[sort]}
              onOptionSelect={(_, d) => { setSort(String(d.optionValue)); setSel(null); }}
            >
              <Option value="tree">整理後の形の順</Option>
              <Option value="rel_path">名前の順</Option>
              <Option value="desc_files">ファイルの多い順</Option>
              <Option value="status">状態の順</Option>
            </Dropdown>
          </div>
        )}
      </div>
      {view === "checks" ? (
        <CheckList planId={plan.id} level={level} lastLevel={deepest} plan={plan} onChanged={(m) => onChanged(m)} />
      ) : (
        <div className={st.split + " dg-approval-split"}>
          <div className={s.col}>
            <VirtualTable
              ariaLabel={`${levelName(level)}の一覧`}
              list={list}
              getKey={(x) => x.id}
              activeKey={active?.id ?? null}
              rowHeight={48}
              height="100%"
              emptyText="この条件のフォルダはありません。"
              onOpen={(x) => setSel(x)}
              columns={[
                {
                  key: "p",
                  header: "整理後の場所と理由",
                  width: "minmax(0, 1fr)",
                  render: (x) => (
                    <div className={st.two} title={`${x.rel_path}\n${plain(x.basis.text)}`}>
                      <span className={st.strong}>
                        {x.rel_path}
                        {x.check_files_desc ? (
                          <span className="dg-attention" style={{ fontWeight: 400 }}>（要確認 {n(x.check_files_desc)} 件）</span>
                        ) : null}
                      </span>
                      <span className={st.sub}>
                        {x.changed ? `【${x.changed.text}】` : ""}
                        {plain(x.basis.text)}
                      </span>
                    </div>
                  ),
                },
                {
                  key: "d",
                  header: <><span className="dg-review-total">中のファイル（下のフォルダの分も含む）</span>
                    <span className="dg-review-count" title="下のフォルダの分も含む">配下の件数</span></>,
                  wrapHeader: true,
                  width: "var(--dg-level-total, 132px)",
                  align: "end",
                  render: (x) => (
                    <span style={{ display: "flex", flexDirection: "column", alignItems: "flex-end", lineHeight: "16px" }}>
                      <span>{n(x.desc_files)} 件</span>
                      {x.over_cap && (
                        <span style={{ color: tokens.colorPaletteDarkOrangeForeground1, fontSize: 12 }} title={x.over_cap_text ?? undefined}>
                          じかに {n(x.direct_files)} 件・多い
                        </span>
                      )}
                    </span>
                  ),
                },
                { key: "s", header: "状態", width: "92px", render: (x) => <NodeStatus node={x} /> },
              ]}
            />
            {deeperNodes > 0 && (
              <Text size={200} className={s.muted}>
                この下の段に、まだ見ていないフォルダが {n(deeperNodes)} 個あります。
              </Text>
            )}
          </div>
          <div className="dg-approval-inspector" key={active?.id}>
            {active ? (
              <NodeDetail
                node={active}
                plan={plan}
                editable={editable}
                busy={act.busy}
                onFix={(reason) => setFix(reason)}
                onUnreject={() => void unreject(active)}
                onChanged={(m) => onChanged(m)}
              />
            ) : (
              <div className={s.card}>
                <Text className={s.muted}>{list.loading ? "フォルダを読み込んでいます…" : "表示できるフォルダがありません。絞り込み条件を変更してください。"}</Text>
              </div>
            )}
          </div>
        </div>
      )}
      <RejectDialog
        open={fix !== null}
        initialReason={fix ?? "unclear_name"}
        node={active}
        planId={plan.id}
        deepest={plan.style ? 0 : deepest}
        onCancel={() => setFix(null)}
        onDone={async (m, reason) => {
          setFix(null);
          if (reason !== "other") {
            const r = await act.run(() => applyFixNow(plan.id));
            onChanged(r === undefined ? m : m.replace(/（.*）$/, "") + "整理案に反映しました。");
          } else onChanged(m);
        }}
      />
      <ConfirmDialog
        open={checkAsk}
        title={`要確認のファイルが ${n(checks)} 件あります`}
        confirmLabel="見ずに承認する"
        cancelLabel="やめる"
        busy={act.busy}
        onCancel={() => setCheckAsk(false)}
        onConfirm={() => void approve()}
      >
        <Text>
          {levelName(level)}には、置き場所に自信がない「要確認」のファイルが <b>{n(checks)} 件</b>あります。人事・契約など大事な資料が違う場所に置かれていないか、承認の前に見ることをおすすめします。
        </Text>
        <Button
          appearance="primary"
          onClick={() => {
            setCheckAsk(false);
            setView("checks");
            setSeen({ ...seen, [seenKey]: true });
          }}
          style={{ alignSelf: "flex-start" }}
        >
          要確認の {n(checks)} 件を見てから承認する
        </Button>
        <Text size={200}>「見ずに承認する」を選んでも、ファイルにはまだ何もしません。実行の前に見直せます。</Text>
      </ConfirmDialog>
      <ConfirmDialog
        open={skipAsk}
        title="これより下の段の確認を省略しますか"
        confirmLabel={`${levelName(level + 1)}から下の確認を省略する`}
        busy={act.busy}
        onCancel={() => setSkipAsk(false)}
        onConfirm={() => void skip()}
      >
        <Text>
          {levelName(level)}はどれも中のファイル（下のフォルダの分も含む）が 1 フォルダの目安（{n(ls?.cap)} 件）以下です。{levelName(level + 1)}から下の、まだ見ていないフォルダ {n(deeperNodes)}{" "}
          個を、確かめずに承認として扱います（「確認を省略」と記録し、後から見直せます）。
        </Text>
        <Text size={200}>ファイルには何もしません。整理案の記録が変わるだけです。</Text>
      </ConfirmDialog>
    </div>
  );
}

/* ------------------------------------------------------------------ 仮想プレビュー */

const TREE_PAGE_SIZE = 150;
const PREVIEW_PAGE_SIZE = 100;

function treeParams(plan_id: number, node_id?: number, offset = 0, q = "", sort = "tree") {
  return { plan_id, node_id, offset, limit: TREE_PAGE_SIZE, q, sort };
}

// 最初に表示する案の番号が分かるときだけ、一覧・詳細・ツリー・配置を並行して読み始める。
// 表示する案は必ず plan_list の結果から決める。失敗時の再試行とエラー表示は各欄が担当する。
function startPreview() {
  const { session, folderSelection, job } = useApp.getState();
  if (job || views.peek("plan_list")) return;
  const plan_id = folderSelection?.planId ?? session?.extensions?.plan?.first_id;
  if (plan_id == null) return;
  void readView<PlanDetail>("plan_detail", { plan_id }).catch(() => undefined);
  void readView("plan_tree", treeParams(plan_id)).catch(() => undefined);
  if (!folderSelection) {
    void readView("plan_destinations", {
      plan_id, recursive: false, q: "", filter: "all", sort: "dest", offset: 0, limit: PREVIEW_PAGE_SIZE,
    }).catch(() => undefined);
  }
}

function TreeLevel(props: {
  planId: number;
  parentId: number | null;
  depth: number;
  selectedId: number | null;
  focusedId: number | null;
  onFocus: (id: number) => void;
  onSelect: (n: PlanNode) => void;
  expandedIds: ReadonlySet<number>;
  onToggle: (id: number) => void;
  version: string;
  scope: PlanNode[];
  onCheck?: (node: PlanNode) => void;
  stale?: boolean;
  onReview?: (node: PlanNode) => void;
  sort: string;
  query?: string;
}) {
  const st = useStyles();
  const [items, setItems] = useState<PlanNode[] | null>(null);
  const [offset, setOffset] = useState(0);
  const [more, setMore] = useState(false);
  const [total, setTotal] = useState(0);
  const [err, setErr] = useState<string | null>(null);
  useLayoutEffect(() => {
    let current = true;
    setErr(null);
    type Branch = { children: PlanNode[]; total: number };
    const show = (r: Branch) => {
      if (!current) return;
      setMore(false);
      setItems(prev => offset ? [...(prev ?? []), ...r.children] : r.children);
      setTotal(r.total);
    };
    const page = viewPage<Branch>("plan_tree", treeParams(props.planId, props.parentId ?? undefined, offset, props.query, props.sort));
    if (page instanceof Promise) {
      if (!offset) setItems(null);
      setMore(true);
      page.then(show).catch((e) => { if (current) setErr(userMessage(e)); });
    } else show(page);
    return () => { current = false; };
  }, [props.planId, props.parentId, props.version, props.query, props.sort, offset]);
  if (err) return <Text style={{ color: tokens.colorPaletteRedForeground1, paddingLeft: props.depth * 16 }}>{err}</Text>;
  if (!items) return <Spinner size="extra-tiny" style={{ paddingLeft: props.depth * 16 }} />;
  if (!items.length && props.query) return <div className="dg-none">一致するフォルダはありません。</div>;
  return (
    <ul role={props.depth === 0 ? "tree" : "group"} aria-label={props.depth === 0 ? "整理後のフォルダ" : undefined} style={{ listStyle: "none", margin: 0, padding: 0 }}>
      {items.map((x) => {
        const hasKids = !props.query && (x.child_count ?? 0) > 0;
        const isOpen = props.expandedIds.has(x.id);
        const inherited = props.scope.some(p => x.rel_path.startsWith(p.rel_path + "/"));
        const checked = inherited || props.scope.some(p => p.id === x.id);
        const partial = !checked && props.scope.some(p => p.rel_path.startsWith(x.rel_path + "/"));
        const toggle = () => props.onToggle(x.id);
        const sample = !isOpen && props.onCheck && x.child_examples?.length
          ? x.child_examples.join("、") + ((x.child_count ?? 0) > x.child_examples.length ? " ほか" : "") : "";
        return (
          <li key={x.id} role="treeitem" aria-label={x.name}
            aria-expanded={hasKids ? isOpen : undefined} aria-selected={props.selectedId === x.id}
            tabIndex={props.focusedId === x.id || (props.focusedId === null && !props.depth && items[0].id === x.id) ? 0 : -1}
            onFocus={(e) => { if (e.target === e.currentTarget) props.onFocus(x.id); }}
            onKeyDown={(e) => {
              if (e.target !== e.currentTarget) return;
              const item = e.currentTarget;
              const visible = Array.from(item.closest('[role="tree"]')?.querySelectorAll<HTMLElement>('[role="treeitem"]') ?? []);
              const index = visible.indexOf(item);
              switch (e.key) {
                case "ArrowDown": visible[index + 1]?.focus(); break;
                case "ArrowUp": visible[index - 1]?.focus(); break;
                case "Home": visible[0]?.focus(); break;
                case "End": visible.at(-1)?.focus(); break;
                case "ArrowRight":
                  if (hasKids && !isOpen) toggle();
                  else if (isOpen) item.querySelector<HTMLElement>('[role="treeitem"]')?.focus();
                  break;
                case "ArrowLeft":
                  if (isOpen) toggle();
                  else item.parentElement?.closest<HTMLElement>('[role="treeitem"]')?.focus();
                  break;
                case "Enter":
                case " ": props.onSelect(x); break;
                default: return;
              }
              e.preventDefault();
            }}
          >
            <div className={`${st.treeBtn} ${props.selectedId === x.id ? st.treeSel : ""}`}
              style={{ "--branch-indent": `calc(${props.depth} * var(--dg-indent, 16px))`, paddingLeft: props.onCheck ? undefined : 5 + props.depth * 16 } as CSSProperties}
              data-included={checked || undefined} data-sample={!!sample || undefined}
              onClick={(e) => { e.currentTarget.parentElement?.focus(); props.onSelect(x); }}
              onDoubleClick={hasKids ? toggle : undefined}>
              {props.onCheck && <input type="checkbox" className="dg-node-check" aria-label={x.rel_path + " を出力対象にする"}
                ref={el => { if (el) el.indeterminate = partial; }} checked={checked} disabled={props.stale || inherited || !x.desc_files}
                title={props.stale ? "整理案を作り直してから選択できます" : inherited ? "親フォルダの選択に含まれます" : "下の階層を含めて選択"}
                onClick={e => e.stopPropagation()} onDoubleClick={e => e.stopPropagation()} onChange={() => props.onCheck?.(x)} />}
              {hasKids ? <button type="button" tabIndex={-1} className="digger-explorer-chevron"
                title={isOpen ? "折りたたむ" : "下の階層を開く"} aria-expanded={isOpen}
                aria-label={x.name + (isOpen ? " を折りたたむ" : " を展開")}
                onDoubleClick={e => e.stopPropagation()} onClick={(e) => {
                e.stopPropagation();
                e.currentTarget.closest<HTMLElement>('[role="treeitem"]')?.focus();
                toggle();
              }}>
                {isOpen ? <ChevronDownRegular /> : <ChevronRightRegular />}
              </button> : <span className="digger-explorer-chevron" aria-hidden />}
              <FolderIcon open={isOpen} />
              <span className="digger-explorer-folder-name" title={x.rel_path + (sample ? "\n" + sample : "")}>
                {props.query ? marked(x.rel_path, [props.query.normalize("NFKC").replaceAll("\\", "/").toLowerCase()]) : x.name}
                {x.status === "rejected" && "（直す予定）"}
              </span>
              <span className="dg-folder-count" title={`下の階層を含めて ${n(x.desc_files)} 件（直下 ${n(x.direct_files)} 件）`}>
                {n(x.desc_files)}
              </span>
              {(x.check_files_desc ?? 0) > 0 && (props.onReview ?
                <button className="dg-check-count" type="button" title="下の階層を含め、要確認だけを表示"
                  aria-label={`${x.rel_path}の要確認 ${n(x.check_files_desc ?? 0)} 件を表示`}
                  onDoubleClick={e => e.stopPropagation()} onClick={e => {
                    e.stopPropagation();
                    props.onReview?.(x);
                  }}>{n(x.check_files_desc ?? 0)}</button>
                : <span className="dg-attention">要確認 {n(x.check_files_desc ?? 0)}</span>)}
              {props.onReview && !x.check_files_desc && <span className="dg-count-empty" aria-hidden>–</span>}
              {sample && <small className="dg-child-examples" title={sample}>{sample}</small>}
            </div>
            {hasKids && isOpen && (
              <TreeLevel
                planId={props.planId}
                parentId={x.id}
                depth={props.depth + 1}
                selectedId={props.selectedId}
                focusedId={props.focusedId}
                onFocus={props.onFocus}
                onSelect={props.onSelect}
                expandedIds={props.expandedIds}
                onToggle={props.onToggle}
                version={props.version}
                scope={props.scope} stale={props.stale} onCheck={props.onCheck} sort={props.sort} onReview={props.onReview}
              />
            )}
          </li>
        );
      })}
      {total > items.length && <li style={{ fontSize: 12, paddingLeft: props.depth * 16 }}><Button size="small" disabled={more} onClick={() => setOffset(items.length)}>続きを表示（残り {n(total - items.length)} 個）</Button></li>}
    </ul>
  );
}

type PreviewSel = { kind: "node"; node: PlanNode } | { kind: "leave" } | { kind: "dup_copy" };

/** 幅や大文字小文字をそろえて探し、強調表示には元のファイル名を使う。 */
function marked(text: string, terms: string[]) {
  if (!terms.length || !text) return text;
  const starts: number[] = [];
  let key = "";
  for (const match of text.matchAll(/\P{M}\p{M}*|\p{M}+/gu)) {
    const folded = match[0].normalize("NFKC").toLowerCase();
    key += folded;
    for (let i = 0; i < folded.length; i++) starts.push(match.index!);
  }
  const matches: [number, number][] = [];
  for (const term of terms) {
    if (!term) continue;
    for (let i = key.indexOf(term); i !== -1; i = key.indexOf(term, i + term.length)) {
      let end = i + term.length;
      while (end < key.length && starts[end] === starts[end - 1]) end++;
      matches.push([starts[i], starts[end] ?? text.length]);
    }
  }
  if (!matches.length) return text;
  const parts = [];
  let end = 0;
  for (const [i, j] of matches.sort((a, b) => a[0] - b[0] || b[1] - a[1])) {
    if (end >= j) continue;
    if (end < i) parts.push(text.slice(end, i));
    parts.push(<mark key={j}>{text.slice(Math.max(i, end), j)}</mark>);
    end = j;
  }
  return [...parts, text.slice(end)];
}

/** 長い名前でも末尾の版・拡張子を見分けられるように、途中だけを省く。 */
function PlacementName({ name, terms }: { name: string; terms: string[] }) {
  const hit = marked(name, terms);
  if (typeof hit !== "string") return <strong className="dg-filename">{hit}</strong>;
  const chars = Array.from(name);
  const tail = chars.length > 12 ? Math.min(10, Math.ceil(chars.length / 3)) : 0;
  return <strong className="dg-filename">{tail ?
    <><span>{chars.slice(0, -tail).join("")}</span><span>{chars.slice(-tail).join("")}</span></> : name}</strong>;
}

/** 表示中の範囲と同じ条件で、同じ確認理由の資料をまとめて選んで読む。 */
function ReasonPicker({ params, onSelect, onClose }: {
  params: Record<string, unknown>; onSelect: (reason: string) => void; onClose: () => void;
}) {
  type Row = { reason: string; count: number };
  const [q, setQ] = useState("");
  const [query, setQuery] = useState("");
  useEffect(() => {
    const timer = window.setTimeout(() => setQuery(q.trim()), 180);
    return () => window.clearTimeout(timer);
  }, [q]);
  const list = usePaged<Row>((offset, limit) => call<Paged<Row>>("plan_destinations", {
    ...params, reasons_only: true, reason: undefined, reason_q: query, offset, limit,
  }), [JSON.stringify(params), query]);
  return <Dialog open onOpenChange={(_, d) => { if (!d.open) onClose(); }}>
    <DialogSurface style={{ maxWidth: 760, width: "94vw" }}><DialogBody>
      <DialogTitle>要確認の理由</DialogTitle>
      <DialogContent>
        <div style={{ display: "grid", gap: 12, minWidth: 0 }}>
          <Text>表示中の範囲で件数が多い順です。理由を選ぶと、該当する資料だけを表示します。</Text>
          <Input type="search" contentBefore={<SearchRegular />} placeholder="確認理由を検索" aria-label="確認理由を検索"
            maxLength={1000} value={q} onChange={(_, d) => setQ(d.value)} />
          <VirtualTable ariaLabel="確認理由と件数" list={list} getKey={r => r.reason} onOpen={r => onSelect(r.reason)}
            height="min(46vh, 390px)" rowHeight={56} emptyText="一致する理由がありません。"
            columns={[
              { key: "why", header: "確認理由", width: "minmax(0, 1fr)", render: r =>
                <div className="dg-reason-text" title={plain(r.reason)}>{plain(r.reason)}</div> },
              { key: "count", header: "該当ファイル", width: "106px", align: "end",
                render: r => <strong className="dg-attention">{n(r.count)} 件</strong> },
            ]} />
        </div>
      </DialogContent>
      <DialogActions><Button onClick={onClose}>閉じる</Button></DialogActions>
    </DialogBody></DialogSurface>
  </Dialog>;
}

const defaultWidths = { normal: 31, full: 50 };
function readWidths() {
  try {
    const value = JSON.parse(localStorage.getItem("digger.planWidths") ?? "null");
    if ([value?.normal, value?.full].every(x => Number.isInteger(x) && x >= 19 && x <= 58)) {
      return { normal: Number(value.normal), full: Number(value.full) };
    }
  } catch { /* 設定が読めないときは既定の幅で表示 */ }
  return defaultWidths;
}

function PreviewPane({ plan, compact, fullscreen, onCloseFullscreen, locked, onChanged }: {
  plan: PlanBrief;
  compact?: boolean;
  fullscreen?: boolean;
  onCloseFullscreen?: () => void;
  locked?: boolean;
  onChanged?: (m: string) => void;
}) {
  const s = useCommon();
  const st = useStyles();
  const [sel, setSel] = useState<PreviewSel | null>(null);
  const [recursive, setRecursive] = useState(false);
  const ver = `${plan.updated_at}`;
  const selection = useApp(x => x.folderSelection);
  const updateSelection = useApp(x => x.setFolderSelection);
  const scope = !compact && selection && samePlan(selection, plan) ? selection.folders : [];
  const setScope = (folders: PlanNode[]) => updateSelection(folders.length ? {
    planId: plan.id, updatedAt: plan.updated_at, folders,
  } : null);
  const [previewScope, setPreviewScope] = useState(scope.length > 0);
  const scoped = previewScope && scope.length > 0;
  const scopeIds = scoped ? scope.map(x => x.id) : undefined;
  const scopeKey = scopeIds?.join(",");
  const [folderQ, setFolderQ] = useState("");
  const [treeQuery, setTreeQuery] = useState("");
  const [treeSort, setTreeSort] = useState("tree");
  const [dense, setDense] = usePreference("digger.planDense");
  const [widths, setWidths] = useState(readWidths);
  const [resizing, setResizing] = useState(false);
  const widthKey = fullscreen ? "full" : "normal";
  const folderWidth = widths[widthKey];
  useLayoutEffect(() => {
    // ドラッグ中の連続書き込みを避け、離した直後に画面を閉じても最後の幅を残す。
    if (compact || resizing || widths === defaultWidths) return;
    try { localStorage.setItem("digger.planWidths", JSON.stringify(widths)); } catch { /* 今回のみ */ }
  }, [compact, resizing, widths]);
  const setWidth = (width: number) => {
    const bounded = Math.min(58, Math.max(19, Math.round(width)));
    setWidths(prev => prev[widthKey] === bounded ? prev : { ...prev, [widthKey]: bounded });
  };
  const explorerRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const timer = window.setTimeout(() => {
      setTreeQuery(folderQ.trim());
      setFocused(null);
    }, 200);
    return () => window.clearTimeout(timer);
  }, [folderQ]);
  const [output, setOutput] = useState(false);
  const [duplicates, setDuplicates] = useState(false);
  const [fix, setFix] = useState<string | null>(null);
  const [picked, setPicked] = useState(new Map<number, string>());
  const [move, setMove] = useState(false);
  const [moveFolder, setMoveFolder] = useState(false);
  const [q, setQ] = useState("");
  const [search, setSearch] = useState("");
  const terms = search.normalize("NFKC").toLowerCase().replaceAll("\\", "/").split(/\s+/).filter(Boolean);
  const findRef = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (compact) return;
    const find = (e: KeyboardEvent) => {
      if (!(e.metaKey || e.ctrlKey) || e.altKey || e.shiftKey || e.key.toLowerCase() !== "f" || !findRef.current) return;
      const dialog = document.activeElement?.closest("[role=dialog]");
      if (dialog && !dialog.contains(findRef.current)) return;
      e.preventDefault();
      findRef.current.focus();
      findRef.current.select();
    };
    window.addEventListener("keydown", find);
    return () => window.removeEventListener("keydown", find);
  }, [compact]);
  const [view, setView] = useState("all");
  const [reason, setReason] = useState("");
  const [showReasons, setShowReasons] = useState(false);
  const [sort, setSort] = useState("dest");
  const act = useAction();
  const node = sel?.kind === "node" ? sel.node : null;
  const placed = !sel || !!node;
  const editable = plan.status !== "executed" && !plan.stale && !locked;
  const totals = (plan as PlanDetail).attention;
  const count = scope.reduce((sum, x) => sum + x.desc_files, 0);
  const [focused, setFocused] = useState<number | null>(null);
  const [expandedIds, setExpandedIds] = useState<Set<number>>(new Set());
  const toggle = (id: number) => setExpandedIds(current => {
    const next = new Set(current);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    return next;
  });
  useEffect(() => {
    const timer = window.setTimeout(() => setSearch(q.trim()), 220);
    return () => window.clearTimeout(timer);
  }, [q]);
  const params = { plan_id: plan.id, node_id: node?.id, node_ids: scopeIds, recursive, q: search, filter: view, sort,
    reason: view === "check" && reason ? reason : undefined };
  const leaf = node && (!node.child_count || !recursive);
  const showOrigin = dense && leaf;
  const files = usePaged<PlanItem>(
    (offset, limit) => {
      if (compact) return Promise.resolve({ total: 0, items: [] });
      if (sel && sel.kind !== "node") return viewPage<Paged<PlanItem>>("plan_unplaced", { plan_id: plan.id, action: sel.kind, offset, limit });
      return viewPage<Paged<PlanItem>>("plan_destinations", { ...params, offset, limit });
    },
    [plan.id, sel?.kind, node?.id, scopeKey, recursive, ver, search, view, sort, compact, reason],
    PREVIEW_PAGE_SIZE,
  );
  const selectMatches = async () => {
    if (!files.total || files.total > 1000) return;
    const page = await act.run(() => call<Paged<PlanItem>>("plan_destinations", { ...params, limit: 1000 }));
    if (page?.items.length && page.total === page.items.length) {
      setPicked(new Map(page.items.map(f => [f.file_id, f.rel_path])));
    }
  };
  const { file, fileTable, openFile, closeFile, dialog } = usePlanFileDialog(plan, files, editable && !scoped, onChanged);
  const pick = (where: PreviewSel | null, selected = false) => {
    setPreviewScope(selected);
    setSel(where);
    closeFile();
    setView("all");
    setReason("");
    setQ("");
    setSearch("");
    setRecursive(true);
  };
  const selectFolder = (x: PlanNode) => {
    if (scope.some(y => x.rel_path.startsWith(y.rel_path + "/"))) return;
    const next = scope.some(y => y.id === x.id) ? scope.filter(y => y.id !== x.id) :
      [...scope.filter(y => !y.rel_path.startsWith(x.rel_path + "/")), x];
    setScope(next);
    pick(null, !!next.length);
  };
  const clearScope = () => {
    setScope([]);
    if (scoped) pick(null);
  };
  const place = async (target: Parameters<typeof moveFiles>[2]) => {
    const res = await act.run(() => callOrJob<{ moved: number; target_path: string }>("plan_move_files", {
      plan_id: plan.id, plan_version: plan.updated_at, file_ids: [...picked.keys()], background: true, ...target,
    }, { onJob: () => { setMove(false); if (fullscreen) onCloseFullscreen?.(); } }));
    if (!res) return;
    setMove(false);
    if ("cancelled" in res) {
      onChanged?.("配置変更を止めました。整理案は変わっていません。");
      return;
    }
    setPicked(new Map());
    onChanged?.(`${n(res.value.moved)} 件の配置を「${res.value.target_path}」に変更しました。原本は動いていません。`);
  };
  const placeFolder = async (parent: PlanNode | null) => {
    if (!node) return;
    const res = await act.run(() => callOrJob<{ moved: number; target_path: string }>("plan_move_branch", {
      plan_id: plan.id, node_id: node.id, parent_node_id: parent?.id ?? null, plan_version: plan.updated_at,
    }, { onJob: () => { setMoveFolder(false); if (fullscreen) onCloseFullscreen?.(); } }));
    if (!res) return;
    setMoveFolder(false);
    onChanged?.("cancelled" in res ? "配置変更を止めました。整理案は変わっていません。" :
      `「${res.value.target_path}」に ${n(res.value.moved)} 件をまとめて配置しました。原本は動いていません。`);
  };
  const outputRatio = <OutputRatio label={scope.length ? "選択した出力範囲" : "整理案全体の出力"}
    total={planTotal(plan)} included={scope.length ? count : plan.items.place} />;
  const tree = (
    <div className={compact ? st.tree : "digger-explorer-sidebar"}>
      {!compact && <div className="dg-tree-head">
        <div className="dg-tree-tools">
          <Input type="search" contentBefore={<SearchRegular />} aria-label="整理後のフォルダ名を検索"
            maxLength={1000} placeholder="フォルダを検索" value={folderQ} onChange={(_, d) => setFolderQ(d.value)} />
          <select aria-label="フォルダの並べ方" value={treeSort} title="フォルダの並べ方"
            onChange={e => { setTreeSort(e.currentTarget.value); setFocused(null); }}>
            <option value="tree">標準順</option><option value="check">要確認順</option>
            <option value="files">件数順</option><option value="name">名前順</option>
          </select>
        </div>
        <div className="dg-roots">
        <button className={`${st.treeBtn} ${!sel && !scoped ? st.treeSel : ""}`} aria-pressed={!sel && !scoped}
          aria-label={`すべての配置 ${n(plan.items.place)} 件`} onClick={() => pick(null)}>
          <FolderRegular /><span>すべて<span className="dg-long-label">の配置</span></span> <b style={{ marginLeft: "auto" }}>{n(plan.items.place)}</b>
        </button>
        {scope.length > 0 &&
          <button className={`${st.treeBtn} ${scoped ? st.treeSel : ""}`} aria-pressed={scoped}
            aria-label={`出力対象のみ ${n(count)} 件`} onClick={() => pick(null, true)}>
            <ArrowExportRegular /><span>出力対象<span className="dg-long-label">のみ</span></span> <b style={{ marginLeft: "auto" }}>{n(count)}</b>
          </button>}
        </div>
        <div className="dg-tree-legend" aria-hidden>
          <span>出力</span><span>フォルダ名</span><span>件数</span><span>要確認</span>
        </div>
      </div>}
      <div className="dg-tree-scroll">
      <TreeLevel
        key={treeSort + ":" + treeQuery} query={treeQuery} sort={treeSort} planId={plan.id} parentId={null} depth={0} selectedId={node?.id ?? null}
        focusedId={focused} onFocus={setFocused} onSelect={x => pick({ kind: "node", node: x })}
        onReview={compact ? undefined : x => { pick({ kind: "node", node: x }); setView("check"); }}
        expandedIds={expandedIds} onToggle={toggle} version={ver}
        scope={scope} stale={plan.stale} onCheck={compact ? undefined : selectFolder}
      />
      {!compact && <div className="dg-other">
        <button type="button" className={`${st.treeBtn} ${sel?.kind === "dup_copy" ? st.treeSel : ""}`}
          aria-pressed={sel?.kind === "dup_copy"} onClick={() => pick({ kind: "dup_copy" })}>
          <CopyRegular /> 重複ファイル <span>{n(plan.items.dup_copy)}</span>
        </button>
        <button type="button" className={`${st.treeBtn} ${sel?.kind === "leave" ? st.treeSel : ""}`}
          aria-pressed={sel?.kind === "leave"} onClick={() => pick({ kind: "leave" })}>
          <DocumentRegular /> 元の場所に残す <span>{n(plan.items.leave)}</span>
        </button>
      </div>}
      </div>
      {!compact && <div className="dg-export-footer">
        {outputRatio}
        <div className="dg-folder-export">
        <Button appearance={scope.length ? "primary" : "secondary"} icon={<ArrowExportRegular />}
          title="選んだフォルダを下の階層も含めて出力します" disabled={!count || plan.stale || locked} onClick={() => setOutput(true)}>
          {scope.length ? `選択を出力（${n(count)} 件）` : "選択を出力"}
        </Button>
        {scope.length ? <Button size="small" appearance="subtle" className="dg-clear-scope" onClick={clearScope}
          title={`${n(scope.length)} フォルダを解除`} aria-label={`${n(scope.length)} フォルダを解除`}>
          <span className="dg-long-label">{n(scope.length)} フォルダを</span>解除
        </Button> :
          <span>ZIP 保存・コピー・移動</span>}
        </div>
      </div>}
    </div>
  );
  if (compact) return tree;
  const filters = [
    ["all", "すべて", plan.items.place], ["check", "要確認", totals?.checks],
    ["relocated", "場所変更", totals?.relocated],
    ["renamed", "名前変更", totals?.renamed], ["user", "手動配置", totals?.edited],
    ["unsorted", "未整理", totals?.unsorted],
  ] as const;
  const explorer = (
    <div className={fullscreen ? "dg-workbench dg-full" : "dg-workbench"}>
      <div ref={explorerRef} className={fullscreen ? "digger-explorer digger-explorer-fullscreen" : "digger-explorer"}
        style={{ "--folder-width": folderWidth + "%" } as CSSProperties}>
        {tree}
        <div className="dg-divider" role="separator" aria-orientation="vertical" tabIndex={0}
          aria-label="フォルダ欄の幅" aria-valuemin={19} aria-valuemax={58} aria-valuenow={folderWidth}
          aria-valuetext={folderWidth + "%"} title="ドラッグまたは左右キーで幅を変更。ダブルクリックで元に戻す"
          onDoubleClick={() => setWidth(defaultWidths[widthKey])}
          onPointerDown={e => { if (e.button === 0) e.currentTarget.setPointerCapture(e.pointerId); }}
          onGotPointerCapture={() => setResizing(true)}
          onLostPointerCapture={() => setResizing(false)}
          onPointerMove={e => {
            const rect = explorerRef.current?.getBoundingClientRect();
            if (rect?.width && e.currentTarget.hasPointerCapture(e.pointerId)) setWidth((e.clientX - rect.x) * 100 / rect.width);
          }}
          onKeyDown={e => {
            if (e.key === "ArrowLeft") setWidth(folderWidth - 3);
            else if (e.key === "ArrowRight") setWidth(folderWidth + 3);
            else if (e.key === "Home") setWidth(19);
            else if (e.key === "End") setWidth(58);
            else if (e.key === "Enter") setWidth(defaultWidths[widthKey]);
            else return;
            e.preventDefault();
          }} />
        <div className={dense ? "dg-list dg-dense" : "dg-list"}>
          <div className="dg-file-tools">
        {placed && <Input ref={findRef} type="search" aria-label="整理案を検索" contentBefore={<SearchRegular />}
          title="検索欄へ移動　Ctrl + F / ⌘ + F"
          contentAfter={!q ? <kbd aria-hidden>{navigator.platform.includes("Mac") ? "⌘ F" : "Ctrl F"}</kbd> : null} aria-keyshortcuts="Control+f Meta+f"
          placeholder={scoped ? "出力対象の中を検索" : node ? "このフォルダ内を検索" : "名前・場所・本文・タグを検索"} value={q} maxLength={1000}
          onChange={(_, d) => setQ(d.value)} />}
            <div className="dg-spacer" />
            {placed &&
            <select value={sort} aria-label="ファイルの並べ方" onChange={e => setSort(e.currentTarget.value)}>
              <option value="dest">整理先順</option><option value="source">元の場所順</option>
              <option value="name">名前順</option><option value="size">容量順</option><option value="record">記録の回順</option>
            </select>}
            <Button size="small" appearance="subtle" aria-pressed={dense} title={dense ? "現在の場所と手がかりを表示" : "1 行ずつ表示"}
              icon={dense ? <TextBulletListSquareRegular /> : <ListRegular />}
              onClick={() => setDense(!dense)}>{dense ? "詳細表示" : "コンパクト"}</Button>
          </div>
          {outputRatio}
          {!scoped && picked.size > 0 && <div className="dg-batch">
            <strong aria-live="polite">ファイルを {n(picked.size)} 件選択中</strong>
            <Button size="small" appearance="subtle" onClick={() => setPicked(new Map())}>選択解除</Button>
            <Button size="small" appearance="primary" icon={<ArrowMoveRegular />} disabled={!editable} onClick={() => setMove(true)}>{n(picked.size)} 件の配置を変更</Button>
          </div>}
          {(sel || search || scoped || view !== "all") && <div className="dg-command dg-location">
            <strong title={node?.rel_path ?? undefined}>
              {node && <FolderIcon open />}
              <span className="dg-tail"><bdi dir="ltr">
              {scoped ? "出力対象のファイル" : node?.rel_path ?? (!sel ? (search ? "検索結果" : "絞り込み結果") : sel.kind === "leave" ? "元の場所に残すファイル" : "重複の写し")}
              </bdi></span>
              <span className="dg-total" aria-live="polite">{files.total === null ? "…" : n(files.total) + " 件"}</span>
            </strong>
            {sel?.kind === "dup_copy" && <Button appearance="primary" size="small" disabled={locked} onClick={() => setDuplicates(true)}>重複を整理</Button>}
            {view === "check" && <Button size="small" disabled={!files.total && !reason} onClick={() => setShowReasons(true)}>
              {reason ? "理由を変更" : "理由別に見る"}</Button>}
            {placed && editable && !scoped && !!(node || search || view !== "all") && !!files.total && files.total <= 1000 &&
              <Button size="small" appearance="subtle" disabled={act.busy || q.trim() !== search}
                title="配置を変更するファイルの選択を、この一覧に置き換えます" onClick={() => void selectMatches()}>
                一覧の {n(files.total)} 件を選択
              </Button>}
            {node && !!node.child_count && <Checkbox checked={recursive} onChange={(_, d) => setRecursive(!!d.checked)} label="下の階層も表示" />}
            {node && editable && node.status !== "rejected" && <Menu>
              <MenuTrigger disableButtonEnhancement><Button size="small" icon={<EditRegular />}>フォルダを編集</Button></MenuTrigger>
              <MenuPopover><MenuList>
                {plan.style && <MenuItem onClick={() => setMoveFolder(true)}>フォルダごと配置を変更</MenuItem>}
                {FIX_ACTIONS.filter(a => a.reason !== "other").map(a =>
                <MenuItem key={a.reason} onClick={() => setFix(a.reason)}>{a.label}</MenuItem>)}</MenuList></MenuPopover>
            </Menu>}
          </div>}
          {scoped && (search || view !== "all") && <div className="dg-attention">
            表示を絞り込んでいます。出力対象は選択したフォルダ全体（{n(count)} 件）です。
          </div>}
          {node?.basis.text && <div className="dg-basis" title={plain(node.basis.text)}>{plain(node.basis.text)}</div>}
          {placed && <div className="dg-command dg-filters" role="group" aria-label="ファイルの絞り込み">
            {filters.map(([v, label, total]) => <button key={v} aria-pressed={view === v} onClick={() => { setView(v); setReason(""); }}
              title={v === "relocated" ? "調査対象からの相対フォルダが変わる資料" : undefined}>
              {label}{!scoped && !node && !search && total != null && <span>{n(total)}</span>}
            </button>)}
          </div>}
          {view === "check" && reason && <div className="dg-picked-reason">
            <span>{plain(reason)}</span>
            <Button size="small" icon={<DismissRegular />} onClick={() => setReason("")}>理由を解除</Button>
          </div>}
          <VirtualTable
            key={[node?.id, sel?.kind, scopeKey, search, view, sort, recursive, dense, reason].join(":")}
            ariaLabel="選んだ場所のファイル" list={files} getKey={f => f.file_id} activeKey={file}
            rowHeight={dense ? 34 : 52} height="100%"
            selectionHeader="配置" selectionLabel={f => f.rel_path + " の配置を変更するため選ぶ"}
            emptyText={view !== "all" || search ? "条件に一致するファイルはありません。" : "該当するファイルはありません。"}
            onOpen={openFile} navigationRef={fileTable} selectable={placed && editable && !scoped} selected={scoped ? undefined : new Set(picked.keys())}
            onToggle={f => setPicked(prev => {
              const next = new Map(prev);
              if (next.has(f.file_id)) next.delete(f.file_id);
              else next.set(f.file_id, f.rel_path);
              return next;
            })}
            columns={[
              { key: "src", header: dense ? "ファイル" : "ファイル名・現在の場所", width: "minmax(0, 1.26fr)", render: f =>
                <div className="dg-file" title={f.rel_path}>
                  <FileIcon ext={f.ext} />
                  <div className="dg-lines"><PlacementName name={f.name} terms={terms} /><small className="dg-tail"><bdi dir="ltr">{marked(folderOf(f.rel_path), terms)}</bdi></small></div>
                </div> },
              { key: "dest", header: placed ? (showOrigin ? "現在のフォルダ" : dense ? "整理後のフォルダ" : "整理先・手がかり") : "理由", width: "minmax(0, 1.08fr)", render: f => {
                const relocated = placed && f.rel_path !== folderOf(f.dest_path) + "/" + f.name;
                const label = showOrigin ? folderOf(f.rel_path) : placed ? folderOf(f.dest_path) : f.leave_reason_text || "同じ内容の写し";
                return <div className="dg-placement" data-relocated={placed && !showOrigin ? relocated : undefined}
                  title={[f.dest_path, f.check_reason, f.why_here, f.leave_reason_text].filter(Boolean).join("\n")}>
                  {placed && !showOrigin && <span className="dg-difference" title={relocated ? "フォルダが変わります" : "相対フォルダは同じです"}>
                    {relocated ? <ArrowRightRegular /> : "＝"}
                  </span>}
                  <div className="dg-lines">
                  <strong className="dg-dest dg-tail"><bdi dir="ltr">{marked(label, terms)}</bdi></strong>
                  <small>{f.renamed && placed ? `新しい名前　${f.dest_name}` :
                    view === "check" && !reason && f.check_reason ? plain(f.check_reason) : f.record ? <RecordMark r={f.record} /> :
                    placed ? f.source === "user" ? "指定したフォルダ" : f.tags?.length ? marked(f.tags.slice(0, 4).join("  ·  "), terms) :
                    plain(f.check_reason || f.why_here || "") : f.dup_rep?.rel_path}</small>
                  </div>
                </div>;
              } },
              { key: "info", header: "状態・容量", width: "72px", align: "end", render: f =>
                <div className="dg-lines dg-info" title={f.check_reason || (f.placed_without_text ? "本文未取得" : "")}>
                  {f.needs_check ? <span className="dg-attention">要確認</span> :
                    f.source === "user" ? <span className="dg-dest">手動</span> : f.placed_without_text ? <small>本文なし</small> : null}
                  {(!dense || !(f.needs_check || f.source === "user" || f.placed_without_text)) && <small>{bytes(f.size)}</small>}
                </div> },
            ]}
          />
        </div>
      </div>
      {dialog}
      {showReasons && <ReasonPicker params={params} onSelect={why => { setReason(why); setShowReasons(false); }}
        onClose={() => setShowReasons(false)} />}
      {moveFolder && node && <NodePicker open planId={plan.id} level={0} title="フォルダごと配置を変更"
        branch={node} confirmLabel="ここに配置" busy={act.busy} error={act.error}
        onCancel={() => { if (!act.busy) setMoveFolder(false); }} onPick={x => void placeFolder(x)}
        onRoot={node.parent_id != null ? () => void placeFolder(null) : undefined}>
        <div style={{ overflowWrap: "anywhere" }}>変更前　<strong>{node.rel_path}</strong></div>
        <Text>配下の {n(node.desc_files)} 件を、階層を保ったまま配置します。原本は動きません。</Text>
        {(search || view !== "all" || !recursive) && <Text className="dg-attention">絞り込みで隠れている資料も対象です。</Text>}
      </NodePicker>}
      {move && <NodePicker open planId={plan.id} level={plan.style ? 0 : depthOf(plan)} title="整理案の配置を変更"
        confirmLabel={`${n(picked.size)} 件をここに配置`} onCancel={() => setMove(false)} busy={act.busy} error={act.error}
        onPick={x => void place({ node_id: x.id })}
        onNewFolder={plan.style ? (name, parent) => void place({ new_folder: { name, parent_node_id: parent?.id } }) : undefined}>
        <Text>選択中の {n(picked.size)} 件の配置だけを変更します。原本は動きません。</Text>
        <div className="dg-scope">{[...picked.values()].map(path => <div key={path}>{path}</div>)}</div>
      </NodePicker>}
      {fix && node && <RejectDialog open initialReason={fix} node={node} planId={plan.id} deepest={plan.style ? 0 : depthOf(plan)}
        onCancel={() => setFix(null)} onDone={async (m, reason) => {
          setFix(null);
          if (reason !== "other") await act.run(() => applyFixNow(plan.id));
          onChanged?.(m);
        }} />}
      {!move && !moveFolder && <ErrorBar text={act.error} />}
      {duplicates && <DuplicateReview onClose={() => setDuplicates(false)}
        onRescan={() => { void act.run(() => scanAndAnalyze({})).then(message => {
          if (message !== undefined) onChanged?.(message || "再読み取りが完了しました。");
        }); }} />}
      {output && <FolderOutput plan={plan} checks={scope.reduce((sum, x) => sum + (x.check_files_desc ?? 0), 0)} folders={scope}
        onClose={() => setOutput(false)} onChanged={m => onChanged?.(m)} />}
    </div>
  );
  if (!fullscreen) return explorer;
  return (
    <Dialog open onOpenChange={(_, data) => { if (!data.open) onCloseFullscreen?.(); }}>
      <DialogSurface
        aria-describedby={undefined}
        style={{ width: "100vw", height: "100vh", maxWidth: "none", maxHeight: "none", padding: 0, border: 0, borderRadius: 0 }}
      >
        <DialogBody className="digger-explorer-fullscreen-body">
          <header className="digger-explorer-fullscreen-header">
            <DialogTitle>フォルダ構成</DialogTitle>
            <Text className={s.muted}>{plan.name}</Text>
            <Button className="dg-wide-list" icon={<SplitVerticalRegular />}
              onClick={() => setWidth(folderWidth < 40 ? defaultWidths.full : defaultWidths.normal)}>
              {folderWidth < 40 ? "左右を均等に" : "一覧を広げる"}
            </Button>
            <Button icon={<ArrowMinimizeRegular />} onClick={onCloseFullscreen}>全画面を閉じる</Button>
          </header>
          <DialogContent className="digger-explorer-fullscreen-content">
            {explorer}
          </DialogContent>
        </DialogBody>
      </DialogSurface>
    </Dialog>
  );
}

function ComparePane({ plans, left, onPropose, busy }: { plans: PlanBrief[]; left: PlanBrief; onPropose: () => void; busy: boolean }) {
  const s = useCommon();
  const others = plans.filter((p) => p.id !== left.id);
  const [right, setRight] = useState<number | null>(others[0]?.id ?? null);
  const r = plans.find((p) => p.id === right);
  const summary = (p: PlanBrief) => (
    <div className={s.col} style={{ gap: 2 }}>
      <Text weight="semibold">{p.name}</Text>
      <Text size={200}>
        分け方：{planShape(p)}・フォルダ {n(p.node_total)} 個・整理先に置くファイル {n(p.items.place)} 件・{PLAN_STATUS_LABEL[p.status]}
      </Text>
    </div>
  );
  if (!others.length)
    return (
      <div className={s.card}>
        <Text>比べる相手の整理案がまだありません。業務先・案件先・年度先・今の部署の形、の別の分け方の案をまとめて作って比べられます（今の案はそのまま残ります）。</Text>
        <Button appearance="primary" disabled={busy} onClick={onPropose} style={{ alignSelf: "flex-start" }}>
          別の分け方の案を作って比べる
        </Button>
      </div>
    );
  return (
    <div className={s.col}>
      <div className={s.row} style={{ alignItems: "flex-end" }}>
        <Field label="比べる相手">
          <Dropdown
            value={r?.name ?? ""}
            selectedOptions={right !== null ? [String(right)] : []}
            onOptionSelect={(_, d) => setRight(Number(d.optionValue))}
            style={{ maxWidth: 420 }}
          >
            {others.map((p) => (
              <Option key={p.id} value={String(p.id)}>
                {p.name}
              </Option>
            ))}
          </Dropdown>
        </Field>
        <Button size="small" disabled={busy} onClick={onPropose}>
          別の分け方の案をもっと作る
        </Button>
      </div>
      <div className={s.grid2}>
        <div className={s.col}>
          {summary(left)}
          <PreviewPane plan={left} compact />
        </div>
        {r && (
          <div className={s.col}>
            {summary(r)}
            <PreviewPane plan={r} compact />
          </div>
        )}
      </div>
    </div>
  );
}

/** 段の確認の理由の文を、画面の言葉（段・まだ見ていない・直す予定）にする。 */
function levelPlain(t: string): string {
  return t
    .replace(/第 ?(\d+) ?階層/g, (_, d: string) => levelName(Number(d)))
    .replace(/この階層/g, "この段")
    .replace(/以降の階層/g, "下の段")
    .replace(/深い階層/g, "下の段")
    .replace(/上の階層/g, "上の段")
    .replace(/未確認か拒否/g, "まだ見ていないか直す予定")
    .replace(/未確認/g, "まだ見ていない")
    .replace(/「まとめすぎ」で拒否した/g, "「もっと分ける」で直す予定にした")
    .replace(/拒否/g, "直す予定に");
}

/** 直したことの記録の 1 行（F14：どのフォルダのことかを書く）。 */
function ruleText(kind: string, p: Record<string, unknown>): string {
  const last = (k: unknown): string => {
    if (Array.isArray(k) && k.length) {
      const x = k[k.length - 1];
      return Array.isArray(x) ? String(x[x.length - 1] ?? "") : String(x);
    }
    return "";
  };
  const folder = String(p.rel_path ?? p.node_path ?? (p.value && p.value !== "_other" ? p.value : "") ?? "") || last(p.key) || last(p.node_key);
  const base = PLAN_RULE_LABEL[kind] ?? kind;
  if (kind === "move_branch") return `${base}　${folder} → ${String(p.target_path)}（${n(Number(p.count))} 件）`;
  if (kind === "rename_node") return `「${folder}」の${base}：「${String(p.name ?? "")}」`;
  if (kind === "merge_values") return `「${folder}」を「${String(p.into ?? "")}」と${base.replace("ほかのフォルダと", "")}`;
  if (kind === "collapse_value") return `「${folder}」を${base}`;
  if (kind === "move_file") return `${base}：${String(p.rel_path ?? p.file_path ?? "")}${p.target_path ? ` → ${String(p.target_path)}` : ""}`;
  if (kind === "note") return `メモ：${String(p.text ?? "")}`;
  return folder ? `「${folder}」：${base}` : base;
}

/* ------------------------------------------------------------------ 分け方を選ぶ（質問で構成を変える） */

type ChoiceCarry = { before: number; kept: number; restored: number; not_restored: number; reasons: string[] };
type ChoiceDiff = { what: string; before: string[]; after: string[]; approvedBefore: number; approvedAfter: number; unapplied: number; carry?: ChoiceCarry | null };

async function topNames(planId: number): Promise<string[]> {
  const r = await call<{ children: PlanNode[] }>("plan_tree", { plan_id: planId, limit: 1000 });
  return r.children.map((x) => x.name);
}

/** 整理案の分け方を、平易な質問で選び直す。答えを変えるとすぐ作り直し、いちばん上のフォルダの並びの違いを見せる。 */
function ChoicesPanel({ plan, open, onChanged }: { plan: PlanDetail; open: boolean; onChanged: (m: string) => void }) {
  const s = useCommon();
  const [qs, setQs] = useState<PlanQuestion[] | null>(null);
  const [err, setErr] = useState<string | null>(null);
  // 質問は大きな調査では組み立てに時間がかかるので、開いたときにだけ読む（M5）。承認や直しのたびには読み直さない
  const [ask, setAsk] = useState<{ q: PlanQuestion; value: string } | null>(null);
  const [diff, setDiff] = useState<ChoiceDiff | null>(null);
  // 大きな調査では質問の下調べがジョブになる（use_job）。取り消されたら、もう一度用意するボタンを出す
  const [qCancelled, setQCancelled] = useState(false);
  const [info, setInfo] = useState<string | null>(null);
  const act = useAction();
  const jobKind = useApp((x) => x.job?.kind);
  const rebuilding = !!jobKind && PLAN_BLOCKING_JOBS.includes(jobKind);
  useEffect(() => {
    setQs(null);
    setErr(null);
    setDiff(null);
    setQCancelled(false);
  }, [plan.id]);
  useEffect(() => {
    if (!open || qs !== null || qCancelled) return;
    let alive = true;
    callOrJob<PlanQuestions>("plan_questions", { plan_id: plan.id }, { reuse: true })
      .then((r) => {
        if (!alive) return;
        if ("cancelled" in r) {
          setQCancelled(true);
          return;
        }
        setQs(r.value.items);
        setErr(null);
      })
      .catch((e) => {
        if (!alive) return;
        setQs([]);
        setErr((e as { code?: string })?.code === "not_analyzed" ? null : userMessage(e));
      });
    return () => {
      alive = false;
    };
  }, [open, qs, plan.id, qCancelled]);
  // 既定（おすすめ）は、整理案の組み立て方ごとの既定（整理の担当が返す）
  const showDefault = true;
  const recommendedOf = (q: PlanQuestion) => q.recommended ?? q.default;
  const valueOf = (q: PlanQuestion) => q.current ?? q.default;
  const labelOf = (q: PlanQuestion, v: string) => q.choices.find((c) => c.value === v)?.label ?? "";
  const kept = plan.nodes.approved + plan.nodes.skipped;
  const risky = kept > 0 || plan.nodes.rejected > 0 || plan.rules.length > 0;

  const apply = async (q: PlanQuestion, value: string) => {
    setAsk(null);
    setInfo(null);
    const before = await topNames(plan.id).catch(() => [] as string[]);
    // 大きな調査では use_job が返り、作り直しをジョブで動かす（上の帯で進み具合を見られ、止められる）
    const res = await act.run(() =>
      callOrJob<PlanBrief & { rebuild: { nodes: number; files: number; unapplied_rules: unknown[]; carry?: ChoiceCarry } }>("plan_update_choices", {
        plan_id: plan.id,
        choices: { [q.id]: value },
      }),
    );
    if (!res) return;
    if ("cancelled" in res) {
      setInfo("作り直しを止めました。整理案は変わっていません（答えも前のままです）。");
      return;
    }
    const r = res.value;
    const after = await topNames(plan.id).catch(() => [] as string[]);
    setDiff({
      what: `「${q.question}」を「${labelOf(q, value)}」に変えました`,
      before,
      after,
      approvedBefore: kept,
      approvedAfter: r.nodes.approved + r.nodes.skipped,
      unapplied: r.rebuild?.unapplied_rules?.length ?? 0,
      carry: r.rebuild?.carry ?? null,
    });
    // 例の文（「今の答え」・変わる件数）は答えごとに違うので、質問を読み直す（N12）。読み直す間は古い例を隠す
    setQs(null);
    onChanged(`分け方を変えて作り直しました（フォルダ ${n(r.rebuild?.nodes ?? r.node_total)} 個）。`);
  };
  const pick = (q: PlanQuestion, value: string) => {
    if (value === valueOf(q)) return;
    if (risky) setAsk({ q, value });
    else void apply(q, value);
  };
  return (
    <div className={open ? s.card : "dg-choices"}>
      {open && <Text size={200} className={s.muted}>答えを変えると整理案を作り直します。原本は動きません。</Text>}
      {diff && <ChoiceDiffView d={diff} onClose={() => setDiff(null)} />}
      {open && (
        <>
          {!qs && !qCancelled && (
            <Spinner
              size="tiny"
              label={
                jobKind === "plan_questions"
                  ? "質問を用意しています。答えごとに整理案を組み立てて比べるため、大きな調査では数十秒かかります（上の帯で進み具合を見られ、止められます）…"
                  : "質問を用意しています（大きな調査では数十秒かかることがあります）…"
              }
              labelPosition="after"
            />
          )}
          {!qs && qCancelled && (
            <div className={s.row}>
              <Text size={200}>質問の下調べを止めました。整理案は変わっていません。</Text>
              <Button size="small" onClick={() => setQCancelled(false)}>
                もう一度用意する
              </Button>
            </div>
          )}
          {qs && qs.length === 0 && !err && <Text size={200}>この調査では、答えによって構成が変わる質問がありません。</Text>}
          {qs && (
            <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(300px, 1fr))", gap: 16 }}>
              {qs.map((q) => (
                <div key={q.id} className={s.col} style={{ gap: 4 }}>
                  <Text weight="semibold" id={`q-${q.id}`}>{q.question}</Text>
                  <Text size={200} className={s.muted}>
                    {q.caution && q.description.startsWith(q.caution) ? q.description.slice(q.caution.length).replace(/^。/, "") : q.description}
                  </Text>
                  {q.note && <Text size={200} className={s.muted}>{q.note.endsWith("。") ? q.note : `${q.note}。`}</Text>}
                  {q.caution && (
                    <InfoBar intent="warning" title="この調査では、年度の手がかりが弱いです">
                      <span style={{ fontWeight: tokens.fontWeightRegular }}>{q.caution.endsWith("。") ? q.caution : `${q.caution}。`}</span>
                    </InfoBar>
                  )}
                  <RadioGroup
                    aria-labelledby={`q-${q.id}`}
                    value={valueOf(q)}
                    disabled={act.busy || rebuilding}
                    onChange={(_, d) => pick(q, d.value)}
                  >
                    {q.choices.map((c) => (
                      <Radio
                        key={c.value}
                        value={c.value}
                        label={
                          <span style={{ display: "flex", flexDirection: "column" }}>
                            <span>
                              {c.label}
                              {showDefault && c.value === recommendedOf(q) ? "（おすすめ）" : ""}
                            </span>
                            <span style={{ fontSize: 12, color: tokens.colorNeutralForeground3 }}>{c.description}</span>
                            {/* 例の文は整理の担当の文をそのまま出す（N1・N13。年度の件数も例の文に入っている） */}
                            {c.example && (
                              <span
                                style={{
                                  fontSize: 12,
                                  color: c.year_files && c.year_from_mtime && c.year_from_mtime * 2 > c.year_files ? tokens.colorPaletteDarkOrangeForeground1 : tokens.colorNeutralForeground3,
                                }}
                              >
                                {c.example.endsWith("。") ? c.example : `${c.example}。`}
                              </span>
                            )}
                            {c.year_unknown && !(c.example ?? "").includes("年度不明") ? (
                              <span style={{ fontSize: 12, color: tokens.colorNeutralForeground3 }}>「年度不明」に入る {n(c.year_unknown)} 件。</span>
                            ) : null}
                          </span>
                        }
                      />
                    ))}
                  </RadioGroup>
                </div>
              ))}
            </div>
          )}
        </>
      )}
      {act.busy && (
        <Spinner
          size="tiny"
          label={jobKind === "plan_update_choices" ? "整理案を作り直しています（上の帯で進み具合を見られ、止められます。止めると整理案は変わりません）…" : "整理案を作り直しています…"}
          labelPosition="after"
        />
      )}
      {info && <Text role="status" size={200}>{info}</Text>}
      <ErrorBar text={err ?? act.error} />
      <ConfirmDialog
        open={ask !== null}
        title="分け方を変えて作り直しますか"
        confirmLabel="変えて作り直す"
        busy={act.busy}
        onConfirm={() => ask && void apply(ask.q, ask.value)}
        onCancel={() => setAsk(null)}
      >
        <Text>
          「{ask?.q.question}」を「{ask ? labelOf(ask.q, ask.value) : ""}」に変えます。
        </Text>
        <ul style={{ margin: 0, paddingLeft: 18 }}>
          {kept > 0 && (
            <li>
              承認（または確認を省略）したフォルダ {n(kept)} 個のうち、名前か中のファイルが変わるものは「まだ見ていない」に戻ります。変わらないフォルダの承認は残ります。
            </li>
          )}
          {plan.nodes.rejected > 0 && (
            <li>
              「直す予定」のフォルダ {n(plan.nodes.rejected)} 個のうち、メモを残したもの（そのほか）は、同じフォルダが残れば「直す予定」のままです。ほかの直し方のものは、直しを記録として当て直し「まだ見ていない」に戻ります。
            </li>
          )}
          {plan.rules.length > 0 && (
            <li>あなたが直したこと {n(plan.rules.length)} 件は残して当て直します。相手のフォルダが無くなると当てられなくなり、「直したことの記録」に印が付きます。</li>
          )}
        </ul>
        <Text size={200} className={s.muted}>
          あとで同じ質問で今の答えに戻すと、今の確認の結果（承認・確認の省略・メモの「直す予定」）を、名前と中のファイルが変わらないフォルダについて戻します。その間に読み取りや分析をやり直していたら戻りません。
        </Text>
      </ConfirmDialog>
    </div>
  );
}

function ChoiceDiffView({ d, onClose }: { d: ChoiceDiff; onClose: () => void }) {
  const s = useCommon();
  const b = new Set(d.before);
  const a = new Set(d.after);
  const added = d.after.filter((x) => !b.has(x));
  const removed = d.before.filter((x) => !a.has(x));
  const same = added.length === 0 && removed.length === 0 && d.before.join("\n") === d.after.join("\n");
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => ref.current?.scrollIntoView({ block: "nearest" }), [d]);
  const col = (title: string, names: string[], mark: Set<string>, color: string, sign: string) => (
    <div className={s.col} style={{ gap: 2, minWidth: 0 }}>
      <Text size={200} weight="semibold">{title}（{n(names.length)} 個）</Text>
      <ul style={{ margin: 0, paddingLeft: 0, listStyle: "none", maxHeight: 220, overflow: "auto" }}>
        {names.map((x) => (
          <li key={x} style={{ fontSize: 13, color: mark.has(x) ? color : undefined, fontWeight: mark.has(x) ? 600 : undefined, overflowWrap: "anywhere" }}>
            {mark.has(x) ? `${sign} ` : "　 "}
            {x}
          </li>
        ))}
      </ul>
    </div>
  );
  return (
    <div ref={ref} role="region" aria-label="変える前と後のいちばん上のフォルダ" style={{ border: `1px solid ${tokens.colorNeutralStroke2}`, borderRadius: tokens.borderRadiusMedium, padding: "10px 12px", display: "flex", flexDirection: "column", gap: 8 }}>
      <div className={s.row} style={{ justifyContent: "space-between" }}>
        <Text weight="semibold">{d.what}</Text>
        <Button size="small" appearance="subtle" onClick={onClose}>閉じる</Button>
      </div>
      <Text size={200}>
        {same
          ? "いちばん上のフォルダの並びは変わりませんでした（中のフォルダが変わっています。「整理後の形を見る」で確かめられます）。"
          : added.length + removed.length === 0
            ? "いちばん上のフォルダの顔ぶれは同じで、並び順が変わりました。"
            : `いちばん上のフォルダ：増えた ${n(added.length)} 個・無くなった ${n(removed.length)} 個。`}
        {!d.carry && d.approvedBefore > 0 ? ` 承認したフォルダ ${n(d.approvedBefore)} 個のうち ${n(d.approvedAfter)} 個が承認のまま残りました。` : ""}
        {d.unapplied > 0 ? ` 当てられなかった直しが ${n(d.unapplied)} 件あります。` : ""}
      </Text>
      {d.carry && (d.carry.before > 0 || d.carry.kept > 0 || d.carry.restored > 0 || d.carry.not_restored > 0 || d.carry.reasons.length > 0) && (
        <div role="status" aria-label="確認の結果の引き継ぎ" className={s.col} style={{ gap: 2 }}>
          <Text size={200}>
            確かめ終えたフォルダ（承認・確認の省略・メモを残した「直す予定」）：変える前 {n(d.carry.before)} 個 → 作り直したあと {n(d.carry.kept)} 個
            {d.carry.before > d.carry.kept ? `（${n(d.carry.before - d.carry.kept)} 個は「まだ見ていない」に戻りました）` : ""}。
          </Text>
          {d.carry.restored > 0 && (
            <Text size={200} style={{ color: tokens.colorPaletteGreenForeground1 }}>
              前にこの答えにしていたときの確認の結果を、名前と中のファイルが同じ {n(d.carry.restored)} 個のフォルダに戻しました（上の「作り直したあと」に含みます）。
            </Text>
          )}
          {d.carry.not_restored > 0 && (
            <Text size={200} style={{ color: tokens.colorPaletteDarkOrangeForeground1 }}>
              前にこの答えで確かめた結果のうち {n(d.carry.not_restored)} 個のフォルダは戻せませんでした（理由は下のとおり）。
            </Text>
          )}
          {d.carry.reasons.map((x) => (
            <Text key={x} size={200}>
              ・{x}
            </Text>
          ))}
        </div>
      )}
      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
        {col("変える前", d.before, new Set(removed), tokens.colorPaletteRedForeground1, "－")}
        {col("変えた後", d.after, new Set(added), tokens.colorPaletteGreenForeground1, "＋")}
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ 整理案 1 つ */

function PlanView({ planId, plans, reloadPlans, onPropose, proposing, selector, newPlan }: { selector: ReactNode; newPlan: ReactNode; planId: number; plans: PlanBrief[]; reloadPlans: () => void; onPropose: () => void; proposing: boolean }) {
  const s = useCommon();
  const setStage = useApp((x) => x.setStage);
  const refresh = useApp((x) => x.refresh);
  const [plan, setPlan] = useState<PlanDetail | null>(() => views.peek<PlanDetail>("plan_detail", { plan_id: planId }) ?? null);
  const [err, setErr] = useState<string | null>(null);
  const [view, setView] = useState("preview");
  const [choices, setChoices] = useState(false);
  const [reasons, setReasons] = useState(false);
  const [fullscreen, setFullscreen] = useState(false);
  const fullscreenButton = useRef<HTMLButtonElement>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const [axes, setAxes] = useState(false);
  const [renaming, setRenaming] = useState(false);
  const [delAsk, setDelAsk] = useState(false);
  const [repro, setRepro] = useState<Record<string, unknown> | null>(null);
  const [ruleAsk, setRuleAsk] = useState<{ id: number; text: string } | null>(null);
  // 当たらなかった直しの理由は plan_rules だけが返す。記録のタブを開いたとき（と整理案を読み直したとき）に読む
  const [ruleWhy, setRuleWhy] = useState<Record<number, string>>({});
  const act = useAction();
  // 整理案を書き換えられないジョブ（作り直し・読み取り・実行など）の間は、書き換える操作を押せなくする
  const lockKind = useApp((x) => (x.job && PLAN_BLOCKING_JOBS.includes(x.job.kind) ? x.job.kind : null));
  const wasLocked = useRef(false);
  const detailRequest = useRef(0);

  const load = useCallback(() => {
    const request = ++detailRequest.current;
    readView<PlanDetail>("plan_detail", { plan_id: planId })
      .then((p) => {
        if (request !== detailRequest.current) return;
        setPlan(p);
        setErr(null);
      })
      .catch((e) => { if (request === detailRequest.current) setErr(userMessage(e)); });
  }, [planId]);
  useEffect(() => {
    setMsg(null);
    setRepro(null);
    load();
  }, [load]);
  // ジョブが終わったら読み直す（開き直して途中から見ている作り直しのジョブでも、結果が画面に出るように）
  useEffect(() => {
    if (lockKind) wasLocked.current = true;
    else if (wasLocked.current) {
      wasLocked.current = false;
      load();
    }
  }, [lockKind, load]);
  const changed = (m?: string) => {
    // 新しいお知らせが出たら古いものは消す（D11）
    setMsg(m ?? null);
    setRepro(null);
    load();
    reloadPlans();
    void refresh("plans").catch(e => setErr(userMessage(e)));
  };
  useEffect(() => {
    if (view !== "rules" || !plan) return;
    let alive = true;
    call<{ items: PlanRule[] }>("plan_rules", { plan_id: plan.id })
      .then((r) => {
        if (!alive) return;
        const m: Record<number, string> = {};
        for (const x of r.items) if (x.applied === false) m[x.id] = x.unapplied_reason || "直したフォルダが今の構成にありません";
        setRuleWhy(m);
      })
      .catch(() => undefined);
    return () => {
      alive = false;
    };
  }, [view, plan]);
  if (err) return <ErrorBar text={err} title="整理案を読めませんでした" />;
  if (!plan) return <Spinner size="small" label="読み込んでいます…" />;
  const editable = plan.status !== "executed" && !(plan.style === "external" && plan.stale);
  const hasRejected = plan.nodes.rejected > 0;

  const reproposal = async () => {
    const r = await act.run(() => call<Record<string, unknown>>("plan_reproposal", { plan_id: plan.id }));
    if (r) {
      changed();
      setRepro(r);
    }
  };

  // 作った後に読み取りか分析をやり直した案は、作り直すまで事前確認・実行ができない
  return (
    <div className="dg-plan-view">
      {lockKind && (
        <InfoBar intent="warning" title={lockKind === "plan_update_choices" ? "整理案を作り直しています" : `${JOB_KIND_LABEL[lockKind] ?? "ほかの処理"}が動いています`}>
          <span style={{ fontWeight: tokens.fontWeightRegular }}>
            {lockKind === "plan_update_choices"
              ? "分け方の答えを変えた作り直しが終わるまで、この整理案を変える操作は押せません。上の帯で進み具合を見られ、「止める」で取り消せます（止めると整理案は変わりません）。"
              : `${JOB_KIND_LABEL[lockKind] ?? "ほかの処理"}が終わるまで、整理案を変える操作は押せません。上の帯で進み具合を見られます。`}
          </span>
        </InfoBar>
      )}
      <fieldset className="dg-plan-body" disabled={!!lockKind} aria-label={lockKind ? "整理案（処理が終わるまで変えられません）" : undefined}>
      <section className="dg-summary" aria-label="分け方を選ぶ">
        <div className="dg-plan-bar">
          {selector}
          <div className="dg-line">
            <span className="dg-shape" title={planShape(plan)}>{planShape(plan)}</span>
            <span className="dg-plan-totals">{n(plan.node_total)} フォルダ</span>
            {!!(plan.reasons.length || plan.notes.length) &&
              <Button size="small" appearance="subtle" icon={<InfoRegular />} aria-label="提案の理由"
                title="提案の理由" aria-expanded={reasons} onClick={() => setReasons(!reasons)} />}
          </div>
          <div className="dg-plan-actions">
            {editable && plan.style && plan.style !== "external" && <Button size="small" appearance="subtle" icon={<SettingsRegular />}
              aria-label={choices ? "閉じる" : "分類条件の質問を開く"} title="年度・分類・フォルダの深さを調整"
              aria-expanded={choices} onClick={() => setChoices(!choices)}>{choices ? "閉じる" : "分類条件"}</Button>}
            {editable && plan.style !== "external" && (
              <Button size="small" appearance="subtle" icon={<EditRegular />} onClick={() => setAxes(true)}>
                分け方を変える
              </Button>
            )}
            {editable && (hasRejected || plan.stale) && (
              <Button icon={<ArrowSyncRegular />} appearance="primary" disabled={act.busy} onClick={() => void reproposal()}>
                直したところを反映する
              </Button>
            )}
            <Menu>
              <MenuTrigger disableButtonEnhancement>
                <Button size="small" appearance="subtle" icon={<MoreHorizontalRegular />} title="ほかの操作" aria-label="整理案のほかの操作" />
              </MenuTrigger>
              <MenuPopover>
                <MenuList>
                  <MenuItem icon={<EditRegular />} onClick={() => setRenaming(true)}>
                    整理案の名前を変える
                  </MenuItem>
                  <MenuItem
                    icon={<CopyRegular />}
                    onClick={async () => {
                      const r = await act.run(() => call<PlanBrief>("plan_duplicate", { plan_id: plan.id }));
                      if (r) changed(`「${r.name}」を作りました。`);
                    }}
                  >
                    複製する
                  </MenuItem>
                  {editable && (
                    <MenuItem icon={<ArrowSyncRegular />} onClick={() => void reproposal()}>
                      最新の内容で作り直す
                    </MenuItem>
                  )}
                  <MenuItem icon={<DeleteRegular />} onClick={() => setDelAsk(true)}>
                    削除する
                  </MenuItem>
                </MenuList>
              </MenuPopover>
            </Menu>
            {newPlan}
          </div>
        </div>
        {reasons && <div className="dg-reasons">
          {plan.reasons.map((r, i) => <div key={i}>{plain(r)}</div>)}
          {plan.notes.map((r, i) => <div key={i}>{plain(r)}</div>)}
        </div>}
        {plan.root_personal === true && (
          <Text size={200} role="note" style={{ color: tokens.colorPaletteDarkOrangeForeground1 }}>
            {rootPersonalText(plan.root_personal_place)}
          </Text>
        )}
        {plan.stale && plan.style === "external" && plan.status !== "executed" && (
          <InfoBar intent="warning" title={plan.stale_text || "調査結果が変わりました"}>
            「新しい案」から外部 AI 用の資料を書き出し直してください。古い返答のままでは実行できません。
          </InfoBar>
        )}
        {plan.stale && editable && (
          <InfoBar intent="warning" title={plan.stale_text || "この整理案は、最新の読み取り・まとまりの前に作ったものです"}>
            <span style={{ fontWeight: tokens.fontWeightRegular }}>
              作り直すまで、実行の画面で事前確認と実行はできません。「直したところを反映する」を押すと、最新の読み取りとまとまり（あなたの修正を含む）で作り直します。中身が変わらなかったフォルダの承認は保たれます。{" "}
            </span>
            <Button size="small" appearance="primary" disabled={act.busy} onClick={() => void reproposal()}>
              直したところを反映する
            </Button>
          </InfoBar>
        )}
        {plan.status === "executed" && (
          <InfoBar intent="info">この整理案は実行に使ったため変えられません（対応表と取り消しのよりどころです）。変えたいときは「ほかの操作」から複製してください。</InfoBar>
        )}
        {plan.status === "approved" && !plan.stale && (
          <div className="dg-command dg-approved">
            <CheckmarkCircleRegular />すべてのフォルダを確かめ終わりました
            <Button size="small" appearance="primary" icon={<ArrowExportRegular />} onClick={() => setStage("execute")}>
              実行へ進む
            </Button>
          </div>
        )}
        {plan.unapplied_rules.length > 0 && (
          <InfoBar intent="warning">当てられなかった直しが {n(plan.unapplied_rules.length)} 件あります（相手のフォルダが無くなったなど）。「直したことの記録」で確かめられます。</InfoBar>
        )}
        {(msg || repro) && (
          <div role="status" className="dg-command dg-status">
            {msg}
            {repro
              ? `作り直しました：フォルダ ${n(repro.nodes as number)} 個。中身が変わって確かめ直しになったフォルダ ${n(repro.changed_nodes as number)} 個。${
                  Array.isArray(repro.notes) && repro.notes.length ? (repro.notes as string[]).map(plain).join("。") : ""
                }`
              : ""}
            <Button size="small" appearance="subtle" aria-label="結果を閉じる" icon={<DismissRegular />}
              onClick={() => { setMsg(null); setRepro(null); }} />
          </div>
        )}
        {act.busy && <Spinner size="tiny" label="反映しています…" labelPosition="after" />}
        <ErrorBar text={act.error} />
        {editable && plan.style && plan.style !== "external" && <ChoicesPanel plan={plan} onChanged={changed} open={choices} />}
      </section>
      <div className="dg-plan-views">
      <TabList size="small" className="dg-tabs" selectedValue={view} onTabSelect={(_, d) => setView(String(d.value))} aria-label="整理案の見方">
        <Tab value="preview">フォルダ構成</Tab>
        <Tab value="review">1 段ずつ確かめる</Tab>
        <Tab value="compare" icon={<SplitVerticalRegular />}>
          ほかの案と比べる
        </Tab>
        <Tab value="rules">直したことの記録（{n(plan.rules.length)}）</Tab>
        <Tab value="naming">名前の入出力</Tab>
      </TabList>
            {view === "preview" && (
              <Button aria-label="フォルダ構成を全画面で見る" ref={fullscreenButton} appearance="subtle" size="small" icon={<ArrowMaximizeRegular />} aria-haspopup="dialog" onClick={() => setFullscreen(true)}>
                全画面
              </Button>
            )}
      </div>
      {view === "review" && <LevelReview plan={plan} onChanged={changed} />}
      {view === "preview" && (
        <PreviewPane
          key={plan.updated_at} plan={plan}
          fullscreen={fullscreen}
          onCloseFullscreen={() => {
            setFullscreen(false);
            requestAnimationFrame(() => fullscreenButton.current?.focus());
          }}
          locked={!!lockKind}
          onChanged={changed}
        />
      )}
      {view === "compare" && <ComparePane plans={plans} left={plan} onPropose={onPropose} busy={proposing} />}
      {view === "rules" && (
        <div className={s.card}>
          <Text size={200}>
            名前の変更・ファイルの移動など、この整理案であなたが直したことの記録です。作り直すたびに当て直します。要らなくなった直しは「取り消す」で 1 件ずつ消せます。
          </Text>
          <ListState loading={false} error={null} empty={plan.rules.length === 0} emptyText="直したことはまだありません。">
            <ul style={{ margin: 0, paddingLeft: 0, listStyle: "none" }}>
              {plan.rules.map((r) => {
                const p = r.payload as Record<string, unknown>;
                const un = r.id in ruleWhy || plan.unapplied_rules.some((x) => (typeof x === "object" && x && (x as { id?: number }).id === r.id) || x === r.id);
                return (
                  <li key={r.id} style={{ display: "flex", alignItems: "center", gap: 8, padding: "2px 0" }}>
                    <Text size={200} style={{ flex: 1, minWidth: 0, overflowWrap: "anywhere" }}>
                      {ruleText(r.kind, p)}（{dt(r.created_at)}）
                      {un ? (
                        <span style={{ color: tokens.colorPaletteDarkOrangeForeground1 }}>
                          【当てられませんでした{ruleWhy[r.id] ? `：${plain(ruleWhy[r.id])}` : ""}】
                        </span>
                      ) : (
                        ""
                      )}
                    </Text>
                    {editable && (
                      <Button size="small" icon={<ArrowUndoRegular />} disabled={act.busy} onClick={() => setRuleAsk({ id: r.id, text: ruleText(r.kind, p) })}>
                        取り消す
                      </Button>
                    )}
                  </li>
                );
              })}
            </ul>
          </ListState>
        </div>
      )}
      {view === "naming" && (
        <div className={s.card}>
          {editable ? <NamingKit target="plan" planId={plan.id} onImported={() => changed("取り込んだ名前でフォルダを作り直しました。")} /> : <Text>{plan.status === "executed" ? "実行に使った整理案の名前は変えられません。" : "調査の更新後は、新しい外部 AI 案を取り込んでから名前を編集してください。"}</Text>}
        </div>
      )}
      </fieldset>

      <ConfirmDialog
        open={ruleAsk !== null}
        title="この直しを取り消しますか"
        confirmLabel="取り消して作り直す"
        busy={act.busy}
        onConfirm={async () => {
          if (!ruleAsk) return;
          const r = await act.run(() => callOrJob<{ nodes: number }>("plan_rule_delete", {
            plan_id: plan.id, rule_id: ruleAsk.id, plan_version: plan.updated_at, background: true,
          }, { onJob: () => setRuleAsk(null) }));
          setRuleAsk(null);
          if (r) changed("cancelled" in r ? "やり直しを止めました。元の修正は残っています。" :
            `「${ruleAsk.text}」を取り消して作り直しました（フォルダ ${n(r.value.nodes)} 個）。`);
        }}
        onCancel={() => setRuleAsk(null)}
      >
        <Text>{ruleAsk?.text}</Text>
        <Text size={200}>
          この直しを記録から消し、整理案を作り直します。直す予定にしたときの直しなら、そのフォルダの「直す予定」も取り下げます。ほかの直しはそのまま残ります。
        </Text>
      </ConfirmDialog>
      <AxesEditor
        open={axes}
        title="分け方を変える"
        initial={plan.levels}
        confirmLabel="この分け方で作り直す"
        warning="分け方を変えると、中身が変わったフォルダは確かめ直しになります。名前の変更やファイルの移動など、あなたが直したことは保ちます。"
        busy={act.busy}
        error={act.error}
        onCancel={() => setAxes(false)}
        onSave={async (levels) => {
          const r = await act.run(() => call("plan_update_levels", { plan_id: plan.id, levels }));
          if (r) {
            setAxes(false);
            changed("分け方を変えて作り直しました。");
          }
        }}
      />
      <RenameDialog
        open={renaming}
        current={plan.name}
        autoName={plan.name}
        busy={act.busy}
        error={act.error}
        onCancel={() => setRenaming(false)}
        onSave={async (name) => {
          if (!name) return;
          const r = await act.run(() => call("plan_rename", { plan_id: plan.id, name }));
          if (r) {
            setRenaming(false);
            changed();
          }
        }}
      />
      <ConfirmDialog
        open={delAsk}
        title="整理案を削除しますか"
        confirmLabel="整理案を削除する"
        danger
        busy={act.busy}
        onCancel={() => setDelAsk(false)}
        onConfirm={async () => {
          const r = await act.run(() => call("plan_delete", { plan_id: plan.id }));
          setDelAsk(false);
          if (r) changed("整理案を削除しました。");
        }}
      >
        <Text>「{plan.name}」と、その確認・直した記録を削除します。元に戻せません。ファイルには何もしません。</Text>
        <ErrorBar text={act.error} />
      </ConfirmDialog>
    </div>
  );
}

/* ------------------------------------------------------------------ 画面 */

export function PlansScreen() {
  const s = useCommon();
  const version = useApp((x) => x.version);
  const session = useApp((x) => x.session);
  const [plans, setPlans] = useState<PlanBrief[] | null>(() => views.peek<{ items: PlanBrief[] }>("plan_list")?.items ?? null);
  const [err, setErr] = useState<string | null>(null);
  const selection = useApp(x => x.folderSelection);
  const updateSelection = useApp(x => x.setFolderSelection);
  const [cur, setCur] = useState<number | null>(selection?.planId ?? plans?.[0]?.id ?? null);
  useEffect(() => {
    if (selection && plans && !samePlan(selection, plans.find(p => p.id === cur))) updateSelection(null);
  }, [cur, plans, selection, updateSelection]);
  const [manual, setManual] = useState(false);
  const [aiOpen, setAiOpen] = useState(false);
  const [info, setInfo] = useState<string | null>(null);
  const act = useAction();
  // 整理案を書き換えられないジョブ（整理案づくり・作り直し・読み取りなど）の間は、案を作る入口を押せなくする
  const lockKind = useApp((x) => (x.job && PLAN_BLOCKING_JOBS.includes(x.job.kind) ? x.job.kind : null));
  const making = lockKind === "plan_propose" || lockKind === "plan_create";
  // 案を作るのも 1 つのジョブなので、ほかのジョブ（質問の下調べなど）の間は押せない（押すと「ほかの処理が動いています」になる）
  const anyJob = useApp((x) => x.job?.kind ?? null);
  const listRequest = useRef(0);
  const load = useCallback(() => {
    const request = ++listRequest.current;
    readView<{ items: PlanBrief[] }>("plan_list")
      .then((r) => {
        if (request !== listRequest.current) return;
        setPlans(r.items);
        setErr(null);
        setCur((c) => (c !== null && r.items.some((p) => p.id === c) ? c : r.items[0]?.id ?? null));
      })
      .catch((e) => { if (request === listRequest.current) setErr(userMessage(e)); });
  }, []);
  useEffect(load, [load, version]);
  useEffect(startPreview, []);

  // 大きな調査では use_job が返り、整理案づくりをジョブで動かす（上の帯で進み具合を見られ、止められる）
  const propose = async (create: "default" | "all") => {
    setInfo(null);
    const res = await act.run(() => callOrJob<{ created: number[] }>("plan_propose", { create }));
    if (!res) return;
    if ("cancelled" in res) {
      setInfo("整理案づくりを止めました。整理案は作っていません。");
      return;
    }
    load();
    if (res.value.created[0] && create === "default") setCur(res.value.created[0]);
  };

  const stale = session?.extensions?.analyze?.stale_reason;
  const selector = (
    <>
        <h1 className={plans?.length ? "dg-visually-hidden" : s.h2}>整理案</h1>
        {!!plans?.length && (
            <TabList className={plans.length === 1 ? "dg-single" : "dg-tabs dg-plan-tabs"} selectedValue={cur ?? undefined} onTabSelect={(_, d) => { setInfo(null); setCur(Number(d.value)); }} aria-label="整理案">
              {plans.map((p) => (
                <Tab key={p.id} value={p.id} title={p.name}
                  aria-label={`${p.name}（${PLAN_STATUS_LABEL[p.status]}${p.stale && p.status !== "executed" ? "・作り直しが必要" : ""}）`}>
                  <span className="dg-plan-name">{p.name}</span>
                  <span className="dg-plan-state" data-stale={p.stale && p.status !== "executed"}>
                    {p.stale && p.status !== "executed" ? "作り直しが必要" : PLAN_STATUS_LABEL[p.status]}
                  </span>
                </Tab>
              ))}
            </TabList>
        )}
    </>
  );
  const newPlan = (
          <Menu>
            <MenuTrigger disableButtonEnhancement>
              <Button size="small" className="dg-add-plan" icon={<AddRegular />} disabled={act.busy || !!lockKind || !!anyJob}>
                新しい案
              </Button>
            </MenuTrigger>
            <MenuPopover>
              <MenuList>
                <MenuItem onClick={() => void propose("default")}>Digger に提案してもらう（1 案）</MenuItem>
                <MenuItem onClick={() => void propose("all")}>別の分け方の案もまとめて作る（比べられます）</MenuItem>
                <MenuItem onClick={() => setManual(true)}>分け方を自分で選んで作る</MenuItem>
                <MenuItem onClick={() => setAiOpen(true)}>外部 AI に整理案を依頼する</MenuItem>
              </MenuList>
            </MenuPopover>
          </Menu>
  );
  return (
    <div className={s.page + " dg-plans"}>
      {!plans?.length && <div className={s.row + " dg-head"}>{selector}</div>}
      {stale && <InfoBar intent="warning">まとまりの分析が最新ではありません。まとまりの画面で「再分析」してから案を作ると、最新の修正が入ります。</InfoBar>}
      <ErrorBar text={act.error ?? err} />
      {info && <div className={s.row} role="status">
        <Text>{info}</Text>
        <Button appearance="subtle" size="small" icon={<DismissRegular />} aria-label="通知を閉じる" onClick={() => setInfo(null)} />
      </div>}
      {(act.busy || making) && (
        <Spinner
          size="small"
          label={making ? "整理案を作っています。上の帯で進み具合を見られ、「止める」で取り消せます（止めると整理案は作りません）…" : "整理案を作っています…（数秒〜数十秒）"}
          labelPosition="after"
        />
      )}
      {lockKind && !making && plans && plans.length === 0 && (
        <InfoBar intent="info">{JOB_KIND_LABEL[lockKind] ?? "ほかの処理"}が終わるまで、整理案は作れません。</InfoBar>
      )}
      {plans === null && !err ? (
        <Spinner size="small" label="読み込んでいます…" />
      ) : plans && plans.length === 0 ? (
        <PlanStart disabled={act.busy || !!lockKind || !!anyJob} onPropose={() => void propose("default")}
          onCompare={() => void propose("all")} onManual={() => setManual(true)}>
          <PlanMethod label="外部 AI に整理案を依頼する" icon={<ArrowExportRegular aria-hidden />}
            hint="Microsoft Copilot に渡す資料を作り、返答を検査します。自動送信はありません。"
            disabled={act.busy || !!anyJob} onClick={() => setAiOpen(true)} />
        </PlanStart>
      ) : (
        plans && (
          <>
            {cur !== null && <PlanView key={cur} selector={selector} newPlan={newPlan} planId={cur} plans={plans} reloadPlans={load} onPropose={() => void propose("all")} proposing={act.busy || !!lockKind || !!anyJob} />}
          </>
        )
      )}
      {aiOpen && <AiPlanDialog onClose={() => setAiOpen(false)} onImported={(id, count) => {
        setAiOpen(false);
        setInfo(`外部 AI の案（${n(count)} 件）を取り込みました。分類が適切か確認してから承認してください。`);
        setCur(id);
        load();
      }} />}
      <AxesEditor
        open={manual}
        title="分け方を選んで整理案を作る"
        initial={["@work"]}
        confirmLabel="この分け方で作る"
        busy={act.busy}
        error={act.error}
        onCancel={() => setManual(false)}
        onSave={async (levels) => {
          setInfo(null);
          // 大きな調査ではジョブになる。ダイアログを閉じて、上の帯の「止める」を押せるようにする
          const res = await act.run(() => callOrJob<PlanBrief>("plan_create", { levels }, { onJob: () => setManual(false) }));
          if (!res) return;
          setManual(false);
          if ("cancelled" in res) {
            setInfo("整理案づくりを止めました。整理案は作っていません。");
            return;
          }
          load();
          setCur(res.value.id);
        }}
      />
    </div>
  );
}
