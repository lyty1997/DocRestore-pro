/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 */

import { useEffect, useRef, useState } from "react";

import { getTaskResults, listTasks } from "../../api/client";
import { canRetrySubmission, newKey, reason, submitFile, submitStage } from "../../api/library";
import type { TaskListItem, TaskResultResponse } from "../../api/schemas";
import { useTranslation } from "../../i18n";

interface Props {
  readonly taskId: string | undefined;
  readonly cancel: () => void;
  readonly submitted: (ids: string[], failed: RegistrationFailure[]) => void;
}

export interface RegistrationFailure {
  readonly key: string;
  readonly request: {
    readonly kind: "task_result";
    readonly task_id: string;
    readonly result_index: number;
    readonly ordinal: number;
    readonly batch_id: string;
    readonly retention_days: number;
  };
  readonly code: string;
  readonly retryable: boolean;
}

type Mode = "paste" | "file" | "result";

interface TaskProps {
  readonly current: string | undefined;
  readonly choose: (taskId: string) => void;
  readonly indices: readonly number[];
  readonly select: (items: number[]) => void;
}

function TaskPicker({ current, choose, indices, select }: TaskProps): React.JSX.Element {
  const { t, language } = useTranslation();
  const [tasks, setTasks] = useState<TaskListItem[]>([]);
  const [query, setQuery] = useState({ page: 1 });
  const [more, setMore] = useState(false);
  const [listFailure, setListFailure] = useState<string>();
  const [results, setResults] = useState<TaskResultResponse[]>([]);
  const [failure, setFailure] = useState<string>();
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let closed = false;
    void listTasks({ page: query.page, page_size: 40 }).then((data) => {
      if (closed) return;
      const rows = data.tasks.filter((item) =>
        ["completed", "failed"].includes(item.status) && item.result_count > 0);
      setTasks((old) => [...old, ...rows.filter((row) =>
        !old.some((task) => task.task_id === row.task_id))]);
      setMore(query.page * data.page_size < data.total);
    }).catch((error: unknown) => { if (!closed) setListFailure(reason(error)); });
    return () => { closed = true; };
  }, [query]);
  useEffect(() => {
    if (!current) return;
    let closed = false;
    void getTaskResults(current).then((data) => {
      if (!closed) setResults(data.results);
    }).catch((error: unknown) => { if (!closed) setFailure(reason(error)); });
    return () => { closed = true; };
  }, [current, attempt]);
  return (
    <div className="lib-stack">
      <label>{t("library.chooseTask")}
        <select value={current ?? ""} onChange={(event) => {
          setResults([]);
          setFailure(undefined);
          choose(event.target.value);
          select([]);
        }}>
          <option value="" disabled>{t("library.chooseTask")}</option>
          {current && !tasks.some((task) => task.task_id === current) &&
            <option value={current}>{current}</option>}
          {tasks.map((task) => (
            <option key={task.task_id} value={task.task_id}>
              {new Date(task.created_at).toLocaleString(language)}
              {" · "}{task.image_dir.split(/[/\\]/u).at(-1)}
              {" · "}{task.task_id.slice(0, 8)}
            </option>
          ))}
        </select>
      </label>
      <p className="lib-note">{t("library.savedOnly")}</p>
      {listFailure !== undefined && <p role="alert">{t("library.error", { reason: listFailure })}</p>}
      {(more || listFailure !== undefined) && <button type="button" onClick={() => {
        setMore(false);
        setListFailure(undefined);
        setQuery({ page: more ? query.page + 1 : query.page });
      }}>{t(more ? "library.more" : "common.retry")}</button>}
      {failure !== undefined && <>
        <p role="alert">{t("library.error", { reason: failure })}</p>
        <button type="button" onClick={() => {
          setFailure(undefined);
          setAttempt(attempt + 1);
        }}>{t("common.retry")}</button>
      </>}
      {results.length > 0 && (
        <fieldset className="lib-options">
          <legend>{t("library.chooseItems")}</legend>
          {results.map((result, index) => (
            <label key={index}>
              <input type="checkbox" checked={indices.includes(index)} disabled={!!result.error}
                onChange={(event) => {
                  select(event.target.checked
                    ? [...indices, index]
                    : indices.filter((number) => number !== index));
                }} />
              {[result.doc_title, result.doc_dir].find(Boolean) ?? t("library.unit", { n: index + 1 })}
              {result.error && " · " + t("library.unavailable")}
            </label>
          ))}
        </fieldset>
      )}
    </div>
  );
}

