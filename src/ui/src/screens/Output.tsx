import { Button, Checkbox, Dropdown, Field, Input, Option, Text } from "@fluentui/react-components";
import { ArrowExportRegular, DeleteRegular, DocumentArrowRightRegular, FolderOpenRegular } from "@fluentui/react-icons";
import { useEffect, useState } from "react";
import { call, readView, userMessage, views } from "../api/client";
import type { AppInfo, ExecBrief, PlanBrief, PlanNode, SessionItem } from "../api/types";
import { ErrorBar, InfoBar, useAction, useCommon } from "../components/common";
import { bytes, cleanPathInput, dt, execTitle, n } from "../lib/format";
import { samePlan, useApp } from "../store";
import { FolderIcon } from "../components/FileIcons";
import { OutputRatio, planTotal } from "../components/OutputRatio";
import { FolderOutput } from "./FolderOutput";
import { DeleteSessionDialog } from "./Home";
import { NamingKit } from "./planParts";

function FolderExport({ onDone }: { onDone: () => void }) {
  const s = useCommon();
  const selection = useApp(x => x.folderSelection);
  const clear = useApp(x => x.setFolderSelection);
  const session = useApp(x => x.session);
  const version = useApp(x => x.version);
  const busy = useApp(x => Boolean(x.job));
  const go = useApp(x => x.setStage);
  const [checked, setChecked] = useState<{ plan: PlanBrief; version: number } | null>(null);
  const [notice, setNotice] = useState("");
  const [err, setErr] = useState("");
  // 事前確認中に台帳が更新されても、確認している組と件数を入れ替えない。
  const [dialog, setDialog] = useState<{ plan: PlanBrief; folders: PlanNode[] } | null>(null);
  useEffect(() => {
    if (!selection || dialog) return;
    let ignored = false;
    setErr("");
    call<{ items: PlanBrief[] }>("plan_list").then(r => {
      if (ignored) return;
      const plan = r.items.find(item => item.id === selection.planId);
      if (plan && samePlan(selection, plan)) setChecked({ plan, version });
      else {
        clear(null);
        setNotice("整理案が更新されたため、出力するフォルダを選び直してください。");
      }
    }, e => { if (!ignored) setErr(userMessage(e)); });
    return () => { ignored = true; };
  }, [selection, version, clear, dialog]);

  const plan = selection && checked?.version === version && samePlan(selection, checked.plan) ? checked.plan : null;
  const folders = selection?.folders ?? [];
  const count = folders.reduce((sum, x) => sum + x.desc_files, 0);
  const analyzed = session?.extensions?.analyze?.analyzed;
  return (
    <section aria-labelledby="export-folders">
      <div className="dg-export-folders">
        <FolderIcon />
        <div>
          <h2 className={s.h3} id="export-folders">整理後のフォルダ</h2>
          <p>{selection ? `${n(folders.length)} フォルダ ・ ${n(count)} 件　${folders.map(x => x.rel_path).join("、")}`
            : analyzed ? "整理案の左側で選んだフォルダを、階層を保って ZIP 保存・コピー・移動できます。"
            : "調査で本文を読み取って分析すると、整理案からフォルダを出力できます。"}</p>
        </div>
        {selection ? (
          <>
            {plan && <OutputRatio label="選択した出力範囲" total={planTotal(plan)} included={count} />}
            <Button appearance="subtle" onClick={() => go("plans")}>選択を変更</Button>
            <Button appearance="primary" icon={<ArrowExportRegular />} disabled={!plan || busy || !count}
              onClick={() => { if (plan) setDialog({ plan, folders }); }}>選択を出力（{n(count)} 件）</Button>
          </>
        ) : (
          <Button appearance="primary" onClick={() => go(analyzed ? "plans" : "survey")}>
            {analyzed ? "整理案でフォルダを選択" : "調査へ戻る"}
          </Button>
        )}
      </div>
      <ErrorBar text={err} />
      {notice && <InfoBar>{notice}</InfoBar>}
      {dialog && <FolderOutput plan={dialog.plan} folders={dialog.folders}
        checks={dialog.folders.reduce((sum, x) => sum + (x.check_files_desc ?? 0), 0)}
        onClose={() => setDialog(null)}
        onChanged={message => { setNotice(message); onDone(); }} />}
    </section>
  );
}

