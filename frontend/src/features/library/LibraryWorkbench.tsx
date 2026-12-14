/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 */

import { useCallback, useEffect, useRef, useState } from "react";

import {
  canRetrySubmission, dismiss, groups, listStages, operation, reason, retryCleanup, submitStage,
  type Group, type LibraryItem, type StagePage,
} from "../../api/library";
import type { Receipt, Target } from "../../api/revisions";
import { useTranslation, type TranslationFn } from "../../i18n";
import { AddMaterial, type RegistrationFailure } from "./AddMaterial";
import { Archive } from "./Archive";
import { StageDetail } from "./StageDetail";

import "./library.css";

interface Props {
  readonly libraryId: string;
  readonly taskId: string | undefined;
  readonly open?: boolean;
}

interface View {
  readonly group: Group;
  readonly stage?: string | undefined;
  readonly tracking?: string[];
  readonly revision: number;
}

function duration(seconds: number, t: TranslationFn): string {
  if (seconds >= 86_400) return t("library.daysLeft", { n: Math.ceil(seconds / 86_400) });
  if (seconds >= 3600) return t("library.hoursLeft", { n: Math.ceil(seconds / 3600) });
  return t("library.minutesLeft", { n: Math.ceil(seconds / 60) });
}

interface PanelProps {
  readonly view: View;
  readonly libraryId: string;
  readonly admitted: (receipt: Receipt) => void;
  readonly change: (group: Group, message: string, stage?: string) => void;
}

function StatusRow({ item, change }: {
  readonly item: LibraryItem;
  readonly change: PanelProps["change"];
}): React.JSX.Element {
  const { t } = useTranslation();
  const [error, setError] = useState<string>();
  const pending = item.state === "preparing";
  const failed = item.state === "failed";
  const cleanup = !pending && !failed;
  async function apply(): Promise<void> {
    try {
      if (failed) {
        await dismiss(item.operation_id);
        change("preparing", "");
      } else {
        const reply = await retryCleanup(item.operation_id);
        change("cleanup", t(reply.state === "discarding" ? "library.cleanupHint" : "library.cleaned"));
      }
    } catch (error_: unknown) { setError(reason(error_)); }
  }
  return (
    <div className="lib-card lib-row">
      <div>
        <strong>{t("library." + (cleanup ? "cleanup" : item.state))}</strong>
        {item.ordinal !== undefined && <span> · {t("library.unit", { n: item.ordinal + 1 })}</span>}
        <p className="lib-note">{item.operation_id} {item.reason}</p>
        {failed && <p>{t(item.reason === "READING_LIMIT_EXCEEDED"
          ? "library.readingLimit" : "library.resubmit")}</p>}
        {cleanup && <p>{t("library.cleanupHint")}</p>}
        {error && <p role="alert">{t("library.error", { reason: error })}</p>}
      </div>
      {!pending && <button type="button" onClick={() => { void apply(); }}>
        {t(failed ? "library.dismiss" : "library.retryCleanup")}
      </button>}
    </div>
  );
}

function Unconfirmed({ item, update, remove }: {
  readonly item: RegistrationFailure;
  readonly update: (failure: RegistrationFailure) => void;
  readonly remove: (id?: string) => void;
}): React.JSX.Element {
  const { t } = useTranslation();
  const [working, setWorking] = useState(false);
  async function retry(): Promise<void> {
    setWorking(true);
    try {
      remove(await submitStage(item.request, item.key));
    } catch (error_: unknown) {
      update({ ...item, code: reason(error_), retryable: canRetrySubmission(error_) });
      setWorking(false);
    }
  }
  return (
    <div className="lib-card lib-row">
      <div role="alert">
        <strong>{t("library.unconfirmed")} · {t("library.unit", { n: item.request.ordinal + 1 })}</strong>
        <p className="lib-note">{item.request.task_id} · {item.code}</p>
        <p>{t(item.retryable ? "library.retryItem" : "library.resubmit")}</p>
      </div>
      <div className="lib-row">
        {item.retryable && <button type="button" disabled={working}
          onClick={() => { void retry(); }}>{t("common.retry")}</button>}
        <button type="button" disabled={working} onClick={() => { remove(); }}>
          {t("library.dismiss")}
        </button>
      </div>
    </div>
  );
}

async function reloadPages(group: Group, depth: number): Promise<StagePage> {
  let page = await listStages(group);
  const items = [...page.items];
  for (let i = 1; i < depth && page.next_cursor; i++) {
    page = await listStages(group, page.next_cursor);
    items.push(...page.items);
  }
  return { items, next_cursor: page.next_cursor };
}

