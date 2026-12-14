import {
  Button, Dialog, DialogActions, DialogBody, DialogContent, DialogSurface, DialogTitle, Field,
  Input, Spinner, Text, Textarea,
} from "@fluentui/react-components";
import { ArrowExportRegular, DocumentArrowLeftRegular, FolderOpenRegular } from "@fluentui/react-icons";
import { useLayoutEffect, useRef, useState } from "react";
import { call } from "../api/client";
import { ErrorBar, InfoBar, useAction, useCommon } from "../components/common";
import { bytes, n } from "../lib/format";
import { jobErrorText, useApp } from "../store";

type Output = { jobId: string; dir: string; bytes: number };
type InputKit = Output & { count: number; groups: number; excluded: number };
type Repair = Output & {
  valid: false;
  counts: Record<string, number>;
  missing: number;
  missing_sample: number[];
  issues: { code: string; at: string; message: string }[];
};
type Imported = { valid: true; plan_id: number; count: number };

const MAX_BYTES = 4 * 1024 * 1024;

function OutputFolder({ output }: { output: Output }) {
  const open = useAction();
  const s = useCommon();
  return <div className={s.col}>
    <div className={s.row}>
      <Text size={200} style={{ flex: 1, minWidth: 160, overflowWrap: "anywhere", userSelect: "text" }}>{output.dir}</Text>
      <Button icon={<FolderOpenRegular />} disabled={open.busy} size="small"
        onClick={() => void open.run(() => call("plan_ai_open", { job_id: output.jobId }))}>保存先を開く</Button>
    </div>
    <ErrorBar text={open.error} />
  </div>;
}

