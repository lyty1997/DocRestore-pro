/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 */

import { useEffect, useState } from "react";

import { canKeepPage } from "../../api/library";
import { entries, type Entries } from "../../api/revisions";
import { useReadingError } from "./useReadingError";

interface Catalogue {
  page: Entries | undefined;
  error: string | undefined;
  loading: boolean;
  more: () => void;
  retry: () => void;
}

export function useEntries(library: string): Catalogue {
  const report = useReadingError();
  const [page, setPage] = useState<Entries>();
  const [error, setError] = useState<string>();
  const [loading, setLoading] = useState(true);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let closed = false;
    void entries(library).then((result) => {
      if (!closed) setPage(result);
    }).catch((error_: unknown) => {
      if (!closed) setError(report(error_));
    }).finally(() => { if (!closed) setLoading(false); });
    return () => { closed = true; };
  }, [library, attempt, report]);

  function retry(): void {
    if (loading) return;
    setError(undefined);
    setLoading(true);
    setAttempt((old) => old + 1);
  }

  function more(): void {
    if (!page?.next_cursor || loading) return;
    setLoading(true);
    setError(undefined);
    void entries(library, page.next_cursor).then((result) => {
      setPage({ ...result, items: [...page.items, ...result.items] });
    }).catch((error_: unknown) => {
      if (!canKeepPage(error_)) setPage(undefined);
      setError(report(error_));
    }).finally(() => { setLoading(false); });
  }
  return { page, error, loading, more, retry };
}