function Inbox({ view, change, libraryId, admitted }: PanelProps): React.JSX.Element {
  const { t, language } = useTranslation();
  const [page, setPage] = useState<StagePage>();
  const [selected, setSelected] = useState(view.stage);
  const [error, setError] = useState<string>();
  const [more, setMore] = useState(false);
  const pagination = useRef({ depth: 1, appending: false });
  const [counts, setCounts] = useState<Partial<Record<Group, string>>>({});
  const group = view.group;

  useEffect(() => {
    let closed = false;
    let timer: number | undefined;
    async function refresh(): Promise<void> {
      const depth = pagination.current.depth;
      const stale = (): boolean => closed || pagination.current.appending
        || pagination.current.depth !== depth;
      try {
        const pages = await Promise.all(groups.map(async (name) => ({
          name, result: await reloadPages(name, name === group ? depth : 1),
        })));
        if (stale()) return;
        const totals: Partial<Record<Group, string>> = {};
        for (const { name, result } of pages) {
          totals[name] = String(result.items.length) + (result.next_cursor ? "+" : "");
          if (group === name) {
            setPage(result);
            setSelected((current) => result.items.some((row) =>
              row.stage_id === current && row.can_preview)
              ? current : result.items.find((row) => row.can_preview)?.stage_id);
          }
        }
        setCounts(totals);
        setError(undefined);
      } catch (error_: unknown) {
        if (!stale()) {
          setPage(undefined);
          setError(reason(error_));
        }
      } finally {
        if (!closed) timer = globalThis.setTimeout(() => { void refresh(); }, 60_000);
      }
    }
    void refresh();
    return () => { closed = true; globalThis.clearTimeout(timer); };
  }, [group]);

  useEffect(() => {
    if (group !== "preparing") return;
    const ids = view.tracking?.length ? view.tracking : page?.items.filter((row) =>
      row.state === "preparing").map((row) => row.operation_id);
    if (!ids?.length) return;
    let stopped = false;
    let timer: number | undefined;
    async function check(tracked: string[]): Promise<void> {
      try {
        const states = await Promise.all(tracked.map((op) => operation(op)));
        if (stopped) return;
        if (states.every((row) => row.state !== "preparing")) {
          const failed = states.find((row) => row.state === "failed");
          const ready = states.find((row) => row.stage_id !== undefined);
          if (failed) change("preparing", t("library.failed"));
          else if (ready) change(ready.state === "isolated" ? "isolated" : "pending", "",
            ready.can_preview ? ready.stage_id : undefined);
          else change("preparing", "");
          return;
        }
        timer = globalThis.setTimeout(() => { void check(tracked); }, 1500);
      } catch (error_: unknown) {
        if (!stopped) setError(reason(error_));
      }
    }
    void check(ids);
    return () => { stopped = true; globalThis.clearTimeout(timer); };
  }, [change, group, page, t, view.tracking]);

  async function loadMore(): Promise<void> {
    if (!page?.next_cursor || pagination.current.appending) return;
    pagination.current.appending = true;
    setMore(true);
    try {
      const next = await listStages(group, page.next_cursor);
      pagination.current.depth++;
      setPage({ items: [...page.items, ...next.items], next_cursor: next.next_cursor });
      setError(undefined);
    } catch (error_: unknown) {
      setError(reason(error_));
    } finally {
      pagination.current.appending = false;
      setMore(false);
    }
  }

  const active = selected ?? page?.items.find((row) => row.can_preview)?.stage_id;
  const status = group === "preparing" || group === "cleanup";
  return (
    <>
      <nav className="lib-tabs" aria-label={t("library.inbox")}>
        {groups.map((name) => (
          <button type="button" key={name} aria-pressed={name === group}
            onClick={() => { change(name, ""); }}>
            {t("library." + name)} <small>{counts[name] ?? "–"}</small>
          </button>
        ))}
        <button type="button" className="lib-refresh" onClick={() => { change(group, ""); }}
          title={t("library.refresh")} aria-label={t("library.refresh")}>
          <svg width="17" height="17" aria-hidden="true" viewBox="0 0 24 24"
            stroke="currentColor" fill="none" strokeWidth="1.8">
            <path d="M20 4v6h-6m6 0a8 8 0 1 0-.4 5" />
          </svg>
        </button>
      </nav>
      {error && <p role="alert">{t("library.error", { reason: error })}</p>}
      {page === undefined && !error && <p role="status">{t("common.loading")}</p>}
      {page?.items.length === 0 && (
        <div className="lib-empty">
          <svg width="52" height="52" viewBox="0 0 48 48" fill="none"
            stroke="currentColor" strokeWidth="1.7" strokeLinejoin="round" aria-hidden="true">
            <path d="M11 22V6h20l6 6v10M30 6v7h7M17 17h13M17 22h8M10 21 5 31v11h38V31l-5-10" />
            <path d="M5 31h13l2 4h8l2-4h13" />
          </svg>
          <h2>{t("library.empty")}</h2>
          {group === "pending" && <p className="lib-note">{t("library.emptyHint")}</p>}
        </div>
      )}
      {page && page.items.length > 0 && (
        <div className={status ? "lib-stack" : "lib-columns"}>
          <div className="lib-stack lib-list">
            {page.items.map((row) => status ? (
              <StatusRow key={row.operation_id} item={row} change={change} />
            ) : (
              <button type="button" key={row.operation_id} className="lib-item"
                aria-pressed={row.stage_id === active} disabled={!row.can_preview}
                onClick={() => { setSelected(row.stage_id); }}>
                <span>{row.name ?? t("library.isolatedItem")}</span>
                <small>{t("library.expires", {
                  when: new Date(row.expires_at ?? "").toLocaleString(language, {
                    dateStyle: "medium", timeStyle: "short",
                  }),
                })}</small>
                <div className="lib-row">
                  {row.remaining_seconds !== undefined &&
                    <small>{t("library.remaining", { time: duration(row.remaining_seconds, t) })}</small>}
                  {row.expiring && <span className="lib-soon">{t("library.soon")}</span>}
                </div>
              </button>
            ))}
            {page.next_cursor && (
              <button type="button" disabled={more} onClick={() => { void loadMore(); }}>
                {t("library.more")}
              </button>
            )}
          </div>
          {!status && (active === undefined
            ? <p className="lib-note">{t(group === "isolated" ? "library.incomplete" : "library.noSelection")}</p>
            : <StageDetail key={active} id={active} changed={change}
                libraryId={libraryId} admitted={admitted} />)}
        </div>
      )}
    </>
  );
}

