import {
  Badge,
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
import { DeleteRegular, FolderOpenRegular, FolderSearchRegular, OpenRegular, ScanRegular } from "@fluentui/react-icons";
import { useEffect, useState } from "react";
import { call, userMessage } from "../api/client";
import type { AppInfo, SessionItem, SessionState } from "../api/types";
import { ConfirmDialog, ErrorBar, ListState, ResultLoading, useAction, useCommon } from "../components/common";
import { bytes, dt, n, progressLabel } from "../lib/format";
import { scanAndAnalyze } from "./Survey";
import { useApp } from "../store";

/** 貼り付けたフォルダの場所の前後の空白・引用符を取る（処理側でも同じことをする。画面に整えた形を見せるため）。 */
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
  const job = useApp((x) => x.job);
  const [items, setItems] = useState<SessionItem[] | null>(null);
  const [listErr, setListErr] = useState<string | null>(null);
  const [info, setInfo] = useState<AppInfo | null>(null);
  const [root, setRoot] = useState("");
  const [del, setDel] = useState<SessionItem | null>(null);
  const create = useAction();
  const open = useAction();
  const remove = useAction();
  const pick = useAction();

  const load = async () => {
    setListErr(null);
    try {
      const r = await call<{ items: SessionItem[] }>("session_list");
      setItems(r.items);
    } catch (e) {
      setListErr(userMessage(e));
    }
  };
  useEffect(() => {
    if (open.busy || create.busy) return;
    void load();
    call<AppInfo>("app_info").then(setInfo, () => undefined);
  }, [session?.session_id]);

  /** 調査を作って、そのまま読み取りを始める（L1：ボタンを 1 つに）。 */
  const doCreate = async () => {
    const cleaned = cleanPathInput(root);
    setRoot(cleaned);
    const session = await create.run(async () => {
      const created = await call<SessionState>("session_create", { root: cleaned });
      await refresh(created);
      return created;
    });
    if (!session) return;
    useApp.setState({ surveyNotice: null });
    setStage("survey");
    const notice = await scanAndAnalyze({}).catch(userMessage);
    if (useApp.getState().session?.session_id === session.session_id) {
      useApp.setState({ surveyNotice: notice });
    }
  };
  const doOpen = async (id: string) => {
    await open.run(async () => {
      // 重い台帳を開く前に、クリックで切り替わった待機画面を描画する。
      if (document.visibilityState === "visible") {
        await new Promise<void>((resolve) => requestAnimationFrame(() => setTimeout(resolve, 0)));
      }
      const opened = await call<SessionState>("session_open", { id });
      await refresh(opened);
      useApp.setState({ surveyNotice: null });
      setStage("survey");
    });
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

  if (create.busy || open.busy) return <ResultLoading />;
  return (
    <div className="digger-home">
      <section className="digger-home-hero">
        <div>
          <span className="digger-mark"><ScanRegular aria-hidden /></span>
          <h1 className="digger-home-title">Digger</h1>
          <p className="digger-home-description">
            業務フォルダを調べ、関連する資料をまとめて整理案を作成します。
          </p>
        </div>
        <form className="digger-home-form" onSubmit={(e) => {
          e.preventDefault();
          if (root.trim() && !create.busy && !job) void doCreate();
        }}>
          <Field label="調査対象">
            <Input
              value={root}
              onChange={(_, d) => setRoot(d.value)}
              onBlur={() => setRoot((v) => cleanPathInput(v))}
              placeholder="フォルダのパス"
              size="large"
            />
          </Field>
          {info?.pick_folder_supported && (
            <Button type="button" size="large" icon={<FolderOpenRegular />} onClick={() => void doPick()} disabled={pick.busy}>
              選択
            </Button>
          )}
          <Button type="submit" size="large" appearance="primary" icon={<FolderSearchRegular />} disabled={!root.trim() || create.busy || Boolean(job)}>
            開始
          </Button>
        </form>
        <ErrorBar text={create.error ?? pick.error} title="調査を開始できませんでした" />
      </section>

      <section className="digger-home-history">
        <h2 className={s.h3}>調査履歴</h2>
        <ErrorBar text={open.error} title="調査を開けませんでした" />
        {items === null && !listErr ? <ResultLoading /> : <ListState loading={false} error={listErr} empty={items?.length === 0} emptyText="調査履歴はありません。" onRetry={() => void load()}>
          <Table aria-label="調査履歴" size="small">
            <TableHeader>
              <TableRow>
                <TableHeaderCell>フォルダ</TableHeaderCell>
                <TableHeaderCell style={{ width: 130 }}>開始日時</TableHeaderCell>
                <TableHeaderCell style={{ width: 190 }}>状態</TableHeaderCell>
                <TableHeaderCell style={{ width: 96 }}>ファイル数</TableHeaderCell>
                <TableHeaderCell style={{ width: 96 }}>記録サイズ</TableHeaderCell>
                <TableHeaderCell style={{ width: 210 }}>操作</TableHeaderCell>
              </TableRow>
            </TableHeader>
            <TableBody>
              {(items ?? []).map((it) => {
                const current = session?.session_id === it.id;
                const busyElsewhere = it.in_use && !current;
                return (
                  <TableRow key={it.id}>
                    <TableCell>
                      <div style={{ display: "flex", flexDirection: "column", alignItems: "flex-start", gap: 2, minWidth: 0, padding: "4px 0" }}>
                        <span className={s.path} title={it.root} style={{ whiteSpace: "normal", wordBreak: "break-all" }}>
                          {it.root}
                        </span>
                        {current && (
                          <Badge appearance="filled" color="brand">
                            使用中
                          </Badge>
                        )}
                        {busyElsewhere && (
                          <Text size={200} style={{ color: tokens.colorPaletteDarkOrangeForeground1 }}>
                            別のウィンドウで使用中
                          </Text>
                        )}
                      </div>
                    </TableCell>
                    <TableCell>{dt(it.created_at)}</TableCell>
                    <TableCell>{progressLabel(it)}</TableCell>
                    <TableCell>{n(it.file_count)} 件</TableCell>
                    <TableCell>{bytes(it.db_bytes)}</TableCell>
                    <TableCell>
                      <div className={s.row} style={{ flexWrap: "nowrap" }}>
                        <Button
                          size="small"
                          icon={<OpenRegular />}
                          disabled={open.busy || Boolean(job) || current || busyElsewhere}
                          onClick={() => void doOpen(it.id)}
                          aria-label={`${it.root} の調査を開く`}
                        >
                          開く
                        </Button>
                        <Button
                          size="small"
                          icon={<DeleteRegular />}
                          disabled={Boolean(job) || busyElsewhere}
                          onClick={() => setDel(it)}
                          aria-label={`${it.root} の調査を削除`}
                        >
                          記録を削除
                        </Button>
                      </div>
                    </TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        </ListState>}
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
