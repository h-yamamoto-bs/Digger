import {
  Breadcrumb,
  BreadcrumbButton,
  BreadcrumbDivider,
  BreadcrumbItem,
  Button,
  Dropdown,
  Input,
  Option,
  Tab,
  TabList,
  Text,
  makeStyles,
  tokens,
} from "@fluentui/react-components";
import { DismissRegular, FolderRegular, SearchRegular } from "@fluentui/react-icons";
import { Fragment, useEffect, useState } from "react";
import { call } from "../api/client";
import type { FileItem, Paged } from "../api/types";
import { bytes, day, n, unanalyzedLabel } from "../lib/format";
import { useApp } from "../store";
import { useCommon } from "./common";
import { FilePanel } from "./FilePanel";
import { usePaged } from "./usePaged";
import { VirtualTable } from "./VirtualTable";

export interface FileFilter {
  q?: string;
  ext?: string;
  top?: string;
  year?: string;
  folder_id?: number;
  noise?: string;
  unanalyzed?: boolean;
  dup_only?: boolean;
  label?: string;
}

interface FolderRow {
  id: number;
  name: string;
  rel_path: string;
  direct_files: number;
  desc_files: number;
  child_count: number;
  state: string;
  reason: string | null;
}

const useStyles = makeStyles({
  split: { display: "grid", gridTemplateColumns: "minmax(0, 1.4fr) minmax(320px, 1fr)", gap: "12px", minHeight: 0 },
  side: {
    border: `1px solid ${tokens.colorNeutralStroke2}`,
    borderRadius: tokens.borderRadiusMedium,
    padding: "10px 12px",
    overflow: "auto",
    maxHeight: "560px",
    backgroundColor: tokens.colorNeutralBackground1,
  },
});

