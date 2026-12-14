import type { PlanBrief } from "../api/types";
import { n } from "../lib/format";

export function planTotal(plan: PlanBrief) {
  const { place, dup_copy, leave } = plan.items;
  return place + dup_copy + leave;
}

/** 全ファイルを分母とする。選択した枝の外も「出力しない」に含める。 */
export function OutputRatio({ total, included, label, done = false }: {
  total: number;
  included: number;
  label: string;
  done?: boolean;
}) {
  const rest = total - included;
  const share = total ? included / total : 0;
  const tenths = Math.round(share * 1000);
  const percent = (value: number, count: number) =>
    value === 0 && count ? "0.1%未満" : value === 1000 && count !== total ? "99.9%超" : `${value / 10}%`;
  return <section className="dg-output-ratio" role="group" aria-label={label} aria-live="polite"
    data-included={included} data-total={total}>
    <div className="dg-ratio-heading">{label} <span>全 {n(total)} 件</span></div>
    <div className="dg-ratio-track" aria-hidden="true"><div style={{ width: `${share * 100}%` }} /></div>
    <div className="dg-ratio-row">
      <span>{done ? "出力した" : "出力する"}</span>
      <strong>{n(included)} 件</strong>
      <b>{percent(tenths, included)}</b>
    </div>
    <div className="dg-ratio-row">
      <span>{done ? "出力しなかった" : "出力しない"}</span>
      <strong>{n(rest)} 件</strong>
      <b>{percent(total ? 1000 - tenths : 0, rest)}</b>
    </div>
  </section>;
}
