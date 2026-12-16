/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 */

import { useCallback, useEffect, useRef, useState } from "react";

import { ApiError } from "../../api/client";
import {
  canKeepPage, canRetrySubmission, discard, dismiss, exportStage, groups, newKey, operation, reason,
  retryCleanup, submitStage,
  type Group, type LibraryItem,
} from "../../api/library";
import { admit, deleteSource, type Removal, type Target } from "../../api/revisions";
import { useTranslation, type TranslationFn } from "../../i18n";
import { AddMaterial, type RegistrationFailure } from "./AddMaterial";
import { Archive, type ArchiveSelection } from "./Archive";
import type { BackupState } from "./LibraryBackup";
import { StageDetail, type StageDecision } from "./StageDetail";
import { currentPage, stagePage, watchPage, type TimedPage } from "./stageTime";
import { StopReading, stopsReading, type ReadingScope } from "./useReadingError";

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
  readonly removing: readonly string[];
  readonly onNavigate: () => void;
  readonly submit: (decision: StageDecision) => void;
  readonly decisions: PendingDecision[];
  readonly change: (group: Group, message: string, stage?: string) => void;
}

interface PendingDecision {
  readonly request: StageDecision;
  readonly working: boolean;
}

interface PendingRemoval {
  readonly request: Target;
  readonly key: string;
  readonly working: boolean;
}

