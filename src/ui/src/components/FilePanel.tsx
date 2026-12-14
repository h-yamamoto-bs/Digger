import { Badge, Button, Spinner, Text, tokens } from "@fluentui/react-components";
import { DocumentCopyRegular, FolderOpenRegular } from "@fluentui/react-icons";
import { useEffect, useState } from "react";
import { call, userMessage } from "../api/client";
import type { FileDetail } from "../api/types";
import { KIND_LABEL, WARNING_LABEL, bytes, dt, plain, unanalyzedLabel } from "../lib/format";
import { ErrorBar, InfoBar, StrengthBadge, useCommon } from "./common";

interface FileGroup {
  group_id: number;
  kind: string;
  name: string;
  status: string;
  role: string;
  evidence?: { text?: string; strength?: string; strength_label?: string } | { text?: string }[];
}

function evidenceText(ev: FileGroup["evidence"]): string {
  if (!ev) return "";
  if (Array.isArray(ev)) return ev.map((e) => e.text).filter(Boolean).join(" / ");
  return ev.text ?? "";
}

/** 「実物を開く」「元の場所を開く」。自動では開かない。 */
export function OpenButtons({ fileId }: { fileId: number }) {
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const open = async (method: "open_copy" | "open_in_explorer") => {
    setMsg(null);
    setErr(null);
    try {
      const r = await call<{ opened: boolean; path: string }>(method, { file_id: fileId });
      if (method === "open_copy") {
        setMsg(
          r.opened
            ? `読み取り専用の写しを開きました（${r.path}）。この写しを直しても元のファイルは変わりません。Digger を閉じると写しは消えます。`
            : `写しを作りましたが、開けませんでした（${r.path}）。`,
        );
      } else {
        setMsg(r.opened ? "元の場所を開きました。" : `元の場所を開けませんでした（${r.path}）。`);
      }
    } catch (e) {
      setErr(userMessage(e));
    }
  };
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
        <Button size="small" icon={<DocumentCopyRegular />} onClick={() => void open("open_copy")}>
          実物を開く（読み取り専用の写し）
        </Button>
        <Button size="small" icon={<FolderOpenRegular />} onClick={() => void open("open_in_explorer")}>
          元の場所を開く
        </Button>
      </div>
      {msg && (
        <Text size={200} role="status">
          {msg}
        </Text>
      )}
      <ErrorBar text={err} />
    </div>
  );
}

