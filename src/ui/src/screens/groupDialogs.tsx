import {
  Button,
  Checkbox,
  Dialog,
  DialogActions,
  DialogBody,
  DialogContent,
  DialogSurface,
  DialogTitle,
  Dropdown,
  Field,
  Input,
  Option,
  Radio,
  RadioGroup,
  Spinner,
  Table,
  TableBody,
  TableCell,
  TableHeader,
  TableHeaderCell,
  TableRow,
  Text,
  Textarea,
} from "@fluentui/react-components";
import { SearchRegular } from "@fluentui/react-icons";
import { useEffect, useState } from "react";
import { call, userMessage } from "../api/client";
import type { AnalysisRun, DiffKind, GroupItem, OverrideItem, Paged, RulesState } from "../api/types";
import { ConfirmDialog, ErrorBar, InfoBar, ListState, useAction, useCommon } from "../components/common";
import { usePaged } from "../components/usePaged";
import { VirtualTable } from "../components/VirtualTable";
import { GROUP_STATUS_LABEL, KIND_LABEL, KIND_ONE_LINE, OVERRIDE_LABEL, dt, n, plain } from "../lib/format";

/** 同じ種類の別の群を選ぶ。 */
export function GroupPicker(props: {
  open: boolean;
  title: string;
  kind: string;
  kinds?: string[];
  excludeId?: number;
  confirmLabel: string;
  children?: React.ReactNode;
  busy?: boolean;
  error?: string | null;
  onPick: (g: GroupItem) => void;
  onCancel: () => void;
}) {
  const s = useCommon();
  const [kind, setKind] = useState(props.kind);
  const [q, setQ] = useState("");
  const [qa, setQa] = useState("");
  const [sel, setSel] = useState<GroupItem | null>(null);
  useEffect(() => {
    if (props.open) {
      setKind(props.kind);
      setSel(null);
      setQ("");
      setQa("");
    }
  }, [props.open, props.kind]);
  const list = usePaged<GroupItem>(
    async (offset, limit) => {
      const r = await call<Paged<GroupItem>>("group_list", { kind, filter: { status: "active", q: qa || undefined }, offset, limit });
      return r;
    },
    [kind, qa, props.open],
  );
  return (
    <Dialog open={props.open} onOpenChange={(_, d) => !d.open && props.onCancel()}>
      <DialogSurface style={{ maxWidth: 820, width: "86vw" }}>
        <DialogBody>
          <DialogTitle>{props.title}</DialogTitle>
          <DialogContent>
            <div className={s.col}>
              {props.children}
              <div className={s.row}>
                {props.kinds && props.kinds.length > 1 && (
                  <Dropdown
                    aria-label="まとまりの種類"
                    value={KIND_LABEL[kind]}
                    selectedOptions={[kind]}
                    onOptionSelect={(_, d) => {
                      setKind(String(d.optionValue));
                      setSel(null);
                    }}
                  >
                    {props.kinds.map((k) => (
                      <Option key={k} value={k} text={KIND_LABEL[k]}>
                        <div style={{ display: "flex", flexDirection: "column" }}>
                          <span>{KIND_LABEL[k]}</span>
                          {KIND_ONE_LINE[k] && <span style={{ fontSize: 12, opacity: 0.75 }}>{KIND_ONE_LINE[k]}</span>}
                        </div>
                      </Option>
                    ))}
                  </Dropdown>
                )}
                {props.kinds && props.kinds.length > 1 && KIND_ONE_LINE[kind] && <Text size={200}>{KIND_ONE_LINE[kind]}</Text>}
                <Input
                  contentBefore={<SearchRegular />}
                  placeholder="名前で探す"
                  aria-label="まとまりを名前で探す"
                  value={q}
                  onChange={(_, d) => setQ(d.value)}
                  onKeyDown={(e) => e.key === "Enter" && setQa(q.trim())}
                />
                <Button onClick={() => setQa(q.trim())}>探す</Button>
              </div>
              <VirtualTable
                ariaLabel="選べるまとまり"
                list={list}
                getKey={(g) => g.id}
                activeKey={sel?.id ?? null}
                height={300}
                emptyText="選べるまとまりがありません。"
                onOpen={(g) => g.id !== props.excludeId && setSel(g)}
                columns={[
                  {
                    key: "n",
                    header: "名前",
                    width: "minmax(0, 1fr)",
                    render: (g) => (g.id === props.excludeId ? `${g.name}（いま見ているもの）` : g.name),
                  },
                  { key: "c", header: "件数", width: "70px", align: "end", render: (g) => n(g.file_count) },
                  { key: "r", header: "入っているファイルの例", width: "minmax(0, 1fr)", render: (g) => g.reps.map((r) => r.name).join("、") },
                ]}
              />
              <Text size={200}>選んだもの：{sel ? `${KIND_LABEL[sel.kind]}「${sel.name}」（${n(sel.file_count)} 件）` : "まだ選んでいません"}</Text>
              <ErrorBar text={props.error ?? null} />
            </div>
          </DialogContent>
          <DialogActions>
            <Button onClick={props.onCancel} disabled={props.busy}>
              やめる
            </Button>
            <Button appearance="primary" disabled={!sel || props.busy} onClick={() => sel && props.onPick(sel)}>
              {props.busy && <Spinner size="tiny" />}
              {props.confirmLabel}
            </Button>
          </DialogActions>
        </DialogBody>
      </DialogSurface>
    </Dialog>
  );
}

