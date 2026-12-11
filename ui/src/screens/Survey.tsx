import { Button, Table, TableBody, TableCell, TableRow, Text } from "@fluentui/react-components";
import { ArrowSyncRegular, PlayRegular, ShieldRegular } from "@fluentui/react-icons";
import { useState } from "react";
import { userMessage } from "../api/client";
import type { JobState } from "../api/types";
import { ErrorBar, InfoBar, revealSoon, useCommon } from "../components/common";
import { FileBrowser, type FileFilter } from "../components/FileBrowser";
import { bytes, n, of, pct, secs, unanalyzedLabel } from "../lib/format";
import { jobErrorText, useApp } from "../store";

/** 走査（と続けて分析）を動かす。結果の文を返す。 */
export async function scanAndAnalyze(params: Record<string, unknown>): Promise<string | null> {
  const { runJob } = useApp.getState();
  const j: JobState = await runJob("scan", params);
  if (j.state === "cancelled") return "読み取りを止めました。「続きから読み取る」で、止めたところから再開できます。";
  if (j.state !== "done") return jobErrorText(j) || "読み取りが終わりませんでした。";
  return analyzeOnly();
}

export async function analyzeOnly(): Promise<string | null> {
  const { runJob } = useApp.getState();
  // 止めた・失敗した分析は何も保存しない（途中までの結果は残らない）。前に分析していればその結果のまま
  const before = useApp.getState().session?.extensions?.analyze?.analyzed;
  const kept = before ? "まとまりは前の分析の結果のままです（途中までの結果は残していません）。" : "まとまりはまだできていません（途中までの結果は残していません）。";
  const a = await runJob("analyze", {});
  if (a.state === "cancelled") return `まとまりの分析を止めました。${kept}`;
  if (a.state !== "done") {
    const why = jobErrorText(a) || "まとまりの分析が終わりませんでした。";
    return `${why}${/[。）]$/.test(why) ? "" : "。"}${kept}`;
  }
  return null;
}

function Breakdown<T>(props: {
  title: string;
  rows: T[];
  label: (r: T) => string;
  count: (r: T) => number;
  size: (r: T) => number;
  total: number;
  onPick: (r: T) => void;
  max?: number;
}) {
  const s = useCommon();
  const [all, setAll] = useState(false);
  const max = props.max ?? 10;
  const rows = all ? props.rows : props.rows.slice(0, max);
  return (
    <section className={s.card}>
      <h2 className={s.h3}>{props.title}</h2>
      <div role="table" aria-label={props.title}>
        <div role="row" className="digger-chart-row digger-chart-header">
          <span role="columnheader">区分</span>
          <span role="columnheader" style={{ textAlign: "end" }}>件数</span>
          <span role="columnheader" style={{ textAlign: "end" }}>容量</span>
        </div>
        {rows.map((r) => {
          const share = pct(props.count(r), props.total);
          return (
            <div role="row" key={props.label(r)} className="digger-chart-row digger-chart-item">
              <span role="cell" style={{ minWidth: 0 }}>
                <Button appearance="transparent" size="small" onClick={() => props.onPick(r)} title={props.label(r)}>
                  <span>{props.label(r)}</span>
                </Button>
              </span>
              <span role="cell" style={{ textAlign: "end" }}>{n(props.count(r))}</span>
              <span role="cell" style={{ textAlign: "end" }}>{bytes(props.size(r))}</span>
              <span className="digger-chart-bar" aria-hidden="true" title={share}>
                <i style={{ width: props.total ? `${props.count(r) / props.total * 100}%` : "0%" }} />
              </span>
            </div>
          );
        })}
      </div>
      {props.rows.length > max && (
        <Button size="small" appearance="subtle" onClick={() => setAll(!all)} style={{ alignSelf: "flex-start" }}>
          {all ? "上位を表示" : `すべて表示（${props.rows.length}）`}
        </Button>
      )}
    </section>
  );
}

