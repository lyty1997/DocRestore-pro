/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 */

import { useCallback, useEffect, useState } from "react";

import { libraryId, reason } from "../../api/library";
import type { AuthStatus } from "../../hooks/useAuthStatus";

interface Access {
  readonly id: string | undefined;
  readonly error: string | undefined;
  readonly open: boolean;
  readonly navigate: (open: boolean) => void;
}

/** 仅在已认证实例探测模块。地址栏只记录工作台视图，重新打开不依赖旧清单。 */
export function useLibrary(auth: AuthStatus): Access {
  const [id, setId] = useState<string>();
  const [error, setError] = useState<string>();
  const [selected, setSelected] = useState(() => location.hash === "#library");
  const available = !auth.loading && auth.authRequired === true && auth.hasToken;
  useEffect(() => {
    if (!available) return;
    let closed = false;
    void libraryId().then((value) => {
      if (!closed) {
        setId(value);
        setError(undefined);
      }
    }).catch((error_: unknown) => {
      if (!closed) {
        setId(undefined);
        setError(reason(error_));
      }
    });
    return () => {
      closed = true;
      setId(undefined);
      setError(undefined);
    };
  }, [available]);
  useEffect(() => {
    function change(): void { setSelected(location.hash === "#library"); }
    globalThis.addEventListener("hashchange", change);
    return () => { globalThis.removeEventListener("hashchange", change); };
  }, []);
  const navigate = useCallback((open: boolean) => {
    setSelected(open);
    if (open) location.hash = "library";
    else if (location.hash === "#library") {
      history.replaceState(history.state, "", location.pathname + location.search);
    }
  }, []);
  return {
    id: available ? id : undefined, error: available ? error : undefined,
    open: available && id !== undefined && selected, navigate,
  };
}
