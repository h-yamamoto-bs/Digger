import { Button, Spinner, Checkbox, Dropdown, Field, Input, Option, Text } from "@fluentui/react-components";
import { DeleteRegular, DocumentArrowRightRegular, FolderOpenRegular } from "@fluentui/react-icons";
import { useEffect, useState } from "react";
import { call, userMessage } from "../api/client";
import type { AppInfo, ExecBrief, SessionItem } from "../api/types";
import { ErrorBar, InfoBar, useAction, useCommon } from "../components/common";
import { bytes, dt, execTitle, n } from "../lib/format";
import { useApp } from "../store";
import { DeleteSessionDialog } from "./Home";
import { NamingKit } from "./planParts";

export function OutputScreen() {
  const s = useCommon();
  const session = useApp((x) => x.session);
  const closeSession = useApp((x) => x.closeSession);
  const refresh = useApp((x) => x.refresh);
  const [info, setInfo] = useState<AppInfo | null>(null);
  const [me, setMe] = useState<SessionItem | null>(null);
  const [execs, setExecs] = useState<ExecBrief[]>([]);
  const [err, setErr] = useState<string | null>(null);
  const [invPath, setInvPath] = useState("");
  const [excerpt, setExcerpt] = useState(false);
  const [invRes, setInvRes] = useState<{ path: string; bytes: number; file_count: number; group_count: number } | null>(null);
  const [predPath, setPredPath] = useState("");
  const [predRes, setPredRes] = useState<{ path: string; rows: number; bytes: number } | null>(null);
  const [execId, setExecId] = useState<number | null>(null);
  const [mapRes, setMapRes] = useState<{ files: { path: string }[] } | null>(null);
  const [logs, setLogs] = useState<string | null>(null);
  const [del, setDel] = useState(false);
  const inv = useAction();
  const pred = useAction();
  const map = useAction();
  const rm = useAction();
  const lg = useAction();

  useEffect(() => {
    Promise.all([call<AppInfo>("app_info"), call<{ items: SessionItem[] }>("session_list"), call<{ items: ExecBrief[] }>("execution_list")])
      .then(([a, l, e]) => {
        setInfo(a);
        setMe(l.items.find((x) => x.id === session?.session_id) ?? null);
        const ex = e.items.filter((x) => x.status !== "planned");
        setExecs(ex);
        setExecId(ex[0]?.id ?? null);
      })
      .catch((e) => setErr(userMessage(e)));
  }, [session?.session_id]);
  if (!session?.open) return null;
  const sel = execs.find((x) => x.id === execId);

  return (
    <div className={s.page}>
      <h1 className={s.h2}>出力</h1>
      <ErrorBar text={err} />
      <div className="digger-dashboard">
        <div className={s.card}>
          <h2 className={s.h3}>ファイル一覧 · CSV</h2>
          <Field label="保存先（任意）">
            <Input value={predPath} onChange={(_, d) => setPredPath(d.value)} placeholder="空欄で既定の場所" />
          </Field>
          <Button
            appearance="primary"
            icon={<DocumentArrowRightRegular />}
            style={{ alignSelf: "flex-start" }}
            disabled={pred.busy}
            onClick={async () => {
              const r = await pred.run(() => call<{ path: string; rows: number; bytes: number }>("export_pred", { path: predPath.trim() || undefined }));
              if (r) setPredRes(r);
            }}
          >
            ファイルの一覧を書き出す
          </Button>
          {pred.busy && <Spinner size="small" label="書き出し中" />}
          <ErrorBar text={pred.error} />
          {predRes && (
            <InfoBar intent="success" title="書き出しました">
              {predRes.path}（{n(predRes.rows)} 行、{bytes(predRes.bytes)}）
            </InfoBar>
          )}
        </div>

        <div className={s.card}>
          <h2 className={s.h3}>対応表 · CSV</h2>
          {!info && !err ? <Spinner size="small" label="実行履歴を読み込み中" /> : err ? null : execs.length === 0 ? (
            <Text className={s.muted}>まだ整理を実行していないため、対応表はありません。</Text>
          ) : (
            <>
              <Field label="対象の実行">
                <Dropdown
                  value={sel ? `#${sel.id} ${execTitle(sel)} ${dt(sel.started_at)}` : ""}
                  selectedOptions={execId !== null ? [String(execId)] : []}
                  onOptionSelect={(_, d) => setExecId(Number(d.optionValue))}
                >
                  {execs.map((x) => (
                    <Option key={x.id} value={String(x.id)} text={`#${x.id} ${execTitle(x)}`}>
                      #{x.id} {execTitle(x)} {dt(x.started_at)}
                    </Option>
                  ))}
                </Dropdown>
              </Field>
              <Button
                style={{ alignSelf: "flex-start" }}
                disabled={map.busy || execId === null}
                onClick={async () => {
                  const r = await map.run(() => call<{ files: { path: string }[] }>("mapping_export", { execution_id: execId }));
                  if (r) setMapRes(r);
                }}
              >
                対応表を書き出す
              </Button>
              {map.busy && <Spinner size="small" label="書き出し中" />}
              <ErrorBar text={map.error} />
              {mapRes && (
                <InfoBar intent="success" title="書き出しました">
                  {mapRes.files.map((f) => f.path).join("、")}（.csv が Excel で開ける表です）
                </InfoBar>
              )}
            </>
          )}
        </div>
      </div>


      <div className="digger-dashboard">
        <div className={s.card}>
          <h2 className={s.h3}>調査データ · JSON</h2>
          <Field label="保存先（任意）" hint="調べたフォルダの中には書き出せません。">
            <Input value={invPath} onChange={(_, d) => setInvPath(d.value)} placeholder="空欄で既定の場所" />
          </Field>
          <Checkbox
            checked={excerpt}
            onChange={(_, d) => setExcerpt(Boolean(d.checked))}
            label="本文の抜粋を含める"
          />
          <Button
            icon={<DocumentArrowRightRegular />}
            style={{ alignSelf: "flex-start" }}
            disabled={inv.busy}
            onClick={async () => {
              const r = await inv.run(() =>
                call<{ path: string; bytes: number; file_count: number; group_count: number }>("export_inventory", {
                  path: invPath.trim() || undefined,
                  include_excerpt: excerpt,
                }),
              );
              if (r) setInvRes(r);
            }}
          >
            JSON を書き出す
          </Button>
          {inv.busy && <Spinner size="small" label="書き出し中" />}
          <ErrorBar text={inv.error} />
          {invRes && (
            <InfoBar intent="success" title="書き出しました">
              {invRes.path}（{bytes(invRes.bytes)}、ファイル {n(invRes.file_count)} 件、まとまり {n(invRes.group_count)} 個）
            </InfoBar>
          )}
        </div>

        <div className={s.card}>
          <h2 className={s.h3}>ログ</h2>
          {info && <Text size={200} className={s.mono}>{info.log_dir}</Text>}
          <Button
            icon={<FolderOpenRegular />}
            style={{ alignSelf: "flex-start" }}
            disabled={lg.busy}
            onClick={async () => {
              const r = await lg.run(() => call<{ opened: boolean; path: string }>("open_logs"));
              if (r) setLogs(r.opened ? "記録の場所を開きました。" : `開けませんでした。場所：${r.path}`);
            }}
          >
            記録の場所を開く
          </Button>
          {logs && <Text size={200}>{logs}</Text>}
          <ErrorBar text={lg.error} />
          {info && (
            <Text size={200} className={s.muted}>
              Digger {info.version}
            </Text>
          )}
        </div>
      </div>

      <div className={s.card}>
        <h2 className={s.h3}>調査記録</h2>
        <InfoBar intent="warning" title="調査の記録には、読み取った本文が入っています">
          調査の記録はこの PC の中だけにあり、外へは送りません。ただし、調べたフォルダの文書の本文（1 件につき最大 2 万字）の写しが入っているため、調べ終わったら削除してください。
          削除しても、調べたフォルダのファイルと整理先に作ったファイルは消えません。
        </InfoBar>
        <div className={s.kv}>
          <Text size={200} className={s.muted}>
            記録のファイル
          </Text>
          <Text size={200} className={s.mono}>
            {session.db_path}
          </Text>
          <Text size={200} className={s.muted}>
            大きさ
          </Text>
          <Text size={200}>{bytes(me?.db_bytes)}</Text>
          <Text size={200} className={s.muted}>
            作った日時
          </Text>
          <Text size={200}>{dt(session.created_at)}</Text>
          <Text size={200} className={s.muted}>
            Digger の保存場所
          </Text>
          <Text size={200} className={s.mono}>
            {info?.home}
          </Text>
        </div>
        <Button icon={<DeleteRegular />} style={{ alignSelf: "flex-start" }} onClick={() => setDel(true)}>
          この調査の記録を削除する
        </Button>
      </div>
      <details className="digger-evidence">
        <summary>名前の入出力</summary>
        <div style={{ marginTop: 12 }}><NamingKit target="groups" onImported={() => void refresh()} /></div>
      </details>
      <DeleteSessionDialog
        item={del ? (me ?? ({ id: session.session_id, root: session.root, db_bytes: null } as unknown as SessionItem)) : null}
        busy={rm.busy}
        error={rm.error}
        onCancel={() => setDel(false)}
        onConfirm={async () => {
          const r = await rm.run(() => call<{ deleted: boolean; files: string[] }>("session_delete", { id: session.session_id }));
          if (r) {
            setDel(false);
            closeSession();
            await refresh().catch(() => undefined);
          }
        }}
      />
    </div>
  );
}
