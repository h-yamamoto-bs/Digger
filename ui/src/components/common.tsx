import {
  Badge,
  Button,
  Dialog,
  DialogActions,
  DialogBody,
  DialogContent,
  DialogSurface,
  DialogTitle,
  MessageBar,
  MessageBarBody,
  MessageBarTitle,
  Spinner,
  Text,
  makeStyles,
  tokens,
} from "@fluentui/react-components";
import { ScanRegular } from "@fluentui/react-icons";
import type { ReactNode } from "react";
import { useState } from "react";
import { userMessage } from "../api/client";
import { STRENGTH_LABEL } from "../lib/format";

export const useCommon = makeStyles({
  card: {
    backgroundColor: tokens.colorNeutralBackground1,
    border: `1px solid ${tokens.colorNeutralStroke2}`,
    borderRadius: tokens.borderRadiusMedium,
    padding: "15px 16px",
    display: "flex",
    flexDirection: "column",
    gap: "8px",
    minWidth: 0,
  },
  row: { display: "flex", gap: "8px", alignItems: "center", flexWrap: "wrap" },
  col: { display: "flex", flexDirection: "column", gap: "8px", minWidth: 0 },
  muted: { color: tokens.colorNeutralForeground3 },
  path: {
    fontFamily: tokens.fontFamilyBase,
    overflow: "hidden",
    textOverflow: "ellipsis",
    whiteSpace: "nowrap",
    minWidth: 0,
  },
  mono: { fontFamily: tokens.fontFamilyBase, fontSize: tokens.fontSizeBase200, wordBreak: "break-all" },
  h2: { fontSize: "26px", fontWeight: tokens.fontWeightSemibold, margin: 0, lineHeight: "34px" },
  h3: { fontSize: tokens.fontSizeBase400, fontWeight: tokens.fontWeightSemibold, margin: 0, lineHeight: tokens.lineHeightBase400 },
  stat: { fontSize: tokens.fontSizeBase600, fontWeight: tokens.fontWeightSemibold, lineHeight: tokens.lineHeightBase600 },
  grid2: { display: "grid", gridTemplateColumns: "repeat(2, minmax(0, 1fr))", gap: "12px" },
  grid3: { display: "grid", gridTemplateColumns: "repeat(3, minmax(0, 1fr))", gap: "12px" },
  grid4: { display: "grid", gridTemplateColumns: "repeat(4, minmax(0, 1fr))", gap: "12px" },
  page: { display: "flex", flexDirection: "column", gap: "16px", padding: "24px clamp(14px, 2.8vw, 36px)", minHeight: 0, minWidth: 0 },
  excerpt: {
    whiteSpace: "pre-wrap",
    wordBreak: "break-word",
    backgroundColor: tokens.colorNeutralBackground3,
    padding: "8px 10px",
    borderRadius: tokens.borderRadiusMedium,
    fontSize: tokens.fontSizeBase200,
    lineHeight: tokens.lineHeightBase200,
    maxHeight: "240px",
    overflow: "auto",
    margin: 0,
  },
  kv: { display: "grid", gridTemplateColumns: "max-content minmax(0, 1fr)", columnGap: "12px", rowGap: "4px", alignItems: "baseline" },
  danger: { color: tokens.colorPaletteRedForeground1 },
});

export function ResultLoading() {
  return (
    <div className="digger-results-loading" role="status" aria-label="読み込み中">
      <span className="digger-mark"><ScanRegular aria-hidden /></span>
    </div>
  );
}

/** 一覧の 3 状態（読み込み中・空・失敗）。どれでもなければ children。 */
export function ListState(props: {
  loading: boolean;
  error: string | null;
  empty: boolean;
  emptyText: string;
  onRetry?: () => void;
  children: ReactNode;
}) {
  if (props.error) {
    return (
      <MessageBar intent="error" role="alert">
        <MessageBarBody>
          <MessageBarTitle>読み込めませんでした</MessageBarTitle>
          {props.error}
        </MessageBarBody>
        {props.onRetry && (
          <Button size="small" onClick={props.onRetry}>
            もう一度読む
          </Button>
        )}
      </MessageBar>
    );
  }
  if (props.loading) {
    return <Spinner size="small" label="読み込んでいます…" labelPosition="after" />;
  }
  if (props.empty) {
    return (
      <Text role="status" style={{ color: tokens.colorNeutralForeground3, padding: "8px 0" }}>
        {props.emptyText}
      </Text>
    );
  }
  return <>{props.children}</>;
}

const strengthColor: Record<string, "success" | "brand" | "warning" | "informative"> = {
  certain: "success",
  strong: "brand",
  medium: "warning",
  weak: "informative",
};

const strengthLevel: Record<string, number> = { certain: 4, strong: 3, medium: 2, weak: 1 };

export function Confidence({ strength, label, detail = false }: { strength?: string | null; label?: string | null; detail?: boolean }) {
  const level = strengthLevel[strength ?? ""];
  if (!level) return <span aria-label="判定なし">—</span>;
  const note = label?.includes("採用") ? "採用済み" : ({ certain: "確実", strong: "高い", medium: "普通", weak: "低い" }[strength ?? ""] ?? "");
  return (
    <span className="digger-confidence" title={`確かさ ${level} / 4 · ${note}`}>
      <strong>{level} / 4</strong>{detail && <small>{note}</small>}
    </span>
  );
}

/** 根拠の強さ。色だけでなく言葉で示す。 */
export function StrengthBadge({ strength, label }: { strength?: string | null; label?: string | null }) {
  if (!strength) return null;
  const text = label && label.includes("採用") ? "あなたが採用" : STRENGTH_LABEL[strength] || label || strength;
  return (
    <Badge appearance="tint" color={strengthColor[strength] ?? "informative"} shape="rounded" size="medium">
      確かさ：{text}
    </Badge>
  );
}