/** ファイル名を 1 行目（太字）、入っているフォルダを 2 行目（小さく。長ければ先頭を切る）に（D1）。 */
export function NameAndFolder({ name, relPath, note }: { name: string; relPath: string; note?: string }) {
  const folder = relPath.includes("/") ? relPath.slice(0, relPath.lastIndexOf("/")) : "（いちばん上）";
  return (
    <div style={{ display: "flex", flexDirection: "column", minWidth: 0, lineHeight: "18px" }} title={relPath}>
      <span style={{ fontWeight: 600, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
        {name}
        {note ? <span style={{ fontWeight: 400, color: tokens.colorNeutralForeground3 }}>　{note}</span> : null}
      </span>
      <span
        style={{
          fontSize: 12,
          color: tokens.colorNeutralForeground3,
          overflow: "hidden",
          textOverflow: "ellipsis",
          whiteSpace: "nowrap",
          direction: "rtl",
          textAlign: "left",
        }}
      >
        <bdi dir="ltr">{folder}</bdi>
      </span>
    </div>
  );
}

/** ファイルを一覧・フォルダでたどる（概観の後の絞り込みと詳細）。 */
export function FileBrowser({ filter, onClearFilter }: { filter: FileFilter; onClearFilter: () => void }) {
  const s = useCommon();
  const st = useStyles();
  const version = useApp((x) => x.version);
  const [tab, setTab] = useState<"list" | "folders">("list");
  const [q, setQ] = useState("");
  const [qApplied, setQApplied] = useState("");
  const [sort, setSort] = useState("rel_path");
  const [selected, setSelected] = useState<number | null>(null);
  const [folder, setFolder] = useState<{ id: number | null; path: { id: number; name: string }[] }>({ id: null, path: [] });
  const [folders, setFolders] = useState<{ folder: FolderRow; children: FolderRow[]; total: number } | null>(null);
  const [folderErr, setFolderErr] = useState<string | null>(null);
  const filterJson = JSON.stringify(filter);

  // 区分を押して絞り込みが変わったら、前の検索語は消す（B3：検索語が残ったまま 0 件になるのを防ぐ）
  useEffect(() => {
    setQ("");
    setQApplied("");
    setSelected(null);
  }, [filterJson]);
  // 打つと少し待って自動で探す（F6）
  useEffect(() => {
    const t = window.setTimeout(() => setQApplied(q.trim()), 400);
    return () => window.clearTimeout(t);
  }, [q]);

  const effective: FileFilter = { ...filter };
  if (qApplied) effective.q = qApplied;
  if (tab === "folders") {
    Object.keys(effective).forEach((k) => delete (effective as Record<string, unknown>)[k]);
    if (folder.id !== null) effective.folder_id = folder.id;
  }
  const filterKey = JSON.stringify(effective);
  const list = usePaged<FileItem>(
    (offset, limit) => {
      const { label: _label, ...f } = effective;
      void _label;
      return call<Paged<FileItem>>("file_list", { offset, limit, sort, order: sort === "size" || sort === "mtime" ? "desc" : "asc", filter: f });
    },
    [filterKey, sort, version, tab],
  );
  // 一覧が変わって、選んでいたファイルが一覧から外れたら詳細を閉じる（F4）
  useEffect(() => {
    setSelected(null);
  }, [filterKey, tab]);

  useEffect(() => {
    if (tab !== "folders") return;
    setFolderErr(null);
    call<{ folder: FolderRow; children: FolderRow[]; total: number }>("folder_tree", {
      ...(folder.id !== null ? { parent: folder.id } : {}),
      limit: 1000,
    })
      .then((r) => {
        setFolders(r);
        if (folder.id === null) setFolder({ id: r.folder.id, path: [{ id: r.folder.id, name: "（調べているフォルダ）" }] });
      })
      .catch((e) => setFolderErr(String(e?.message ?? e)));
  }, [tab, folder.id]);

  const parts: string[] = [];
  if (filter.label) parts.push(filter.label);
  if (qApplied) parts.push(`言葉「${qApplied}」`);
  const emptyText =
    tab === "folders"
      ? folders && folders.children.length > 0
        ? "このフォルダのすぐ下にファイルはありません。上のフォルダを選んでください。"
        : "このフォルダにファイルはありません。"
      : parts.length
        ? `「${parts.join("」と「")}」に当てはまるファイルはありません。絞り込みを外すと、ほかのファイルも出ます。`
        : "ファイルはありません。";

  return (
    <div className={s.col}>
      <div className={s.row}>
        <TabList size="small" selectedValue={tab} onTabSelect={(_, d) => setTab(d.value as "list" | "folders")} aria-label="見方">
          <Tab value="list">一覧で見る</Tab>
          <Tab value="folders">フォルダでたどる</Tab>
        </TabList>
        {tab === "list" && (
          <>
            <Input
              size="small"
              contentBefore={<SearchRegular />}
              placeholder="ファイル名・本文の言葉で探す"
              value={q}
              onChange={(_, d) => setQ(d.value)}
              onKeyDown={(e) => e.key === "Enter" && setQApplied(q.trim())}
              aria-label="ファイル名・本文の言葉で探す"
              style={{ minWidth: 240 }}
            />
            <Dropdown
              size="small"
              aria-label="並べ方"
              value={{ rel_path: "場所の順", size: "大きい順", mtime: "新しい順", name: "名前の順" }[sort]}
              selectedOptions={[sort]}
              onOptionSelect={(_, d) => setSort(String(d.optionValue))}
            >
              <Option value="rel_path">場所の順</Option>
              <Option value="name">名前の順</Option>
              <Option value="size">大きい順</Option>
              <Option value="mtime">新しい順</Option>
            </Dropdown>
          </>
        )}
      </div>
      {tab === "list" && (filter.label || qApplied) && (
        <div className={s.row} role="group" aria-label="いまの絞り込み">
          <Text size={200}>絞り込み：</Text>
          {filter.label && (
            <Button size="small" icon={<DismissRegular />} iconPosition="after" onClick={onClearFilter} aria-label={`絞り込み「${filter.label}」を外す`}>
              {filter.label}
            </Button>
          )}
          {qApplied && (
            <Button
              size="small"
              icon={<DismissRegular />}
              iconPosition="after"
              onClick={() => {
                setQ("");
                setQApplied("");
              }}
              aria-label={`言葉「${qApplied}」での絞り込みを外す`}
            >
              言葉「{qApplied}」
            </Button>
          )}
        </div>
      )}
      {tab === "folders" && (
        <div className={s.col}>
          <Breadcrumb aria-label="いまのフォルダ" size="small">
            {folder.path.map((p, i) => (
              <Fragment key={p.id}>
                <BreadcrumbItem>
                  <BreadcrumbButton
                    current={i === folder.path.length - 1}
                    onClick={() => setFolder({ id: p.id, path: folder.path.slice(0, i + 1) })}
                  >
                    {p.name}
                  </BreadcrumbButton>
                </BreadcrumbItem>
                {i < folder.path.length - 1 && <BreadcrumbDivider />}
              </Fragment>
            ))}
          </Breadcrumb>
          {folderErr && <Text className={s.danger}>{folderErr}</Text>}
          {folders && folders.children.length > 0 && (
            <div className={s.row} role="list" aria-label="中のフォルダ">
              {folders.children.map((c) => (
                <Button
                  key={c.id}
                  role="listitem"
                  size="small"
                  icon={<FolderRegular />}
                  onClick={() => setFolder({ id: c.id, path: [...folder.path, { id: c.id, name: c.name }] })}
                >
                  {c.name}（{n(c.desc_files)} 件）
                </Button>
              ))}
              {folders.total > folders.children.length && <Text size={200}>ほか {n(folders.total - folders.children.length)} 個</Text>}
            </div>
          )}
          <Text size={200} className={s.muted}>
            下の一覧は、いま選んでいるフォルダのすぐ下にあるファイルです。中のフォルダは上のボタンで開きます。
          </Text>
        </div>
      )}
      <div className={st.split}>
        <VirtualTable
          ariaLabel="ファイルの一覧"
          list={list}
          getKey={(f) => f.id}
          activeKey={selected}
          rowHeight={44}
          height={460}
          emptyText={emptyText}
          onOpen={(f) => setSelected(f.id)}
          footer={list.total !== null ? `${n(list.total)} 件${parts.length && tab === "list" ? `（絞り込み：${parts.join("・")}）` : ""}` : undefined}
          columns={[
            {
              key: "p",
              header: "ファイル名／入っているフォルダ",
              width: "minmax(0, 1fr)",
              render: (f) => <NameAndFolder name={f.name} relPath={f.rel_path} note={f.match === "text" ? "（本文・題名に一致）" : undefined} />,
            },
            {
              key: "st",
              header: "気になる点",
              width: "150px",
              // 見切れないよう短い札にし、詳しい理由は札にかざすと出る（詳細の欄にも出る。N20）
              render: (f) => {
                const [tag, why] = f.noise
                  ? f.noise === "system"
                    ? ["プログラム", "プログラムや設定のファイル（整理しません）"]
                    : ["一時ファイル", "一時ファイル・自動生成のファイル（整理しません）"]
                  : f.unanalyzed_reason
                    ? ["読めない", `中身を読めない：${unanalyzedLabel(f.unanalyzed_reason)}`]
                    : f.dup_group_id
                      ? ["同じ中身あり", "中身がまったく同じファイルがほかにもあります"]
                      : ["", ""];
                return tag ? (
                  <span title={why} aria-label={why}>
                    {tag}
                  </span>
                ) : (
                  ""
                );
              },
            },
            { key: "s", header: "大きさ", width: "84px", align: "end", render: (f) => bytes(f.size) },
            { key: "m", header: "更新日", width: "90px", align: "end", render: (f) => day(f.mtime) },
          ]}
        />
        <div className={st.side} aria-label="ファイルの詳細">
          {selected ? (
            <FilePanel fileId={selected} />
          ) : (
            <Text className={s.muted}>一覧の行を選ぶ（クリックか Enter）と、ここに詳細と本文の冒頭を出します。</Text>
          )}
        </div>
      </div>
    </div>
  );
}
