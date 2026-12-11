import {
  Button,
  FluentProvider,
  Spinner,
  Tab,
  TabList,
  Text,
  Toaster,
  makeStyles,
  tokens,
  webDarkTheme,
  type Theme,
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
  ScanRegular,
  PlayRegular,
  TreeDeciduousRegular,
  WarningRegular,
} from "@fluentui/react-icons";
import { useEffect, useRef, useState } from "react";
import { call, ready, userMessage } from "./api/client";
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

const theme: Theme = {
  ...webDarkTheme,
  colorNeutralBackground1: "#171b20",
  colorNeutralBackground2: "#101317",
  colorNeutralBackground3: "#222830",
  colorNeutralForeground1: "#eef3f6",
  colorNeutralForeground2: "#b6c0cb",
  colorNeutralForeground3: "#9ca9b7",
  colorNeutralStroke1: "#455360",
  colorNeutralStroke2: "#303942",
  colorNeutralStroke3: "#283038",
  colorBrandBackground: "#76dfc5",
  colorBrandBackgroundHover: "#92ead6",
  colorBrandBackgroundPressed: "#5ec6ae",
  colorBrandBackground2: "#203b35",
  colorBrandForeground1: "#76dfc5",
  colorBrandForeground2: "#a1ecd9",
  colorNeutralForegroundOnBrand: "#112720",
  colorCompoundBrandStroke: "#76dfc5",
  colorStrokeFocus2: "#8befd6",
  fontFamilyBase: "'Segoe UI', 'Yu Gothic UI', 'Meiryo UI', 'Hiragino Sans', 'Noto Sans JP', sans-serif",
};

export const TOASTER_ID = "digger-toaster";