export function ErrorBar({ text, title }: { text: string | null; title?: string }) {
  if (!text) return null;
  return (
    <MessageBar intent="error" role="alert">
      <MessageBarBody>
        {title && <MessageBarTitle>{title}</MessageBarTitle>}
        {text}
      </MessageBarBody>
    </MessageBar>
  );
}

export function InfoBar({ children, intent = "info", title }: { children: ReactNode; intent?: "info" | "warning" | "success" | "error"; title?: string }) {
  return (
    <MessageBar intent={intent} layout="multiline">
      <MessageBarBody>
        {title && <MessageBarTitle>{title}</MessageBarTitle>}
        {children}
      </MessageBarBody>
    </MessageBar>
  );
}

/**
 * 確認のダイアログ。danger のときは「取り返しがつかない」側の見た目にする。
 * confirmText を入れると、その文字列の入力が一致するまで押せない（完全削除など）。
 */
export function ConfirmDialog(props: {
  open: boolean;
  title: string;
  children: ReactNode;
  confirmLabel: string;
  danger?: boolean;
  busy?: boolean;
  disabled?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
  cancelLabel?: string;
}) {
  return (
    <Dialog open={props.open} modalType="alert" onOpenChange={(_, d) => !d.open && !props.busy && props.onCancel()}>
      <DialogSurface aria-describedby={undefined} style={{ maxWidth: 640 }}>
        <DialogBody>
          <DialogTitle>{props.title}</DialogTitle>
          <DialogContent style={{ overflowWrap: "anywhere" }}>
            <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>{props.children}</div>
          </DialogContent>
          <DialogActions>
            <Button appearance="secondary" onClick={props.onCancel} disabled={props.busy}>
              {props.cancelLabel ?? "やめる"}
            </Button>
            <Button
              appearance="primary"
              onClick={props.onConfirm}
              disabled={props.busy || props.disabled}
              style={props.danger ? { backgroundColor: tokens.colorPaletteRedBackground3 } : undefined}
            >
              {props.busy ? <Spinner size="tiny" /> : null}
              {props.confirmLabel}
            </Button>
          </DialogActions>
        </DialogBody>
      </DialogSurface>
    </Dialog>
  );
}

/** 非同期の操作を 1 つ持つ（押している間は busy、失敗は error）。 */
export function useAction() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const run = async <T,>(fn: () => Promise<T>, onError?: (msg: string) => void): Promise<T | undefined> => {
    setBusy(true);
    setError(null);
    try {
      return await fn();
    } catch (e) {
      const msg = userMessage(e);
      setError(msg);
      onError?.(msg);
      return undefined;
    } finally {
      setBusy(false);
    }
  };
  return { busy, error, setError, run };
}

/** 長いパスを切って全体はツールチップ（title）で。 */
export function PathText({ path, strong }: { path: string; strong?: boolean }) {
  const s = useCommon();
  return (
    <span className={s.path} title={path} style={strong ? { fontWeight: 600 } : undefined}>
      {path}
    </span>
  );
}

export function Stat({ label, value, sub }: { label: string; value: ReactNode; sub?: ReactNode }) {
  const s = useCommon();
  return (
    <div className={s.col} style={{ gap: 2 }}>
      <Text size={200} className={s.muted}>
        {label}
      </Text>
      <span className={s.stat}>{value}</span>
      {sub && (
        <Text size={200} className={s.muted}>
          {sub}
        </Text>
      )}
    </div>
  );
}

/** 横棒（件数の比）。数は文字でも出すので、棒は飾り。 */
export function Bar({ value, max }: { value: number; max: number }) {
  const w = max > 0 ? Math.max(1, Math.round((value / max) * 100)) : 0;
  return (
    <div aria-hidden style={{ background: tokens.colorNeutralBackground4, height: 6, borderRadius: 3, width: "100%" }}>
      <div style={{ width: `${w}%`, height: 6, borderRadius: 3, background: tokens.colorBrandBackground }} />
    </div>
  );
}

/**
 * 画面の上に出す 1 行：「いま何の段階か・次に何をするか」。
 * 例：<NextStep now="まとまりを確かめる段階" next="違うまとまりを直し、終わったら「整理案へ進む」" />
 */
export function NextStep({ now, next, action }: { now: string; next: ReactNode; action?: ReactNode }) {
  return (
    <div
      role="note"
      aria-label="いまの段階と次にすること"
      style={{
        display: "flex",
        alignItems: "center",
        gap: 12,
        flexWrap: "wrap",
        padding: "8px 12px",
        borderRadius: tokens.borderRadiusMedium,
        backgroundColor: tokens.colorBrandBackground2,
        border: `1px solid ${tokens.colorBrandStroke2}`,
      }}
    >
      <Text>
        <b>いま：</b>
        {now}　<b>次に：</b>
        {next}
      </Text>
      {action}
    </div>
  );
}

/** 押した結果が画面の下に出るとき、その位置まで動かして一瞬目立たせる（F2・F22）。 */
export function revealSoon(id: string) {
  window.setTimeout(() => {
    const el = document.getElementById(id);
    if (!el) return;
    el.scrollIntoView({ behavior: "smooth", block: "start" });
    el.animate?.([{ boxShadow: `0 0 0 3px ${tokens.colorBrandStroke1}` }, { boxShadow: "0 0 0 0 transparent" }], { duration: 1200 });
  }, 80);
}
