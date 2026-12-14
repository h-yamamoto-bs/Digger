import {
  Badge,
  Button,
  Dropdown,
  Input,
  Option,
  Tab,
  TabList,
  Text,
  Tooltip,
  makeStyles,
  tokens,
} from "@fluentui/react-components";
import {
  ArrowLeftRegular,
  ArrowSyncRegular,
  CheckmarkRegular,
  DismissCircleRegular,
  EditRegular,
  HistoryRegular,
  MergeRegular,
  SearchRegular,
  SettingsRegular,
  ArrowExportRegular,
  ArrowRightRegular,
  SubtractCircleRegular,
  BranchCompareRegular,
  AddCircleRegular,
} from "@fluentui/react-icons";
import { useEffect, useRef, useState } from "react";
import { FileIcon } from "../components/FileIcons";
import { call, readView, userMessage, viewPage } from "../api/client";
import type { FileItem, GroupDetail, GroupItem, GroupMember, Paged } from "../api/types";
import { Confidence, ConfirmDialog, ErrorBar, InfoBar, useAction, useCommon } from "../components/common";
import { NameAndFolder } from "../components/FileBrowser";
import { FilePanel } from "../components/FilePanel";
import { AllChoices, GroupChoice, type OpenDuplicates } from "../components/GroupChoices";
import { OutputRatio } from "../components/OutputRatio";
import { usePaged } from "../components/usePaged";
import { VirtualTable } from "../components/VirtualTable";
import { KIND_LABEL, KIND_SHORT, bytes, dt, n, of, plain, unanalyzedLabel, WARNING_LABEL } from "../lib/format";
import { useApp } from "../store";
import { analyzeOnly, scanAndAnalyze } from "./Survey";
import { DuplicateReview, type DuplicateTarget } from "./DuplicateReview";
import { CreateGroupDialog, DiffDialog, GroupPicker, MoveModeChoice, OverridesDialog, RenameDialog, RulesDialog, statusText } from "./groupDialogs";

