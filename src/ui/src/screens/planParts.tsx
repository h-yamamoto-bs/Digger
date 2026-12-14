import {
  Button,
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
  tokens,
} from "@fluentui/react-components";
import { AddRegular, ArrowDownRegular, ArrowUpRegular, DeleteRegular, DocumentArrowLeftRegular } from "@fluentui/react-icons";
import { useEffect, useRef, useState } from "react";
import { call, userMessage } from "../api/client";
import type { AxisInfo, Paged, PlanFile, PlanItem, PlanLevel, PlanNode } from "../api/types";
import { ErrorBar, InfoBar, useAction, useCommon } from "../components/common";
import { usePaged } from "../components/usePaged";
import { VirtualTable } from "../components/VirtualTable";
import { callOrJob } from "../store";
import { AXIS_LABEL, REJECT_REASONS, STYLE_EXAMPLE, STYLE_LABEL, levelName, n, pct } from "../lib/format";

/** 同じ整理案の、ある階層のフォルダを 1 つ選ぶ。 */
export function NodePicker(props: {
  open: boolean;
  planId: number;
  level: number;
  title: string;
  excludeId?: number;
  branch?: PlanNode;
  onRoot?: () => void;
  confirmLabel: string;
  busy?: boolean;
  error?: string | null;
  children?: React.ReactNode;
  onPick: (n: PlanNode) => void;
  /** 渡すと、先頭に「新しいフォルダを作って移す」を出す（名前と、選んだフォルダの下か、いちばん上か。N23） */
  onNewFolder?: (name: string, parent: PlanNode | null) => void;
  onCancel: () => void;
}) {
  const s = useCommon();
  const [sel, setSel] = useState<PlanNode | null>(null);
  const [newName, setNewName] = useState("");
  const [query, setQuery] = useState("");
  const [root, setRoot] = useState(false);
  const blocked = (x: PlanNode) => {
    if (x.id === props.excludeId || x.id === props.branch?.id) return "このフォルダ";
    if (!props.branch) return "";
    if (x.rel_path.startsWith(props.branch.rel_path + "/")) return "配下";
    if (x.id === props.branch.parent_id) return "現在の親";
    if (x.status === "rejected") return "修正待ち";
    return "";
  };
  useEffect(() => {
    if (props.open) {
      setSel(null);
      setNewName("");
      setQuery("");
      setRoot(false);
    }
  }, [props.open]);
  const list = usePaged<PlanNode>(
    (offset, limit) => props.open ? call<PlanLevel>("plan_level", { plan_id: props.planId, level: props.level, offset, limit, sort: "rel_path", q: query }) : Promise.resolve({ items: [], total: 0 }),
    [props.planId, props.level, props.open, query],
  );
  return (
    <Dialog open={props.open} onOpenChange={(_, d) => !d.open && props.onCancel()}>
      <DialogSurface style={{ maxWidth: 760, width: "86vw" }}>
        <DialogBody>
          <DialogTitle>{props.title}</DialogTitle>
          <DialogContent>
            <div className={s.col}>
              {props.children}
              {props.onNewFolder && (
                <div className={s.row} role="group" aria-label="新しいフォルダを作って移す" style={{ border: `1px solid ${tokens.colorNeutralStroke2}`, borderRadius: 4, padding: 8 }}>
                  <Text size={200} weight="semibold">
                    新しいフォルダを作って移す：
                  </Text>
                  <Input value={newName} onChange={(_, d) => setNewName(d.value)} placeholder="例：台帳・名簿" aria-label="新しいフォルダの名前" style={{ minWidth: 200 }} />
                  <Button size="small" appearance="primary" disabled={!newName.trim() || props.busy} onClick={() => props.onNewFolder?.(newName.trim(), sel)}>
                    {sel ? `「${sel.rel_path}」の下に作って移す` : "いちばん上に作って移す"}
                  </Button>
                  <Text size={200} className={s.muted}>
                    下の一覧でフォルダを選ぶと、その下に作ります。
                  </Text>
                </div>
              )}
              <div className={s.row}>
                <Input type="search" aria-label="移し先を検索" placeholder="フォルダ名で絞り込み" value={query}
                  style={{ flex: 1 }} onChange={(_, d) => { setRoot(false); setSel(null); setQuery(d.value); }} />
                {props.onRoot && <Button aria-pressed={root} disabled={props.busy} appearance={root ? "primary" : "secondary"}
                  onClick={() => { setSel(null); setRoot(true); }}>最上位を選ぶ</Button>}
              </div>
              <VirtualTable
                ariaLabel="選べるフォルダ"
                list={list}
                getKey={(x) => x.id}
                activeKey={sel?.id ?? null}
                height={300}
                emptyText="選べるフォルダがありません。"
                onOpen={(x) => { setRoot(false); setSel(blocked(x) ? null : x); }}
                columns={[
                  {
                    key: "p",
                    header: "整理後の場所",
                    width: "minmax(0, 1fr)",
                    render: (x) => blocked(x) ? <span className={s.muted}>{x.rel_path}（{blocked(x)}）</span> : x.rel_path,
                  },
                  { key: "c", header: "中のファイル", width: "96px", align: "end", render: (x) => `${n(x.desc_files)} 件` },
                ]}
              />
              {props.branch ? <div aria-live="polite" style={{ overflowWrap: "anywhere" }}>
                変更後　<strong>{root ? props.branch.name : sel ? sel.rel_path + "/" + props.branch.name : "上の一覧から親フォルダを選んでください"}</strong>
              </div> : <Text size={200}>選んだもの：{sel ? sel.rel_path : "まだ選んでいません"}</Text>}
              <ErrorBar text={props.error ?? null} />
            </div>
          </DialogContent>
          <DialogActions>
            <Button onClick={props.onCancel} disabled={props.busy}>
              やめる
            </Button>
            <Button appearance="primary" disabled={(!sel && !root) || props.busy}
              onClick={() => root ? props.onRoot?.() : sel && props.onPick(sel)}>
              {props.confirmLabel}
            </Button>
          </DialogActions>
        </DialogBody>
      </DialogSurface>
    </Dialog>
  );
}

