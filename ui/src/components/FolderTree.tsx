import { Button, Spinner, Text } from "@fluentui/react-components";
import { ChevronDownRegular, ChevronRightRegular, FolderOpenRegular, FolderRegular } from "@fluentui/react-icons";
import { useState, type ReactNode } from "react";
import { usePaged } from "./usePaged";

interface Folder {
  id: number;
  name: string;
  rel_path: string;
  child_count?: number;
}

interface TreeProps<T extends Folder> {
  label: string;
  version: string | number;
  root?: T;
  selectedId: number | null;
  onSelect: (node: T) => void;
  loadChildren: (parentId: number | null, offset: number, limit: number) => Promise<{ items: T[]; total: number }>;
  mark?: (node: T) => boolean;
  details?: (node: T) => ReactNode;
}

interface BranchProps<T extends Folder> extends TreeProps<T> {
  depth: number;
  expanded: ReadonlySet<number>;
  focused: number | null;
  onFocus: (id: number) => void;
  onToggle: (id: number) => void;
}

function FolderTreeItem<T extends Folder>({ node, first, ...props }: BranchProps<T> & { node: T; first: boolean }) {
  const hasChildren = (node.child_count ?? 0) > 0;
  const open = hasChildren && props.expanded.has(node.id);
  const select = () => {
    if (hasChildren && !open) props.onToggle(node.id);
    props.onSelect(node);
  };
  const Icon = open ? FolderOpenRegular : FolderRegular;

  return (
    <li
      role="treeitem"
      aria-label={node.name}
      aria-expanded={hasChildren ? open : undefined}
      aria-selected={props.selectedId === node.id}
      tabIndex={props.focused === node.id || (props.focused === null && first) ? 0 : -1}
      onFocus={(e) => { if (e.target === e.currentTarget) props.onFocus(node.id); }}
      onKeyDown={(e) => {
        if (e.target !== e.currentTarget) return;
        const item = e.currentTarget;
        const visible = Array.from(item.closest('[role="tree"]')?.querySelectorAll<HTMLElement>('[role="treeitem"]') ?? []);
        const index = visible.indexOf(item);
        switch (e.key) {
          case "ArrowDown": visible[index + 1]?.focus(); break;
          case "ArrowUp": visible[index - 1]?.focus(); break;
          case "Home": visible[0]?.focus(); break;
          case "End": visible.at(-1)?.focus(); break;
          case "ArrowRight":
            if (hasChildren && !open) props.onToggle(node.id);
            else if (open) item.querySelector<HTMLElement>('[role="treeitem"]')?.focus();
            break;
          case "ArrowLeft":
            if (open) props.onToggle(node.id);
            else item.parentElement?.closest<HTMLElement>('[role="treeitem"]')?.focus();
            break;
          case "Enter":
          case " ": select(); break;
          default: return;
        }
        e.preventDefault();
      }}
    >
      <div
        className="digger-folder-row"
        data-marked={props.mark?.(node) || undefined}
        style={{ paddingInlineStart: 6 + props.depth * 16 }}
        title={node.rel_path || node.name}
        onClick={(e) => { e.currentTarget.parentElement?.focus(); select(); }}
      >
        <span
          aria-hidden
          className="digger-explorer-chevron"
          onClick={(e) => {
            if (!hasChildren) return;
            e.stopPropagation();
            e.currentTarget.closest<HTMLElement>('[role="treeitem"]')?.focus();
            props.onToggle(node.id);
          }}
        >
          {hasChildren && (open ? <ChevronDownRegular /> : <ChevronRightRegular />)}
        </span>
        <Icon aria-hidden className="digger-explorer-folder" />
        <span className="digger-explorer-folder-name">{node.name}</span>
        {props.details?.(node)}
      </div>
      {open && <FolderTreeBranch {...props} depth={props.depth + 1} parentId={node.id} />}
    </li>
  );
}

function FolderTreeBranch<T extends Folder>({ parentId, ...props }: BranchProps<T> & { parentId: number | null }) {
  const page = usePaged((offset, limit) => props.loadChildren(parentId, offset, limit), [parentId, props.version], 100);
  const items = page.loaded();
  const top = props.depth === 0;
  return (
    <ul className="digger-folder-tree" role={top ? "tree" : "group"} aria-label={top ? props.label : undefined}>
      {items.map((node, index) => <FolderTreeItem key={node.id} {...props} node={node} first={top && index === 0} />)}
      <li role="presentation" className="digger-folder-tree-status" style={{ paddingInlineStart: 6 + props.depth * 16 }}>
        {page.error ? (
          <><Text size={200}>{page.error}</Text> <Button size="small" onClick={page.reload}>再読み込み</Button></>
        ) : page.loading ? (
          <Spinner size="extra-tiny" label="フォルダを読み込み中" />
        ) : items.length < (page.total ?? 0) ? (
          <Button size="small" appearance="subtle" onClick={() => page.ensure(items.length, items.length)}>さらに表示</Button>
        ) : top && items.length === 0 ? (
          <Text size={200}>フォルダがありません。</Text>
        ) : null}
      </li>
    </ul>
  );
}

export function FolderTree<T extends Folder>(props: TreeProps<T>) {
  const [expanded, setExpanded] = useState<Set<number>>(() => new Set(props.root ? [props.root.id] : []));
  const [focused, setFocused] = useState<number | null>(null);
  const onToggle = (id: number) => setExpanded((current) => {
    const next = new Set(current);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    return next;
  });
  const branch = { ...props, depth: 0, expanded, focused, onFocus: setFocused, onToggle };

  if (props.root) {
    return (
      <ul className="digger-folder-tree" role="tree" aria-label={props.label}>
        <FolderTreeItem {...branch} node={props.root} first />
      </ul>
    );
  }
  return <FolderTreeBranch {...branch} parentId={null} />;
}