/** 選んだ 2 件以上のファイルで、新しいまとまりを作る（F8）。種類と名前（任意）を選ぶ。 */
export function CreateGroupDialog(props: {
  open: boolean;
  files: { id: number; name: string }[];
  kinds: string[];
  busy?: boolean;
  error?: string | null;
  onCreate: (kind: string, name: string) => void;
  onCancel: () => void;
}) {
  const s = useCommon();
  const [kind, setKind] = useState(props.kinds[0]);
  const [name, setName] = useState("");
  useEffect(() => {
    if (props.open) {
      setKind(props.kinds[0]);
      setName("");
    }
  }, [props.open, props.kinds]);
  return (
    <Dialog open={props.open} onOpenChange={(_, d) => !d.open && props.onCancel()}>
      <DialogSurface style={{ maxWidth: 640 }}>
        <DialogBody>
          <DialogTitle>選んだ {n(props.files.length)} 件で新しいまとまりを作る</DialogTitle>
          <DialogContent>
            <div className={s.col}>
              <Text size={200}>
                入れるファイル：{props.files.slice(0, 5).map((f) => f.name).join("、")}
                {props.files.length > 5 ? ` ほか ${n(props.files.length - 5)} 件` : ""}
              </Text>
              <Field label="まとまりの種類">
                <RadioGroup value={kind} onChange={(_, d) => setKind(d.value)} aria-label="まとまりの種類">
                  {props.kinds.map((k) => (
                    <Radio
                      key={k}
                      value={k}
                      label={
                        <span style={{ display: "flex", flexDirection: "column" }}>
                          <span>{KIND_LABEL[k]}</span>
                          {KIND_ONE_LINE[k] && <span style={{ fontSize: 12, opacity: 0.75 }}>{KIND_ONE_LINE[k]}</span>}
                        </span>
                      }
                    />
                  ))}
                </RadioGroup>
              </Field>
              <Field label="名前（空にすると Digger が付けます）">
                <Input value={name} onChange={(_, d) => setName(d.value)} aria-label="新しいまとまりの名前" />
              </Field>
              <Text size={200}>
                ファイルそのものには何もしません。分析し直しても、このまとまりは作り直されます。修正の履歴から取り消せます（取り消すと、作ったあとにこのまとまりへ付けた修正も一緒に取り消します）。
              </Text>
              <ErrorBar text={props.error ?? null} />
            </div>
          </DialogContent>
          <DialogActions>
            <Button onClick={props.onCancel} disabled={props.busy}>
              やめる
            </Button>
            <Button appearance="primary" disabled={props.busy || props.files.length < 2} onClick={() => props.onCreate(kind, name.trim())}>
              {props.busy && <Spinner size="tiny" />}
              まとまりを作る
            </Button>
          </DialogActions>
        </DialogBody>
      </DialogSurface>
    </Dialog>
  );
}