const useStyles = makeStyles({
  split: { display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(min(100%, 330px), 1fr))", gap: "12px", minHeight: 0, alignItems: "start" },
  panel: {
    backgroundColor: tokens.colorNeutralBackground1,
    border: `1px solid ${tokens.colorNeutralStroke2}`,
    borderRadius: tokens.borderRadiusMedium,
    padding: "12px 14px",
    display: "flex",
    flexDirection: "column",
    gap: "10px",
    minWidth: 0,
  },
  two: { display: "flex", flexDirection: "column", minWidth: 0, lineHeight: "18px" },
  sub: { fontSize: tokens.fontSizeBase200, color: tokens.colorNeutralForeground3, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" },
  name: { fontWeight: tokens.fontWeightSemibold, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" },
});

const GROUP_KINDS = ["dup", "series", "record", "case", "template", "term"];
/** 利用者がまとまりを作るとき・入れるときに選べる種類 */
const EDIT_KINDS = ["series", "record", "case", "template"];
const STALE_TEXT: Record<string, string> = {
  rescanned: "前回の分析の後に、フォルダをもう一度読み取りました。",
  rules_changed: "分析設定が変わりました。",
  not_analyzed: "まだ分析していません。",
};

function TwoLine({ top, bottom, title }: { top: React.ReactNode; bottom: React.ReactNode; title?: string }) {
  const st = useStyles();
  return (
    <div className={st.two} title={title}>
      <span className={st.name}>{top}</span>
      <span className={st.sub}>{bottom}</span>
    </div>
  );
}

/* ------------------------------------------------------------------ 群の詳細 */

const MEMBER_PAGE_SIZE = 100;

function GroupPanel({ groupId, onChanged, openDups }: { groupId: number; onChanged: (message: string) => void; openDups: OpenDuplicates }) {
  const s = useCommon();
  const st = useStyles();
  const version = useApp((x) => x.version);
  const [member, setMember] = useState<GroupMember | null>(null);
  const detail = useRef<HTMLDivElement>(null);
  const inspector = useRef<HTMLDivElement>(null);
  // 「候補」は元から代表の抜粋を添える。明示的に開いたときだけ右欄で詳細へ移る。
  const showMember = (item: GroupMember) => {
    setMember(item);
    requestAnimationFrame(() => {
      if (!detail.current || !inspector.current) return;
      const box = inspector.current;
      box.scrollTop += detail.current.getBoundingClientRect().top - box.getBoundingClientRect().top - 12;
      detail.current.focus({ preventScroll: true });
    });
  };
  const backToMembers = () => {
    const list = inspector.current?.querySelector<HTMLElement>('[role="grid"]');
    if (!list) return;
    list.focus({ preventScroll: true });
    const row = list.querySelector<HTMLElement>('[aria-selected="true"]');
    (row ?? list).scrollIntoView({ block: "nearest" });
  };
  const [rename, setRename] = useState(false);
  const [merge, setMerge] = useState(false);
  const [moveTo, setMoveTo] = useState(false);
  const [moveMode, setMoveMode] = useState<"move" | "add">("move");
  const [dismiss, setDismiss] = useState(false);
  const [sameName, setSameName] = useState<number>(0);
  const act = useAction();

  // 一覧の最初のページに詳細も含まれる。見出しだけのために別途読み込まない。
  const members = usePaged<GroupMember, GroupDetail>(
    (offset, limit) => {
      const page = viewPage<GroupDetail>("group_detail", { id: groupId, offset, limit });
      const map = (r: GroupDetail) => ({ total: r.member_total, items: r.members, header: r });
      return page instanceof Promise ? page.then(map) : map(page);
    },
    [groupId, version],
    MEMBER_PAGE_SIZE,
  );
  const g = members.header;
  useEffect(() => {
    setSameName(0);
    if (g?.status !== "candidate") return;
    // 候補は、採用前に代表のファイルと本文の冒頭を見せ、同名のまとまりがあれば知らせる。
    if (g.members[0]) setMember(m => m ?? g.members[0]);
    let current = true;
    readView<Paged<GroupItem>>("group_list", { kind: g.kind, filter: { status: "active", q: g.name }, limit: 20 })
      .then(x => { if (current) setSameName(x.items.filter(o => o.name === g.name).length); })
      .catch(() => undefined);
    return () => { current = false; };
  }, [g]);

  const edit = async (action: string, extra: Record<string, unknown>, done: string) => {
    const r = await act.run(() => call<{ unapplied: unknown[] }>("group_edit", { action, group_id: groupId, ...extra }));
    if (r) {
      setRename(false);
      setMerge(false);
      setMoveTo(false);
      setDismiss(false);
      onChanged(done + (r.unapplied?.length ? `（${r.unapplied.length} 件は当てられませんでした）` : "") + " 修正履歴から元に戻せます。");
    }
    return r;
  };

  if (!g && members.error) return <ErrorBar text={members.error} title="まとまりを読めませんでした" />;
  if (!g) return <Text className={s.muted}>読み込んでいます…</Text>;
  const can = (a: string) => g.allowed_actions.includes(a);
  const dismissOverride = g.overrides.find((o) => o.action === "dismiss" && o.active);
  const isDup = g.kind === "dup";
  const isCand = g.status === "candidate";

  return (
    <div ref={inspector} className={st.panel + " dg-group-panel"} aria-label={`まとまり「${g.name}」の詳細`}>
      <div className={s.row} style={{ justifyContent: "space-between" }}>
        <div className={s.col} style={{ gap: 2 }}>
          <Text size={200} className={s.muted}>
            {KIND_LABEL[g.kind]}
            {g.user_name ? `（Digger が付けた名前：${g.auto_name}）` : ""}
          </Text>
          <h2 className={s.h3}>{g.name}</h2>
        </div>
        <div className={s.row}>
          <Confidence strength={g.strength} label={g.strength_label} detail />
          <Badge appearance={g.status === "auto" ? "ghost" : "tint"} color={g.status === "dismissed" ? "danger" : g.status === "confirmed" ? "success" : "informative"}>
            {statusText(g.status)}
          </Badge>
        </div>
      </div>
      <GroupChoice group={g} openDups={openDups} />
      <div className="dg-group-evidence">{plain(g.evidence_text)}</div>
      <Text size={200} className={s.muted}>
        {n(g.file_count)} 件・{bytes(g.total_bytes)}
        {isDup && g.reclaimable_bytes !== undefined ? `・写しを片付けると ${bytes(g.reclaimable_bytes)} 空きます` : ""}
      </Text>
      {g.status === "dismissed" && (
        <InfoBar intent="warning">このまとまりは「使わない」にしました。一覧と整理案の分け方には使いません。</InfoBar>
      )}
      {isCand && (
        <InfoBar intent="info" title="候補（確認が要ります）">
          手がかりが 1 つだけなので、まとまりとは言い切れません。整理案の分け方には使いません。下のファイルと本文の冒頭を見て、同じ仲間なら「採用する」、違えば「違う」を選んでください。
          {g.extends
            ? ` これは、まとまり「${g.extends.name}」を広げる候補です。採用すると、${g.extends.added ? `${n(g.extends.added)} 件を` : "ファイルを"}「${g.extends.name}」に足し、この候補は消えます。`
            : sameName > 0
              ? ` 同じ名前のまとまりが既に ${sameName} 組あります。採用すると同じ名前が 2 つ並ぶので、迷ったら「違う」を選び、既にあるまとまりのほうに足りないファイルを入れてください。`
              : ""}
        </InfoBar>
      )}
      {isCand ? (
        <div className={s.row}>
          <Button
            size="small"
            appearance="primary"
            icon={<CheckmarkRegular />}
            disabled={act.busy}
            onClick={() =>
              void edit(
                "adopt",
                {},
                g.extends
                  ? `採用しました。まとまり「${g.extends.name}」に合流しました。次に整理案を作り直すときから使われます。`
                  : "採用しました。まとまりになり、次に整理案を作り直すときから使われます。",
              )
            }
          >
            {g.extends ? `採用する（「${g.extends.name}」に足す）` : "採用する（まとまりにする）"}
          </Button>
          <Button size="small" icon={<DismissCircleRegular />} disabled={act.busy} onClick={() => void edit("reject", {}, "「違う」にしました。候補から消えます。")}>
            違う（候補から消す）
          </Button>
          {can("rename") && (
            <Button size="small" icon={<EditRegular />} onClick={() => setRename(true)}>
              名前を変える
            </Button>
          )}
        </div>
      ) : (
      <div className={s.row + " dg-group-edits"}>
        {can("confirm") && g.status !== "confirmed" && (
          <Button size="small" icon={<CheckmarkRegular />} disabled={act.busy} onClick={() => void edit("confirm", {}, "「あなたが確かめた」にしました。")}>
            正しいと確かめた
          </Button>
        )}
        {can("rename") && (
          <Button size="small" icon={<EditRegular />} onClick={() => setRename(true)}>
            名前を変える
          </Button>
        )}
        {can("merge") && (
          <Button size="small" icon={<MergeRegular />} title="ほかのまとまりをここへまとめる" onClick={() => setMerge(true)}>
            まとめる
          </Button>
        )}
        {can("dismiss") && g.status !== "dismissed" && (
          <Button size="small" icon={<DismissCircleRegular />} title="このまとまりは使わない" onClick={() => setDismiss(true)}>
            使わない
          </Button>
        )}
        {g.status === "dismissed" && dismissOverride && (
          <Button
            size="small"
            disabled={act.busy}
            onClick={async () => {
              const r = await act.run(() => call("override_undo", { id: dismissOverride.id }));
              if (r) {
                onChanged("「使わない」を取り消しました。");
              }
            }}
          >
            「使わない」を取り消す
          </Button>
        )}
      </div>
      )}
      {g.kind === "record" && !isCand && (
        <Text size={200} className={s.muted}>
          回ごとに 1 件ずつ増える記録です。どの回も要るので、いちばん新しいものを選んだり、古い回を片付けたりはしません。整理案では同じフォルダに回の順で並べます。
        </Text>
      )}
      <ErrorBar text={act.error} title="修正できませんでした" />

      <Text weight="semibold">
        ファイル（{n(g.member_total)} 件{g.kind === "series" ? "、古い順" : g.kind === "record" ? "、回の順" : ""}）
      </Text>
      <VirtualTable
        ariaLabel={`「${g.name}」に入っているファイル`}
        list={members}
        getKey={(m) => m.file_id}
        activeKey={member?.file_id ?? null}
        rowHeight={52}
        height={Math.min(364, Math.max(52, (g.member_total || 1) * 52))}
        emptyText="ファイルがありません。"
        onOpen={showMember}
        columns={[
          {
            key: "n",
            header: "ファイル名・分類の理由",
            width: "minmax(0, 1fr)",
            render: (m) => (
              <div className="dg-group-file">
                <FileIcon ext={m.name.includes(".") ? m.name.split(".").at(-1) : undefined} compact />
                <TwoLine
                title={`${m.rel_path}\n${plain(m.evidence_text)}`}
                top={
                  <>
                    {m.name}
                    {m.role === "rep" && isDup ? "（代表）" : ""}
                    {/* 定期の記録は回ごとに要る記録なので、いちばん新しいものの印は付けない */}
                    {g.kind === "series" && m.evidence?.latest ? "（いちばん新しい版）" : ""}
                    {g.output?.mode === "latest" && !m.evidence?.latest ? "（出力しない）" : ""}
                    {g.kind === "record" && m.evidence?.order ? `（${n(m.evidence.order)} 回目）` : ""}
                    {m.source === "user" ? "（あなたが入れた）" : ""}
                  </>
                }
                bottom={isDup ? m.rel_path : m.unanalyzed_reason ? `中身を読めない（${unanalyzedLabel(m.unanalyzed_reason)}）／${plain(m.evidence_text)}` : plain(m.evidence_text)}
                />
              </div>
            ),
          },
          { key: "s", header: "確かさ", width: "62px", align: "end", render: (m) => <Confidence strength={m.strength} label={m.strength_label} /> },
          { key: "z", header: "大きさ", width: "72px", align: "end", render: (m) => bytes(m.size) },
        ]}
      />
      {member && (
        <div ref={detail} className={s.col + " dg-member-detail"} role="region" aria-label="ファイルの詳細"
          tabIndex={-1} onKeyDown={e => {
            if (e.key === "Escape" && e.currentTarget.contains(e.target as Node)) {
              e.preventDefault();
              backToMembers();
            }
          }}>
          <Button className="dg-back" size="small" appearance="subtle" icon={<ArrowLeftRegular />}
            title="一覧に戻る（Esc）" onClick={backToMembers}>ファイル一覧に戻る</Button>
          <div className={s.row} style={{ justifyContent: "space-between" }}>
            <h3 className={s.h3}>{member.name}</h3>
            {!isDup && !isCand && g.status !== "dismissed" && (
              <div className={s.row}>
                {can("exclude") && (
                  <Button
                    size="small"
                    icon={<SubtractCircleRegular />}
                    disabled={act.busy}
                    onClick={async () => {
                      const r = await edit("exclude", { file_id: member.file_id }, `「${member.name}」をこのまとまりから外しました。`);
                      if (r) setMember(null);
                    }}
                  >
                    このまとまりから外す
                  </Button>
                )}
                {can("include") && (
                  <Button size="small" icon={<ArrowRightRegular />} onClick={() => setMoveTo(true)}>
                    別のまとまりへ…
                  </Button>
                )}
              </div>
            )}
          </div>
          <div className={s.row}>
            <Confidence strength={member.strength} label={member.strength_label} detail />
            <Text size={200}>{plain(member.evidence_text)}</Text>
          </div>
          {member.warnings.length > 0 && (
            <Text size={200}>本文の読み取りに疑い：{member.warnings.map((w) => WARNING_LABEL[w] ?? w).join("、")}（名前だけで判断しています）</Text>
          )}
          <FilePanel fileId={member.file_id} />
        </div>
      )}

      <RenameDialog
        open={rename}
        current={g.user_name ?? ""}
        autoName={g.auto_name}
        busy={act.busy}
        error={act.error}
        onCancel={() => setRename(false)}
        onSave={(name) => void edit("rename", { name }, name ? `名前を「${name}」にしました。` : "自動の名前に戻しました。")}
      />
      {merge && <GroupPicker
        open
        title={`「${g.name}」へまとめるまとまりを選ぶ`}
        kind={g.kind}
        excludeId={g.id}
        confirmLabel="選んだまとまりをここへまとめる"
        busy={act.busy}
        error={act.error}
        onCancel={() => setMerge(false)}
        onPick={(o) => void edit("merge", { other_group_id: o.id }, `「${o.name}」をまとめました（「${o.name}」は「使わない」として残ります）。`)}
      >
        <Text size={200}>選んだまとまりのファイルをすべて「{g.name}」に入れます。選んだほうは「使わない」として残ります。</Text>
      </GroupPicker>}
      {moveTo && Boolean(member) && <GroupPicker
        open
        title={`「${member?.name ?? ""}」を入れるまとまりを選ぶ`}
        kind={g.kind}
        kinds={EDIT_KINDS}
        excludeId={g.id}
        confirmLabel={moveMode === "move" ? "選んだまとまりへ移す" : "選んだまとまりにも入れる"}
        busy={act.busy}
        error={act.error}
        onCancel={() => setMoveTo(false)}
        onPick={async (o) => {
          if (!member) return;
          const r = await act.run(() =>
            call("group_edit", {
              action: "include",
              group_id: o.id,
              file_id: member.file_id,
              ...(moveMode === "move" ? { from_group_id: g.id } : {}),
            }),
          );
          if (r) {
            setMoveTo(false);
            setMember(null);
            onChanged(`「${member.name}」を「${o.name}」へ${moveMode === "move" ? "移しました" : "も入れました"}。修正履歴から元に戻せます。`);
          }
        }}
      >
        <MoveModeChoice value={moveMode} onChange={setMoveMode} kind={g.kind} />
      </GroupPicker>}
      <ConfirmDialog
        open={dismiss}
        title="このまとまりを使わないことにしますか"
        confirmLabel="使わない"
        busy={act.busy}
        onCancel={() => setDismiss(false)}
        onConfirm={() => void edit("dismiss", {}, "「使わない」にしました。")}
      >
        <Text>
          「{g.name}」（{n(g.file_count)} 件）を、一覧と整理案の分け方に使わないことにします。ファイルそのものには何もしません。修正履歴から元に戻せます。
        </Text>
      </ConfirmDialog>
    </div>
  );
}

/* ------------------------------------------------------------------ 種類ごとの一覧 */

function KindTab({ kind, onChanged, openDups }: { kind: string; onChanged: () => void; openDups: OpenDuplicates }) {
  const s = useCommon();
  const st = useStyles();
  const gs = useApp((x) => x.groupSummary);
  const version = useApp((x) => x.version);
  const [status, setStatus] = useState("active");
  const [sort, setSort] = useState("file_count");
  const [q, setQ] = useState("");
  const [qa, setQa] = useState("");
  const [sel, setSel] = useState<number | null>(null);
  const [layer, setLayer] = useState<"groups" | "candidates">("groups");
  // 採用や除外で対象の行がなくなっても、一覧に操作結果を残す。
  const [note, setNote] = useState<string | null>(null);
  useEffect(() => { setNote(null); }, [layer, q, sort, status]);
  useEffect(() => {
    setSel(null);
    setLayer("groups");
  }, [kind]);
  useEffect(() => {
    const timer = window.setTimeout(() => setQa(q.trim()), 240);
    return () => window.clearTimeout(timer);
  }, [q]);
  useEffect(() => { setSel(null); }, [status, sort]);
  const cand = layer === "candidates";
  const k = gs?.kinds[kind];
  const list = usePaged<GroupItem>(
    (offset, limit) => {
      const page = viewPage<Paged<GroupItem>>("group_list", {
        kind,
        filter: { status: cand ? "candidate" : status, q: qa || undefined },
        sort,
        order: sort === "name" ? "asc" : "desc",
        offset,
        limit,
      });
      if (page instanceof Promise && !offset && !sel && !cand && !qa && status === "active" &&
          sort === "file_count" && k?.first_id && !useApp.getState().job) {
        void readView<GroupDetail>("group_detail", { id: k.first_id, offset: 0, limit: MEMBER_PAGE_SIZE })
          .catch(() => undefined);
      }
      return page;
    },
    [kind, status, sort, qa, version, cand],
    80,
  );
  // 入力直後に行を選んだ場合も、検索結果に残った行のパネルと選択中のファイルは保つ。
  const first = list.get(0)?.id;
  useEffect(() => {
    if (list.loading || list.total === null) return;
    setSel(id => id && list.loaded().some(x => x.id === id) ? id : first ?? null);
  }, [first, list.loading, list.total, qa]);
  const current = sel ?? first;
  const hasLayer = kind !== "dup" && k?.candidates !== undefined;
  const denom = kind === "dup" ? gs?.file_count ?? 0 : gs?.analyzable_count ?? 0;
  return (
    <div className={s.col + " dg-group-browser"}>
      <div className="dg-command dg-group-tools">
        {hasLayer && (
          <TabList
            size="small"
            selectedValue={layer}
            onTabSelect={(_, d) => {
              setLayer(d.value as "groups" | "candidates");
              setSel(null);
            }}
            aria-label="まとまりと候補"
          >
            <Tab value="groups">まとまり（{n(k?.groups)} 組）</Tab>
            <Tab value="candidates">
              候補（{n(k?.candidates)} 組・{n(k?.candidate_files)} 件）
            </Tab>
          </TabList>
        )}
        {!hasLayer && <Text size={200}>{n(k?.groups)} 組　{n(k?.files)} / {n(denom)} 件</Text>}
        <div className="dg-spacer" />
            <Input
              size="small"
              contentBefore={<SearchRegular />}
              placeholder="名前・ファイル・場所を検索"
              aria-label="まとまりを名前で探す"
              value={q}
              contentAfter={q ? <Button size="small" appearance="transparent" icon={<DismissCircleRegular />}
                aria-label="まとまりの検索を解除" title="検索を解除"
                onClick={() => { setQ(""); setQa(""); }} /> : undefined}
              onChange={(_, d) => setQ(d.value)}
              onKeyDown={(e) => e.key === "Enter" && !e.nativeEvent.isComposing && setQa(q.trim())}
            />
            {!cand && (
            <Dropdown
              size="small"
              aria-label="状態で絞る"
              value={{ active: "使うもの", confirmed: "あなたが確かめたもの", auto: "まだ確かめていないもの", dismissed: "使わないにしたもの", any: "すべて" }[status]}
              selectedOptions={[status]}
              onOptionSelect={(_, d) => setStatus(String(d.optionValue))}
            >
              <Option value="active">使うもの</Option>
              <Option value="auto">まだ確かめていないもの</Option>
              <Option value="confirmed">あなたが確かめたもの</Option>
              <Option value="dismissed">使わないにしたもの</Option>
              <Option value="any">すべて</Option>
            </Dropdown>
            )}
            <Dropdown
              size="small"
              aria-label="並べ方"
              value={{ file_count: "件数の多い順", total_bytes: "容量の大きい順", name: "名前の順", status: "状態の順" }[sort]}
              selectedOptions={[sort]}
              onOptionSelect={(_, d) => setSort(String(d.optionValue))}
            >
              <Option value="file_count">件数の多い順</Option>
              <Option value="total_bytes">容量の大きい順</Option>
              <Option value="name">名前の順</Option>
              <Option value="status">状態の順</Option>
            </Dropdown>
      </div>
      {gs && (kind === "series" || kind === "dup") && !cand && !q && !qa && status === "active" &&
        <AllChoices kind={kind} summary={gs} openDups={openDups} />}
      {note ? <Text size={200} role="status" style={{ color: tokens.colorPaletteGreenForeground1, overflowWrap: "anywhere" }}>
        {note}
      </Text> : cand && <Text className={s.muted} size={200}>候補は採用するまで整理案に使いません。</Text>}
      <div className={st.split + " dg-groups-split"}>
        <div className={s.col}>
          <VirtualTable
            ariaLabel={cand ? `${KIND_LABEL[kind]}の候補の一覧` : `${KIND_LABEL[kind]}の一覧`}
            list={list}
            getKey={(g) => g.id}
            activeKey={current}
            rowHeight={56}
            height="100%"
            emptyText={qa ? `検索条件に一致する${cand ? "候補" : "まとまり"}はありません。`
              : cand ? "確認が要る候補はありません。" : status === "active" ? `${KIND_LABEL[kind]}のまとまりは見つかりませんでした。` : "該当するまとまりはありません。"}
            onOpen={(g) => { setNote(null); setSel(g.id); }}
            columns={[
              {
                key: "n",
                header: "名前",
                width: "minmax(0, 1fr)",
                render: (g) => (
                  <div className={st.two} title={`${g.name}\n${plain(g.evidence_text)}\n例：${g.reps.map((r) => r.rel_path).join("\n")}`}>
                    <span className={st.name}>
                      {g.name}
                      {g.status !== "auto" && g.status !== "candidate" ? `（${statusText(g.status)}）` : ""}
                    </span>
                    <span className={st.sub}>
                      {g.output_mode && <b className="dg-choice-mark">
                        {{ keep: "削除しない", latest: "最新だけ", all: "すべて残す" }[g.output_mode]}</b>}
                      {g.latest_path ?? g.reps[0]?.rel_path}
                    </span>
                  </div>
                ),
              },
              { key: "c", header: "件数", width: "56px", align: "end", render: (g) => n(g.file_count) },
              { key: "s", header: "確かさ", width: "62px", align: "end", render: (g) => <Confidence strength={g.strength} label={g.strength_label} /> },
            ]}
          />
        </div>
        <div>
          {current ? (
            <GroupPanel key={current} groupId={current} onChanged={message => { setNote(message); onChanged(); }} openDups={openDups} />
          ) : (
            <div className={s.card}>
              <Text className={s.muted}>{list.loading ? "読み込んでいます…" : qa
                ? "検索欄の × を押すと、検索を解除できます。" : "条件を変えると該当するまとまりを探せます。"}</Text>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ 未分類・未解析 */

function FilesTab({ mode, onChanged }: { mode: "unclassified" | "unanalyzed"; onChanged: () => void }) {
  const s = useCommon();
  const st = useStyles();
  const gs = useApp((x) => x.groupSummary);
  const version = useApp((x) => x.version);
  const [sub, setSub] = useState<string>("");
  const [sel, setSel] = useState<FileItem | null>(null);
  const [pick, setPick] = useState(false);
  const act = useAction();
  const [note, setNote] = useState<string | null>(null);
  // 2 件以上を選んで新しいまとまりを作る（F8）
  const [checked, setChecked] = useState<Map<number, string>>(new Map());
  const [create, setCreate] = useState(false);
  const createAct = useAction();
  const [createNote, setCreateNote] = useState<string | null>(null);
  useEffect(() => {
    setSub("");
    setSel(null);
    setChecked(new Map());
  }, [mode]);
  const filter =
    mode === "unclassified" ? { unclassified: sub || true } : sub ? { unanalyzed_reason: sub } : { unanalyzed: true };
  const list = usePaged<FileItem>((offset, limit) => viewPage<Paged<FileItem>>("file_list", { filter, offset, limit }), [mode, sub, version]);
  const reasons = Object.entries(gs?.unanalyzed.by_reason ?? {}).sort((a, b) => b[1] - a[1]);
  return (
    <div className={s.col}>
      <div className={s.card}>
        {mode === "unclassified" ? (
          <>
            <Text>
              <b>ほかと似ていないファイル：中身を読めた {n(gs?.analyzable_count)} 件のうち {n(gs?.unclassified_count)} 件</b>。
              版違い・同じ番号や名前・同じ様式などの仲間が見つからなかったファイルです。<b>失敗ではありません。</b>整理案では、1 件ずつ置き場所が提案されます。
            </Text>
            <Text size={200} className={s.muted}>
              うち {n(gs?.term_only_count)} 件は、名前や本文に共通の語がある仲間に入っています。仲間があるのに入っていないものは、選んで「まとまりに入れる」で入れられます。
            </Text>
          </>
        ) : (
          <>
            <Text>
              <b>中身を読めなかったファイル：{of(gs?.unanalyzed.total, gs?.file_count)}</b>。名前・日付・種類だけで整理に入り、本文を手がかりにしたまとまりには入りません。
            </Text>
            <Text size={200} className={s.muted}>
              中身は「実物を開く」（読み取り専用の写し）で確かめられます。
            </Text>
          </>
        )}
      </div>
      <TabList size="small" selectedValue={sub} onTabSelect={(_, d) => setSub(String(d.value))} aria-label="絞り込み">
        {mode === "unclassified" ? (
          <>
            <Tab value="">すべて（{n(gs?.unclassified_count)}）</Tab>
            <Tab value="term_only">共通の語の仲間だけあり（{n(gs?.term_only_count)}）</Tab>
            <Tab value="no_term">仲間なし（{n((gs?.unclassified_count ?? 0) - (gs?.term_only_count ?? 0))}）</Tab>
          </>
        ) : (
          <>
            <Tab value="">すべて（{n(gs?.unanalyzed.total)}）</Tab>
            {reasons.map(([k, v]) => (
              <Tab key={k} value={k}>
                {unanalyzedLabel(k)}（{n(v)}）
              </Tab>
            ))}
          </>
        )}
      </TabList>
      <div className={s.row}>
        <Button
          size="small"
          icon={<AddCircleRegular />}
          disabled={checked.size < 2 || createAct.busy}
          onClick={() => {
            setCreateNote(null);
            setCreate(true);
          }}
        >
          {checked.size >= 2 ? `選んだ ${n(checked.size)} 件で新しいまとまりを作る…` : "左の「選ぶ」で 2 件以上選ぶと、新しいまとまりを作れます"}
        </Button>
        {checked.size > 0 && (
          <Button size="small" appearance="subtle" onClick={() => setChecked(new Map())}>
            選ぶのをやめる（{n(checked.size)} 件）
          </Button>
        )}
        {createNote && (
          <Text size={200} role="status" style={{ color: tokens.colorPaletteGreenForeground1 }}>
            {createNote}
          </Text>
        )}
      </div>
      <div className={st.split}>
        <VirtualTable
          ariaLabel={mode === "unclassified" ? "ほかと似ていないファイル" : "中身を読めなかったファイル"}
          list={list}
          getKey={(f) => f.id}
          selectable
          selected={new Set(checked.keys())}
          onToggle={(f) => {
            const nx = new Map(checked);
            if (nx.has(f.id)) nx.delete(f.id);
            else nx.set(f.id, f.name);
            setChecked(nx);
          }}
          activeKey={sel?.id ?? null}
          height={520}
          rowHeight={44}
          emptyText={mode === "unclassified" ? "ほかと似ていないファイルはありません。" : "中身を読めなかったファイルはありません。"}
          onOpen={(f) => setSel(f)}
          columns={[
            {
              key: "p",
              header: "ファイル名／入っているフォルダ",
              width: "minmax(0, 1fr)",
              render: (f) => <NameAndFolder name={f.name} relPath={f.rel_path} />,
            },
            ...(mode === "unanalyzed"
              ? [{ key: "r", header: "理由", width: "170px", render: (f: FileItem) => unanalyzedLabel(f.unanalyzed_reason) }]
              : []),
            { key: "z", header: "大きさ", width: "72px", align: "end" as const, render: (f: FileItem) => bytes(f.size) },
          ]}
        />
        <div className={st.panel}>
          {sel ? (
            <>
              <div className={s.row} style={{ justifyContent: "space-between" }}>
                <Text weight="semibold">{sel.name}</Text>
                <Button size="small" icon={<AddCircleRegular />} onClick={() => setPick(true)}>
                  まとまりに入れる…
                </Button>
              </div>
              {note && (
                <Text size={200} role="status">
                  {note}
                </Text>
              )}
              <FilePanel fileId={sel.id} />
            </>
          ) : (
            <Text className={s.muted}>一覧のファイルを選ぶ（クリックか Enter）と、詳細と本文の冒頭を出します。</Text>
          )}
        </div>
      </div>
      {pick && Boolean(sel) && <GroupPicker
        open
        title={`「${sel?.name ?? ""}」を入れるまとまりを選ぶ`}
        kind="series"
        kinds={EDIT_KINDS}
        confirmLabel="選んだまとまりに入れる"
        busy={act.busy}
        error={act.error}
        onCancel={() => setPick(false)}
        onPick={async (o) => {
          if (!sel) return;
          const r = await act.run(() => call("group_edit", { action: "include", group_id: o.id, file_id: sel.id }));
          if (r) {
            setNote(`「${o.name}」に入れました。修正履歴から元に戻せます。`);
            setPick(false);
            onChanged();
          }
        }}
      />}
      <CreateGroupDialog
        open={create}
        files={[...checked].map(([id, name]) => ({ id, name }))}
        kinds={EDIT_KINDS}
        busy={createAct.busy}
        error={createAct.error}
        onCancel={() => setCreate(false)}
        onCreate={async (kind, name) => {
          const r = await createAct.run(() =>
            call<{ group: GroupItem | null; unapplied: unknown[] }>("group_create", { kind, file_ids: [...checked.keys()], ...(name ? { name } : {}) }),
          );
          if (r) {
            setCreate(false);
            setChecked(new Map());
            setCreateNote(
              `${KIND_LABEL[kind]}のまとまり「${r.group?.name ?? name}」を作りました（${n(r.group?.file_count ?? 0)} 件）。「${KIND_SHORT[kind]}」の一覧で見られます。修正履歴から取り消せます。`,
            );
            onChanged();
          }
        }}
      />
    </div>
  );
}

/* ------------------------------------------------------------------ 画面 */

export function GroupsScreen() {
  const s = useCommon();
  const gs = useApp((x) => x.groupSummary);
  const tab = useApp((x) => x.groupsTab);
  const setTab = useApp((x) => x.setGroupsTab);
  const refresh = useApp((x) => x.refresh);
  const busy = useApp((x) => Boolean(x.job));
  const setStage = useApp((x) => x.setStage);
  const [dups, setDups] = useState<"all" | DuplicateTarget | null>(null);
  const [rules, setRules] = useState(false);
  const [hist, setHist] = useState(false);
  const [diff, setDiff] = useState<{ open: boolean; runId?: number | null }>({ open: false });
  const [err, setErr] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);

  const changed = () => void refresh().catch((e) => setErr(userMessage(e)));
  const reanalyze = async () => {
    setErr(null);
    setMsg(null);
    try {
      const r = await analyzeOnly();
      if (r) setErr(r);
      else {
        const st = useApp.getState().groupSummary;
        setDiff({ open: true, runId: st?.analysis.run_id ?? null });
      }
    } catch (e) {
      setErr(userMessage(e));
    }
  };

  if (!gs) return <div className={s.page}>まとまりを読み込んでいます…</div>;
  const stale = gs.analysis.stale_reason;

  return (
    <div className={s.page + " dg-groups"}>
      {dups !== null && <DuplicateReview target={dups === "all" ? undefined : dups} onClose={() => setDups(null)} onRescan={() => {
        void scanAndAnalyze({}).then(setMsg, e => setErr(userMessage(e)));
      }} />}
      <div className="dg-page-heading">
        <h1 className={s.h2} title={`分析日時 ${dt(gs.analysis.finished_at)}`}>まとまり</h1>
        <Text size={200} className={s.muted}>分析日時 {dt(gs.analysis.finished_at)}</Text>
        {!stale && gs.output_estimate != null &&
          <OutputRatio label="出力の見込み" total={gs.file_count} included={gs.output_estimate} />}
        <div className={s.row}>
          <Button appearance="subtle" size="small" icon={<SettingsRegular />} onClick={() => setRules(true)}>
            分析設定
          </Button>
          <Tooltip content="設定と修正を反映して、読み取った記録だけで分析し直します（ファイルは読み直しません）" relationship="description">
            <Button appearance="subtle" size="small" icon={<ArrowSyncRegular />} disabled={busy} onClick={() => void reanalyze()}>
              再分析
            </Button>
          </Tooltip>
          <Button appearance="subtle" size="small" icon={<BranchCompareRegular />} onClick={() => setDiff({ open: true })}>
            変更点
          </Button>
          <Button appearance="subtle" size="small" icon={<HistoryRegular />} onClick={() => setHist(true)}>
            修正履歴
          </Button>
          <Button size="small" appearance="primary" icon={<ArrowExportRegular />} onClick={() => setStage("plans")}>
            整理案へ進む
          </Button>
        </div>
      </div>
      {stale && (
        <InfoBar intent="warning" title="分析し直すと反映されます">
          {STALE_TEXT[stale] ?? ""}「再分析」を押すと反映します。あなたの修正は保たれます。
        </InfoBar>
      )}
      {gs.analysis.unapplied_overrides > 0 && (
        <InfoBar intent="warning" title={`適用できなかった修正が ${n(gs.analysis.unapplied_overrides)} 件あります`}>
          「修正履歴」で理由を確かめられます。
        </InfoBar>
      )}
      <ErrorBar text={err} />
      {msg && <InfoBar>{msg}</InfoBar>}
      <TabList className="dg-kinds" size="small" selectedValue={tab} onTabSelect={(_, d) => setTab(String(d.value))} aria-label="まとまりの種類">
        {GROUP_KINDS.map(k => (
          <Tab key={k} value={k} aria-label={KIND_SHORT[k] + "（" + n(gs.kinds[k]?.groups) + " 組）"}>
            {KIND_SHORT[k]}<small>{n(gs.kinds[k]?.groups)} 組{gs.kinds[k]?.candidates ? " ・ 候補 " + n(gs.kinds[k]?.candidates) : ""}</small>
          </Tab>
        ))}
        <Tab value="unclassified">似ていないもの<small>{n(gs.unclassified_count)} 件</small></Tab>
        <Tab value="unanalyzed">読めないもの<small>{n(gs.unanalyzed.total)} 件</small></Tab>
      </TabList>
      {GROUP_KINDS.includes(tab) ? (
        <KindTab key={tab} kind={tab} onChanged={changed} openDups={setDups} />
      ) : (
        <FilesTab mode={tab as "unclassified" | "unanalyzed"} onChanged={changed} />
      )}
      <RulesDialog
        open={rules}
        onClose={() => setRules(false)}
        onSaved={(needs) => {
          setRules(false);
          changed();
          if (needs) setMsg("設定を保存しました。「再分析」を押すと反映します。");
        }}
      />
      {hist && <OverridesDialog open onClose={() => setHist(false)} onChanged={changed} />}
      <DiffDialog open={diff.open} runId={diff.runId} onClose={() => setDiff({ open: false })} />
    </div>
  );
}