/** ファイル 1 件：場所・大きさ・属するまとまりと根拠・本文の冒頭。 */
export function FilePanel({ fileId, showGroups = true, showPath = true }: { fileId: number; showGroups?: boolean; showPath?: boolean }) {
  const s = useCommon();
  const [d, setD] = useState<FileDetail | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [full, setFull] = useState(false);
  useEffect(() => {
    let alive = true;
    setD(null);
    setErr(null);
    setFull(false);
    call<FileDetail>("file_detail", { id: fileId })
      .then((r) => alive && setD(r))
      .catch((e) => alive && setErr(userMessage(e)));
    return () => {
      alive = false;
    };
  }, [fileId]);
  if (err) return <ErrorBar text={err} title="ファイルの詳細を読めませんでした" />;
  if (!d) return <Spinner size="tiny" label="読み込んでいます…" labelPosition="after" />;
  const x = d.extract;
  const text = x?.text ?? "";
  const limit = 1500;
  const unanalyzed = d.noise
    ? null
    : d.state === "failed" || d.state === "skipped"
      ? d.reason ?? d.state
      : x && x.status !== "ok"
        ? x.status
        : null;
  // 同じ種類・同じ名前のまとまりと候補が両方あるときは 1 回だけ出す（B6）。候補は「（候補）」と書く
  const all = ((d.groups ?? []) as unknown as FileGroup[]).filter((g) => g.status !== "dismissed");
  const seen = new Set<string>();
  const groups = [...all.filter((g) => g.status !== "candidate"), ...all.filter((g) => g.status === "candidate")].filter((g) => {
    const k = `${g.kind}:${g.name}`;
    if (seen.has(k)) return false;
    seen.add(k);
    return true;
  });
  const sensitive = d.sensitive ?? [];
  const facetLabels = (d.facets ?? [])
    .filter((f) => ["function", "subject", "doctype"].includes(f.facet) && (f.label || f.value))
    .map((f) => ({ k: f.facet, v: String(f.label || f.value) }));
  // 分析の担当の「ファイルの状態」（メール・読取不可・空ファイル）と、意味のない名前のファイルの「名前の候補」
  const stateLabels = Array.from(new Set((d.facets ?? []).filter((f) => f.facet === "state").map((f) => String(f.label || f.value))));
  const nameHint = (d.facets ?? []).find((f) => f.facet === "name_hint");
  const warnings = x?.warnings ?? [];
  return (
    <div className={s.col}>
      <div className={s.kv}>
        {showPath && <>
          <Text size={200} className={s.muted}>場所</Text>
          <Text size={200} className={s.mono}>{d.rel_path}</Text>
        </>}
        <Text size={200} className={s.muted}>
          大きさ・更新
        </Text>
        <Text size={200}>
          {bytes(d.size)}・{dt(d.mtime)}
        </Text>
        {x?.title && (
          <>
            <Text size={200} className={s.muted}>
              題名
            </Text>
            <Text size={200}>{x.title}</Text>
          </>
        )}
      </div>
      {facetLabels.length > 0 && (
        <Text size={200}>
          <span className={s.muted}>中身の分類（Digger の見立て）：</span>
          {Array.from(new Set(facetLabels.map((f) => f.v))).slice(0, 4).join("・")}
        </Text>
      )}
      {stateLabels.length > 0 && (
        <Text size={200}>
          <span className={s.muted}>ファイルの状態：</span>
          {stateLabels.join("・")}
        </Text>
      )}
      {nameHint && (
        <Text size={200}>
          <span className={s.muted}>名前の候補（題名や本文の最初の行から。名前は変えません）：</span>
          {String(nameHint.label || nameHint.value)}
        </Text>
      )}
      {sensitive.length > 0 && (
        <InfoBar intent="warning" title="見せる相手が限られる資料かもしれません">
          {sensitive.join("・")}。整理先のフォルダを見られる人が、元のフォルダと同じか確かめてください。
        </InfoBar>
      )}
      {d.noise && (
        <InfoBar intent="info">
          {d.noise === "system" ? "プログラムや設定のファイル（隔離の候補）" : "一時ファイル・自動で作られたファイル"}のため、まとまりと整理には入れず、元の場所に残します。
        </InfoBar>
      )}
      {unanalyzed && (
        <InfoBar intent="warning" title="中身を読めませんでした">
          理由：{unanalyzedLabel(unanalyzed)}
          {x?.reason ? `（${x.reason}）` : ""}。名前・日付・種類だけで扱います。中身は「実物を開く」で確かめられます。
        </InfoBar>
      )}
      {warnings.length > 0 && (
        <div className={s.row}>
          {warnings.map((w) => (
            <Badge key={w} appearance="outline" color="warning">
              {WARNING_LABEL[w] ?? "読み取りに疑い"}
            </Badge>
          ))}
        </div>
      )}
      <OpenButtons fileId={d.id} />
      <div className={s.col} style={{ gap: 4 }}>
        <Text weight="semibold" size={300}>
          本文の冒頭
        </Text>
        {text ? (
          <>
            <pre className={s.excerpt} tabIndex={0} aria-label="本文の冒頭">
              {full ? text : text.slice(0, limit)}
              {!full && text.length > limit ? "…" : ""}
            </pre>
            <Text size={200} className={s.muted}>
              読み取った文字 {x?.char_count?.toLocaleString("ja-JP")} 字
              {x?.truncated ? "（長いため途中まで）" : ""}。書式や図は含みません。
            </Text>
            {text.length > limit && (
              <Button size="small" appearance="subtle" onClick={() => setFull(!full)} style={{ alignSelf: "flex-start" }}>
                {full ? "冒頭だけにする" : "読み取った本文をすべて表示"}
              </Button>
            )}
          </>
        ) : (
          <Text size={200} className={s.muted}>
            本文はありません（{unanalyzed ? unanalyzedLabel(unanalyzed) : x?.status === "ok" ? "文字がありません" : "読み取っていません"}
            ）。「実物を開く」で中身を確かめられます。
          </Text>
        )}
      </div>
      {showGroups && (
        <div className={s.col} style={{ gap: 4 }}>
          <Text weight="semibold" size={300}>
            入っているまとまり
          </Text>
          {groups.length === 0 ? (
            <Text size={200} className={s.muted}>
              どのまとまりにも入っていません（ほかと似ていないファイルです。整理案では置き場所が提案されます）。
            </Text>
          ) : (
            groups.map((g) => {
              const ev = g.evidence && !Array.isArray(g.evidence) ? g.evidence : undefined;
              return (
                <div key={g.group_id} style={{ borderLeft: `3px solid ${tokens.colorNeutralStroke1}`, paddingLeft: 8 }}>
                  <div className={s.row}>
                    <Text size={200} weight="semibold">
                      {KIND_LABEL[g.kind] ?? g.kind}：{g.name}
                      {g.status === "candidate" ? "（候補。まだ確かめていません）" : ""}
                    </Text>
                    {ev?.strength && <StrengthBadge strength={ev.strength} label={ev.strength_label} />}
                  </div>
                  <Text size={200}>{plain(evidenceText(g.evidence))}</Text>
                </div>
              );
            })
          )}
        </div>
      )}
    </div>
  );
}