export function SurveyScreen() {
  const s = useCommon();
  const session = useApp((x) => x.session);
  const inv = useApp((x) => x.inventory);
  const gs = useApp((x) => x.groupSummary);
  const job = useApp((x) => x.job);
  const setStage = useApp((x) => x.setStage);
  const setGroupsTab = useApp((x) => x.setGroupsTab);
  const setUnverified = useApp((x) => x.setUnverifiedOpen);
  const surveyNotice = useApp((x) => x.surveyNotice);
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [filter, setFilter] = useState<FileFilter | null>(null);

  if (!session?.open) return null;
  const analyze = session.extensions?.analyze;
  const scanned = Boolean(session.scan_completed);

  const go = async (fn: () => Promise<string | null>) => {
    useApp.setState({ surveyNotice: null });
    setMsg(null);
    setErr(null);
    try {
      const r = await fn();
      if (r) setMsg(r);
    } catch (e) {
      setErr(userMessage(e));
    }
  };
  const showFiles = (f: FileFilter) => {
    setFilter(f);
    revealSoon("survey-files");
  };

  const risks = session.root_risks ?? [];
  const t = inv?.totals;
  // 押してから使えるまでの時間：読み取りの始めから、分析が終わったところまで（分析が後なら）を合わせる（N21）
  const endAt = (() => {
    const a = analyze?.finished_at ? new Date(analyze.finished_at).getTime() : 0;
    const b = session.scan_finished_at ? new Date(session.scan_finished_at).getTime() : 0;
    // 分析を後からやり直したとき（読み取りの 10 分より後）は、読み取りの時間だけにする
    return (a && b && a - b < 600000 ? Math.max(a, b) : b) || null;
  })();
  const took = session.scan_started_at && endAt ? Math.max(0, (endAt - new Date(session.scan_started_at).getTime()) / 1000) : null;
  const unclassified = gs?.unclassified_count ?? null;

  return (
    <div className={s.page}>
      <div className={s.row} style={{ justifyContent: "space-between" }}>
        <div className={s.col}>
          <h1 className={s.h2}>調査</h1>
          {took !== null && <Text size={200} className={s.muted}>所要時間 {secs(took)}</Text>}
        </div>
        {analyze?.analyzed && (
          <div className={s.row}>
            <Button onClick={() => setStage("groups")}>まとまりを表示</Button>
            <Button appearance="primary" onClick={() => setStage("plans")}>整理案を作成</Button>
          </div>
        )}
      </div>
      {session.root_exists === false && (
        <InfoBar intent="error" title="調べているフォルダが見つかりません">
          {session.root} が見つかりません。ドライブやネットワークの接続を確かめてください。結果を見ることはできますが、読み取りと実行はできません。
        </InfoBar>
      )}
      {risks.length > 0 && (
        <InfoBar intent="warning" title="このフォルダでは整理の実行はできません">
          {risks.map((r) => r.message).join("。")}。調べることはできますが、実行（3 の段階）はできません。もっと下のフォルダを選んでください。
        </InfoBar>
      )}
      {session.migration?.backup && (
        <InfoBar intent="info">
          古い版の調査の記録を新しい形に直しました。直す前の記録は {session.migration.backup} に残しています。
        </InfoBar>
      )}
      <ErrorBar text={err} title="止まりました" />
      {(msg || surveyNotice) && <InfoBar intent="warning">{msg || surveyNotice}</InfoBar>}

      {!scanned && (
        <div className={s.card}>
          <h2 className={s.h3}>{session.scan_interrupted ? "読み取りが途中で止まっています" : "フォルダを読み取る"}</h2>
          <div className={s.row}>
            {session.scan_interrupted ? (
              <>
                <Button appearance="primary" icon={<PlayRegular />} disabled={Boolean(job)} onClick={() => void go(() => scanAndAnalyze({}))}>
                  続きから読み取る（おすすめ）
                </Button>
                <Button size="small" appearance="subtle" icon={<ArrowSyncRegular />} disabled={Boolean(job)} onClick={() => void go(() => scanAndAnalyze({ restart: true }))}>
                  最初から読み取り直す（フォルダの中身を大きく変えたとき）
                </Button>
              </>
            ) : (
              <Button appearance="primary" icon={<PlayRegular />} disabled={Boolean(job) || session.root_exists === false} onClick={() => void go(() => scanAndAnalyze({}))}>
                読み取りを始める
              </Button>
            )}
          </div>
          {job && <Text className={s.muted}>上の帯に進み具合を出しています。</Text>}
        </div>
      )}

      {scanned && inv && t && (
        <>
          {(!analyze?.analyzed || analyze.stale_reason) && !job && (
            <InfoBar intent="warning" title={analyze?.analyzed ? "まとまりの分析が古くなっています" : "まとまりの分析がまだです"}>
              {analyze?.stale_reason === "rescanned"
                ? "前回の分析の後に、もう一度読み取りました。"
                : analyze?.stale_reason === "rules_changed"
                  ? "見つけ方の設定が変わりました。"
                  : ""}
              分析は読み取った記録だけを使い、ファイルは読み直しません。{" "}
              <Button size="small" appearance="primary" onClick={() => void go(analyzeOnly)}>
                まとまりを分析する
              </Button>
            </InfoBar>
          )}
          <section className="digger-metrics" aria-label="調査の概要">
            {[
              ["ファイル", n(t.file_count), "件"],
              ["総容量", bytes(t.total_bytes), ""],
              ["フォルダ", n(t.folder_count), `空フォルダ ${n(t.empty_folder_count)} 個`],
              ["重複", n(t.duplicate_file_count), `${n(t.duplicate_group_count)} 組`],
              ["本文未取得", n(t.unanalyzed_count), "件"],
            ].map(([label, value, sub]) => (
              <div className="digger-metric" key={label}>
                <Text className={s.muted} size={200}>{label}</Text>
                <strong>{value}</strong>
                {sub && <Text className={s.muted} size={200}>{sub}</Text>}
              </div>
            ))}
          </section>
            <div className={s.row}>
              <Button size="small" onClick={() => setUnverified(true)}>
                読み取りの内訳
              </Button>
              {analyze?.analyzed && unclassified !== null && unclassified > 0 && (
                <Button
                  size="small"
                  appearance="subtle"
                  onClick={() => {
                    setGroupsTab("unclassified");
                    setStage("groups");
                  }}
                >
                  未分類のファイル
                </Button>
              )}
              {t.missing_count > 0 && <Text size={200}>前回あって今回見つからなかったファイル：{n(t.missing_count)} 件</Text>}
              {t.noise_count > 0 && (
                <Text size={200} className={s.muted}>
                  整理しないファイル（一時ファイルなど）：{n(t.noise_count)} 件
                </Text>
              )}
            </div>

          <div className="digger-dashboard">
            <Breakdown
              title="拡張子"
              rows={inv.by_ext}
              label={(r) => r.ext && r.ext !== "（なし）" ? r.ext : "なし"}
              count={(r) => r.count}
              size={(r) => r.bytes}
              total={t.file_count}
              onPick={(r) => showFiles({ ext: r.ext === "（なし）" ? "" : r.ext, label: r.ext && r.ext !== "（なし）" ? r.ext : "拡張子なし" })}
            />
            <Breakdown
              title="フォルダ別"
              rows={inv.by_top}
              label={(r) => r.name}
              count={(r) => r.count}
              size={(r) => r.bytes}
              total={t.file_count}
              onPick={(r) => showFiles({ top: r.name, label: `フォルダ ${r.name}` })}
            />
            <Breakdown
              title="更新年別"
              rows={inv.by_year}
              label={(r) => (r.year === "不明" ? "不明" : `${r.year} 年`)}
              count={(r) => r.count}
              size={(r) => r.bytes}
              total={t.file_count}
              onPick={(r) => showFiles({ year: r.year, label: `更新した年 ${r.year}` })}
            />
          </div>

          <div className={s.grid2}>
            <div className={s.card}>
              <h3 className={s.h3}>中身を読めなかった理由（{of(t.unanalyzed_count, t.file_count)}）</h3>
              {Object.keys(inv.unanalyzed.by_reason).length === 0 ? (
                <Text className={s.muted}>中身を読めなかったファイルはありません。</Text>
              ) : (
                <Table size="extra-small" aria-label="中身を読めなかった理由">
                  <TableBody>
                    {Object.entries(inv.unanalyzed.by_reason)
                      .sort((a, b) => b[1] - a[1])
                      .map(([k, v]) => (
                        <TableRow key={k}>
                          <TableCell>{unanalyzedLabel(k)}</TableCell>
                          <TableCell style={{ width: 80, textAlign: "end" }}>{n(v)} 件</TableCell>
                        </TableRow>
                      ))}
                  </TableBody>
                </Table>
              )}
              <Button size="small" onClick={() => showFiles({ unanalyzed: true, label: "中身を読めなかったもの" })} style={{ alignSelf: "flex-start" }}>
                読めなかったファイルを一覧で見る
              </Button>
            </div>
            <div className={s.card}>
              <h3 className={s.h3}>整理しないファイル（プログラム・一時ファイル）</h3>
              <Text>
                プログラムや設定のファイル（.bat .exe .dll など）：<b>{n(inv.noise.system.count)} 件</b>（{bytes(inv.noise.system.bytes)}）
                {inv.noise.system.by_ext.length > 0 && `：${inv.noise.system.by_ext.map((e) => `${e.ext} ${e.count} 件`).join("、")}`}
              </Text>
              <Text>
                一時ファイル・自動で作られたファイル：<b>{n(inv.noise.temp.count)} 件</b>（{bytes(inv.noise.temp.bytes)}）
              </Text>
              <div className={s.row}>
                <Button size="small" onClick={() => showFiles({ noise: "system", label: "プログラム・設定のファイル" })}>
                  プログラムのファイルを一覧で見る
                </Button>
                <Button size="small" onClick={() => showFiles({ noise: "temp", label: "一時ファイル" })}>
                  一時ファイルを一覧で見る
                </Button>
                <Button size="small" icon={<ShieldRegular />} onClick={() => setStage("execute")} disabled={inv.noise.system.count === 0}>
                  隔離の画面へ
                </Button>
              </div>
            </div>
          </div>

          <div className={s.card} id="survey-files">
            <div className={s.row} style={{ justifyContent: "space-between" }}>
              <h3 className={s.h3}>ファイルを見る</h3>
              {!filter && (
                <Button size="small" onClick={() => showFiles({})}>
                  全 {n(t.file_count)} 件を一覧で見る
                </Button>
              )}
            </div>
            {filter ? (
              <FileBrowser filter={filter} onClearFilter={() => setFilter({})} />
            ) : (
              <Text className={s.muted}>上の区分を押すか「一覧で見る」を押すと、ファイルの一覧と本文の冒頭を出します。</Text>
            )}
          </div>

          <div className={s.card}>
            <h3 className={s.h3}>もう一度読み取る</h3>
            <Button icon={<ArrowSyncRegular />} disabled={Boolean(job) || session.root_exists === false} onClick={() => void go(() => scanAndAnalyze({}))} style={{ alignSelf: "flex-start" }}>
              もう一度読み取る
            </Button>
          </div>
        </>
      )}
    </div>
  );
}