export function OutputScreen() {
  const s = useCommon();
  const session = useApp((x) => x.session);
  const closeSession = useApp((x) => x.closeSession);
  const refresh = useApp((x) => x.refresh);
  const [info, setInfo] = useState<AppInfo | null>(() => views.peek<AppInfo>("app_info") ?? null);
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
  const [revision, setRevision] = useState(0);
  const [logs, setLogs] = useState<string | null>(null);
  const [del, setDel] = useState(false);
  const inv = useAction();
  const pred = useAction();
  const map = useAction();
  const rm = useAction();
  const lg = useAction();

  useEffect(() => {
    Promise.all([readView<AppInfo>("app_info"), readView<{ items: SessionItem[] }>("session_list", { current_only: true }), call<{ items: ExecBrief[] }>("execution_list")])
      .then(([a, l, e]) => {
        setInfo(a);
        setMe(l.items.find((x) => x.id === session?.session_id) ?? null);
        const ex = e.items.filter((x) => x.status !== "planned");
        setExecs(ex);
        setExecId(ex[0]?.id ?? null);
      })
      .catch((e) => setErr(userMessage(e)));
  }, [session?.session_id, revision]);
  if (!session?.open) return null;
  const sel = execs.find((x) => x.id === execId);

  return (
    <div className={s.page + " dg-output"}>
      <div className="dg-page-heading"><h1 className={s.h2}>出力</h1></div>
      <FolderExport onDone={() => setRevision(r => r + 1)} />
      <ErrorBar text={err} />
      <div className="dg-export-list">
        <div className="dg-export-item">
          <div><h2 className={s.h3}>ファイル一覧 · CSV</h2><p>Excel で個々のファイルを確認する</p></div>
          <Field label="保存先（任意）">
            <Input value={predPath} onBlur={() => setPredPath(cleanPathInput)} onChange={(_, d) => setPredPath(d.value)} placeholder="空欄で既定の場所" />
          </Field>
          <Button
            icon={<DocumentArrowRightRegular />}
            disabled={pred.busy}
            onClick={async () => {
              const r = await pred.run(() => call<{ path: string; rows: number; bytes: number }>("export_pred", { path: cleanPathInput(predPath) || undefined }));
              if (r) setPredRes(r);
            }}
          >
            ファイルの一覧を書き出す
          </Button>
          <ErrorBar text={pred.error} />
          {predRes && (
            <InfoBar intent="success" title="書き出しました">
              {predRes.path}（{n(predRes.rows)} 行、{bytes(predRes.bytes)}）
            </InfoBar>
          )}
        </div>

        <div className="dg-export-item">
          <div><h2 className={s.h3}>対応表 · CSV</h2><p>整理前と整理後の場所を照合する</p></div>
          {execs.length === 0 ? (
            <Text className={s.muted}>整理を実行すると書き出せます。</Text>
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
                disabled={map.busy || execId === null}
                onClick={async () => {
                  const r = await map.run(() => call<{ files: { path: string }[] }>("mapping_export", { execution_id: execId }));
                  if (r) setMapRes(r);
                }}
              >
                対応表を書き出す
              </Button>
              <ErrorBar text={map.error} />
              {mapRes && (
                <InfoBar intent="success" title="書き出しました">
                  {mapRes.files.map((f) => f.path).join("、")}（.csv が Excel で開ける表です）
                </InfoBar>
              )}
            </>
          )}
        </div>
        <div className="dg-export-item">
          <div><h2 className={s.h3}>調査データ · JSON</h2><p>ファイルと分類の情報を保存する</p></div>
          <div>
            <Field label="保存先（任意）" hint="調べたフォルダの中には書き出せません。">
              <Input value={invPath} onBlur={() => setInvPath(cleanPathInput)} onChange={(_, d) => setInvPath(d.value)} placeholder="空欄で既定の場所" />
            </Field>
            <Checkbox
              checked={excerpt}
              onChange={(_, d) => setExcerpt(Boolean(d.checked))}
              label="本文の抜粋を含める"
            />
          </div>
          <Button
            icon={<DocumentArrowRightRegular />}
            disabled={inv.busy}
            onClick={async () => {
              const r = await inv.run(() =>
                call<{ path: string; bytes: number; file_count: number; group_count: number }>("export_inventory", {
                  path: cleanPathInput(invPath) || undefined,
                  include_excerpt: excerpt,
                }),
              );
              if (r) setInvRes(r);
            }}
          >
            JSON を書き出す
          </Button>
          <ErrorBar text={inv.error} />
          {invRes && (
            <InfoBar intent="success" title="書き出しました">
              {invRes.path}（{bytes(invRes.bytes)}、ファイル {n(invRes.file_count)} 件、まとまり {n(invRes.group_count)} 個）
            </InfoBar>
          )}
        </div>

        <div className="dg-export-item">
          <div><h2 className={s.h3}>ログ</h2><p>{info && `Digger ${info.version}`}</p></div>
          {info && <Text size={200} className={s.mono}>{info.log_dir}</Text>}
          <Button
            icon={<FolderOpenRegular />}
            disabled={lg.busy}
            onClick={async () => {
              const r = await lg.run(() => call<{ opened: boolean; path: string }>("open_logs"));
              if (r) setLogs(r.opened ? "記録の場所を開きました。" : `開けませんでした。場所：${r.path}`);
            }}
          >
            記録の場所を開く
          </Button>
          {logs && <Text className="dg-log-result" size={200}>{logs}</Text>}
          <ErrorBar text={lg.error} />
        </div>
      </div>

      <section className={s.col + " dg-export-record"}>
        <h2 className={s.h3}>調査記録</h2>
        <InfoBar intent="warning" title="調査の記録には、読み取った本文が入っています">
          この PC に最大 2 万字ずつ保存されます。不要になったら記録を削除してください。元のファイルと整理先のファイルは残ります。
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
      </section>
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
