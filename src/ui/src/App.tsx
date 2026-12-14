import {
  Button,
  FluentProvider,
  Spinner,
  Tab,
  TabList,
  Text,
  Toaster,
  makeStyles,
} from "@fluentui/react-components";
import {
  ArrowSyncRegular,
  BoxMultipleRegular,
  DismissRegular,
  DocumentArrowRightRegular,
  FolderSearchRegular,
  HomeRegular,
  QuestionCircleRegular,
  FolderRegular,
  PlayRegular,
  FolderListRegular,
  WarningRegular,
} from "@fluentui/react-icons";
import { useEffect, useRef, useState } from "react";
import { call, ready, userMessage, views } from "./api/client";
import { DiggerMark } from "./components/FileIcons";
import { DisplaySettings, useDisplay } from "./components/DisplaySettings";
import { ErrorBar } from "./components/common";
import { JobBar } from "./components/JobBar";
import { UnverifiedDialog } from "./components/UnverifiedDialog";
import { n } from "./lib/format";
import { ExecuteScreen } from "./screens/Execute";
import { GroupsScreen } from "./screens/Groups";
import { HomeScreen } from "./screens/Home";
import { OutputScreen } from "./screens/Output";
import { PlansScreen } from "./screens/Plans";
import { SurveyScreen } from "./screens/Survey";
import { useApp, type Stage } from "./store";

export const TOASTER_ID = "digger-toaster";