/** フォルダを直す（L18。処理側では「拒否と理由」の 6 種類）。 */
export function RejectDialog(props: {
  open: boolean;
  node: PlanNode | null;
  planId: number;
  deepest: number;
  initialReason?: string;
  onDone: (msg: string, reason: string) => void;
  onCancel: () => void;
}) {
  const s = useCommon();
  const [reason, setReason] = useState("unclear_name");
  const [name, setName] = useState("");
  const [text, setText] = useState("");
  const [target, setTarget] = useState<PlanNode | null>(null);
  const [pickTarget, setPickTarget] = useState(false);
  const [checked, setChecked] = useState<Set<number>>(new Set());
  const [fileAction, setFileAction] = useState<"move" | "exclude">("move");
  const [moveTarget, setMoveTarget] = useState<PlanNode | null>(null);
  const [pickMove, setPickMove] = useState(false);
  const act = useAction();
  const node = props.node;
  useEffect(() => {
    if (props.open) {
      setReason(props.initialReason ?? "unclear_name");
      setName(node?.name ?? "");
      setText("");
      setTarget(null);
      setChecked(new Set());
      setMoveTarget(null);
      setFileAction("move");
      act.setError(null);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [props.open, node?.id, props.initialReason]);
  const files = usePaged<PlanItem>(
    (offset, limit) =>
      node ? call<Paged<PlanItem>>("plan_node_files", { node_id: node.id, recursive: true, sort: "record", offset, limit }) : Promise.resolve({ total: 0, items: [] }),
    [node?.id, props.open],
  );
  const sources = node?.basis.group?.sources ?? [];

  const submit = async () => {
    if (!node) return;
    let payload: Record<string, unknown> = {};
    if (reason === "unclear_name") payload = { name };
    if (reason === "same_as_other") payload = { target_node_id: target?.id };
    if (reason === "other") payload = { text };
    if (reason === "wrong_files") {
      const ids = Array.from(checked);
      if (fileAction === "move") {
        payload = { moves: ids.map((file_id) => ({ file_id, node_id: moveTarget?.id })) };
      } else {
        const excludes: { file_id: number; group_id: number }[] = [];
        const srcIds = new Set(sources.map((x) => x.group_id));
        for (const fid of ids) {
          const pf = await call<PlanFile>("plan_file", { plan_id: props.planId, file_id: fid });
          for (const g of pf.groups) if (srcIds.has(g.group_id) && g.kind !== "dup") excludes.push({ file_id: fid, group_id: g.group_id });
        }
        if (!excludes.length) {
          act.setError("選んだファイルは、このフォルダのまとまりから外せません（中身がまったく同じ写しか、まとまりに入っていません）。「別のフォルダへ移す」を使ってください。");
          return;
        }
        payload = { excludes };
      }
    }
    const r = await act.run(() => call("plan_reject", { node_id: node.id, reason, payload }));
    if (r)
      props.onDone(
        reason === "unclear_name"
          ? `「${node.rel_path}」の名前を「${name.trim()}」にします。`
          : `「${node.rel_path}」を直します（${REJECT_REASONS.find((x) => x.key === reason)?.label}）。`,
        reason,
      );
  };

  const ready =
    (reason === "unclear_name" && name.trim() && name.trim() !== node?.name) ||
    reason === "too_fine" ||
    reason === "too_coarse" ||
    (reason === "same_as_other" && target) ||
    (reason === "wrong_files" && checked.size > 0 && (fileAction === "exclude" || moveTarget)) ||
    (reason === "other" && text.trim());

  return (
    <>
      <Dialog open={props.open && !pickTarget && !pickMove} onOpenChange={(_, d) => !d.open && props.onCancel()}>
        <DialogSurface style={{ maxWidth: 820, width: "88vw" }}>
          <DialogBody>
            <DialogTitle>フォルダを直す：{node?.rel_path}</DialogTitle>
            <DialogContent>
              <div className={s.col}>
                <Text size={200}>
                  したいことを選んでください。「直す」を押すと、すぐに整理案に反映します（「そのほか」はメモを残すだけ）。ファイルには何もしません。
                </Text>
                <RadioGroup value={reason} onChange={(_, d) => setReason(d.value)} aria-label="直し方">
                  {REJECT_REASONS.map((r) => (
                    <Radio
                      key={r.key}
                      value={r.key}
                      disabled={r.key === "too_fine" && node?.value === "_other"}
                      label={
                        <span>
                          <b>{r.label}</b>
                          <span style={{ color: tokens.colorNeutralForeground3, fontSize: 12 }}>　{r.help}</span>
                        </span>
                      }
                    />
                  ))}
                </RadioGroup>
                {reason === "unclear_name" && (
                  <Field label="新しい名前" required>
                    <Input value={name} onChange={(_, d) => setName(d.value)} />
                  </Field>
                )}
                {reason === "same_as_other" && (
                  <div className={s.row}>
                    <Button onClick={() => setPickTarget(true)}>相手のフォルダを選ぶ</Button>
                    <Text>{target ? `相手：${target.rel_path}` : "まだ選んでいません"}</Text>
                  </div>
                )}
                {reason === "wrong_files" && (
                  <div className={s.col}>
                    <Text size={200}>ほかへ移したいファイルに印を付けてください（Space でも選べます）。</Text>
                    <VirtualTable
                      ariaLabel="このフォルダのファイル"
                      list={files}
                      getKey={(f) => f.file_id}
                      selectable
                      selected={checked}
                      onToggle={(f) => {
                        const nx = new Set(checked);
                        if (nx.has(f.file_id)) nx.delete(f.file_id);
                        else nx.add(f.file_id);
                        setChecked(nx);
                      }}
                      height={220}
                      emptyText="ファイルがありません。"
                      columns={[
                        { key: "d", header: "置く予定の名前", width: "minmax(0, 1fr)", render: (f) => f.dest_name },
                        { key: "o", header: "いまの場所", width: "minmax(0, 1fr)", render: (f) => <span title={f.rel_path}>{f.rel_path}</span> },
                      ]}
                    />
                    <Text size={200}>選んだファイル：{n(checked.size)} 件</Text>
                    <RadioGroup value={fileAction} onChange={(_, d) => setFileAction(d.value as "move" | "exclude")} aria-label="選んだファイルの扱い">
                      <Radio value="move" label="別のフォルダへ移す（この整理案での置き場所を固定します）" />
                      <Radio
                        value="exclude"
                        disabled={sources.length === 0}
                        label={
                          sources.length
                            ? `まとまり「${sources.map((x) => x.name).join("」「")}」から外す（まとまりの画面の修正にも残ります）`
                            : "まとまりから外す（このフォルダはまとまりで作られていないため使えません）"
                        }
                      />
                    </RadioGroup>
                    {fileAction === "move" && (
                      <div className={s.row}>
                        <Button onClick={() => setPickMove(true)}>移し先のフォルダを選ぶ</Button>
                        <Text>{moveTarget ? `移し先：${moveTarget.rel_path}` : "まだ選んでいません"}</Text>
                      </div>
                    )}
                  </div>
                )}
                {reason === "other" && (
                  <Field label="理由" required>
                    <Textarea value={text} onChange={(_, d) => setText(d.value)} rows={3} />
                  </Field>
                )}
                <ErrorBar text={act.error} title="直せませんでした" />
              </div>
            </DialogContent>
            <DialogActions>
              <Button onClick={props.onCancel} disabled={act.busy}>
                やめる
              </Button>
              <Button appearance="primary" disabled={!ready || act.busy} onClick={() => void submit()}>
                {act.busy && <Spinner size="tiny" />}
                {reason === "other" ? "メモを残す" : "直す"}
              </Button>
            </DialogActions>
          </DialogBody>
        </DialogSurface>
      </Dialog>
      {node && (
        <NodePicker
          open={props.open && pickTarget}
          planId={props.planId}
          level={node.level}
          excludeId={node.id}
          title="まとめる相手のフォルダ（同じ段のもの）"
          confirmLabel="このフォルダを相手にする"
          onCancel={() => setPickTarget(false)}
          onPick={(x) => {
            setTarget(x);
            setPickTarget(false);
          }}
        />
      )}
      {node && (
        <NodePicker
          open={props.open && pickMove}
          planId={props.planId}
          level={props.deepest}
          title="移し先のフォルダ"
          confirmLabel="ここへ移す"
          onCancel={() => setPickMove(false)}
          onPick={(x) => {
            setMoveTarget(x);
            setPickMove(false);
          }}
        />
      )}
    </>
  );
}

/** 階層ごとの軸（分け方）を選ぶ。軸の被覆率・フォルダ数を見ながら。 */
export function AxesEditor(props: {
  open: boolean;
  title: string;
  initial: string[];
  confirmLabel: string;
  warning?: string;
  busy?: boolean;
  error?: string | null;
  onSave: (levels: string[]) => void;
  onCancel: () => void;
}) {
  const s = useCommon();
  const [levels, setLevels] = useState<string[]>(props.initial);
  const isStyle = (lv: string[]) => lv.length === 1 && lv[0].startsWith("@");
  const [mode, setMode] = useState<string>(isStyle(props.initial) ? props.initial[0].slice(1) : props.initial.length ? "axes" : "work");
  const [axes, setAxes] = useState<AxisInfo[] | null>(null);
  const [cap, setCap] = useState(50);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    if (!props.open) return;
    setMode(isStyle(props.initial) ? props.initial[0].slice(1) : props.initial.length ? "axes" : "work");
    setLevels(props.initial.length && !isStyle(props.initial) ? props.initial : ["kind"]);
    call<{ axes: AxisInfo[]; cap: number }>("plan_axes")
      .then((r) => {
        setAxes(r.axes);
        setCap(r.cap);
      })
      .catch((e) => setErr(userMessage(e)));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [props.open]);
  const set = (i: number, v: string) => setLevels(levels.map((x, k) => (k === i ? v : x)));
  const move = (i: number, d: number) => {
    const nx = [...levels];
    const [x] = nx.splice(i, 1);
    nx.splice(i + d, 0, x);
    setLevels(nx);
  };
  const dup = new Set(levels.filter((x, i) => levels.indexOf(x) !== i));
  return (
    <Dialog open={props.open} onOpenChange={(_, d) => !d.open && props.onCancel()}>
      <DialogSurface style={{ maxWidth: 980, width: "90vw" }}>
        <DialogBody>
          <DialogTitle>{props.title}</DialogTitle>
          <DialogContent>
            <div className={s.col}>
              {props.warning && <InfoBar intent="warning">{props.warning}</InfoBar>}
              <ErrorBar text={err} />
              <RadioGroup value={mode} onChange={(_, d) => setMode(d.value)} aria-label="組み立て方">
                {Object.keys(STYLE_LABEL).map((k) => (
                  <Radio
                    key={k}
                    value={k}
                    label={
                      <span style={{ display: "flex", flexDirection: "column" }}>
                        <span>{STYLE_LABEL[k]}</span>
                        <span style={{ fontSize: 12, color: tokens.colorNeutralForeground3 }}>{STYLE_EXAMPLE[k]?.example}</span>
                      </span>
                    }
                  />
                ))}
                <Radio
                  value="axes"
                  label={
                    <span style={{ display: "flex", flexDirection: "column" }}>
                      <span>段ごとの分け方を自分で並べる（慣れた人向け）</span>
                      <span style={{ fontSize: 12, color: tokens.colorNeutralForeground3 }}>どのフォルダの下でも、同じ段は同じ分け方になります</span>
                    </span>
                  }
                />
              </RadioGroup>
              {mode !== "axes" ? (
                <InfoBar intent="info" title={STYLE_LABEL[mode]}>
                  {STYLE_EXAMPLE[mode]?.help ?? ""} 1〜2 件だけのフォルダは作りません。
                </InfoBar>
              ) : (
              <>
              <Text size={200}>
                段ごとに 1 つの分け方を選びます。同じ段は、どのフォルダの下でも同じ分け方になります。表の「当てはまるファイルの割合」が低い分け方は、多くのファイルが「なし」のフォルダに入ります。
              </Text>
              <div className={s.col}>
                {levels.map((lv, i) => (
                  <div key={i} className={s.row}>
                    <Text style={{ width: 170 }}>{levelName(i + 1)}</Text>
                    <Dropdown
                      aria-label={`${levelName(i + 1)}の分け方`}
                      value={AXIS_LABEL[lv] ?? lv}
                      selectedOptions={[lv]}
                      onOptionSelect={(_, d) => set(i, String(d.optionValue))}
                      style={{ minWidth: 200 }}
                    >
                      {Object.keys(AXIS_LABEL).map((a) => (
                        <Option key={a} value={a}>
                          {AXIS_LABEL[a]}
                        </Option>
                      ))}
                    </Dropdown>
                    <Button size="small" icon={<ArrowUpRegular />} aria-label={`${levelName(i + 1)}を上へ`} disabled={i === 0} onClick={() => move(i, -1)} />
                    <Button size="small" icon={<ArrowDownRegular />} aria-label={`${levelName(i + 1)}を下へ`} disabled={i === levels.length - 1} onClick={() => move(i, 1)} />
                    <Button size="small" icon={<DeleteRegular />} aria-label={`${levelName(i + 1)}を消す`} disabled={levels.length <= 1} onClick={() => setLevels(levels.filter((_, k) => k !== i))} />
                    {dup.has(lv) && <Text style={{ color: tokens.colorPaletteRedForeground1 }}>同じ分け方を 2 回は使えません</Text>}
                  </div>
                ))}
                <Button
                  size="small"
                  icon={<AddRegular />}
                  style={{ alignSelf: "flex-start" }}
                  disabled={levels.length >= 6}
                  onClick={() => setLevels([...levels, Object.keys(AXIS_LABEL).find((a) => !levels.includes(a)) ?? "kind"])}
                >
                  段を足す
                </Button>
              </div>
              <Text weight="semibold">分け方ごとの形（全体を 1 段だけで分けた場合。1 フォルダの目安 {n(cap)} 件）</Text>
              {axes ? (
                <Table size="extra-small" aria-label="分け方ごとの形">
                  <TableHeader>
                    <TableRow>
                      <TableHeaderCell>分け方</TableHeaderCell>
                      <TableHeaderCell>当てはまるファイルの割合</TableHeaderCell>
                      <TableHeaderCell>できるフォルダの数</TableHeaderCell>
                      <TableHeaderCell>いちばん多いフォルダ</TableHeaderCell>
                      <TableHeaderCell>いちばん上に使わない理由（Digger の提案）</TableHeaderCell>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {axes.map((a) => (
                      <TableRow key={a.axis}>
                        <TableCell>{AXIS_LABEL[a.axis] ?? a.label}</TableCell>
                        <TableCell>
                          {pct(a.covered_files, a.files)}（{n(a.covered_files)}/{n(a.files)}）
                        </TableCell>
                        <TableCell>{n(a.folders)} 個</TableCell>
                        <TableCell>{n(a.max_folder)} 件</TableCell>
                        <TableCell>{a.first_level_excluded ?? "—"}</TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              ) : (
                <Spinner size="tiny" />
              )}
              </>
              )}
              <ErrorBar text={props.error ?? null} />
            </div>
          </DialogContent>
          <DialogActions>
            <Button onClick={props.onCancel} disabled={props.busy}>
              やめる
            </Button>
            <Button
              appearance="primary"
              disabled={props.busy || (mode === "axes" && (dup.size > 0 || !levels.length))}
              onClick={() => props.onSave(mode === "axes" ? levels : [`@${mode}`])}
            >
              {props.confirmLabel}
            </Button>
          </DialogActions>
        </DialogBody>
      </DialogSurface>
    </Dialog>
  );
}

interface ImportResult {
  kit_size: number;
  adopted: number;
  fixed: number;
  blank: number;
  ignored: number;
  not_returned: number;
  details: { adopted: { id: number; name: string; raw: string; fixed: boolean }[]; ignored: { line: number; reason: string; id?: number }[] };
}

const IGNORE_LABEL: Record<string, string> = {
  no_tab: "番号と名前が 2 列に分かれていない",
  bad_id: "番号が読めない",
  unknown_id: "表に無い番号",
  duplicate_id: "同じ番号が 2 回",
};

/** 名前の一括編集。本文は扱わず、表は手元で編集する。 */
export function NamingKit({ target, planId, onImported }: { target: "groups" | "plan"; planId?: number; onImported: () => void }) {
  const s = useCommon();
  const [dir, setDir] = useState("");
  const [out, setOut] = useState<{ dir: string; count: number; files: string[] } | null>(null);
  const [tsv, setTsv] = useState("");
  const [source, setSource] = useState("");
  const [fileError, setFileError] = useState("");
  const fileRef = useRef<HTMLInputElement>(null);
  const [res, setRes] = useState<ImportResult | null>(null);
  const exp = useAction();
  const imp = useAction();
  const readFile = (f: File | undefined) => {
    if (!f) return;
    const r = new FileReader();
    setTsv("");
    setSource("");
    setFileError("");
    setRes(null);
    r.onload = () => {
      const value = String(r.result ?? "");
      if (!value.trim() || value.includes("\u0000") || value.includes("\ufffd")) {
        setFileError("UTF-8 のタブ区切りで保存した表を選んでください。");
        return;
      }
      setSource(f.name);
      setTsv(value);
    };
    r.onerror = () => setFileError("表を読み取れませんでした。ファイルを確認してください。");
    r.readAsText(f, "utf-8");
  };
  return (
    <div className={s.col}>
      <Text size={400} weight="semibold">{target === "groups" ? "まとまり" : "フォルダ"}の名前をまとめて編集</Text>
      <Text>今の名前・件数・代表ファイルを手元の表で確認できます。本文は含めません。</Text>
      <div className={s.row} style={{ alignItems: "flex-end" }}>
        <Field label="書き出す先のフォルダ（空欄なら Digger の保存場所の「exports」）" style={{ flex: 1 }}>
          <Input value={dir} onChange={(_, d) => setDir(d.value)} placeholder="空欄で既定の場所" />
        </Field>
        {window.pywebview?.api && <Button disabled={exp.busy} onClick={async () => {
          const r = await exp.run(() => call<{ path?: string }>("pick_folder"));
          if (r?.path) setDir(r.path);
        }}>参照</Button>}
        <Button
          disabled={exp.busy}
          onClick={async () => {
            const r = await exp.run(() =>
              call<{ dir: string; count: number; files: string[] }>("naming_export", { target, plan_id: planId, dir: dir.trim() || undefined }),
            );
            if (r) { setOut(r); setTsv(""); setRes(null); setSource(""); setFileError(""); }
          }}
        >
          名前の表を書き出す
        </Button>
      </div>
      <ErrorBar text={exp.error} />
      {out && (
        <InfoBar intent="success" title={`${n(out.count)} 件分を書き出しました`}>
          <span style={{ overflowWrap: "anywhere" }}>{out.dir}</span>
        </InfoBar>
      )}
      <div style={{ borderTop: `1px solid ${tokens.colorNeutralStroke2}`, paddingTop: 14 }}>
        <Text weight="semibold">folder_names.tsv の「新しい名前」だけを書き換えます。</Text>
        <div>空欄の行はそのままです。最後に書き出した表を UTF-8 のタブ区切りで保存して読み込んでください。</div>
      </div>
      <ErrorBar text={fileError || null} />
      {source ? <div className={s.row}>
        <Text weight="semibold">{source}</Text>
        <Text>読み込み済み</Text>
        <Button appearance="subtle" onClick={() => { setTsv(""); setSource(""); }}>解除</Button>
      </div> : <details>
        <summary>番号と新しい名前の 2 列を貼り付ける</summary>
        <Textarea aria-label="番号と新しい名前" style={{ width: "100%" }} value={tsv}
          onChange={(_, d) => setTsv(d.value)} rows={4} resize="vertical" placeholder={"1\t見積書\n2\t議事録"} />
      </details>}
      <div className={s.row}>
        <input
          ref={fileRef}
          type="file"
          accept=".tsv,.txt"
          hidden
          aria-hidden
          tabIndex={-1}
          onChange={(e) => {
            readFile(e.target.files?.[0]);
            e.target.value = "";
          }}
        />
        <Button icon={<DocumentArrowLeftRegular />} onClick={() => fileRef.current?.click()}>
          ファイルから読み込む
        </Button>
        <Button
          appearance="primary"
          disabled={!tsv.trim() || imp.busy}
          onClick={async () => {
            setFileError("");
            const result = await imp.run(() => callOrJob<ImportResult>("naming_import", {
              target, plan_id: planId, tsv_text: tsv, background: true,
            }));
            if (!result) return;
            if ("cancelled" in result) {
              setFileError("取り込みを止めました。名前は変わっていません。");
              return;
            }
            const r = result.value;
            if (r) {
              setRes(r);
              if (r.adopted) {
                setTsv("");
                setSource("");
                onImported();
              }
            }
          }}
        >
          名前を取り込む
        </Button>
      </div>
      <ErrorBar text={imp.error} title="取り込めませんでした" />
      {res && (
        <InfoBar intent={res.ignored ? "warning" : "success"} title="取り込みの結果">
          全 {n(res.kit_size)} 件のうち、採用 {n(res.adopted)} 件（使えない文字などを直したもの {n(res.fixed)} 件）、空欄 {n(res.blank)} 件、無視 {n(res.ignored)} 件、表にないもの {n(res.not_returned)} 件。
          {res.details.ignored.length > 0 &&
            ` 無視した行：${res.details.ignored
              .slice(0, 10)
              .map((x) => `${x.line} 行目（${IGNORE_LABEL[x.reason] ?? x.reason}）`)
              .join("、")}`}
        </InfoBar>
      )}
    </div>
  );
}
