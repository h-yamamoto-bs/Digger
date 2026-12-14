import { Checkbox, makeStyles, mergeClasses, tokens } from "@fluentui/react-components";
import { useVirtualizer } from "@tanstack/react-virtual";
import type { KeyboardEvent, ReactNode, Ref } from "react";
import { useEffect, useId, useImperativeHandle, useRef, useState } from "react";
import { ListState } from "./common";
import type { PagedList } from "./usePaged";

export interface TableNavigation { focusRow: (index: number) => void }

export interface Column<T> {
  key: string;
  header: ReactNode;
  /** CSS grid のトラック（例 "minmax(0, 2fr)" "96px"） */
  width: string;
  render: (item: T, index: number) => ReactNode;
  align?: "start" | "end";
  /** 見出しを折り返して出す（長い見出しを切らない） */
  wrapHeader?: boolean;
}

const useStyles = makeStyles({
  wrap: {
    display: "flex",
    flexDirection: "column",
    border: `1px solid ${tokens.colorNeutralStroke2}`,
    borderRadius: tokens.borderRadiusMedium,
    minHeight: 0,
    minWidth: 0,
    backgroundColor: tokens.colorNeutralBackground1,
    outlineStyle: "none",
    ":focus-visible": { boxShadow: `0 0 0 2px ${tokens.colorStrokeFocus2}` },
  },
  head: {
    display: "grid",
    alignItems: "center",
    columnGap: "8px",
    padding: "0 10px",
    minHeight: "30px",
    borderBottom: `1px solid ${tokens.colorNeutralStroke2}`,
    backgroundColor: tokens.colorNeutralBackground2,
    fontSize: tokens.fontSizeBase200,
    fontWeight: tokens.fontWeightSemibold,
    color: tokens.colorNeutralForeground2,
  },
  scroller: { overflow: "auto", position: "relative", minHeight: 0 },
  row: {
    position: "absolute",
    left: 0,
    right: 0,
    display: "grid",
    alignItems: "center",
    columnGap: "8px",
    padding: "0 10px",
    borderBottom: `1px solid ${tokens.colorNeutralStroke3}`,
    fontSize: tokens.fontSizeBase300,
    cursor: "default",
    ":hover": { backgroundColor: tokens.colorNeutralBackground1Hover },
  },
  clickable: { cursor: "pointer" },
  selected: { backgroundColor: tokens.colorBrandBackground2, ":hover": { backgroundColor: tokens.colorBrandBackground2Hover } },
  cell: { minWidth: 0, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" },
  end: { textAlign: "end", fontVariantNumeric: "tabular-nums" },
  placeholder: { color: tokens.colorNeutralForeground4 },
  footer: {
    padding: "2px 10px",
    fontSize: tokens.fontSizeBase200,
    color: tokens.colorNeutralForeground3,
    borderTop: `1px solid ${tokens.colorNeutralStroke3}`,
  },
});

/**
 * 仮想スクロールの表。数万行でも見えている分だけ描く。
 * キーボード：↑↓ PageUp PageDown Home End で行を移り、Enter で開く、Space で選ぶ（選べる表のとき）。
 */
export function VirtualTable<T>(props: {
  ariaLabel: string;
  list: PagedList<T>;
  columns: Column<T>[];
  getKey: (item: T) => string | number;
  rowHeight?: number;
  height?: number | string;
  emptyText: string;
  onOpen?: (item: T, index: number) => void;
  activeKey?: string | number | null;
  navigationRef?: Ref<TableNavigation>;
  selectable?: boolean;
  selectionHeader?: string;
  selectionLabel?: (item: T) => string;
  selected?: Set<string | number>;
  onToggle?: (item: T) => void;
  footer?: ReactNode;
}) {
  const s = useStyles();
  const id = useId();
  const rowH = props.rowHeight ?? 32;
  const ref = useRef<HTMLDivElement>(null);
  const grid = useRef<HTMLDivElement>(null);
  const total = props.list.total ?? 0;
  const [active, setActive] = useState(0);
  const v = useVirtualizer({ count: total, getScrollElement: () => ref.current, estimateSize: () => rowH, overscan: 12 });
  const vitems = v.getVirtualItems();
  const first = vitems.length ? vitems[0].index : 0;
  const last = vitems.length ? vitems[vitems.length - 1].index : 0;
  const { ensure } = props.list;

  useEffect(() => {
    if (total > 0) ensure(first, last);
  }, [first, last, total, ensure]);

  useEffect(() => {
    if (active >= total && total > 0) setActive(total - 1);
  }, [total, active]);

  const cols = (props.selectable ? "32px " : "") + props.columns.map((c) => c.width).join(" ");

  const move = (to: number) => {
    const i = Math.max(0, Math.min(total - 1, to));
    setActive(i);
    v.scrollToIndex(i, { align: "auto" });
    // 一覧の外にもスクロール領域がある場合、仮想リスト内に収めるだけでは見えない。
    requestAnimationFrame(() => {
      const el = grid.current;
      if (el?.contains(document.activeElement)) {
        el.querySelector<HTMLElement>(`[aria-rowindex="${i + 2}"]`)?.scrollIntoView({ block: "nearest", inline: "nearest" });
      }
    });
  };

  // 詳細で前後に移動した場合も、閉じたときに最後に読んだ行へ戻す。
  useImperativeHandle(props.navigationRef, () => ({
    focusRow: (index: number) => {
      if (!total) return;
      move(index);
      grid.current?.focus({ preventScroll: true });
    },
  }));

  const onKey = (e: KeyboardEvent<HTMLDivElement>) => {
    if (!total || (e.target !== e.currentTarget && e.key === " ")) return;
    const page = Math.max(1, Math.floor((ref.current?.clientHeight ?? rowH * 10) / rowH) - 1);
    switch (e.key) {
      case "ArrowDown":
        move(active + 1);
        break;
      case "ArrowUp":
        move(active - 1);
        break;
      case "PageDown":
        move(active + page);
        break;
      case "PageUp":
        move(active - page);
        break;
      case "Home":
        move(0);
        break;
      case "End":
        move(total - 1);
        break;
      case "Enter": {
        const it = props.list.get(active);
        if (it && props.onOpen) props.onOpen(it, active);
        break;
      }
      case " ": {
        const it = props.list.get(active);
        if (it && props.selectable && props.onToggle) props.onToggle(it);
        else if (it && props.onOpen) props.onOpen(it, active);
        break;
      }
      default:
        return;
    }
    e.preventDefault();
  };

  const body = (
    <div ref={ref} className={s.scroller} style={{ height: props.height ?? 360 }} role="rowgroup">
      <div style={{ height: v.getTotalSize(), position: "relative" }}>
        {vitems.map((vi) => {
          const it = props.list.get(vi.index);
          const key = it ? props.getKey(it) : undefined;
          const isSel = key !== undefined && props.selected?.has(key);
          const isActiveKey = key !== undefined && props.activeKey !== undefined && props.activeKey === key;
          return (
            <div
              key={vi.key}
              id={`${id}-r${vi.index}`}
              role="row"
              aria-rowindex={vi.index + 2}
              data-cursor={vi.index === active || undefined}
              aria-selected={props.selectable ? Boolean(isSel) : isActiveKey || undefined}
              className={mergeClasses(
                s.row,
                props.onOpen && s.clickable,
                (isSel || isActiveKey) && s.selected,
              )}
              style={{ top: vi.start, height: rowH, boxSizing: "border-box", gridTemplateColumns: cols }}
              onClick={() => {
                setActive(vi.index);
                if (it && props.onOpen) props.onOpen(it, vi.index);
              }}
            >
              {props.selectable && (
                <div role="gridcell" onClick={(e) => e.stopPropagation()}>
                  {it && (
                    <Checkbox
                      tabIndex={-1}
                      aria-label={props.selectionLabel?.(it) ?? "選ぶ"}
                      checked={Boolean(isSel)}
                      onChange={() => {
                        setActive(vi.index);
                        props.onToggle?.(it);
                      }}
                    />
                  )}
                </div>
              )}
              {props.columns.map((c) => (
                <div key={c.key} role="gridcell" className={mergeClasses(s.cell, c.align === "end" && s.end)}>
                  {it ? c.render(it, vi.index) : <span className={s.placeholder}>…</span>}
                </div>
              ))}
            </div>
          );
        })}
      </div>
    </div>
  );

  return (
    <div
      className={s.wrap}
      ref={grid}
      tabIndex={0}
      role="grid"
      aria-label={props.ariaLabel}
      aria-rowcount={total + 1}
      aria-multiselectable={props.selectable || undefined}
      aria-activedescendant={total ? `${id}-r${active}` : undefined}
      onKeyDown={onKey}
    >
      <div className={s.head} style={{ gridTemplateColumns: cols }} role="row" aria-rowindex={1}>
        {props.selectable && <span role="columnheader">{props.selectionHeader ?? "選択"}</span>}
        {props.columns.map((c) => (
          <span
            key={c.key}
            role="columnheader"
            className={mergeClasses(s.cell, c.align === "end" && s.end)}
            style={c.wrapHeader ? { whiteSpace: "normal", lineHeight: "15px" } : undefined}
          >
            {c.header}
          </span>
        ))}
      </div>
      <div style={{ padding: props.list.total === null || total === 0 ? 10 : 0 }}>
        <ListState
          loading={props.list.total === null && props.list.loading}
          error={props.list.total === null ? props.list.error : null}
          empty={props.list.total === 0}
          emptyText={props.emptyText}
          onRetry={props.list.reload}
        >
          {body}
        </ListState>
      </div>
      {(props.footer || (props.list.error && props.list.total !== null)) && (
        <div className={s.footer}>
          {props.list.error && props.list.total !== null ? `一部を読み込めませんでした：${props.list.error}` : props.footer}
        </div>
      )}
    </div>
  );
}