export function LibraryWorkbench({ libraryId, taskId, open = true }: Props): React.JSX.Element | undefined {
  const { t } = useTranslation();
  const [adding, setAdding] = useState(false);
  const [target, setTarget] = useState<Target | "first">();
  const archive = target !== undefined;
  const [message, setMessage] = useState("");
  const [failures, setFailures] = useState<RegistrationFailure[]>([]);
  const [view, setView] = useState<View>({ group: "pending", revision: 0 });
  const change = useCallback((group: Group, note: string, stage?: string) => {
    setMessage(note);
    setTarget(undefined);
    setView((old) => ({ group, stage, revision: old.revision + 1 }));
  }, []);

  function track(ids: string[]): void {
    setTarget(undefined);
    setView((old) => ({
      group: "preparing", revision: old.revision + 1,
      tracking: [...new Set([...(old.tracking ?? []), ...ids])],
    }));
  }

  // 切到任务页时卸载清单和预览，未确认的提交只留在当前资料库的组件内存中。
  if (!open && !adding && failures.length === 0) return undefined;
  return (
    <section className="lib lib-stack" hidden={!open}>
      <header className="lib-row">
        <div>
          <h1>{t("library.nav")}</h1>
          <p className="lib-note">{t(archive ? "library.archiveHint" : "library.hint")}</p>
        </div>
        {!adding && <div className="lib-row">
          <button type="button" onClick={() => {
            if (archive) change("pending", "");
            else { setTarget("first"); setMessage(""); }
          }}>{t(archive ? "library.inbox" : "library.archive")}</button>
          <button className="lib-primary" type="button"
          onClick={() => { setAdding(true); setMessage(""); }}>
          <span aria-hidden="true">＋</span> {t("library.add")}
          </button>
        </div>}
      </header>
      {message && <p className={view.group === "preparing" && !archive
        ? "lib-warning" : "lib-message"} role="status">{message}</p>}
      {!adding && failures.map((item) => (
        <Unconfirmed key={item.key} item={item}
          update={(next) => {
            setFailures((old) => old.map((row) => row.key === next.key ? next : row));
          }}
          remove={(id) => {
            setFailures((old) => old.filter((row) => row.key !== item.key));
            setMessage("");
            if (id) track([id]);
          }} />
      ))}
      {adding ? (
        <AddMaterial taskId={taskId} cancel={() => { setAdding(false); }}
          submitted={(ids, failed) => {
            setAdding(false);
            setFailures((old) => [...old, ...failed]);
            setMessage(failed.length === 0 ? t("library.submitted", { n: ids.length })
              : t("library.batchFail", { done: ids.length, failed: failed.length }));
            track(ids);
          }} />
      ) : open && (
        archive ? <Archive key={view.revision} target={target} libraryId={libraryId}
          changed={(result) => {
            setTarget("first");
            setView((old) => ({ group: "pending", revision: old.revision + 1 }));
            setMessage(result.state === "deleted"
              ? t("library.removed", { n: result.shared_objects }) : t("library.removing"));
          }}
          navigate={(next) => { setTarget(next); setMessage(""); }} /> :
        <Inbox key={view.revision} view={view} change={change} libraryId={libraryId}
          admitted={(receipt) => {
            setTarget(receipt);
            setMessage(t(receipt.reused ? "library.reused" : "library.saved"));
          }} />
      )}
    </section>
  );
}