export function AiPlanDialog({ onClose, onImported }: {
  onClose: () => void;
  onImported: (id: number, count: number) => void;
}) {
  const s = useCommon();
  const [dir, setDir] = useState("");
  const [showExport, setShowExport] = useState(true);
  const [kit, setKit] = useState<InputKit | null>(null);
  const [repair, setRepair] = useState<Repair | null>(null);
  const [source, setSource] = useState("");
  const [text, setText] = useState("");
  const [notice, setNotice] = useState("");
  const fileInput = useRef<HTMLInputElement>(null);
  const result = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    if (repair) result.current?.scrollIntoView({ block: "nearest" });
  }, [repair]);
  const runJob = useApp(x => x.runJob);
  const job = useApp(x => x.job);
  const cancel = useApp(x => x.cancelJob);
  const busy = useAction();
  const stop = useAction();
  const locked = busy.busy || !!job;
  const progress = job?.kind === "plan_ai_export" || job?.kind === "plan_ai_import" ? job : null;
  const reset = () => {
    setSource(""); setText(""); setRepair(null); setNotice(""); busy.setError(null);
  };

  const read = async (file: File | undefined) => {
    if (!file) return;
    reset();
    await busy.run(async () => {
      if (file.size > MAX_BYTES) throw new Error("返答は 4 MiB 以内にしてください。空白や任意の理由を省くと短くできます。");
      const raw = await file.arrayBuffer();
      let value: string;
      try {
        value = new TextDecoder("utf-8", { fatal: true }).decode(raw);
      } catch {
        throw new Error("UTF-8 の JSON ファイルを選んでください。");
      }
      if (!value.trim()) throw new Error("ファイルが空です。Copilot の返答が入ったファイルを選んでください。");
      setSource(file.name); setText(value);
    });
  };

  const run = async (exporting: boolean) => {
    setNotice(""); setRepair(null); stop.setError(null);
    await busy.run(async () => {
      if (!exporting && new TextEncoder().encode(text).length > MAX_BYTES)
        throw new Error("返答は 4 MiB 以内にしてください。空白や任意の理由を省くと短くできます。");
      const result = exporting
        ? await runJob("plan_ai_export", { dir: dir.trim() || undefined })
        : await runJob("plan_ai_import", { dir: dir.trim() || undefined, json_text: text });
      if (result.state === "cancelled") {
        setNotice("処理を止めました。整理案は変わっていません。");
        return;
      }
      if (result.state !== "done" || !result.result) throw new Error(jobErrorText(result) || "処理を完了できませんでした。");
      if (exporting) {
        setKit({ ...result.result, jobId: result.id } as InputKit);
      } else {
        const value = result.result as Repair | Imported;
        if (value.valid) onImported(value.plan_id, value.count);
        else {
          setShowExport(!!value.counts.request_mismatch);
          setRepair({ ...value, jobId: result.id });
        }
      }
    });
  };

  return <Dialog open onOpenChange={(_, data) => { if (!data.open && !locked) onClose(); }}>
    <DialogSurface style={{ width: "min(700px, 94vw)", maxWidth: "94vw" }}>
      <DialogBody>
        <DialogTitle>外部 AI に整理案を依頼する</DialogTitle>
        <DialogContent>
          <div className={s.col} style={{ gap: 14, padding: "2px 3px" }}>
            <Text>Digger からの自動送信はありません。ファイル名、元の相対パス、まとまり、タグ、本文の頻出語には個人名や機密情報が含まれることがあります。渡す前に内容と共有先を確認してください。</Text>
            <div className={s.row} style={{ alignItems: "end" }}>
              <Field label="資料と検査結果の保存先" style={{ flex: 1, minWidth: 200 }}>
                <Input placeholder="空欄なら Digger の保存場所の exports" value={dir} disabled={locked}
                  onChange={(_, d) => setDir(d.value)} />
              </Field>
              {window.pywebview?.api && <Button disabled={locked} onClick={async () => {
                const pick = await busy.run(() => call<{ path?: string }>("pick_folder"));
                if (pick?.path) setDir(pick.path);
              }}>参照</Button>}
            </div>
            <details className={s.card} open={showExport} onToggle={e => setShowExport(e.currentTarget.open)}>
              <summary className={s.h3} style={{ cursor: "pointer" }}>1　Microsoft Copilot に渡す資料を作る</summary>
              <div className={s.col} style={{ marginTop: 8 }}>
                <Text>prompt.txt の指示文と input.json の内容を手動で送ります。本文全体は含みません。</Text>
                <div className={s.row}>
                  <Button icon={<ArrowExportRegular />} disabled={locked} appearance={kit ? "secondary" : "primary"}
                    onClick={() => void run(true)}>資料とプロンプトを書き出す</Button>
                </div>
                {kit && <>
                  <Text role="status">{n(kit.count)} ファイル・{n(kit.groups)} 組のまとまり（{bytes(kit.bytes)}）を書き出しました。</Text>
                  {kit.excluded > 0 && <Text size={200}>重複の写しや開発用など、対象外の {n(kit.excluded)} 件は含めていません。</Text>}
                  <OutputFolder output={kit} />
                </>}
              </div>
            </details>
            <section className={s.card}>
              <h3 className={s.h3}>2　Copilot の返答を検査する</h3>
              <Text>配置漏れ、重複、階層などを検査します。通った案は未承認で追加され、原本は動きません。</Text>
              <input ref={fileInput} type="file" accept=".json,.txt" hidden onChange={e => {
                void read(e.target.files?.[0]); e.target.value = "";
              }} />
              <div className={s.row}>
                <Button disabled={locked} icon={<DocumentArrowLeftRegular />} onClick={() => fileInput.current?.click()}>
                  返答ファイルを選ぶ
                </Button>
                {source && <>
                  <Text style={{ overflowWrap: "anywhere" }}>{source}</Text>
                  <Button appearance="subtle" size="small" disabled={locked} onClick={reset}>解除</Button>
                </>}
              </div>
              {!source && <Textarea rows={3} resize="vertical" aria-label="Microsoft Copilot の返答" value={text}
                placeholder="または Copilot が返した JSON を貼り付ける（4 MiB まで）" disabled={locked}
                onChange={(_, d) => { setText(d.value); setRepair(null); setNotice(""); busy.setError(null); }} />}
              {repair && <div ref={result} role="alert" className={s.col}>
                <InfoBar intent="warning" title="検査で問題が見つかったため、取り込んでいません。">
                  {!!repair.counts.request_mismatch
                    ? "資料と返答の組み合わせを確認してください。調査や分析を更新した場合は、手順 1 からやり直してください。"
                    : "Copilot の同じチャットに errors.json と repair_prompt.txt の指示文を送ってください。修正後の JSON をここで再検査できます。"}
                </InfoBar>
                <div style={{ maxHeight: 135, overflowY: "auto", overflowWrap: "anywhere" }}>
                  {repair.missing > 0 && <div>未配置 {n(repair.missing)} 件（ID {repair.missing_sample.join("、")}{repair.missing > 10 ? " ほか" : ""}）</div>}
                  {repair.issues.filter(issue => issue.code !== "missing_ids").map((issue, i) => <div key={i}>
                    <Text size={200} className={s.muted}>{issue.at}　</Text>{issue.message}
                  </div>)}
                  {Object.values(repair.counts).reduce((sum, count) => sum + count, 0) > repair.issues.length &&
                    <Text size={200}>ほかの指摘は errors.json で確認できます。</Text>}
                </div>
                <OutputFolder output={repair} />
              </div>}
            </section>
          </div>
        </DialogContent>
        <DialogActions fluid>
          <div className={s.col} style={{ width: "100%" }}>
            <ErrorBar text={busy.error || stop.error} />
            {notice && <Text role="status">{notice}</Text>}
            <div className={s.row} style={{ justifyContent: "flex-end" }}>
              {progress && <>
                <Spinner size="tiny" label={progress.phase_label || "準備しています"} labelPosition="after" />
                <Button onClick={() => void stop.run(cancel)} disabled={stop.busy}>止める</Button>
              </>}
              <Button disabled={locked} onClick={onClose}>閉じる</Button>
              <Button appearance="primary" disabled={locked || !text.trim() || !!repair} onClick={() => void run(false)}>
                検査して取り込む
              </Button>
            </div>
          </div>
        </DialogActions>
      </DialogBody>
    </DialogSurface>
  </Dialog>;
}
