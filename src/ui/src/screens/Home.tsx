import {
  Button,
  Field,
  Input,
  Table,
  TableBody,
  TableCell,
  TableHeader,
  TableHeaderCell,
  TableRow,
  Text,
  tokens,
} from "@fluentui/react-components";
import { ArrowRightRegular, CopyRegular, DeleteRegular, FolderOpenRegular, SearchRegular, HistoryRegular, ShieldCheckmarkRegular } from "@fluentui/react-icons";
import { useEffect, useState } from "react";
import { call, readView, userMessage, views } from "../api/client";
import type { AppInfo, SessionItem, SessionState } from "../api/types";
import { ConfirmDialog, ErrorBar, ListState, useAction, useCommon } from "../components/common";
import { FolderIcon } from "../components/FileIcons";
import { basename, bytes, cleanPathInput, dt, n, progressLabel } from "../lib/format";
import { jobErrorText, useApp } from "../store";

/** 調査の削除の確認（ホームと出力で同じ文。S2・B11）。 */
export function DeleteSessionDialog(props: { item: SessionItem | null; busy: boolean; error: string | null; onConfirm: () => void; onCancel: () => void }) {
  const it = props.item;
  const undoable = it?.undoable ?? 0;
  return (
    <ConfirmDialog
      open={Boolean(it)}
      title="この調査の記録を削除しますか"
      confirmLabel="調査の記録を削除する"
      danger
      busy={props.busy}
      onConfirm={props.onConfirm}
      onCancel={props.onCancel}
    >
      <Text>
        「{it?.root}」の調査の記録（{bytes(it?.db_bytes)}）を削除します。まとまりの修正、整理案、承認、実行の記録も消え、元に戻せません。
      </Text>
      {undoable > 0 ? (
        <Text weight="semibold" style={{ color: tokens.colorPaletteRedForeground1 }}>
          この調査で実行した整理が {n(undoable)} 件あり、まだ取り消していません。削除すると、その整理を Digger で取り消せなくなります（整理先にできたファイルを手で消すことになります）。
        </Text>
      ) : (
        <Text weight="semibold">実行した整理を後から Digger で取り消すこともできなくなります（いまは取り消していない整理はありません）。</Text>
      )}
      <Text weight="semibold">調べたフォルダのファイルと、整理先に作ったファイルは消えません。</Text>
      <Text size={200}>調査の記録には読み取った本文の写しが入っています。調べ終わったら削除すると、本文の写しが残りません。</Text>
      <ErrorBar text={props.error} />
    </ConfirmDialog>
  );
}

