/**
 * 画面が一度に読む件数の上限。製品では下の既定のまま。
 *
 * e2e の試験用の組み立て（vite build --mode e2e）のときだけ、ページを開く前に置かれた
 * window.__DIGGER_TEST_LIMITS__ を読んで小さくする（上限で切れたときの表示・ページ送りを試すため）。
 * 製品の組み立てでは __DIGGER_E2E__ が false に置き換わり、この読み取りは丸ごと取り除かれる（r28 低1）。
 */
declare const __DIGGER_E2E__: boolean;

export type Limits = { sensitiveMax: number; ackPage: number; ackShow: number };

export const DEFAULT_LIMITS: Limits = { sensitiveMax: 50000, ackPage: 1000, ackShow: 100 };

/** 上書きできる範囲（試験の組み立てでも、この範囲の整数だけ受け付ける） */
const RANGE: Record<keyof Limits, [number, number]> = {
  sensitiveMax: [1, 50000],
  ackPage: [1, 1000],
  ackShow: [1, 1000],
};

/** 上書きの値を確かめて当てる。整数でない・範囲の外・知らない形の値は使わず既定のまま */
export function parseLimits(raw: unknown): Limits {
  const out = { ...DEFAULT_LIMITS };
  if (!raw || typeof raw !== "object") return out;
  const r = raw as Record<string, unknown>;
  for (const k of Object.keys(RANGE) as (keyof Limits)[]) {
    const v = r[k];
    const [lo, hi] = RANGE[k];
    if (typeof v === "number" && Number.isInteger(v) && v >= lo && v <= hi) out[k] = v;
  }
  return out;
}

const L: Limits =
  typeof __DIGGER_E2E__ !== "undefined" && __DIGGER_E2E__
    ? parseLimits((globalThis as { __DIGGER_TEST_LIMITS__?: unknown }).__DIGGER_TEST_LIMITS__)
    : DEFAULT_LIMITS;

/** 整理から外す欄で読む「見られる人の資料・個人のフォルダの資料」の上限 */
export const SENSITIVE_MAX = L.sensitiveMax;
/** 実行前の確認の明細（execution_sensitive）を 1 回に読む件数 */
export const ACK_PAGE = L.ackPage;
/** 確認の明細で、まとまりの中に一度に出す件数（「続きを表示」で増やす） */
export const ACK_SHOW = L.ackShow;
