import { useCallback, useLayoutEffect, useRef, useState } from "react";
import { userMessage } from "../api/client";

export interface PageResult<T, Header = undefined> {
  total: number;
  items: T[];
  header?: Header;
}

export interface PagedList<T> {
  total: number | null;
  loading: boolean;
  error: string | null;
  get: (i: number) => T | undefined;
  ensure: (start: number, end: number) => void;
  reload: () => void;
  /** 読み込み済みの行（選択の照合などに使う） */
  loaded: () => T[];
}

/**
 * 処理側の一覧（offset / limit）を必要な範囲だけ読む。
 * 仮想スクロールで見えている範囲を ensure() で伝えると、足りないページを読む。
 */
export function usePaged<T, Header = undefined>(
  fetchPage: (offset: number, limit: number) => PageResult<T, Header> | Promise<PageResult<T, Header>>,
  deps: unknown[],
  pageSize = 200,
): PagedList<T> & { header?: Header } {
  const [header, setHeader] = useState<Header>();
  const items = useRef(new Map<number, T>());
  const pages = useRef(new Set<number>());
  const inflight = useRef(new Set<number>());
  const gen = useRef(0);
  const [total, setTotal] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [, setTick] = useState(0);
  const fetchRef = useRef(fetchPage);
  fetchRef.current = fetchPage;

  const loadPage = useCallback(
    async (p: number) => {
      if (pages.current.has(p) || inflight.current.has(p)) return;
      inflight.current.add(p);
      const g = gen.current;
      try {
        const page = fetchRef.current(p * pageSize, pageSize);
        const res = page instanceof Promise ? await page : page;
        if (g !== gen.current) return;
        if (p === 0) setHeader(res.header);
        res.items.forEach((it, k) => items.current.set(p * pageSize + k, it));
        pages.current.add(p);
        setTotal(res.total);
        setError(null);
      } catch (e) {
        if (g !== gen.current) return;
        setError(userMessage(e));
      } finally {
        if (g === gen.current) {
          inflight.current.delete(p);
          setLoading(false);
          setTick((t) => t + 1);
        }
      }
    },
    [pageSize],
  );

  const reset = useCallback(() => {
    gen.current += 1;
    items.current = new Map();
    pages.current = new Set();
    inflight.current = new Set();
    setLoading(true);
    setError(null);
    void loadPage(0);
  }, [loadPage]);

  useLayoutEffect(() => {
    setHeader(undefined);
    setTotal(null);
    reset();
    return () => { gen.current += 1; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);

  const ensure = useCallback(
    (start: number, end: number) => {
      const a = Math.max(0, Math.floor(start / pageSize));
      const b = Math.max(a, Math.floor(Math.max(start, end) / pageSize));
      for (let p = a; p <= b; p++) void loadPage(p);
    },
    [loadPage, pageSize],
  );

  return {
    header,
    total,
    loading,
    error,
    get: (i) => items.current.get(i),
    ensure,
    reload: reset,
    loaded: () => Array.from(items.current.values()),
  };
}