const useStyles = makeStyles({
  app: {
    height: "100vh",
    display: "grid",
    gridTemplateRows: "auto auto minmax(0, 1fr)",
    gridTemplateColumns: "var(--nav-width) minmax(0, 1fr) var(--help-width, 0px)",
    gridTemplateAreas: `"head head head" "job job job" "nav main help"`,
    backgroundColor: tokens.colorNeutralBackground2,
    position: "relative",
  },
  head: {
    gridArea: "head",
    display: "grid",
    gridTemplateColumns: "auto minmax(0, 1fr) auto",
    alignItems: "center",
    gap: "16px",
    minHeight: "60px",
    padding: "7px 20px",
    backgroundColor: tokens.colorNeutralBackground1,
    borderBottom: `1px solid ${tokens.colorNeutralStroke2}`,
  },
  brand: { display: "flex", alignItems: "center", gap: "9px", fontWeight: tokens.fontWeightBold, fontSize: tokens.fontSizeBase400 },
  target: { minWidth: 0, display: "flex", flexDirection: "column" },
  targetLine: { display: "flex", minWidth: 0, whiteSpace: "nowrap" },
  targetHead: { overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", minWidth: "24px", direction: "rtl", textAlign: "left" },
  band: { display: "flex", alignItems: "center", gap: "8px" },
  job: { gridArea: "job" },
  nav: {
    gridArea: "nav",
    backgroundColor: tokens.colorNeutralBackground1,
    borderRight: `1px solid ${tokens.colorNeutralStroke2}`,
    padding: "16px 10px",
    display: "flex",
    flexDirection: "column",
    gap: "12px",
    overflow: "auto",
  },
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
  { key: "plans", label: "整理案", icon: <TreeDeciduousRegular /> },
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
  const head = sep >= 0 ? path.slice(0, sep + 1) : "";
  const tail = sep >= 0 ? path.slice(sep + 1) : path;
  return (
    <span className={s.targetLine} title={path}>
      {prefix && <span style={{ flexShrink: 0 }}>{prefix}</span>}
      <span className={s.targetHead}>
        <bdi dir="ltr">{head}</bdi>
      </span>
      <span style={{ flexShrink: 0, fontWeight: 600 }}>{tail}</span>
    </span>
  );
}

function Header({ helpOpen, toggleHelp, helpButton }: { helpOpen: boolean; toggleHelp: () => void; helpButton: React.Ref<HTMLButtonElement> }) {
  const s = useStyles();
  const session = useApp((x) => x.session);
  const inv = useApp((x) => x.inventory);
  const job = useApp((x) => x.job);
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
  return (
    <header className={s.head}>
      <span className={s.brand}><span className="digger-mark"><ScanRegular aria-hidden /></span>Digger</span>
      <div className={s.target}>
        {session?.open ? (
          <div className="digger-target">
            <FolderRegular aria-hidden />
            <TailPath path={session.root ?? ""} />
            {session.root_exists === false && <Text size={200}>フォルダ未接続</Text>}
            {closeErr && <Text size={200} role="alert">{closeErr}</Text>}
          </div>
        ) : null}
      </div>
      <div className={s.band}>
        {t && (
          <>
            <Text size={200}>
              ファイル <b>{n(t.file_count)}</b> 件（全 {n(t.file_count)} 件）
            </Text>
            {t.unanalyzed_count > 0 ? (
              <Button
                appearance="outline"
                icon={<WarningRegular />}
                onClick={() => setUnverified(true)}
                aria-label={`中身を読めなかったファイル ${t.unanalyzed_count} 件。内訳を開く`}
              >
                中身を読めなかったファイル <b style={{ marginLeft: 4 }}>{n(t.unanalyzed_count)}</b> 件
              </Button>
            ) : (
              <Button appearance="subtle" onClick={() => setUnverified(true)} aria-label="読み取りの内訳を開く">
                読み取りの内訳
              </Button>
            )}
          </>
        )}
        {session?.open && (
          <Button appearance="subtle" icon={<DismissRegular />} disabled={closing || Boolean(job)} onClick={() => void doClose()} title="ファイルには何もしません。記録は残り、ホームから開き直せます。">
            この調査を閉じる
          </Button>
        )}
        <Button ref={helpButton} appearance={helpOpen ? "secondary" : "subtle"} icon={<QuestionCircleRegular />}
          onClick={toggleHelp} aria-expanded={helpOpen} aria-controls={helpOpen ? "digger-help" : undefined}>
          ヘルプ
        </Button>
      </div>
    </header>
  );
}

function Nav() {
  const s = useStyles();
  const stage = useApp((x) => x.stage);
  const setStage = useApp((x) => x.setStage);
  const gate = useStageGate();
  return (
    <nav className={s.nav} aria-label="段階">
      <TabList vertical selectedValue={stage} onTabSelect={(_, d) => setStage(d.value as Stage)} size="large">
        {STAGES.map((st) => (
          <Tab key={st.key} value={st.key} icon={st.icon} className="digger-nav-tab" aria-label={st.label} disabled={Boolean(gate[st.key])} title={gate[st.key] ?? undefined}>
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
    "調査・分析・整理案の作成中は元のファイルは変わりません。履歴から調査を開き直すと、前回の整理案や修正を引き継げます。",
  ] },
  survey: { title: "調査結果の見方", paragraphs: [
    "グラフの項目を選ぶと、対応するファイルに絞り込めます。横棒は全ファイルに占める件数の割合です。",
    "本文を読み取れなかった資料も、名前や更新日を手がかりに整理できます。フォルダの内容が変わったら「もう一度読み取る」を使います。",
  ] },
  groups: { title: "まとまりの確認", paragraphs: [
    "種類を選び、一覧から開くと構成ファイルを見られます。「判定理由」を開くと、同じまとまりにした手がかりを確認できます。",
    "定期の記録は、月報・日報・週次の記録のように、回ごとに 1 件ずつ増える記録です。",
    "確かさは根拠の強さを 1〜4 で表した目安です。4 が最も強く、正解する確率を表した数字ではありません。",
  ] },
  plans: { title: "整理案の確認", paragraphs: [
    "フォルダ構成は仮想のプレビューです。左のツリーでフォルダを選び、右の一覧で配置を確認できます。",
    "ツリーは上下キーで移動し、左右キーで展開・折りたたみ、Enter で選択できます。承認や修正は「1 段ずつ確かめる」から行います。",
  ] },
  execute: { title: "実行と取り消し", paragraphs: [
    "事前確認で対象と整理先を確かめます。複製は原本を残し、移動は整理先へ移します。",
    "整理と隔離の結果は履歴から取り消せます。ごみ箱送りと完全削除は Digger から取り消せません。",
  ] },
  output: { title: "書き出し形式", paragraphs: [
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
  const job = useApp((x) => x.job);
  const refresh = useApp((x) => x.refresh);
  const resumeJob = useApp((x) => x.resumeJob);
  const refreshError = useApp((x) => x.refreshError);
  const loadingResults = job?.state === "done" && (job.kind === "scan" || job.kind === "analyze");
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
    void start();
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
        <div className={`${s.app} digger-shell${helpOpen ? " digger-shell-help" : ""}`}>
          <Header helpOpen={helpOpen} toggleHelp={() => helpOpen ? closeHelp() : setHelpOpen(true)} helpButton={helpButton} />
          <div className={s.job}>{job && !loadingResults && <JobBar key={job.id} />}</div>
          <Nav />
          <main className={s.main} aria-label="画面">
            {loadingResults ? (
              <div className="digger-results-loading" role="status" aria-label="調査結果を読み込み中">
                <span className="digger-mark"><ScanRegular aria-hidden /></span>
              </div>
            ) : refreshError ? (
              <div style={{ padding: 20 }}>
                <ErrorBar title="結果を読み込めませんでした" text={refreshError} />
                <Button onClick={() => void start()}>表示を更新する</Button>
              </div>
            ) : null}
            <div style={{ display: loadingResults || refreshError ? "none" : "contents" }}><Screen /></div>
          </main>
          {helpOpen && <HelpPanel close={closeHelp} panel={panel} />}
          <UnverifiedDialog />
        </div>
      )}
    </FluentProvider>
  );
}
