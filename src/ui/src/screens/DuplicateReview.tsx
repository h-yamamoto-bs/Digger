import { Button, Dialog, DialogActions, DialogBody, DialogContent, DialogSurface, DialogTitle, Input, Spinner } from "@fluentui/react-components";
import { DeleteRegular, SearchRegular } from "@fluentui/react-icons";
import { useEffect, useState } from "react";
import { call, userMessage } from "../api/client";
import type { ExecDetail, Preflight, TrashDupsPreview } from "../api/types";
import { ErrorBar, InfoBar, useAction } from "../components/common";
import { bytes, dt, n } from "../lib/format";
import { useApp, waitJobEnd } from "../store";
import { runExec } from "./Execute";

type Group = TrashDupsPreview["items"][number];
type Entry = NonNullable<Group["copy_items"]>[number];
interface Selection { keep: Entry; remove: Entry[]; generation: number }
const PAGE = 12;
const REVIEW_PAGE = 50;
function members(group: Group): Entry[] {
  if (!group.rep_file_id || !group.copy_items?.length) return [];
  return [{ file_id: group.rep_file_id, rel_path: group.rep, size: group.copy_items[0].size,
    mtime: group.rep_mtime }, ...group.copy_items];
}

function DuplicateGroup({ group, value, change, generation }: {
  generation: number;
  group: Group; value: Selection | undefined; change: (v: Selection) => void;
}) {
  const [show, setShow] = useState(20);
  const entries = members(group);
  if (!entries.length) return <InfoBar intent="warning">この組のファイルを確認できませんでした。</InfoBar>;
  const keep = value?.keep ?? entries[0];
  const remove = value?.remove ?? [];
  const marked = new Set(remove.map(x => x.file_id));
  const other = entries.filter(x => x.file_id !== keep.file_id);
  const update = (keeper: Entry, chosen: Entry[]) => change({ keep: keeper, remove: chosen, generation });
  return <section className="dg-duplicates" aria-label={group.name}>
    <div className="dg-command">
      <strong title={group.sha256}>{group.name}</strong>
      <small>{n(entries.length)} 件 ・ 1 件 {bytes(keep.size)}</small>
      <div className="dg-spacer" />
      <Button size="small" appearance="subtle" onClick={() => update(keep, remove.length === other.length ? [] : other)}>
        {remove.length === other.length ? "この組を解除" : "保護以外を選択"}
      </Button>
    </div>
    {group.latest_protected && <small>「最新だけ残す」で選んだ版を保護中です。変更するには「版違い」で「すべて残す」を選んでください。</small>}
    {entries.slice(0, show).map(item => {
      const pinned = item.file_id === keep.file_id;
      const trash = marked.has(item.file_id);
      const path = item.rel_path;
      const dir = path.slice(0, path.lastIndexOf("/") + 1);
      return <div className="dg-dup-row" data-trash={trash} key={item.file_id}>
        <label><input type="radio" name={"keep-" + group.group_id} aria-label={path + " を保護"}
          checked={pinned} disabled={group.latest_protected}
          onChange={() => update(item, remove.filter(x => x.file_id !== item.file_id))} />
          {pinned ? "保護中" : "保護"}</label>
        <div className="dg-lines" title={path}><strong>{path.slice(dir.length)}</strong><small>{dir || "対象フォルダ直下"}</small></div>
        <time>{dt(item.mtime)}</time>
        <label><input type="checkbox" aria-label={path + " をごみ箱へ"} disabled={pinned} checked={trash}
          onChange={() => update(keep, trash ? remove.filter(x => x.file_id !== item.file_id) : [...remove, item])} />
          削除</label>
      </div>;
    })}
    {show < entries.length && <Button size="small" onClick={() => setShow(show + 50)}>続きを表示（残り {n(entries.length - show)} 件）</Button>}
  </section>;
}