const useStyles = makeStyles({
  targetLine: { display: "flex", minWidth: 0, whiteSpace: "nowrap" },
  targetHead: { overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", minWidth: "0", direction: "rtl", textAlign: "left" },
  job: { gridArea: "job" },
  main: { gridArea: "main", overflow: "auto", minWidth: 0, minHeight: 0 },
});

interface StageDef {
  key: Stage;
  label: string;
  icon: JSX.Element;
}

const STAGES: StageDef[] = [
  { key: "home", label: "ホーム", icon: <HomeRegular /> },
  { key: "survey", label: "調査", icon: <FolderSearchRegular /> },
  { key: "groups", label: "まとまり", icon: <BoxMultipleRegular /> },
  { key: "plans", label: "整理案", icon: <FolderListRegular /> },
  { key: "execute", label: "実行", icon: <PlayRegular /> },
  { key: "output", label: "出力", icon: <DocumentArrowRightRegular /> },
];

function useStageGate(): Record<Stage, string | null> {
  const session = useApp((x) => x.session);
  const open = Boolean(session?.open);
  const scanned = Boolean(session?.scan_completed);
  const analyzed = Boolean(session?.extensions?.analyze?.analyzed);
  return {
    home: null,
    survey: open ? null : "ホームで調べるフォルダを選ぶと進めます",
    groups: !open ? "ホームで調べるフォルダを選ぶと進めます" : !analyzed ? "読み取りが終わると進めます" : null,
    plans: !open ? "ホームで調べるフォルダを選ぶと進めます" : !analyzed ? "読み取りが終わると進めます" : null,
    execute: !open ? "ホームで調べるフォルダを選ぶと進めます" : !scanned ? "読み取りが終わると進めます" : null,
    output: open ? null : "ホームで調べるフォルダを選ぶと進めます",
  };
}

/** 長い場所は先頭を切り、フォルダ名を必ず残す（D4）。 */
export function TailPath({ path, prefix }: { path: string; prefix?: string }) {
  const s = useStyles();
  const sep = Math.max(path.lastIndexOf("/"), path.lastIndexOf("\\"));
  const parent = path.slice(0, sep > 0 ? sep : 0);
  const previous = Math.max(parent.lastIndexOf("/"), parent.lastIndexOf("\\"));
  const head = previous > 0 ? "…" + path.slice(previous, sep + 1) : path.slice(0, sep + 1);
  const tail = sep >= 0 ? path.slice(sep + 1) : path;
  return (
    <span className={s.targetLine} title={path}>
      {prefix && <span style={{ flexShrink: 0 }}>{prefix}</span>}
      <span className={s.targetHead}>
        <bdi dir="ltr">{head}</bdi>
      </span>
      <span style={{ maxWidth: "100%", overflow: "hidden", textOverflow: "ellipsis", flexShrink: 0, fontWeight: 600 }}>{tail}</span>
    </span>
  );
}

function Header({ helpOpen, toggleHelp, helpButton, display }: {
  helpOpen: boolean; toggleHelp: () => void; helpButton: React.Ref<HTMLButtonElement>;
  display: ReturnType<typeof useDisplay>;
}) {
  const open = useApp(x => x.session?.open);
  const Brand = useApp(x => x.stage) === "home" ? "h1" : "div";
  return (
    <header className="dg-top">
      <Brand className="dg-brand" title={document.title}>
        <DiggerMark />
        <span className="dg-name">Digger<span className="dg-caption"><span> | </span>フォルダ探索アプリ</span></span>
      </Brand>
      {open && <Nav />}
      <div className="dg-top-actions">
        <DisplaySettings {...display} />
        <Button ref={helpButton} appearance={helpOpen ? "secondary" : "subtle"} icon={<QuestionCircleRegular />}
          title="ヘルプ" aria-label="ヘルプ" onClick={toggleHelp} aria-expanded={helpOpen} aria-controls={helpOpen ? "digger-help" : undefined}>
          <span className="dg-display-label">ヘルプ</span>
        </Button>
      </div>
    </header>
  );
}

function SessionBar() {
  const session = useApp((x) => x.session);
  const inv = useApp((x) => x.inventory);
  const busy = useApp((x) => Boolean(x.job));
  const closeSession = useApp((x) => x.closeSession);
  const setUnverified = useApp((x) => x.setUnverifiedOpen);
  const [closing, setClosing] = useState(false);
  const [closeErr, setCloseErr] = useState<string | null>(null);
  const t = inv?.totals;
  const doClose = async () => {
    setClosing(true);
    setCloseErr(null);
    try {
      await call("session_close");
      closeSession();
    } catch (e) {
      setCloseErr(userMessage(e));
    } finally {
      setClosing(false);
    }
  };
  if (!session?.open) return null;
  return (
    <footer className="dg-session" aria-label="現在の調査">
      <div className="digger-target">
        <FolderRegular aria-hidden />
        <TailPath path={session.root ?? ""} />
      </div>
      {session.root_exists === false && <Text size={200} className="dg-attention">フォルダ未接続</Text>}
      {closeErr && <Text size={200} role="alert">{closeErr}</Text>}
      {t && (
        <>
          <Text size={200}>全 {n(t.file_count)} 件</Text>
          {session.duplicates_only ? <Text size={200}>重複の照合のみ</Text> : t.unanalyzed_count > 0 ? (
            <Button size="small" appearance="subtle" className="dg-read-warning" icon={<WarningRegular />}
              onClick={() => setUnverified(true)} aria-label={`中身を読めなかったファイル ${t.unanalyzed_count} 件。内訳を開く`}>
              本文未取得 {n(t.unanalyzed_count)} 件
            </Button>
          ) : (
            <Button size="small" appearance="subtle" onClick={() => setUnverified(true)} aria-label="読み取りの内訳を開く">
              読み取りの内訳
            </Button>
          )}
        </>
      )}
      <Button size="small" className="dg-close-session" appearance="subtle" icon={<DismissRegular />} disabled={closing || busy}
        onClick={() => void doClose()} title="記録は残り、ホームから開き直せます。">
        この調査を閉じる
      </Button>
    </footer>
  );
}

function Nav() {
  const stage = useApp((x) => x.stage);
  const setStage = useApp((x) => x.setStage);
  const gate = useStageGate();
  return (
    <nav aria-label="段階">
      <TabList selectedValue={stage} onTabSelect={(_, d) => setStage(d.value as Stage)}
        onKeyDown={e => {
          // 既存の上下キーでの工程移動も引き続き利用できる。
          if (e.key !== "ArrowUp" && e.key !== "ArrowDown") return;
          const tabs = [...e.currentTarget.querySelectorAll<HTMLElement>('[role=tab]:not(:disabled):not([aria-disabled=true])')];
          const index = tabs.indexOf(document.activeElement as HTMLElement);
          if (index < 0) return;
          e.preventDefault();
          tabs[(index + (e.key === "ArrowDown" ? 1 : -1) + tabs.length) % tabs.length]?.focus();
        }}>
        {STAGES.map((st) => (
          <Tab key={st.key} value={st.key} icon={st.icon} className="digger-nav-tab" aria-label={st.label} disabled={Boolean(gate[st.key])} title={gate[st.key] ?? (st.key === "output" ? "選択したフォルダ・一覧・対応表の書き出し" : st.label)}>
            <span className="digger-nav-label">{st.label}</span>
          </Tab>
        ))}
      </TabList>
    </nav>
  );
}

function Screen() {
  const stage = useApp((x) => x.stage);
  switch (stage) {
    case "home":
      return <HomeScreen />;
    case "survey":
      return <SurveyScreen />;
    case "groups":
      return <GroupsScreen />;
    case "plans":
      return <PlansScreen />;
    case "execute":
      return <ExecuteScreen />;
    case "output":
      return <OutputScreen />;
  }
}

const helpByStage: Record<Stage, { title: string; paragraphs: string[] }> = {
  home: { title: "調査の始め方", paragraphs: [
    "フォルダを選択するか、エクスプローラーのアドレス欄からパスを貼り付けて「開始」を押します。",
    "「重複だけ調べる」は、同じ内容のファイルを先に確認できます。整理案が必要なときは、あとから「本文を読み取って分析」を押します。",
    "調査・分析・整理案の作成中は元のファイルは変わりません。履歴から調査を開き直すと、前回の整理案や修正を引き継げます。",
  ] },
  survey: { title: "調査結果の見方", paragraphs: [
    "グラフの項目を選ぶと、対応するファイルに絞り込めます。横棒は全ファイルに占める件数の割合です。",
    "本文を読み取れなかった資料も、名前や更新日を手がかりに整理できます。フォルダの内容が変わったら「もう一度読み取る」を使います。",
  ] },
  groups: { title: "まとまりの確認", paragraphs: [
    "種類を選び、名前や元の場所で検索できます。行を選ぶと右側にまとめた理由とファイルが並びます。",
    "ファイルを開くと本文の冒頭が見えます。Esc で一覧に戻れます。",
    "「同じ中身」から重複を整理できます。残すファイルを保護して、ごみ箱へ送るものだけにチェックを付けてください。",
    "定期の記録は、月報・日報・週次の記録のように、回ごとに 1 件ずつ増える記録です。",
    "確かさは根拠の強さを 1〜4 で表した目安です。4 が最も強く、正解する確率を表した数字ではありません。",
  ] },
  plans: { title: "整理案の確認", paragraphs: [
    "「外部 AI に整理案を依頼する」で Microsoft Copilot に渡す資料と指示文を保存し、返答の JSON を検査できます。案があるときは「新しい案」から開きます。ファイル名や頻出語を共有してよいか確認してから、手動で送ってください。",
    "左のフォルダ名を押すと、右に現在の場所と整理先を表示します。検索欄に単語を空白で区切って入れると、すべてを含む資料に絞り込めます。",
    "左の検索欄の横で「要確認順」を選ぶと、確認が必要な資料の多いフォルダが上に並びます。オレンジ色の件数を押すと、その中で確認が必要な資料だけを表示します。",
    "「→」はフォルダ構成が変わる行、「＝」は今と同じ階層に置く行です。「場所変更」で変わる行だけを確認できます。Ctrl + F または ⌘ + F で検索欄へ移動できます。",
    "左のチェックはフォルダの出力用です。下の階層も含めて、ZIP 保存・コピー・移動ができます。「移動」は実際に元の場所からファイルを移します。",
    "右のチェックは整理案の配置変更用です。複数のファイルを一緒に既存・新規フォルダへ配置できます。ここでは原本は動きません。",
    "ツリーは上下キーで移動し、左右キーで展開・折りたたみ、Enter で選択できます。承認や修正は「1 段ずつ確かめる」から行います。",
  ] },
  execute: { title: "実行と取り消し", paragraphs: [
    "事前確認で対象と整理先を確かめます。複製は原本を残し、移動は整理先へ移します。",
    "整理と隔離の結果は履歴から取り消せます。ごみ箱送りと完全削除は Digger から取り消せません。",
  ] },
  output: { title: "書き出し形式", paragraphs: [
    "「整理案」の左で選んだフォルダはここでも出力できます。別の案を開いたり、案を修正したり、調査を閉じたりすると選択は解除されます。",
    "ファイル一覧と実行の対応表は CSV、調査結果全体は JSON で書き出せます。保存先を省略すると exports に保存します。",
    "本文の抜粋を含めると資料の内容が出力されます。調査記録にも本文の写しが含まれます。",
  ] },
};

function HelpPanel({ close, panel }: { close: () => void; panel: React.Ref<HTMLElement> }) {
  const { title, paragraphs } = helpByStage[useApp((x) => x.stage)];
  return (
    <aside className="digger-help" id="digger-help" aria-label="ヘルプ" tabIndex={-1} ref={panel}>
      <div className="digger-help-head">
        <Text weight="semibold">ヘルプ</Text>
        <Button appearance="subtle" icon={<DismissRegular />} aria-label="ヘルプを閉じる" onClick={close} />
      </div>
      <h2>{title}</h2>
      {paragraphs.map((p) => <p key={p}>{p}</p>)}
    </aside>
  );
}

export function App() {
  const s = useStyles();
  const display = useDisplay();
  const { theme } = display;
  const jobId = useApp((x) => x.job?.id);
  const unverifiedOpen = useApp(x => x.unverifiedOpen);
  const refresh = useApp((x) => x.refresh);
  const resumeJob = useApp((x) => x.resumeJob);
  const [helpOpen, setHelpOpen] = useState(false);
  const helpButton = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLElement>(null);
  const closeHelp = () => {
    setHelpOpen(false);
    helpButton.current?.focus();
  };
  useEffect(() => {
    if (!helpOpen) return;
    panel.current?.focus();
    const escape = (e: KeyboardEvent) => {
      if (e.key === "Escape" && panel.current?.contains(document.activeElement)) closeHelp();
    };
    document.addEventListener("keydown", escape);
    return () => document.removeEventListener("keydown", escape);
  }, [helpOpen]);
  const [boot, setBoot] = useState<"loading" | "ok" | string>("loading");

  const start = async () => {
    setBoot("loading");
    try {
      await ready();
      await refresh();
      const st = useApp.getState().session;
      if (st?.open) {
        useApp.getState().setStage(st.scan_completed ? "survey" : "survey");
      }
      setBoot("ok");
      const running = st?.running_job;
      if (running && running.state === "running") void resumeJob(running);
    } catch (e) {
      setBoot(userMessage(e));
    }
  };

  useEffect(() => {
    const reset = () => views.clear();
    window.addEventListener("focus", reset);
    void start();
    return () => window.removeEventListener("focus", reset);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return (
    <FluentProvider theme={theme} style={{ background: theme.colorNeutralBackground2 }}>
      <Toaster toasterId={TOASTER_ID} position="bottom-end" />
      {boot === "loading" ? (
        <div style={{ padding: 40 }}>
          <Spinner label="Digger を準備しています…" />
        </div>
      ) : boot !== "ok" ? (
        <div style={{ padding: 40, display: "flex", flexDirection: "column", gap: 12, maxWidth: 640 }}>
          <ErrorBar text={boot} title="起動できませんでした" />
          <Button icon={<ArrowSyncRegular />} onClick={() => void start()} style={{ alignSelf: "flex-start" }}>
            もう一度つなぐ
          </Button>
        </div>
      ) : (
        <div className={`digger-shell${helpOpen ? " digger-shell-help" : ""}`}>
          <Header display={display} helpOpen={helpOpen} toggleHelp={() => helpOpen ? closeHelp() : setHelpOpen(true)} helpButton={helpButton} />
          <div className={s.job}>{jobId && <JobBar key={jobId} />}</div>
          <main className={s.main} aria-label="画面">
            <Screen />
          </main>
          {helpOpen && <HelpPanel close={closeHelp} panel={panel} />}
          <SessionBar />
          {unverifiedOpen && <UnverifiedDialog />}
        </div>
      )}
    </FluentProvider>
  );
}