export function HomeScreen() {
  const s = useCommon();
  const session = useApp((x) => x.session);
  const refresh = useApp((x) => x.refresh);
  const setStage = useApp((x) => x.setStage);
  const closeSession = useApp((x) => x.closeSession);
  const runJob = useApp((x) => x.runJob);
  const busy = useApp((x) => Boolean(x.job));
  const [items, setItems] = useState<SessionItem[] | null>(() => views.peek<{ items: SessionItem[] }>("session_list")?.items ?? null);
  const [listErr, setListErr] = useState<string | null>(null);
  const [info, setInfo] = useState<AppInfo | null>(() => views.peek<AppInfo>("app_info") ?? null);
  const [root, setRoot] = useState("");
  const [query, setQuery] = useState("");
  const searchable = (items?.length ?? 0) > 5;
  const filter = searchable ? query.trim().normalize("NFKC").toLowerCase() : "";
  const visible = items?.filter(it => !filter || it.root.normalize("NFKC").toLowerCase().includes(filter));
  const [del, setDel] = useState<SessionItem | null>(null);
  const create = useAction();
  const open = useAction();
  const remove = useAction();
  const pick = useAction();

  const load = async () => {
    setListErr(null);
    try {
      const r = await readView<{ items: SessionItem[] }>("session_list");
      setItems(r.items);
    } catch (e) {
      setListErr(userMessage(e));
    }
  };
  useEffect(() => {
    void load();
    readView<AppInfo>("app_info").then(setInfo, () => undefined);
  }, [session?.session_id]);

  /** 「重複だけ調べる」はハッシュの照合まで。本文の抽出や分析は別途選択できる。 */
  const doCreate = async (duplicatesOnly = false) => {
    const cleaned = cleanPathInput(root);
    setRoot(cleaned);
    const r = await create.run(() => call<SessionState>("session_create", { root: cleaned }));
    if (!r) return;
    await refresh();
    setStage("survey");
    // 読み取りと続けてのまとまりの分析。結果は調査の画面に出る
    void (async () => {
      try {
        const j = await runJob("scan", duplicatesOnly ? { extract: false } : {});
        if (j.state === "done" && !duplicatesOnly) await runJob("analyze", {});
        else if (j.state === "failed") create.setError(jobErrorText(j));
      } catch {
        /* 調査の画面で続きから始められる */
      }
    })();
  };
  const doOpen = async (id: string) => {
    const r = await open.run(() => call<SessionState>("session_open", { id }));
    if (r) {
      await refresh();
      setStage("survey");
    }
  };
  const doPick = async () => {
    const r = await pick.run(() => call<{ supported: boolean; path: string | null }>("pick_folder"));
    if (r?.path) setRoot(r.path);
  };
  const doDelete = async () => {
    if (!del) return;
    const r = await remove.run(() => call("session_delete", { id: del.id }));
    if (r) {
      if (session?.session_id === del.id) closeSession();
      setDel(null);
      await refresh().catch(() => undefined);
      await load();
    }
  };

  return (
    <div className="digger-home">
      <section aria-labelledby="start-title" className="dg-launch">
        <div className="dg-welcome">
          <div>
            <h2 id="start-title">フォルダを整理する</h2>
            <p>ファイルを調べて、整理後のフォルダ構成を提案します。<br />
              必要なフォルダだけを ZIP で保存、コピー、移動できます。</p>
          </div>
          <Folders />
        </div>
        <form onSubmit={e => {
          e.preventDefault();
          if (root.trim() && !create.busy && !busy) void doCreate();
        }}>
          <Field label="調査対象">
            <Input value={root} type="text" spellCheck={false} autoComplete="off"
              contentBefore={<FolderOpenRegular aria-hidden />}
              onChange={(_, d) => setRoot(d.value)}
              onBlur={() => setRoot(v => cleanPathInput(v))}
              placeholder={info?.pick_folder_supported ? "フォルダを選ぶか、パスを貼り付けてください" : "エクスプローラーからフォルダのパスを貼り付けてください"}
              size="large" />
          </Field>
          {info?.pick_folder_supported && (
            <Button type="button" size="large" appearance={root.trim() ? "secondary" : "primary"}
              onClick={() => void doPick()} disabled={pick.busy}>フォルダを選択</Button>
          )}
          <div className="dg-launch-actions">
            <span className="dg-safety"><ShieldCheckmarkRegular aria-hidden />調査中は元のファイルを変更しません</span>
            <Button type="button" icon={<CopyRegular />} disabled={!root.trim() || create.busy || busy}
              title="本文の読み取りを省き、内容が同じファイルを探します" onClick={() => void doCreate(true)}>
              重複だけ調べる
            </Button>
            <Button type="submit" appearance="primary" icon={<ArrowRightRegular />} iconPosition="after"
              disabled={!root.trim() || create.busy || busy}>開始</Button>
          </div>
        </form>
        <ErrorBar text={create.error ?? pick.error} title="調査を開始できませんでした" />
      </section>
      <section className="digger-home-history" aria-labelledby="history-title">
        <div className="dg-history-head">
          <h2 className={s.h3} id="history-title"><HistoryRegular aria-hidden />調査履歴</h2>
          {searchable && <Input type="search" aria-label="調査履歴を検索" contentBefore={<SearchRegular />}
            value={query} onChange={(_, d) => setQuery(d.value)} placeholder="フォルダ名・場所を検索" />}
        </div>
        <ErrorBar text={open.error} title="調査を開けませんでした" />
        <ListState loading={items === null && !listErr} error={listErr} empty={visible?.length === 0}
          emptyText={filter ? "一致する履歴はありません。" : "調査を始めると、ここから前回の続きが開けます。"} onRetry={() => void load()}>
          <Table aria-label="調査履歴" size="small" className="dg-recent">
            <TableHeader>
              <TableRow>
                <TableHeaderCell>フォルダ</TableHeaderCell>
                <TableHeaderCell className="dg-recent-time">開始日時</TableHeaderCell>
                <TableHeaderCell className="dg-recent-state">状態</TableHeaderCell>
                <TableHeaderCell className="dg-recent-count">件数</TableHeaderCell>
                <TableHeaderCell className="dg-recent-buttons">操作</TableHeaderCell>
              </TableRow>
            </TableHeader>
            <TableBody>
              {visible?.map(it => {
                const current = session?.session_id === it.id;
                const busyElsewhere = it.in_use && !current;
                const name = basename(it.root) || it.root;
                return (
                  <TableRow key={it.id}>
                    <TableCell>
                      <div className="dg-recent-folder" title={it.root}>
                        <FolderIcon open={current} />
                        <div className="dg-lines"><strong>{name}</strong>
                          <small className="dg-tail"><bdi dir="ltr">{it.root}</bdi></small>
                        </div>
                      </div>
                    </TableCell>
                    <TableCell className="dg-recent-time">{dt(it.created_at)}</TableCell>
                    <TableCell>
                      {it.duplicates_only && it.scan_completed ? "重複を照合済み" : progressLabel(it)}
                      {busyElsewhere && <Text size={200} style={{ color: tokens.colorPaletteDarkOrangeForeground1 }}>別のウィンドウで使用中</Text>}
                    </TableCell>
                    <TableCell className="dg-recent-count">{n(it.file_count)}</TableCell>
                    <TableCell>
                      <div className="dg-recent-actions">
                        <Button size="small" disabled={open.busy || busy || busyElsewhere}
                          onClick={() => current ? setStage("survey") : void doOpen(it.id)}
                          aria-label={`${it.root} の調査を開く`}>
                          {current ? "再開" : "開く"}
                        </Button>
                        <Button size="small" appearance="subtle" icon={<DeleteRegular />}
                          disabled={busy || busyElsewhere} onClick={() => setDel(it)}
                          title={`調査記録を削除（${bytes(it.db_bytes)}）`} aria-label={`${it.root} の調査を削除`} />
                      </div>
                    </TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        </ListState>
      </section>

      <DeleteSessionDialog
        item={del}
        busy={remove.busy}
        error={remove.error}
        onConfirm={() => void doDelete()}
        onCancel={() => {
          setDel(null);
          remove.setError(null);
        }}
      />
    </div>
  );
}

/** 仕切りの付いた書類フォルダ。外部画像を必要としない。 */
function Folders() {
  return (
    <svg className="dg-folder-art" viewBox="0 0 180 124" fill="none" aria-hidden>
      <g transform="rotate(-7 86 64)">
        <path d="M21 29q0-6 6-6h35l10 10h69q6 0 6 6v61q0 6-6 6H27q-6 0-6-6Z" fill="#2861bf" stroke="#3476d9"/>
        <path d="M29 41V22q0-4 4-4h79l12 12v40H29Z" fill="#c2d6f3"/>
        <path d="M112 18v9q0 3 3 3h9" fill="#91aed5"/>
        <path d="M39 29h42m-42 6h65" stroke="#84a4d3" strokeWidth="2"/>
      </g>
      <g transform="rotate(6 99 65)">
        <path d="M48 39q0-4 4-4h22l7-8h57q5 0 5 5v59H48Z" fill="#f5c77b"/>
        <rect x="39" y="42" width="108" height="58" rx="4" fill="#fff7e7"/>
        <path d="M49 50h38m4 0h20" stroke="#bca98c" strokeWidth="2" />
      </g>
      <path d="M24 55q0-5 5-5h36l11 9h74q6 0 5 6l-7 38q-1 5-7 5H32q-6 0-6-5Z" fill="#4280e2" stroke="#75a9f3" strokeWidth="1.25"/>
      <path d="M34 59h26" stroke="#a4c9ff" strokeWidth="2" strokeLinecap="round"/>
      <rect x="36" y="76" width="42" height="20" rx="2" fill="#f3f7fe"/>
      <path d="M41 82h24m-24 5h31" stroke="#7397cc" strokeWidth="2"/>
    </svg>
  );
}