export function AddMaterial({ taskId, cancel, submitted }: Props): React.JSX.Element {
  const { t } = useTranslation();
  const [mode, setMode] = useState<Mode>(taskId ? "result" : "paste");
  const [days, setDays] = useState("30");
  const [name, setName] = useState("");
  const [body, setBody] = useState("");
  const [format, setFormat] = useState("markdown");
  const [encoding, setEncoding] = useState("");
  const [selected, choose] = useState(taskId);
  const [indices, select] = useState<number[]>([]);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState<string>();
  const file = useRef<HTMLInputElement>(null);
  const busy = useRef(false);
  // 仅保存在表单生命周期内。服务端可能已认领上传，即使客户端没收到操作 ID。
  const pending = useRef<{ request: object; key: string } | undefined>(undefined);

  function resetRequest(): void {
    pending.current = undefined;
    setError(undefined);
  }

  async function submit(): Promise<void> {
    if (busy.current) return;
    const retention = Number(days);
    const input = file.current?.files?.[0];
    if (!Number.isSafeInteger(retention) || retention < 1 ||
        (mode === "result" && (!selected || indices.length === 0)) ||
        (mode === "paste" && !body.trim()) ||
        (mode === "file" && !input)) {
      setError(t("library.invalid"));
      return;
    }
    busy.current = true;
    setError(undefined);
    setWorking(true);
    try {
      if (mode === "result" && selected) {
        const batch = newKey();
        const ids: string[] = [];
        const failures: RegistrationFailure[] = [];
        // 同一输出前缀逐项处理。每项有独立回执，失败项不重交成功的兄弟项。
        for (const index of indices) {
          const key = newKey();
          const request: RegistrationFailure["request"] = {
            retention_days: retention, batch_id: batch, kind: "task_result",
            task_id: selected, result_index: index, ordinal: index,
          };
          try {
            ids.push(await submitStage(request, key));
          } catch (error_: unknown) {
            failures.push({ request, key, code: reason(error_), retryable: canRetrySubmission(error_) });
          }
        }
        submitted(ids, failures);
      } else {
        if (!pending.current) {
          const item = mode === "file" && input
            ? { kind: "upload", ...await submitFile(input, encoding) }
            : { kind: "text", format, body, name: name.trim() || t("library.note") };
          pending.current = {
            key: newKey(), request: { ...item, retention_days: retention, batch_id: newKey() },
          };
        }
        const { request, key } = pending.current;
        const id = await submitStage(request, key);
        pending.current = undefined;
        submitted([id], []);
      }
    } catch (error_: unknown) {
      setError(t("library.error", { reason: reason(error_) }));
    } finally {
      busy.current = false;
      setWorking(false);
    }
  }

  return (
    <form className="lib-card lib-add" onChange={resetRequest} onSubmit={(event) => {
      event.preventDefault();
      void submit();
    }}>
      <div className="lib-row">
        <h2>{t("library.new")}</h2>
        <button type="button" disabled={working} onClick={cancel}>{t("common.cancel")}</button>
      </div>
      <fieldset disabled={working} className="lib-stack">
        <div className="lib-segment">
          {(["paste", "file", "result"] as const).map((key) => (
            <button type="button" key={key} aria-pressed={key === mode}
              onClick={() => { if (key !== mode) { resetRequest(); select([]); setMode(key); } }}>
              {t("library." + key)}
            </button>
          ))}
        </div>
        {mode === "paste" && (
          <>
            <div className="lib-fields">
              <label>{t("library.name")}
                <input maxLength={240} value={name} placeholder={t("library.note")}
                  onChange={(event) => { setName(event.target.value); }} />
              </label>
              <label>{t("library.body")}
                <select value={format} onChange={(event) => { setFormat(event.target.value); }}>
                  <option value="markdown">Markdown</option>
                  <option value="txt">TXT</option>
                </select>
              </label>
            </div>
            <textarea value={body} rows={7} aria-label={t("library.bodyHint")}
              placeholder={t("library.bodyHint")}
              onChange={(event) => { setBody(event.target.value); }} />
          </>
        )}
        {mode === "file" && (
          <>
            <div className="lib-fields">
              <label>{t("library.file")}<input type="file" ref={file} accept=".md,.markdown,.txt" /></label>
              <label>{t("library.encoding")}
                <select value={encoding} onChange={(event) => { setEncoding(event.target.value); }}>
                  <option value="">{t("library.automatic")}</option>
                  {["utf8", "gb18030", "utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be"]
                    .map((value) => <option key={value} value={value}>{value.toUpperCase()}</option>)}
                </select>
              </label>
            </div>
            <p className="lib-note">{t("library.fileHint")}</p>
          </>
        )}
        {mode === "result" && (
          <TaskPicker current={selected} choose={choose} indices={indices} select={select} />
        )}
        <div className="lib-row lib-bottom">
          <label>{t("library.days")}
            <input type="number" value={days} required min="1" step="1"
              onChange={(event) => { setDays(event.target.value); }} />
          </label>
          <span className="lib-note">{t("library.expiryHint")}</span>
          <button className="lib-primary" type="submit">
            {t(working ? "library.working" : "library.submit")}
          </button>
        </div>
      </fieldset>
      {error && <p role="alert">{error}</p>}
    </form>
  );
}
