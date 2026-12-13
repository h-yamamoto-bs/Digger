import { Button } from "@fluentui/react-components";
import { ArrowRightRegular, ChevronRightRegular, SettingsRegular, SplitVerticalRegular } from "@fluentui/react-icons";
import { type ReactNode, useId } from "react";
import { FolderIcon } from "../components/FileIcons";
import { basename, bytes, n } from "../lib/format";
import { useApp } from "../store";

export function PlanMethod({ label, hint, icon, disabled, onClick }: {
  label: string; hint: string; icon: ReactNode; disabled: boolean; onClick: () => void;
}) {
  const id = useId();
  return (
    <button type="button" className="dg-plan-method" disabled={disabled} onClick={onClick}
      aria-labelledby={id} aria-describedby={id + "-hint"}>
      {icon}
      <span><strong id={id}>{label}</strong><small id={id + "-hint"}>{hint}</small></span>
      <ChevronRightRegular aria-hidden />
    </button>
  );
}

export function PlanStart({ disabled, onPropose, onCompare, onManual, children }: {
  disabled: boolean; onPropose: () => void; onCompare: () => void; onManual: () => void; children?: ReactNode;
}) {
  const root = useApp(x => x.session?.root ?? "");
  const totals = useApp(x => x.inventory?.totals);
  return (
    <section className="dg-plan-start" aria-label="整理案の作成方法">
      <div className="dg-start-primary">
        <FolderIcon open />
        <div className="dg-start-info">
          <h2 title={root}>{basename(root) || root}</h2>
          {totals && <span>{n(totals.file_count)} ファイル　{n(totals.folder_count)} フォルダ　{bytes(totals.total_bytes)}</span>}
        </div>
        <p>業務・案件・年度・部署の分け方をこの PC で比較し、資料に合う構成を 1 つ提案します。原本は動きません。</p>
        <Button appearance="primary" icon={<ArrowRightRegular />} iconPosition="after"
          disabled={disabled} onClick={onPropose}>自動で提案する</Button>
      </div>
      <h3>ほかの作り方</h3>
      <div className="dg-plan-methods">
        <PlanMethod label="複数の案を作って比べる" icon={<SplitVerticalRegular aria-hidden />}
          hint="分け方ごとに案を作り、フォルダの構成や件数を見比べます。" disabled={disabled} onClick={onCompare} />
        <PlanMethod label="分け方を自分で選ぶ" icon={<SettingsRegular aria-hidden />}
          hint="「年度 → 業務」のように、上の階層から順に分け方を指定します。" disabled={disabled} onClick={onManual} />
        {children}
      </div>
    </section>
  );
}