/** 名前を変える（空にすると自動の名前に戻す）。 */
export function RenameDialog(props: {
  open: boolean;
  current: string;
  autoName: string;
  busy?: boolean;
  error?: string | null;
  onSave: (name: string) => void;
  onCancel: () => void;
}) {
  const [v, setV] = useState(props.current);
  useEffect(() => {
    if (props.open) setV(props.current);
  }, [props.open, props.current]);
  return (
    <Dialog open={props.open} onOpenChange={(_, d) => !d.open && props.onCancel()}>
      <DialogSurface style={{ maxWidth: 520 }}>
        <DialogBody>
          <DialogTitle>名前を変える</DialogTitle>
          <DialogContent>
            <Field label="新しい名前" hint={`空にすると Digger が付けた名前（${props.autoName}）に戻します。分析し直しても、付けた名前は変わりません。`}>
              <Input value={v} onChange={(_, d) => setV(d.value)} onKeyDown={(e) => e.key === "Enter" && props.onSave(v.trim())} />
            </Field>
            <ErrorBar text={props.error ?? null} />
          </DialogContent>
          <DialogActions>
            <Button onClick={props.onCancel} disabled={props.busy}>
              やめる
            </Button>
            <Button appearance="primary" onClick={() => props.onSave(v.trim())} disabled={props.busy}>
              名前を保存
            </Button>
          </DialogActions>
        </DialogBody>
      </DialogSurface>
    </Dialog>
  );
}

/** 修正の履歴と取り消し。 */
export function OverridesDialog(props: { open: boolean; onClose: () => void; onChanged: () => void }) {
  const s = useCommon();
  const [activeOnly, setActiveOnly] = useState(true);
  const [tick, setTick] = useState(0);
  const undo = useAction();
  const [unapplied, setUnapplied] = useState(0);
  const list = usePaged<OverrideItem>(
    async (offset, limit) => {
      const r = await call<Paged<OverrideItem> & { unapplied_count: number }>("override_list", { active_only: activeOnly, offset, limit });
      setUnapplied(r.unapplied_count);
      return r;
    },
    [activeOnly, tick, props.open],
  );
  // まとまりを作った記録の取り消しは、後から付けた修正も消えるので、先に確かめる（F8）
  const [askCreate, setAskCreate] = useState<OverrideItem | null>(null);
  const doUndo = async (o: OverrideItem) => {
    const r = await undo.run(() => call("override_undo", { id: o.id }));
    if (r) {
      setAskCreate(null);
      setTick((t) => t + 1);
      props.onChanged();
    }
  };
  return (
    <Dialog open={props.open} onOpenChange={(_, d) => !d.open && props.onClose()}>
      <DialogSurface style={{ maxWidth: 1000, width: "90vw" }}>
        <DialogBody>
          <DialogTitle>修正履歴</DialogTitle>
          <DialogContent>
            <div className={s.col}>
              <Text size={200}>
                あなたが行った修正（外す・入れる・まとめる・作る・確かめた・使わない・名前の変更）の記録です。分析し直しても当て直します。取り消した修正も記録として残ります。
              </Text>
              {unapplied > 0 && (
                <InfoBar intent="warning" title={`当てられなかった修正が ${n(unapplied)} 件あります`}>
                  相手のまとまりが無くなったなどの理由で当てられなかった修正です。理由は各行に出しています。
                </InfoBar>
              )}
              <Checkbox checked={activeOnly} onChange={(_, d) => setActiveOnly(Boolean(d.checked))} label="取り消していない修正だけを出す" />
              <VirtualTable
                ariaLabel="修正の履歴"
                list={list}
                getKey={(o) => o.id}
                rowHeight={44}
                height={360}
                emptyText="修正はまだありません。"
                columns={[
                  { key: "a", header: "したこと", width: "150px", render: (o) => OVERRIDE_LABEL[o.action] ?? o.action_label },
                  {
                    key: "g",
                    header: "対象",
                    width: "minmax(0, 1fr)",
                    render: (o) => (
                      o.action === "rename" ? (
                        <div style={{ display: "flex", flexDirection: "column", minWidth: 0 }}>
                          <span className={s.path} title={String(o.payload?.name ?? "")}>
                            {o.payload?.name ? `名前を「${String(o.payload.name)}」にした` : "名前を Digger が付けた名前に戻した"}
                          </span>
                          <span className={s.path} style={{ fontSize: 12 }}>
                            {KIND_LABEL[o.kind] ?? o.kind}のまとまり
                            {o.payload?.prev_name ? `（前の名前「${String(o.payload.prev_name)}」）` : ""}
                          </span>
                        </div>
                      ) : (
                        <div style={{ display: "flex", flexDirection: "column", minWidth: 0 }}>
                          <span className={s.path} title={`${KIND_LABEL[o.kind] ?? o.kind}「${o.group_name ?? ""}」`}>
                            {`${KIND_LABEL[o.kind] ?? o.kind}「${o.group_name ?? "（無くなったまとまり）"}」`}
                          </span>
                          <span className={s.path} style={{ fontSize: 12 }}>
                            {o.file_path ?? ""}
                          </span>
                        </div>
                      )
                    ),
                  },
                  { key: "t", header: "日時", width: "140px", render: (o) => dt(o.created_at) },
                  {
                    key: "s",
                    header: "状態",
                    width: "170px",
                    render: (o) => (o.active ? (o.unapplied_reason ? `当てられなかった：${o.unapplied_reason}` : "当てています") : "取り消した"),
                  },
                  {
                    key: "u",
                    header: "操作",
                    width: "96px",
                    render: (o) =>
                      o.active ? (
                        <Button size="small" onClick={() => (o.action === "create" ? setAskCreate(o) : void doUndo(o))} disabled={undo.busy} aria-label={`修正「${OVERRIDE_LABEL[o.action] ?? o.action_label}」を取り消す`}>
                          取り消す
                        </Button>
                      ) : null,
                  },
                ]}
              />
              <ErrorBar text={undo.error} />
              <ConfirmDialog
                open={askCreate !== null}
                title="作ったまとまりを取り消しますか"
                confirmLabel="まとまりごと取り消す"
                busy={undo.busy}
                onCancel={() => setAskCreate(null)}
                onConfirm={() => askCreate && void doUndo(askCreate)}
              >
                <Text>
                  {KIND_LABEL[askCreate?.kind ?? ""] ?? ""}のまとまり「{askCreate?.group_name ?? ""}」を無くします。作ったあとにこのまとまりへ付けた修正（名前の変更・入れる・外す・確かめた・使わない）も、一緒に取り消します。
                </Text>
                <Text size={200}>ファイルそのものには何もしません。取り消した修正も、記録として履歴に残ります。</Text>
              </ConfirmDialog>
            </div>
          </DialogContent>
          <DialogActions>
            <Button appearance="primary" onClick={props.onClose}>
              閉じる
            </Button>
          </DialogActions>
        </DialogBody>
      </DialogSurface>
    </Dialog>
  );
}

