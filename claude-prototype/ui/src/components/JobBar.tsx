import {
  Button,
  ProgressBar,
  Text,
  makeStyles,
  tokens,
} from "@fluentui/react-components";
import { DismissCircleRegular } from "@fluentui/react-icons";
import { useState } from "react";
import { userMessage } from "../api/client";
import { JOB_KIND_LABEL, n, phaseLabel, secs } from "../lib/format";
import { PLAN_EDIT_JOBS, useApp } from "../store";

const useStyles = makeStyles({
  bar: {
    display: "grid",
    gridTemplateColumns: "minmax(0, 1fr) auto",
    gap: "4px 16px",
    alignItems: "center",
    padding: "8px 20px",
    backgroundColor: tokens.colorBrandBackground2,
    borderBottom: `1px solid ${tokens.colorBrandStroke2}`,
  },
  cur: {
    overflow: "hidden",
    textOverflow: "ellipsis",
    whiteSpace: "nowrap",
    color: tokens.colorNeutralForeground2,
    fontSize: tokens.fontSizeBase200,
  },
});

/** 待たせる処理の進捗（工程・件数・いまのファイル・経過）と中止。 */
export function JobBar() {
  const s = useStyles();
  const job = useApp((x) => x.job);
  const cancel = useApp((x) => x.cancelJob);
  const [asked, setAsked] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  if (!job) return null;
  const total = job.total ?? 0;
  const value = total > 0 ? Math.min(1, job.done / total) : undefined;
  const label = phaseLabel(job.kind, job.phase, job.phase_label);
  const isFileOp = ["execute", "undo", "quarantine", "trash_dups"].includes(
    job.kind,
  );
  const isPlanJob = [
    "plan_questions",
    ...PLAN_EDIT_JOBS,
    "plan_propose",
    "plan_create",
  ].includes(job.kind);
  return (
    <section className={s.bar} aria-label="処理の進み具合" aria-live="polite">
      <div
        style={{
          minWidth: 0,
          display: "flex",
          flexDirection: "column",
          gap: 4,
        }}
      >
        <Text weight="semibold">
          {JOB_KIND_LABEL[job.kind] ?? "処理"}：{label}
          {total > 0 && isPlanJob
            ? job.kind === "plan_questions"
              ? `（答えの組み合わせ ${n(total)} 通り中 ${n(job.done)} 通り）`
              : job.kind === "plan_propose" && total > 1
                ? `（${n(total)} 段階中 ${n(job.done)} 段階）`
                : ""
            : total > 0
              ? job.phase === "extract"
                ? `（文字を読む対象の ${n(total)} 件中 ${n(job.done)} 件。画像・一時ファイルなどは読みません）`
                : `（${n(total)} 件中 ${n(job.done)} 件）`
              : job.done
                ? `（${n(job.done)} 件）`
                : ""}
          {job.failed ? `・失敗 ${n(job.failed)} 件` : ""}・経過{" "}
          {secs(job.elapsed_sec)}
        </Text>
        <ProgressBar value={value} thickness="large" aria-label="進み具合" />
        <div className={s.cur} title={job.current}>
          {job.current
            ? isPlanJob
              ? `いま：${job.current}`
              : `いまのファイル：${job.current}`
            : " "}
        </div>
        {err && (
          <Text size={200} style={{ color: tokens.colorPaletteRedForeground1 }}>
            {err}
          </Text>
        )}
      </div>
      <Button
        icon={<DismissCircleRegular />}
        disabled={asked || job.state !== "running"}
        onClick={async () => {
          setAsked(true);
          try {
            await cancel();
          } catch (e) {
            setErr(userMessage(e));
            setAsked(false);
          }
        }}
      >
        {asked
          ? "止めています…（区切りのよいところで止まります）"
          : isFileOp
            ? "止める（続きは後から実行できます）"
            : PLAN_EDIT_JOBS.includes(job.kind)
              ? "止める（整理案は変わりません）"
              : job.kind === "plan_propose" || job.kind === "plan_create"
                ? "止める（整理案は作りません）"
                : job.kind === "plan_questions"
                  ? "止める（あとでもう一度用意できます）"
                  : job.kind === "preflight"
                    ? "止める（予定は作りません。ファイルは動いていません）"
                    : "止める（続きから再開できます）"}
      </Button>
    </section>
  );
}
