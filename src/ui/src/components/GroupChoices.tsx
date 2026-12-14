import { Button } from "@fluentui/react-components";
import { CheckmarkRegular } from "@fluentui/react-icons";
import { call } from "../api/client";
import type { GroupDetail, GroupSummary } from "../api/types";
import { n } from "../lib/format";
import { useApp } from "../store";
import type { DuplicateTarget } from "../screens/DuplicateReview";
import { ErrorBar, useAction } from "./common";
import { OutputRatio } from "./OutputRatio";

type Mode = "keep" | "pending" | "latest" | "all";
type Outcome = { changed: number; skipped: number; layout_changed: boolean };
export type OpenDuplicates = (scope: "all" | DuplicateTarget) => void;

function useDecision(kind: string, token: string | undefined, groupId?: number) {
  const busy = useApp(s => Boolean(s.job));
  const stale = useApp(s => s.groupSummary?.analysis.stale_reason);
  const refresh = useApp(s => s.refresh);
  const act = useAction();
  const save = (mode: Mode) => act.run(async () => {
    const result = await call<Outcome>("group_output_set", {
      kind, token, mode, ...(groupId == null ? { all_groups: true } : { group_id: groupId }),
    });
    await refresh();
    return result;
  });
  return { save, busy: act.busy || busy || !!stale, error: act.error };
}

export function GroupChoice({ group: g, openDups }: { group: GroupDetail; openDups: OpenDuplicates }) {
  const d = g.output;
  const { save, busy, error } = useDecision(g.kind, d?.token, g.id);
  if (g.status === "candidate" || g.status === "dismissed") return null;
  if (g.kind === "template") {
    const same = g.status === "confirmed" || (g.evidence as { same_layout?: boolean } | null)?.same_layout;
    return <div className="dg-choice">
      <strong>{same ? "同じ様式は一つのフォルダへ" : "よく似た様式の書類です"}</strong>
      <small>{same ? "記入内容が違う書類はそれぞれ残します。手動の配置や個人用の資料、案件の区別などを優先することがあります。" :
        "欄の並びなどが異なるため、同じ様式なら「正しいと確かめた」を押してください。次の整理案で一緒にまとめます。"}</small>
    </div>;
  }
  if (!d) return null;
  const keep = d.mode === "keep";
  const latest = d.mode === "latest";
  return <section className="dg-choice" aria-label="この組の扱い">
    {g.kind === "dup" ? <>
      <strong>この組の重複を削除しますか？</strong>
      <div className="dg-command">
        <Button size="small" disabled={busy}
          onClick={() => void save(keep ? "pending" : "keep")}>{keep ? "「削除しない」を解除" : "削除しない"}</Button>
        <Button size="small" disabled={busy || keep} onClick={() => openDups({ group_id: g.id, sha256: g.gkey })}>
          削除するファイルを選ぶ
        </Button>
      </div>
      <small>{keep ? "削除しない設定です。一括整理の候補からも外しました。" :
        "1 件以上を保護し、選んだファイルだけを確認後にごみ箱へ送ります。"}</small>
    </> : <>
      <strong>この組はどの版を出力しますか？</strong>
      <div className="dg-command">
        <Button size="small" disabled={busy} aria-pressed={!latest} icon={!latest ? <CheckmarkRegular /> : undefined}
          onClick={() => void save("all")}>すべて残す</Button>
        <Button size="small" disabled={busy || !!d.reason} aria-pressed={latest} icon={latest ? <CheckmarkRegular /> : undefined}
          onClick={() => void save("latest")}>最新だけ残す</Button>
      </div>
      {d.reason ? <small>{d.reason}</small> : <>
        <span className="dg-latest-file">最新版　{d.latest_path}</span>
        <small>{latest ? `旧版 ${n(d.older_count)} 件は出力せず、元の場所に残します。` :
          "版・日付・更新日時の順で判定します。最新だけにしても旧版は削除しません。"}</small>
      </>}
    </>}
    <ErrorBar text={error} />
  </section>;
}

/** 絞り込み中は全組を対象とする操作を出さない。削除の実行は必ず確認画面から。 */
export function AllChoices({ kind, summary, openDups }: {
  kind: "series" | "dup"; summary: GroupSummary; openDups: OpenDuplicates;
}) {
  const set = summary.output?.[kind];
  const { save, busy, error } = useDecision(kind, set?.token);
  if (!set?.total) return null;
  return <>
    <div className="dg-command dg-choice-bulk" role="group" aria-label="全組の扱い">
      {kind === "series" ? <>
        <span>最新だけ <strong>{n(set.chosen)}</strong> 組　すべて残す <strong>{n(set.total - set.chosen)}</strong> 組</span>
        <div className="dg-spacer" />
        {set.eligible < set.total && <small>{n(set.total - set.eligible)} 組は判定を保留</small>}
        <Button size="small" disabled={busy || set.chosen === 0} onClick={() => void save("all")}>全組ですべて残す</Button>
        <Button size="small" disabled={busy || set.chosen === set.eligible}
          title="判定できる組だけ、旧版を出力から外します。原本は削除しません"
          onClick={() => void save("latest")}>判定できる {n(set.eligible)} 組で最新だけ残す</Button>
      </> : <>
        <span>削除しない <strong>{n(set.chosen)}</strong> 組　確認できる重複 <strong>{n(set.total - set.chosen)}</strong> 組</span>
        <div className="dg-spacer" />
        {set.chosen > 0 && <Button size="small" disabled={busy} onClick={() => void save("pending")}>全組の保護を解除</Button>}
        <Button size="small" disabled={busy || set.chosen === set.total} onClick={() => void save("keep")}>全組を削除しない</Button>
        <Button size="small" disabled={busy || set.chosen === set.total} onClick={() => openDups("all")}>重複を整理</Button>
      </>}
    </div>
    <ErrorBar text={error} />
  </>;
}

export function SurveyChoices({ summary }: { summary: GroupSummary }) {
  const setTab = useApp(s => s.setGroupsTab);
  const setStage = useApp(s => s.setStage);
  const open = (kind: string) => { setTab(kind); setStage("groups"); };
  const info = summary.output;
  if (!info || summary.output_estimate == null) return null;
  return <section className="dg-survey-choices" aria-label="まとまりと出力の確認">
    <div className="dg-choice-links">
      <strong>整理案を作る前に</strong>
      <div className="dg-command">
        {info.dup.total > 0 && <Button size="small" onClick={() => open("dup")}>重複の削除を選ぶ（{n(info.dup.total)} 組）</Button>}
        {info.series.total > 0 && <Button size="small" onClick={() => open("series")}>残す版を選ぶ（{n(info.series.total)} 組）</Button>}
        {summary.kinds.template?.groups > 0 && <Button size="small" onClick={() => open("template")}>
          同じ様式を確認（{n(summary.kinds.template.groups)} 組）</Button>}
      </div>
      <small>同じ中身のファイルは各組 1 件を出力し、残りも元の場所に残します。
        {info.series.chosen ? `最新だけ出力する組は ${n(info.series.chosen)} 組です。` : "版違いはすべて残します。"}
        整理案の設定や選んだ範囲で件数が変わります。</small>
    </div>
    <OutputRatio label="出力の見込み" total={summary.file_count} included={summary.output_estimate} />
  </section>;
}