/** SHA-256 が一致した組のみ。別ページの選択も確定の前に全件再掲する。 */
export type DuplicateTarget = { group_id: number; sha256: string };
export function DuplicateReview({ onClose, onRescan, initialSearch = "", target }: {
  onClose: () => void; onRescan: () => void; initialSearch?: string;
  target?: DuplicateTarget;
}) {
  const act = useAction();
  const jobKind = useApp(x => x.job?.kind);
  const [q, setQ] = useState(initialSearch);
  const [term, setTerm] = useState(initialSearch);
  const [offset, setOffset] = useState(0);
  const [sort, setSort] = useState("bytes");
  const [page, setPage] = useState<{ term: string; sort: string; offset: number; data: TrashDupsPreview }>();
  // ページを切り替える瞬間にも、次のページ番号と前のページの削除候補を混ぜない。
  const preview = page?.offset === offset && page.sort === sort && page.term === q.trim() && page.term === term ? page.data : undefined;
  const [err, setErr] = useState("");
  const [picks, setPicks] = useState(new Map<number, Selection>());
  const [confirm, setConfirm] = useState<Preflight>();
  const [result, setResult] = useState<string>();
  const [review, setReview] = useState(0);
  const analyzing = jobKind === "analyze";
  const busy = act.busy || (!!jobKind && !analyzing);
  useEffect(() => {
    const timer = window.setTimeout(() => { setTerm(q.trim()); setOffset(0); }, 200);
    return () => window.clearTimeout(timer);
  }, [q]);
  useEffect(() => {
    let ignore = false;
    setErr("");
    call<TrashDupsPreview>("trash_dups_preview", { limit: PAGE, offset, sort, q: term, ...target }).then(r => {
      if (!ignore) setPage({ term, offset, sort, data: r });
    }, e => { if (!ignore) setErr(userMessage(e)); });
    return () => { ignore = true; };
  }, [term, offset, sort, target]);
  const chosen = [...picks.values()].filter(x => x.remove.length > 0);
  const remove = chosen.flatMap(g => g.remove.map(item => ({ ...item, keeper: g.keep.rel_path })));
  const total = remove.reduce((v, x) => v + x.size, 0);
  const can = preview?.trash_available && !preview.execution_blocked && remove.length > 0 && !busy && !analyzing;
  const stopAnalysis = () => act.run(async () => {
    if (useApp.getState().job?.kind !== "analyze") return;
    await useApp.getState().cancelJob();
    await waitJobEnd();
  });
  const selectPage = () => {
    if (!preview) return;
    const next = new Map(picks);
    for (const group of preview.items) {
      const entries = members(group);
      const keep = next.get(group.group_id)?.keep ?? entries[0];
      if (keep) next.set(group.group_id, {
        keep, remove: entries.filter(e => e.file_id !== keep.file_id), generation: preview.generation,
      });
    }
    setPicks(next);
  };
  const discard = async (pf: Preflight) => {
    await call("execution_discard", { execution_id: pf.execution_id, execution_token: pf.execution_token });
  };
  const back = async () => {
    if (confirm && !result) await act.run(() => discard(confirm));
    setConfirm(undefined);
    setReview(0);
  };
  const close = async () => {
    if (act.busy) return;
    await back();
    onClose();
  };
  const prepare = async () => {
    if (!can) return;
    if (chosen.some(g => g.generation !== preview.generation)) {
      setErr("再読み取りで調査内容が変わりました。重複の一覧を開き直してください。");
      return;
    }
    setErr("");
    const pf = await act.run(() => call<Preflight>("trash_dups_plan", {
      mode: "trash", verify: true, generation: preview.generation,
      file_ids: remove.map(m => m.file_id), keep_file_ids: chosen.map(g => g.keep.file_id),
    }));
    if (!pf) return;
    if (!pf.can_execute || pf.mode !== "trash" || !pf.execution_token || pf.confirm_count !== remove.length) {
      await act.run(() => discard(pf));
      setErr("対象の一部が見つからないか、変更されています。調査をやり直してから選択してください。");
      return;
    }
    setConfirm(pf);
  };
  const execute = async () => {
    if (!confirm || !can) return;
    const r = await act.run(() => runExec("trash_dups", {
      execution_id: confirm.execution_id, execution_token: confirm.execution_token, confirm: true,
    }));
    if (!r) return;
    if (!r.ok && r.code === "execution_changed") {
      setConfirm(undefined);
      setErr(r.text ?? "実行内容が変わりました。もう一度選択してください。");
      return;
    }
    const d = await act.run(() => call<ExecDetail>("execution_detail", { execution_id: confirm.execution_id }));
    setResult((r.text ? r.text + " " : "") + (d ? `選択した ${n(remove.length)} 件のうち ${n(d.files_done)} 件をごみ箱へ送りました。` : "実行履歴で結果を確認してください。"));
  };
  return <Dialog open onOpenChange={(_, d) => { if (!d.open) void close(); }}>
    <DialogSurface className="dg-duplicate-dialog" style={{ width: "min(940px, 95vw)", maxWidth: "none" }}>
      <DialogBody>
        <DialogTitle>{result ? "重複の整理結果" : confirm ? "ごみ箱へ送る前の確認" : "重複ファイルを整理"}</DialogTitle>
        <DialogContent>
          {result ? <InfoBar>{result} 調査結果や整理案には前回の読み取り時点の内容が残っています。最新にするには再読み取りしてください。</InfoBar> :
            confirm ? <div className="dg-dup-body">
              <InfoBar intent="warning">以下のファイルだけをごみ箱へ送ります。実行直前に保護したファイルと中身を照合します。戻す場合はOSのごみ箱を開いてください。</InfoBar>
              <div className="dg-command"><strong>{n(chosen.length)} 組　{n(remove.length)} 件 ・ {bytes(total)}</strong>
                <div className="dg-spacer" />
                {remove.length > REVIEW_PAGE && <>
                  <Button size="small" disabled={!review} onClick={() => setReview(review - REVIEW_PAGE)}>前へ</Button>
                  {review + 1} – {Math.min(review + REVIEW_PAGE, remove.length)}
                  <Button size="small" disabled={review + REVIEW_PAGE >= remove.length} onClick={() => setReview(review + REVIEW_PAGE)}>次へ</Button>
                </>}
              </div>
              <div className="dg-dup-scroll" key={review}>{remove.slice(review, review + REVIEW_PAGE).map(m =>
                <div key={m.file_id} className="dg-dup-pair"><strong>削除　{m.rel_path}</strong><div>保護　{m.keeper}</div></div>)}</div>
            </div> : <div className="dg-dup-body">
              <div>中身が完全に一致したファイルです。各組で 1 件を保護します。右の「削除」にチェックしたものだけをごみ箱へ送ります。</div>
              {!target && <div className="dg-command">
                <Input type="search" aria-label="重複ファイルを検索" contentBefore={<SearchRegular />} value={q} maxLength={1000}
                  onChange={(_, d) => setQ(d.value)} placeholder="名前・場所を検索" />
                <select disabled={busy} value={sort} aria-label="重複の並べ方" title="重複の並べ方"
                  onChange={e => { setOffset(0); setSort(e.currentTarget.value); }}>
                  <option value="bytes">重複容量順</option>
                  <option value="copies">写しの件数順</option>
                  <option value="name">名前順</option>
                </select>
                {preview && preview.items.length > 1 &&
                  <Button size="small" disabled={busy || !!term}
                    title={term ? "検索を解除してからページ全体を選択できます" : "このページにある各組の保護中以外のファイルを選択します"}
                    onClick={selectPage}>このページの保護以外を選択</Button>}
                <div className="dg-spacer" />
                {preview && <><small>全 {n(preview.total)} 組 ・ 重複分 {bytes(preview.bytes)}</small>
                  {preview.total > PAGE && <>
                    <Button size="small" disabled={busy || !offset} onClick={() => setOffset(offset - PAGE)}>前の組</Button>
                    <small>{offset + 1} – {Math.min(offset + PAGE, preview.total)}</small>
                    <Button size="small" disabled={busy || offset + PAGE >= preview.total} onClick={() => setOffset(offset + PAGE)}>次の組</Button>
                  </>}
                </>}
              </div>}
              {analyzing && <InfoBar>
                分析中も選択できます。先に整理するときは分析を止めます。分析は後からやり直せます。{" "}
                <Button size="small" disabled={busy} onClick={() => void stopAnalysis()}>
                  {act.busy ? "分析を停止中…" : "分析を止めて重複を先に整理"}
                </Button>
              </InfoBar>}
              {preview?.execution_blocked && <InfoBar intent="warning">この調査対象ではファイルを移動できません。</InfoBar>}
              {preview && !preview.trash_available && <InfoBar intent="warning">{preview.trash_unavailable_reason || "この場所ではごみ箱を使えません。"}</InfoBar>}
              {!preview && !err && <Spinner size="small" />}
              {preview && !preview.total && <div>{term ? "一致する重複はありません。" : "整理できる重複はありません。"}</div>}
              <fieldset disabled={busy} className="dg-dup-scroll" key={sort + ":" + term + ":" + offset}>
                {preview?.items.map(g => <DuplicateGroup key={g.group_id} group={g} generation={preview.generation} value={picks.get(g.group_id)}
                  change={v => setPicks(prev => new Map(prev).set(g.group_id, v))} />)}
              </fieldset>
            </div>}
          <ErrorBar text={err || act.error} />
        </DialogContent>
        <DialogActions style={{ gridColumn: "1 / -1", width: "100%", alignItems: "center", flexWrap: "wrap" }}>
          {!result && !confirm && <><strong aria-live="polite">全ページの選択　{n(remove.length)} 件 ・ {bytes(total)}</strong>
            {remove.length > 0 && <Button appearance="subtle" size="small" disabled={busy} onClick={() => setPicks(new Map())}>選択解除</Button>}</>}
          <div className="dg-spacer" />
          {act.busy && <Spinner size="tiny" />}
          {result ? <>
            <Button onClick={onClose}>閉じる</Button>
            <Button appearance="primary" onClick={() => { onClose(); onRescan(); }}>再読み取りする</Button>
          </> : confirm ? <>
            <Button disabled={busy} onClick={() => void back()}>選択に戻る</Button>
            <Button className="dg-danger" disabled={!can} icon={<DeleteRegular />} onClick={() => void execute()}>{n(remove.length)} 件をごみ箱へ送る</Button>
          </> : <>
            <Button disabled={act.busy} onClick={() => void close()}>閉じる</Button>
            <Button appearance="primary" disabled={!can} onClick={() => void prepare()}>削除対象を確認</Button>
          </>}
        </DialogActions>
      </DialogBody>
    </DialogSurface>
  </Dialog>;
}
