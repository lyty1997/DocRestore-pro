/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 */

import { useEffect, useState } from "react";

import { reason } from "../../api/library";
import { entries, type Entries } from "../../api/revisions";

interface Catalogue {
  page: Entries | undefined;
  error: string | undefined;
  loading: boolean;
  more: () => void;
}

export function useEntries(library: string): Catalogue {
  const [page, setPage] = useState<Entries>();
  const [error, setError] = useState<string>();
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    let closed = false;
    void entries(library).then((result) => {
      if (!closed) setPage(result);
    }).catch((error_: unknown) => {
      if (!closed) setError(reason(error_));
    }).finally(() => { if (!closed) setLoading(false); });
    return () => { closed = true; };
  }, [library]);

  function more(): void {
    if (!page?.next_cursor || loading) return;
    setLoading(true);
    setError(undefined);
    void entries(library, page.next_cursor).then((result) => {
      setPage({ ...result, items: [...page.items, ...result.items] });
    }).catch((error_: unknown) => {
      setError(reason(error_));
    }).finally(() => { setLoading(false); });
  }
  return { page, error, loading, more };
}