/** 分析の前回との差。 */
export function DiffDialog(props: { open: boolean; onClose: () => void; runId?: number | null }) {
  const s = useCommon();
  const [runs, setRuns] = useState<AnalysisRun[] | null>(null);
  const [runId, setRunId] = useState<number | null>(null);
  const [diff, setDiff] = useState<{ run_id: number; diff: Record<string, DiffKind | boolean> } | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    if (!props.open) return;
    setErr(null);
    call<Paged<AnalysisRun>>("analysis_runs", { limit: 50 })
      .then((r) => {
        setRuns(r.items);
        setRunId(props.runId ?? r.items[0]?.id ?? null);
      })
      .catch((e) => setErr(userMessage(e)));
  }, [props.open, props.runId]);
  useEffect(() => {
    if (!props.open || runId === null) return;
    setDiff(null);
    call<{ run_id: number; diff: Record<string, DiffKind | boolean> }>("analysis_diff", { run_id: runId })
      .then(setDiff)
      .catch((e) => setErr(userMessage(e)));
  }, [props.open, runId]);
  const kinds = diff ? (Object.entries(diff.diff).filter(([, v]) => typeof v === "object") as [string, DiffKind][]) : [];
  const run = runs?.find((r) => r.id === runId);
  const isFirst = runs && runs.length > 0 && runs[runs.length - 1].id === runId;
  return (
    <Dialog open={props.open} onOpenChange={(_, d) => !d.open && props.onClose()}>
      <DialogSurface style={{ maxWidth: 960, width: "90vw" }}>
        <DialogBody>
          <DialogTitle>前回の分析との差</DialogTitle>
          <DialogContent>
            <div className={s.col}>
              <ErrorBar text={err} />
              <ListState loading={runs === null && !err} error={null} empty={runs?.length === 0} emptyText="分析の記録がありません。">
                <Field label="比べる分析">
                  <Dropdown
                    value={run ? `${dt(run.finished_at ?? run.started_at)} の分析` : ""}
                    selectedOptions={runId !== null ? [String(runId)] : []}
                    onOptionSelect={(_, d) => setRunId(Number(d.optionValue))}
                  >
                    {(runs ?? []).map((r) => (
                      <Option key={r.id} value={String(r.id)} text={`${dt(r.finished_at ?? r.started_at)} の分析`}>
                        {dt(r.finished_at ?? r.started_at)} の分析（未分類 {n(r.unclassified_count)} 件）
                      </Option>
                    ))}
                  </Dropdown>
                </Field>
                {isFirst && <Text size={200}>最初の分析なので、すべてが「新しい」として出ます。</Text>}
                {!diff ? (
                  <Spinner size="tiny" label="読み込んでいます…" />
                ) : (
                  <>
                    <Table size="small" aria-label="種類ごとの差">
                      <TableHeader>
                        <TableRow>
                          <TableHeaderCell>種類</TableHeaderCell>
                          <TableHeaderCell>新しいまとまり</TableHeaderCell>
                          <TableHeaderCell>無くなったまとまり</TableHeaderCell>
                          <TableHeaderCell>入ったファイル</TableHeaderCell>
                          <TableHeaderCell>外れたファイル</TableHeaderCell>
                        </TableRow>
                      </TableHeader>
                      <TableBody>
                        {kinds.map(([k, v]) => (
                          <TableRow key={k}>
                            <TableCell>{KIND_LABEL[k] ?? v.label}</TableCell>
                            <TableCell>{n(v.new_groups)}</TableCell>
                            <TableCell>{n(v.removed_groups)}</TableCell>
                            <TableCell>{n(v.added_members)}</TableCell>
                            <TableCell>{n(v.removed_members)}</TableCell>
                          </TableRow>
                        ))}
                      </TableBody>
                    </Table>
                    {diff.diff.changed === false && <Text>前回の分析から変わったところはありません。</Text>}
                    <Text weight="semibold">変わったところの例（種類ごとに最大 50 件）</Text>
                    <div style={{ maxHeight: 260, overflow: "auto" }} tabIndex={0} aria-label="変わったところの例">
                      {kinds.every(([, v]) => !v.examples?.length) ? (
                        <Text className={s.muted}>例はありません。</Text>
                      ) : (
                        kinds.map(([k, v]) =>
                          (v.examples ?? []).map((e, i) => (
                            <div key={`${k}-${i}`} style={{ fontSize: 12, padding: "2px 0" }}>
                              {KIND_LABEL[k]}：{e.change_label}「{e.group}」{e.path ? ` ― ${e.path}` : ""}
                            </div>
                          )),
                        )
                      )}
                    </div>
                  </>
                )}
              </ListState>
            </div>
          </DialogContent>
          <DialogActions>
            <Button appearance="primary" onClick={props.onClose}>
              閉じる
            </Button>
          </DialogActions>
        </DialogBody>
      </DialogSurface>
    </Dialog>
  );
}

