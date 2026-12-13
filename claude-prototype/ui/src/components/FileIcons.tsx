/** ウィンドウにも使うスコップの原稿。隣にアプリ名があるため読み上げない。 */
export function DiggerMark() {
  return <img src="./digger.svg" width="34" height="34" alt="" draggable={false} />;
}

export function FolderIcon({ open = false }: { open?: boolean }) {
  return (
    <svg aria-hidden="true" className="digger-explorer-folder" width="20" height="20" viewBox="0 0 20 20" fill="none">
      <path d="M1.5 5A1.5 1.5 0 0 1 3 3.5h5l2 2h7A1.5 1.5 0 0 1 18.5 7v8a1.5 1.5 0 0 1-1.5 1.5H3A1.5 1.5 0 0 1 1.5 15z" fill="var(--folder-back)" stroke="var(--folder-edge)"/>
      <path d={open ? "M1.8 15.5 3.6 9A1.5 1.5 0 0 1 5 8h13a1 1 0 0 1 1 1.2l-1.2 6a1.5 1.5 0 0 1-1.5 1.3H3a1.4 1.4 0 0 1-1.2-1Z" : "M1.5 7.5h17V15A1.5 1.5 0 0 1 17 16.5H3A1.5 1.5 0 0 1 1.5 15z"} fill="var(--folder-front)" stroke="var(--folder-edge)"/>
    </svg>
  );
}

export function FileIcon({ ext, compact }: { ext?: string | null; compact?: boolean }) {
  const type = ext?.replace(/^\./, "").toLowerCase() ?? "";
  return (
    <span aria-hidden="true" className="dg-ext" data-ext={type}>
      <svg width="24" height="28" viewBox="0 0 24 28" fill="none">
        <path d="M3 1.5h11.8L21.5 8v16.5a2 2 0 0 1-2 2H4.5a2 2 0 0 1-2-2v-21a2 2 0 0 1 2-2z" fill="var(--paper)" stroke="var(--paper-edge)" />
        <path d="M14.5 2v5a1.5 1.5 0 0 0 1.5 1.5h5" stroke="var(--paper-edge)"/>
      </svg>
      <span>{!compact && (type.slice(0, 4).toUpperCase() || "–")}</span>
    </span>
  );
}
