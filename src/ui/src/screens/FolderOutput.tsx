import { Button, Checkbox, Dialog, DialogActions, DialogBody, DialogContent, DialogSurface, DialogTitle, Field, Input, Spinner, Text } from "@fluentui/react-components";
import { ArchiveRegular, CopyRegular, FolderOpenRegular, FolderArrowRightRegular } from "@fluentui/react-icons";
import { useEffect, useState } from "react";
import { call, canDownloadZip, downloadZip, userMessage } from "../api/client";
import type { ExecDefaults, PlanBrief, PlanNode, Preflight, ExecDetail } from "../api/types";
import { ErrorBar, InfoBar, useAction, useCommon } from "../components/common";
import { n, bytes, cleanPathInput } from "../lib/format";
import { useApp } from "../store";
import { AckDetail, runExec, runPreflight } from "./Execute";
import { OutputRatio, planTotal } from "../components/OutputRatio";

const modes = [
  { key: "zip", title: "ZIP 保存", text: "1つに圧縮", icon: <ArchiveRegular /> },
  { key: "copy", title: "コピー", text: "原本を残す", icon: <CopyRegular /> },
  { key: "move", title: "移動", text: "元の場所から移す", icon: <FolderArrowRightRegular /> },
] as const;

export function FolderOutput({ plan, folders, checks, onClose, onChanged }: {
  plan: PlanBrief; folders: PlanNode[]; checks: number; onClose: () => void; onChanged: (message: string) => void;
}) {
  const s = useCommon();
  const act = useAction();
  const [mode, setMode] = useState<"zip" | "copy" | "move">("zip");
  const [defs, setDefs] = useState<ExecDefaults>();
  const [err, setErr] = useState("");
  const [path, setPath] = useState("");
  const [pf, setPf] = useState<Preflight>();
  const [ack, setAck] = useState<string | null>(null);
  const [agree, setAgree] = useState(false);
  const [done, setDone] = useState<string>();
  const [completed, setCompleted] = useState<number>();
  const [incomplete, setIncomplete] = useState(false);
  const stage = useApp((x) => x.setStage);
  const jobKind = useApp((x) => x.job?.kind);
  const count = folders.reduce((sum, f) => sum + f.desc_files, 0);
  const title = modes.find((m) => m.key === mode)!.title;
  const suggested = mode === "zip" ? defs?.default_zip : defs?.default_dest;
  const dest = cleanPathInput(path) || suggested || "";
  useEffect(() => {
    call<ExecDefaults>("execution_defaults").then(setDefs, e => setErr(userMessage(e)));
  }, []);
  const discard = async (pending: Preflight) => {
    await call("execution_discard", { execution_id: pending.execution_id, execution_token: pending.execution_token });
  };
  const close = async () => {
    if (act.busy) return;
    if (pf && !done) await act.run(() => discard(pf));
    if (done) onChanged(done);
    onClose();
  };
  const check = async () => {
    setErr("");
    const r = await act.run(() => runPreflight({
      plan_id: plan.id, node_ids: folders.map(f => f.id), plan_version: plan.updated_at, mode, dest_root: dest,
      options: { verify: "sha256" },
    }));
    if (r) {
      const paths = new Set(r.selected_folders);
      if (!r.selected_folders || paths.size !== folders.length || folders.some(f => !paths.has(f.rel_path)) ||
          r.files_planned > count || r.mode !== mode || !r.execution_token) {
        await act.run(() => discard(r));
        setErr("選択と事前確認が一致しません。整理案を開き直してください。");
      } else setPf(r);
    }
  };
  const execute = async () => {
    if (!pf) return;
    const r = await act.run(() => runExec("execute", {
      execution_id: pf.execution_id, execution_token: pf.execution_token, confirm_folders: pf.selected_folders,
      ...(ack && agree ? { ack_sensitive: ack } : {}),
    }));
    if (r?.ok) {
      const actual = await act.run(() => call<ExecDetail>("execution_detail", { execution_id: pf.execution_id }));
      const partial = actual?.status !== "done" || actual.files_done !== count;
      if (actual?.files_done != null) setCompleted(actual.files_done);
      setIncomplete(partial);
      const message = actual && actual.files_done != null
        ? `${n(actual.files_done)} / ${n(count)} 件を${title}しました。保存先　${pf.dest_root}`
        : "処理が終了しました。";
      setDone(message + (partial ? "　実行履歴で対象外・未完了のファイルを確認してください。" : "")
        + (mode === "move" && actual?.files_done ? "　次の整理の前に再読み取りしてください。" : ""));
    } else {
      setErr(mode === "zip" && r?.text?.startsWith("止めました") ? "ZIP 保存を中止しました。" : r?.text ?? "");
      reset();
    }
  };
  function reset() { setPf(undefined); setAck(null); setAgree(false); }
  const back = async () => {
    if (pf) await act.run(() => discard(pf));
    reset();
  };
  const blocked = !defs || defs.execution_blocked || plan.stale;
  const needAck = !!pf?.sensitive_ack_required;
  return <Dialog open onOpenChange={(_, d) => { if (!d.open) close(); }}>
    <DialogSurface className="dg-export-dialog" style={{ width: "min(760px, 94vw)", maxWidth: "none" }}>
      <DialogBody>
        <DialogTitle>選択したフォルダを出力</DialogTitle>
        <DialogContent>
          <div className={s.col + " dg-output-options"}>
            <div className="dg-output-summary">
              <div className="dg-scope">
                <strong>{n(folders.length)} フォルダ　{n(count)} 件</strong>
                <div>{folders.map(f => <div key={f.id}>{f.rel_path}　{n(f.desc_files)} 件</div>)}</div>
                <small>親からの階層を保ち、配下のファイルを含めます。重複の写しは元に残します。</small>
              </div>
              {(!done || completed != null) && <OutputRatio label={done ? "出力結果" : pf ? "事前確認の結果" : "選択した出力範囲"}
                total={pf?.scope_total ?? planTotal(plan)} included={completed ?? pf?.files_planned ?? count} done={!!done} />}
            </div>
            {done ? <InfoBar intent={incomplete ? "warning" : "success"}>{done}</InfoBar> : <>
              {defs?.execution_blocked && <InfoBar intent="warning">{defs.root_risks.map(x => x.message).join("。")}</InfoBar>}
              {checks > 0 && <span className="dg-attention">選んだ範囲に、置き場所の要確認が {n(checks)} 件あります。</span>}
              {!pf ? <>
                <div className="dg-modes" role="group" aria-label="出力方法">{modes.map(m =>
                  <button key={m.key} type="button" aria-pressed={mode === m.key} disabled={act.busy}
                    onClick={() => { if (mode !== m.key) { setMode(m.key); setPath(""); } }}>
                    {m.icon}<strong>{m.title}</strong><small>{m.text}</small>
                  </button>)}</div>
                <Field label={mode === "zip" ? "ZIP の保存先（ファイル名を含む）" : "出力先フォルダ"}>
                  <div className={s.row}>
                    <Input aria-label="出力先の絶対パス" style={{ flex: 1, minWidth: 200 }} value={path} onBlur={() => setPath(cleanPathInput)} placeholder={suggested} title={dest}
                      disabled={act.busy} onChange={(_, d) => setPath(d.value)} />
                    {!canDownloadZip && <Button icon={<FolderOpenRegular />} disabled={act.busy} onClick={async () => {
                      const r = await act.run(() => call<{ path?: string; message?: string }>("pick_folder", { save_zip: mode === "zip" }));
                      if (r?.path) {
                        setPath(r.path);
                        setErr("");
                      } else if (r?.message) setErr(r.message);
                    }}>参照</Button>}
                  </div>
                </Field>
                <Text size={200}>空欄のままなら表示中の場所に保存します。同名ファイルは上書きしません。
                  {canDownloadZip && mode === "zip" && "保存後にブラウザでもダウンロードできます。"}</Text>
              </> : <>
                {mode === "move" && <InfoBar intent="warning">移動後は元の場所から開けなくなります。実行履歴から取り消せます。</InfoBar>}
                <strong>{title}するファイル　{n(pf.files_planned)} 件 ・ {bytes(pf.bytes_planned)}</strong>
                <div style={{ overflowWrap: "anywhere" }}>{pf.dest_root}</div>
                {Object.entries(pf.skipped).map(([key, num]) => <InfoBar key={key} intent="warning">対象外 {n(num)} 件　{pf.skipped_text[key] ?? key}</InfoBar>)}
                {[...pf.blockers, ...pf.warnings].filter(w => w.code !== "move_changes_source").map(w => <InfoBar key={w.code} intent="warning">{w.message}</InfoBar>)}
                {needAck && <>
                  <AckDetail executionId={pf.execution_id} execToken={pf.execution_token} expected={pf.sensitive_count}
                    short={p => p} onReady={setAck} />
                  <Checkbox disabled={!ack} checked={agree} onChange={(_, d) => setAgree(!!d.checked)}
                    label="閲覧範囲を確認し、これらの資料も出力します" />
                </>}
              </>}
            </>}
            <ErrorBar text={err || act.error} />
            {act.busy && <div className={s.row}><Spinner size="tiny" label={jobKind === "preflight" ? "事前確認中" : "処理中"} />
              {jobKind && <Button onClick={() => void useApp.getState().cancelJob()}>中止</Button>}</div>}
          </div>
        </DialogContent>
        <DialogActions>
          <Button disabled={act.busy} onClick={close}>{done ? "閉じる" : "キャンセル"}</Button>
          {done && mode === "zip" && canDownloadZip && pf?.execution_token &&
            <Button appearance="primary" onClick={() => downloadZip(pf.execution_id, pf.execution_token!, setErr)}>ZIP をダウンロード</Button>}
          {done ? (mode !== "zip" || incomplete) && <Button onClick={() => { void close(); stage("execute"); }}>実行履歴で確認</Button> :
            pf ? <>
              <Button disabled={act.busy} onClick={() => void back()}>設定に戻る</Button>
              <Button appearance="primary" className={mode === "move" ? "dg-danger" : undefined} disabled={act.busy || !pf.can_execute || !pf.sensitive_checked ||
                !pf.sensitive_rules_current || (needAck && (!ack || !agree))}
                onClick={() => void execute()}>{n(pf.files_planned)} 件を{title}する</Button>
            </> : <Button appearance="primary" disabled={act.busy || blocked || !count} onClick={() => void check()}>事前確認へ</Button>}
        </DialogActions>
      </DialogBody>
    </DialogSurface>
  </Dialog>;
}