const THRESHOLDS: { key: string; label: string; help: string; percent?: boolean; int?: boolean }[] = [
  { key: "series_same_name_min_similarity", label: "同じ名前でも、本文の重なりがこれより少なければ別の文書として分ける", help: "既定 15%", percent: true },
  { key: "series_content_min_similarity", label: "名前が違っても、本文の重なりがこれ以上なら版違いとみなす", help: "既定 85%", percent: true },
  { key: "template_min_jaccard", label: "表の見出しや記入欄がこれ以上同じなら、同じ様式とみなす", help: "既定 70%", percent: true },
  { key: "case_identifier_max_file_ratio", label: "全体のこれ以上のファイルに出る番号は、まとめる手がかりにしない", help: "既定 20%", percent: true },
  { key: "term_min_files", label: "共通の語として扱うのに要るファイルの数", help: "既定 3 件", int: true },
];

const LIST_RULES: { key: string; label: string; help: string; basic?: boolean }[] = [
  { key: "term_stoplist", label: "まとめるのに使わない語", help: "1 行に 1 つ。分け方の手がかりにしたくない語（例：レビュー、資料）。", basic: true },
  { key: "identifier_exclude", label: "まとめる手がかりにしない番号", help: "1 行に 1 つ。様式番号など、多くの文書に出るが案件ではない番号。例：ISO9001" },
  { key: "generic_names", label: "意味のない名前として扱う語", help: "1 行に 1 つ。この語だけの名前は、名前だけでは版違いと見なしません。例：資料" },
  { key: "identifier_patterns", label: "番号の形（担当者向け）", help: "1 行に 1 つ。番号の決まった形を、担当者が書きます。ふつうは空のままにします。" },
];

