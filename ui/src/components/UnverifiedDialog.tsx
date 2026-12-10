import {
  Button,
  Dialog,
  DialogActions,
  DialogBody,
  DialogContent,
  DialogSurface,
  DialogTitle,
  Tab,
  TabList,
  Text,
} from "@fluentui/react-components";
import { useState } from "react";
import { call } from "../api/client";
import type { FileItem, Paged } from "../api/types";
import { bytes, n, unanalyzedLabel } from "../lib/format";
import { useApp } from "../store";
import { useCommon } from "./common";
import { usePaged } from "./usePaged";
import { VirtualTable } from "./VirtualTable";
import { NameAndFolder } from "./FileBrowser";

/** 確認できなかったものの内訳：未解析（読めなかった）／未分類（読めたが入らなかった）／対象外。 */
export function UnverifiedDialog() {
  const s = useCommon();
  const open = useApp((x) => x.unverifiedOpen);
  const setOpen = useApp((x) => x.setUnverifiedOpen);
  const inv = useApp((x) => x.inventory);
  const gs = useApp((x) => x.groupSummary);
  const setStage = useApp((x) => x.setStage);
  const setGroupsTab = useApp((x) => x.setGroupsTab);
  const [reason, setReason] = useState<string>("");
  const by = inv?.unanalyzed.by_reason ?? {};
  const reasons = Object.entries(by).sort((a, b) => b[1] - a[1]);
  const list = usePaged<FileItem>(
    (offset, limit) =>
      call<Paged<FileItem>>("file_list", {
        offset,
        limit,
        filter: reason ? { unanalyzed_reason: reason } : { unanalyzed: true },
      }),
    [reason, open, inv?.totals.unanalyzed_count],
  );
  if (!inv) return null;
  const t = inv.totals;
  const unclassified = gs?.unclassified_count ?? t.unclassified_count;
  const termOnly = gs?.term_only_count ?? t.term_only_count;
  return (
    <Dialog open={open} onOpenChange={(_, d) => setOpen(d.open)}>
      <DialogSurface style={{ maxWidth: 900, width: "90vw" }}>
        <DialogBody>
          <DialogTitle>読み取りの内訳</DialogTitle>
          <DialogContent>
            <div className={s.col}>
              <Text>
                全 {n(t.file_count)} 件の内訳です。どれも消したり動かしたりはしていません。気をつけてほしいのは左の「中身を読めなかったファイル」だけです。
              </Text>
              <div className={s.grid3} style={{ gridTemplateColumns: "1.2fr 1fr 1fr" }}>
                <div className={s.card} style={{ borderColor: t.unanalyzed_count ? "#c19c00" : undefined }}>
                  <Text weight="semibold">中身を読めなかったファイル</Text>
                  <span className={s.stat}>{n(t.unanalyzed_count)} 件</span>
                  <Text size={200} className={s.muted}>
                    パスワード付き・壊れている・空などで、文字を読めなかったファイルです。名前・日付・種類で整理に入ります。中身は「実物を開く」で確かめてください。
                  </Text>
                </div>
                <div className={s.card}>
                  <Text weight="semibold">ほかと似ていないファイル</Text>
                  <span className={s.stat}>{unclassified === null || unclassified === undefined ? "分析前" : `${n(unclassified)} 件`}</span>
                  <Text size={200} className={s.muted}>
                    読めたが、版違い・同じ番号や名前・同じ様式などの仲間が見つからなかったファイルです。<b>失敗ではありません。</b>整理案では、1 件ずつ置き場所が提案されます
                    {termOnly ? `（うち ${n(termOnly)} 件は、名前や本文に共通の語がある仲間に入っています）` : ""}。
                  </Text>
                  {unclassified !== null && unclassified !== undefined && (
                    <Button
                      size="small"
                      onClick={() => {
                        setGroupsTab("unclassified");
                        setStage("groups");
                        setOpen(false);
                      }}
                    >
                      ほかと似ていないファイルを見る
                    </Button>
                  )}
                </div>
                <div className={s.card}>
                  <Text weight="semibold">整理しないファイル（一時ファイルなど）</Text>
                  <span className={s.stat}>{n(t.noise_count)} 件</span>
                  <Text size={200} className={s.muted}>
                    プログラム・設定のファイル {n(inv.noise.system.count)} 件（{bytes(inv.noise.system.bytes)}）、一時ファイル {n(inv.noise.temp.count)} 件。まとまりと整理には入れず、元の場所に残します。
                  </Text>
                </div>
              </div>
              <Text weight="semibold">中身を読めなかった理由</Text>
              {reasons.length === 0 ? (
                <Text className={s.muted}>中身を読めなかったファイルはありません。</Text>
              ) : (
                <>
                  <TabList
                    size="small"
                    selectedValue={reason}
                    onTabSelect={(_, d) => setReason(String(d.value))}
                    aria-label="読めなかった理由で絞る"
                  >
                    <Tab value="">すべて（{n(t.unanalyzed_count)}）</Tab>
                    {reasons.map(([k, v]) => (
                      <Tab key={k} value={k}>
                        {unanalyzedLabel(k)}（{n(v)}）
                      </Tab>
                    ))}
                  </TabList>
                  <VirtualTable
                    ariaLabel="中身を読めなかったファイル"
                    list={list}
                    getKey={(f) => f.id}
                    height={260}
                    rowHeight={44}
                    emptyText="該当するファイルはありません。"
                    columns={[
                      { key: "p", header: "ファイル名／入っているフォルダ", width: "minmax(0, 1fr)", render: (f) => <NameAndFolder name={f.name} relPath={f.rel_path} /> },
                      { key: "r", header: "理由", width: "200px", render: (f) => unanalyzedLabel(f.unanalyzed_reason) },
                      { key: "s", header: "大きさ", width: "90px", align: "end", render: (f) => bytes(f.size) },
                    ]}
                  />
                </>
              )}
            </div>
          </DialogContent>
          <DialogActions>
            <Button appearance="primary" onClick={() => setOpen(false)}>
              閉じる
            </Button>
          </DialogActions>
        </DialogBody>
      </DialogSurface>
    </Dialog>
  );
}