interface PendingRegistration extends RegistrationFailure {
  readonly working?: boolean;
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
  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  async function apply(): Promise<void> {
    try {
      if (failed) {
        await dismiss(item.operation_id);
        if (mounted.current) change("preparing", "");
      } else {
        const reply = await retryCleanup(item.operation_id);
        if (mounted.current) {
          change("cleanup", t(reply.state === "discarding" ? "library.cleanupHint" : "library.cleaned"));
        }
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

function Unconfirmed({ item, retry, remove }: {
  readonly item: PendingRegistration;
  readonly retry: () => void;
  readonly remove: () => void;
}): React.JSX.Element {
  const { t } = useTranslation();
  return (
    <div className="lib-card lib-row">
      <div role="alert">
        <strong>{t("library.unconfirmed")} · {t("library.unit", { n: item.request.ordinal + 1 })}</strong>
        <p className="lib-note">{item.request.task_id} · {item.code}</p>
        <p>{t(item.retryable ? "library.retryItem" : "library.resubmit")}</p>
      </div>
      <div className="lib-row">
        {item.retryable && <button type="button" disabled={item.working}
          onClick={retry}>{t(item.working ? "library.working" : "common.retry")}</button>}
        <button type="button" disabled={item.working} onClick={remove}>
          {t("library.dismiss")}
        </button>
      </div>
    </div>
  );
}

async function reloadPages(
  group: Group, depth: number, target: string | undefined, stale: () => boolean,
  first?: TimedPage,
): Promise<TimedPage & { depth: number }> {
  let page = first ?? await stagePage(group);
  const items = [...page.items];
  let loaded = 1;
  // 新记录可将仍可见的选择推到更深页，按新游标继续定位。
  let seeking = target !== undefined && !items.some((row) => row.stage_id === target);
  while ((loaded < depth || seeking) && page.next_cursor && !stale()) {
    page = await stagePage(group, page.next_cursor);
    items.push(...page.items);
    loaded++;
    if (seeking && page.items.some((row) => row.stage_id === target)) seeking = false;
  }
  return { items, next_cursor: page.next_cursor, depth: loaded };
}

function Inbox({ view, change, libraryId, submit, decisions, onNavigate, removing }: PanelProps): React.JSX.Element {
  const { t, language } = useTranslation();
  const [page, setPage] = useState<TimedPage>();
  const [selected, setSelected] = useState(view.stage);
  const [error, setError] = useState<string>();
  const [more, setMore] = useState(false);
  const pagination = useRef({ depth: 1, appending: false, target: view.stage });
  const downloading = useRef<string | undefined>(undefined);
  const [counts, setCounts] = useState<Partial<Record<Group, string>>>({});
  const group = view.group;

  useEffect(() => {
    if (!page) return;
    return watchPage(page, () => {
      const updated = currentPage(page);
      const target = pagination.current.target;
      if (target && page.items.some((row) => row.stage_id === target)
          && !updated.items.some((row) => row.stage_id === target)) {
        change("cleanup", t("library.expired"));
      } else setPage((old) => old === page ? updated : old);
    });
  }, [change, page, t]);

  useEffect(() => {
    let closed = false;
    let timer: number | undefined;
    async function refresh(): Promise<void> {
      // 翻页失败或改选后又选回，深度和目标都可能与请求发出时相同。
      const start = pagination.current;
      const { depth, target } = start;
      const stale = (): boolean => closed || pagination.current !== start
        || (target !== undefined && downloading.current === target);
      // 每个分组都处理自己的错误。拒读先撤页，后到的网络错误不能把它覆盖。
      function failed(error_: unknown): undefined {
        if (closed || pagination.current !== start) return;
        if (!canKeepPage(error_)) {
          pagination.current = { ...start };
          setPage(undefined);
        } else if (stale()) return;
        setError(reason(error_));
      }
      try {
        if (start.appending || stale()) return;
        const load = async (name: Group) => ({
          name, result: await reloadPages(name, name === group ? depth : 1,
            name === group ? target : undefined, stale),
        });
        const results = await Promise.all(groups.map((name) => load(name).catch(failed)));
        const pages = results.filter((entry) => entry !== undefined);
        if (stale() || pages.length !== groups.length) return;
        // 其他窗口可在详情轮询前完成导出。原目标消失时先检查唯一可迁入的可读分组。
        const current = pages.find(({ name }) => name === group)?.result;
        if (group === "pending" && target && !current?.items.some((row) => row.stage_id === target)) {
          const first = pages.find(({ name }) => name === "exported")?.result;
          const exported = await reloadPages("exported", 1, target, stale, first);
          if (stale()) return;
          if (currentPage(exported).items.some((row) => row.stage_id === target && row.can_preview)) {
            change("exported", "", target);
            return;
          }
        }
        const totals: Partial<Record<Group, string>> = {};
        for (const { name, result: received } of pages) {
          const result = currentPage(received);
          totals[name] = String(result.items.length) + (result.next_cursor ? "+" : "");
          if (group === name) {
            setPage(result);
            const next = result.items.some((row) => row.stage_id === target && row.can_preview)
              ? target : result.items.find((row) => row.can_preview)?.stage_id;
            pagination.current = { depth: received.depth, appending: false, target: next };
            setSelected(next);
          }
        }
        setCounts(totals);
        setError(undefined);
      } catch (error_: unknown) {
        failed(error_);
      } finally {
        if (!closed) timer = globalThis.setTimeout(() => { void refresh(); }, 60_000);
      }
    }
    void refresh();
    return () => { closed = true; globalThis.clearTimeout(timer); };
  }, [change, group]);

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
          else if (ready && (ready.state === "pending" || ready.state === "isolated" || ready.state === "exported")) {
            change(ready.state, "", ready.can_preview ? ready.stage_id : undefined);
          } else change("preparing", "");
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
    pagination.current = { ...pagination.current, appending: true };
    setMore(true);
    try {
      const next = await stagePage(group, page.next_cursor);
      pagination.current = { ...pagination.current, depth: pagination.current.depth + 1 };
      setPage((old) => old && currentPage({ items: [...old.items, ...next.items], next_cursor: next.next_cursor }));
      setError(undefined);
    } catch (error_: unknown) {
      if (!canKeepPage(error_)) setPage(undefined);
      setError(reason(error_));
    } finally {
      pagination.current = { ...pagination.current, appending: false };
      setMore(false);
    }
  }

  async function download(stage: string): Promise<void> {
    downloading.current = stage;
    try {
      await exportStage(stage);
    } finally {
      if (downloading.current === stage) downloading.current = undefined;
    }
  }

  const active = page?.items.find((row) => row.stage_id === selected && row.can_preview)?.stage_id
    ?? page?.items.find((row) => row.can_preview)?.stage_id;
  const waiting = decisions.find(({ request }) => request.item.stage_id === active)?.request;
  const discarding = waiting !== undefined && "discard" in waiting;
  const status = group === "preparing" || group === "cleanup";
  return (
    <>
      <nav className="lib-tabs" aria-label={t("library.inbox")} onClickCapture={onNavigate}>
        {groups.map((name) => (
          <button type="button" key={name} aria-pressed={name === group}
            onClick={() => { change(name, ""); }}>
            {t("library." + name)} <small>{name === group && page
              ? String(page.items.length) + (page.next_cursor ? "+" : "") : counts[name] ?? "–"}</small>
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
      {page?.items.length === 0 && !page.next_cursor && (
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
      {page && (page.items.length > 0 || page.next_cursor) && (
        <div className={status ? "lib-stack" : "lib-columns"}>
          <div className="lib-stack lib-list">
            {page.items.map((row) => status ? (
              <StatusRow key={row.operation_id} item={row} change={change} />
            ) : (
              <button type="button" key={row.operation_id} className="lib-item"
                aria-pressed={row.stage_id === active} disabled={!row.can_preview}
                onClick={() => {
                  if (active !== row.stage_id) onNavigate();
                  pagination.current = { ...pagination.current, target: row.stage_id };
                  setSelected(row.stage_id);
                }}>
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
          {!status && !discarding && (active === undefined
            ? <p className="lib-note">{t(group === "isolated" ? "library.incomplete" : "library.noSelection")}</p>
            : <StageDetail key={active} id={active} changed={change} download={download}
                libraryId={libraryId} submit={submit} onAction={onNavigate} removing={removing}
                awaitingReceipt={waiting !== undefined} />)}
        </div>
      )}
    </>
  );
}

export function LibraryWorkbench({ libraryId, taskId, open = true }: Props): React.JSX.Element | undefined {
  const { t } = useTranslation();
  const [adding, setAdding] = useState(false);
  const [target, setTarget] = useState<ArchiveSelection>();
  const archive = target !== undefined;
  const [message, setMessage] = useState("");
  const [blocked, setBlocked] = useState<string>();
  const [failures, setFailures] = useState<PendingRegistration[]>([]);
  const [decisions, setDecisions] = useState<PendingDecision[]>([]);
  const [removals, setRemovals] = useState<PendingRemoval[]>([]);
  const [archiveVersion, setArchiveVersion] = useState(0);
  // 删源会使阅读游标失效，独立备份的回执不随来源清单重置。
  const [backup, setBackup] = useState<BackupState>({ working: false });
  const [view, setView] = useState<View>({ group: "pending", revision: 0 });
  // 后台轮询不算用户改选。切换文档、分组或操作新表单后，旧回执只能更新提示。
  const interaction = useRef(0);
  const interacted = (): void => { interaction.current++; };
  useEffect(() => { interaction.current++; }, [open]);
  const change = useCallback((group: Group, note: string, stage?: string) => {
    setBlocked(undefined);
    setMessage(note);
    setTarget(undefined);
    setView((old) => ({ group, stage, revision: old.revision + 1 }));
  }, []);

  function track(ids: string[]): void {
    interacted();
    setBlocked(undefined);
    setTarget(undefined);
    setView((old) => ({
      group: "preparing", revision: old.revision + 1,
      tracking: [...new Set([...(old.tracking ?? []), ...ids])],
    }));
  }

  function forget(key: string): void {
    setFailures((old) => old.filter((row) => row.key !== key));
  }

  function actionFailure(error: unknown, started: number, scope: ReadingScope): { code: string; stop: boolean } {
    const code = reason(error);
    const stop = started === interaction.current && stopsReading(code, scope);
    if (stop) setBlocked(code);
    return { code, stop };
  }

  async function retryRegistration(item: PendingRegistration): Promise<void> {
    if (item.working) return;
    interacted();
    const started = interaction.current;
    const update = (next: PendingRegistration): void => {
      setFailures((old) => old.map((row) => row.key === item.key ? next : row));
    };
    update({ ...item, working: true });
    try {
      const id = await submitStage(item.request, item.key);
      forget(item.key);
      if (started === interaction.current) {
        setMessage("");
        track([id]);
      } else {
        setMessage(t("library.earlierDecision", { id, message: t("library.submitted", { n: 1 }) }));
      }
    } catch (error_: unknown) {
      const { code } = actionFailure(error_, started, "operation");
      update({ ...item, working: false, code, retryable: canRetrySubmission(error_) });
    }
  }

  function removed(result: Removal): void {
    setTarget((current) => typeof current === "object" && current.source_id === result.source_id ?
      "first" : current);
    setArchiveVersion((version) => version + 1);
    setMessage(result.state === "deleted"
      ? t("library.removed", { n: result.shared_objects }) : t("library.removing"));
  }

  function remove(request: Target, key = newKey()): void {
    interacted();
    const started = interaction.current;
    setRemovals((old) => [...old.filter((row) => row.key !== key), { request, key, working: true }]);
    const finish = (): void => { setRemovals((old) => old.filter((row) => row.key !== key)); };
    void deleteSource(request, key).then((result) => {
      finish();
      if (started === interaction.current && blocked && stopsReading(blocked, "operation")) {
        setBlocked(undefined);
      }
      removed(result);
    }).catch((error_: unknown) => {
      const { code, stop } = actionFailure(error_, started, "operation");
      if (canRetrySubmission(error_)) {
        setRemovals((old) => old.map((row) => row.key === key ? { request, key, working: false } : row));
      } else {
        finish();
        setArchiveVersion((version) => version + 1);
        if (!stop) setMessage(t("library.error", { reason: code }));
      }
    });
  }

  // 预览与列表都可能先于回执失效。保留用户确认过的请求，不再根据当前预览重做选择。
  function submit(request: StageDecision): void {
    const { item, key } = request;
    interacted();
    const started = interaction.current;
    setDecisions((old) => [...old.filter((row) => row.request.key !== key), { request, working: true }]);
    const finish = (): void => { setDecisions((old) => old.filter((row) => row.request.key !== key)); };
    const late = (message: string): void => {
      setMessage(t("library.earlierDecision", { id: item.operation_id, message }));
    };
    async function send(): Promise<void> {
      if ("discard" in request) {
        const result = await discard(item.stage_id, key);
        if (result.operation_id !== item.operation_id ||
            (result.state !== "discarding" && result.state !== "deleted")) {
          throw new ApiError("丢弃回执与操作不符", { kind: "parse" });
        }
        const cleaning = result.state === "discarding";
        const note = t(cleaning ? "library.cleanupHint" : "library.discarded");
        if (started === interaction.current) change(cleaning ? "cleanup" : "pending", note);
        else late(note);
      } else {
        const receipt = await admit(item, request.choice, request.hashes, key);
        const note = t(receipt.reused ? "library.reused" : "library.saved");
        if (started === interaction.current) {
          setBlocked(undefined);
          setTarget(receipt);
          setArchiveVersion((version) => version + 1);
          setMessage(note);
        } else late(note);
      }
    }
    void send().then(finish).catch((error_: unknown) => {
      const { code, stop } = actionFailure(error_, started, "item");
      if (canRetrySubmission(error_)) {
        setDecisions((old) => old.map((row) => row.request.key === key ? { request, working: false } : row));
      } else {
        finish();
        if (started !== interaction.current) late(t("library.error", { reason: code }));
        else if (code === "STAGE_EXPIRED") change("cleanup", t("library.expired"));
        else if (!stop) setMessage(t("library.error", { reason: code }));
      }
    });
  }

  // 切到任务页时卸载清单和预览，未确认的提交只留在当前资料库的组件内存中。
  if (!open && !adding && failures.length === 0) return undefined;
  const removing = removals.map((row) => row.request.source_id);
  return (
    <section className="lib lib-stack" hidden={!open} onChangeCapture={interacted}>
      <header className="lib-row">
        <div>
          <h1>{t("library.nav")}</h1>
          <p className="lib-note">{t(archive ? "library.archiveHint" : "library.hint")}</p>
        </div>
        {!adding && <div className="lib-row" onClickCapture={interacted}>
          <button type="button" onClick={() => {
            if (archive) change("pending", "");
            else { setBlocked(undefined); setTarget("first"); setMessage(""); }
          }}>{t(archive ? "library.inbox" : "library.archive")}</button>
          <button className="lib-primary" type="button"
          onClick={() => { setAdding(true); setMessage(""); }}>
          <span aria-hidden="true">＋</span> {t("library.add")}
          </button>
        </div>}
      </header>
      {message && <p className={view.group === "preparing" && !archive
        ? "lib-warning" : "lib-message"} role="status">{message}</p>}
      {removals.map(({ request, key, working }) => (
        <section key={key} className="lib-card lib-row">
          {working ? <p role="status">{t("library.working")}</p> : <>
            <p role="alert" className="lib-warning">
              {t("library.removalUnconfirmed", { id: request.source_id })}
            </p>
            <button type="button" onClick={() => { remove(request, key); }}>{t("common.retry")}</button>
          </>}
        </section>
      ))}
      {decisions.map(({ request, working }) => (
        <section className="lib-card lib-row lib-admission" key={request.key}>
          {"discard" in request ? (
            <p className="lib-warning" role={working ? "status" : "alert"}>
              {t(working ? "library.discarding" : "library.discardUnconfirmed", { id: request.item.operation_id })}
            </p>
          ) : <div>
            <small>{t("library.version", { id: request.choice.snapshot.slice(0, 10) })} · {request.item.operation_id}</small>
            {!working && <p className="lib-warning" role="alert">{t("library.lostReply")}</p>}
          </div>}
          <button type="button" disabled={working} onClick={() => { submit(request); }}>
            {t(working ? "library.working" : ("discard" in request ? "common.confirm" : "library.confirmAdmission"))}
          </button>
        </section>
      ))}
      {!adding && failures.map((item) => (
        <Unconfirmed key={item.key} item={item}
          retry={() => { void retryRegistration(item); }} remove={() => { forget(item.key); }} />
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
      ) : open && (blocked ? <div className="lib-card lib-row">
        <p role="alert">{t("library.error", { reason: blocked })}</p>
        <button type="button" onClick={() => {
          interacted();
          // 已消失的固定版不能反复请求，也不能默认为用户打开别的资料。
          if (archive && blocked === "LIBRARY_NOT_FOUND") setTarget("list");
          setBlocked(undefined);
        }}>{t("library.refresh")}</button>
      </div> : <StopReading.Provider value={setBlocked}>
        {archive ? <Archive version={archiveVersion} target={target} libraryId={libraryId}
          backup={backup} updateBackup={setBackup} onAction={interacted}
          changed={removed} remove={remove} removing={removing}
          navigate={(next) => { interacted(); setTarget(next); setMessage(""); }} /> :
        <Inbox key={view.revision} view={view} change={change} libraryId={libraryId} removing={removing}
          decisions={decisions} submit={submit} onNavigate={interacted} />}
      </StopReading.Provider>)}
    </section>
  );
}