/** 見つけ方の設定（L14）。よく使う 3 つを先に出し、残りは「詳しい設定」に畳む。保存後は再分析が要る。 */
export function RulesDialog(props: { open: boolean; onClose: () => void; onSaved: (needs: boolean) => void }) {
  const s = useCommon();
  const [st, setSt] = useState<RulesState | null>(null);
  const [lists, setLists] = useState<Record<string, string>>({});
  const [th, setTh] = useState<Record<string, string>>({});
  const [fy, setFy] = useState("4");
  const [cap, setCap] = useState("50");
  const [more, setMore] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const save = useAction();
  useEffect(() => {
    if (!props.open) return;
    setErr(null);
    setMore(false);
    call<RulesState>("rules_get")
      .then((r) => {
        setSt(r);
        const l: Record<string, string> = {};
        for (const x of LIST_RULES) l[x.key] = ((r.rules[x.key] as string[] | undefined) ?? []).join("\n");
        setLists(l);
        const t: Record<string, string> = {};
        const ov = (r.rules.thresholds as Record<string, number> | undefined) ?? {};
        for (const x of THRESHOLDS) {
          const v = ov[x.key] ?? (r.effective[x.key] as number);
          t[x.key] = x.percent ? String(Math.round(v * 100)) : String(v);
        }
        setTh(t);
        setFy(String(r.effective.fiscal_year_start_month ?? 4));
        setCap(String(r.effective.folder_cap ?? 50));
      })
      .catch((e) => setErr(userMessage(e)));
  }, [props.open]);

  const defOf = (x: (typeof THRESHOLDS)[number]) => {
    const v = st?.defaults[x.key] as number | undefined;
    if (v === undefined) return "";
    return x.percent ? String(Math.round(v * 100)) : String(v);
  };

  const doSave = async () => {
    if (!st) return;
    const rules: Record<string, unknown> = {};
    for (const x of LIST_RULES) {
      const arr = (lists[x.key] ?? "")
        .split("\n")
        .map((v) => v.trim())
        .filter(Boolean);
      rules[x.key] = arr.length ? arr : null;
    }
    const thr: Record<string, number> = { ...((st.rules.thresholds as Record<string, number> | undefined) ?? {}) };
    for (const x of THRESHOLDS) {
      const raw = Number(th[x.key]);
      if (!Number.isFinite(raw)) {
        save.setError(`「${x.label}」は数で入力してください`);
        return;
      }
      const v = x.percent ? raw / 100 : Math.round(raw);
      if (v === st.defaults[x.key]) delete thr[x.key];
      else thr[x.key] = v;
    }
    rules.thresholds = Object.keys(thr).length ? thr : null;
    rules.fiscal_year_start_month = Number(fy) === 4 ? null : Number(fy);
    rules.folder_cap = Number(cap) === Number(st.defaults.folder_cap) ? null : Number(cap);
    const r = await save.run(() => call<RulesState>("rules_set", { rules }));
    if (r) props.onSaved(Boolean(r.needs_reanalysis));
  };

  const basicList = LIST_RULES.filter((x) => x.basic);
  const moreList = LIST_RULES.filter((x) => !x.basic);
  return (
    <Dialog open={props.open} onOpenChange={(_, d) => !d.open && props.onClose()}>
      <DialogSurface style={{ maxWidth: 900, width: "90vw" }}>
        <DialogBody>
          <DialogTitle>見つけ方の設定</DialogTitle>
          <DialogContent>
            <div className={s.col}>
              <Text size={200}>
                まとまりの見つけ方と、整理案の作り方を変えます。保存した後に「再分析」すると反映します（ファイルは読み直しません）。あなたの修正は保たれます。どれも「既定に戻す」で元に戻せます。
              </Text>
              <ErrorBar text={err} />
              {!st ? (
                <Spinner size="tiny" label="読み込んでいます…" />
              ) : (
                <>
                  <Text weight="semibold">よく使う設定</Text>
                  <div className={s.grid2}>
                    <Field label="年度の始まりの月" hint="整理案の「年度」の分け方に使います。既定 4 月">
                      <div className={s.row}>
                        <Dropdown value={`${fy} 月`} selectedOptions={[fy]} onOptionSelect={(_, d) => setFy(String(d.optionValue))}>
                          {Array.from({ length: 12 }, (_, i) => String(i + 1)).map((m) => (
                            <Option key={m} value={m} text={`${m} 月`}>
                              {m} 月
                            </Option>
                          ))}
                        </Dropdown>
                        <Button size="small" appearance="subtle" disabled={fy === "4"} onClick={() => setFy("4")}>
                          既定に戻す
                        </Button>
                      </div>
                    </Field>
                    <Field label="1 つのフォルダに置くファイルの数の上限" hint={`整理案で、これを超えるフォルダはさらに分けます。既定 ${n(Number(st.defaults.folder_cap ?? 50))} 件`}>
                      <div className={s.row}>
                        <Input type="number" value={cap} contentAfter="件" onChange={(_, d) => setCap(d.value)} />
                        <Button
                          size="small"
                          appearance="subtle"
                          disabled={Number(cap) === Number(st.defaults.folder_cap ?? 50)}
                          onClick={() => setCap(String(st.defaults.folder_cap ?? 50))}
                        >
                          既定に戻す
                        </Button>
                      </div>
                    </Field>
                    {basicList.map((x) => (
                      <Field key={x.key} label={x.label} hint={x.help}>
                        <Textarea resize="vertical" rows={3} value={lists[x.key] ?? ""} onChange={(_, d) => setLists({ ...lists, [x.key]: d.value })} />
                      </Field>
                    ))}
                  </div>
                  <Button
                    appearance="subtle"
                    onClick={() => setMore(!more)}
                    aria-expanded={more}
                    style={{ alignSelf: "flex-start" }}
                  >
                    {more ? "詳しい設定を閉じる" : "詳しい設定を開く（ふつうは変えません）"}
                  </Button>
                  {more && (
                    <>
                      <div className={s.grid2}>
                        {moreList.map((x) => (
                          <Field key={x.key} label={x.label} hint={x.help}>
                            <Textarea resize="vertical" rows={3} value={lists[x.key] ?? ""} onChange={(_, d) => setLists({ ...lists, [x.key]: d.value })} />
                          </Field>
                        ))}
                      </div>
                      <div className={s.grid2}>
                        {THRESHOLDS.map((x) => (
                          <Field key={x.key} label={x.label} hint={x.help}>
                            <div className={s.row}>
                              <Input
                                type="number"
                                value={th[x.key] ?? ""}
                                contentAfter={x.percent ? "%" : "件"}
                                onChange={(_, d) => setTh({ ...th, [x.key]: d.value })}
                              />
                              <Button size="small" appearance="subtle" disabled={th[x.key] === defOf(x)} onClick={() => setTh({ ...th, [x.key]: defOf(x) })}>
                                既定に戻す
                              </Button>
                            </div>
                          </Field>
                        ))}
                      </div>
                    </>
                  )}
                </>
              )}
              <ErrorBar text={save.error} title="保存できませんでした" />
            </div>
          </DialogContent>
          <DialogActions>
            <Button onClick={props.onClose} disabled={save.busy}>
              やめる
            </Button>
            <Button appearance="primary" onClick={() => void doSave()} disabled={!st || save.busy}>
              保存する
            </Button>
          </DialogActions>
        </DialogBody>
      </DialogSurface>
    </Dialog>
  );
}

/** 「別の群へ」：移す（元から外す）か、ほかにも入れるか。 */
export function MoveModeChoice({ value, onChange, kind }: { value: "move" | "add"; onChange: (v: "move" | "add") => void; kind: string }) {
  return (
    <RadioGroup value={value} onChange={(_, d) => onChange(d.value as "move" | "add")} aria-label="入れ方">
      <Radio value="move" label="このまとまりから外して、選んだまとまりへ移す" />
      <Radio value="add" label={kind === "case" ? "このまとまりにも残したまま、選んだ番号・名称のまとまりにも入れる" : "このまとまりにも残したまま、選んだまとまりにも入れる"} />
    </RadioGroup>
  );
}

export function statusText(st: string): string {
  return GROUP_STATUS_LABEL[st] ?? st;
}

export { plain };
