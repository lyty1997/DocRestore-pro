/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 */

import { useEffect, useRef, useState } from "react";

import { getTaskResults, listTasks } from "../../api/client";
import { newKey, reason, submitFile, submitStage } from "../../api/library";
import type { TaskListItem, TaskResultResponse } from "../../api/schemas";
import { useTranslation } from "../../i18n";

interface Props {
  readonly taskId: string | undefined;
  readonly cancel: () => void;
  readonly submitted: (ids: string[], failed: number) => void;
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
  const [page, setPage] = useState(1);
  const [more, setMore] = useState(false);
  const [results, setResults] = useState<TaskResultResponse[]>([]);
  const [failure, setFailure] = useState<string>();
  useEffect(() => {
    let closed = false;
    void listTasks({ page, page_size: 40 }).then((data) => {
      if (closed) return;
      const rows = data.tasks.filter((item) =>
        ["completed", "failed"].includes(item.status) && item.result_count > 0);
      setTasks((old) => [...old, ...rows.filter((row) =>
        !old.some((task) => task.task_id === row.task_id))]);
      setMore(page * data.page_size < data.total);
    }).catch((error: unknown) => { if (!closed) setFailure(reason(error)); });
    return () => { closed = true; };
  }, [page]);
  useEffect(() => {
    if (!current) return;
    let closed = false;
    void getTaskResults(current).then((data) => {
      if (!closed) setResults(data.results);
    }).catch((error: unknown) => { if (!closed) setFailure(reason(error)); });
    return () => { closed = true; };
  }, [current]);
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
      {more && <button type="button" onClick={() => { setPage(page + 1); }}>{t("library.more")}</button>}
      {failure !== undefined && <p role="alert">{t("library.error", { reason: failure })}</p>}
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
      const options = { retention_days: retention, batch_id: newKey() };
      if (mode === "result") {
        const ids: string[] = [];
        let failure: unknown;
        // 同一输出前缀逐项处理。每项有独立回执，失败项不重交成功的兄弟项。
        for (const index of indices) {
          try {
            ids.push(await submitStage({
              ...options, kind: "task_result", task_id: selected,
              result_index: index, ordinal: index,
            }, newKey()));
          } catch (error_: unknown) {
            failure = error_;
          }
        }
        if (ids.length === 0) throw failure;
        submitted(ids, indices.length - ids.length);
      } else {
        const item = mode === "file" && input
          ? { kind: "upload", ...await submitFile(input, encoding) }
          : { kind: "text", format, body, name: name.trim() || t("library.note") };
        submitted([await submitStage({ ...options, ...item }, newKey())], 0);
      }
    } catch (error_: unknown) {
      setError(t("library.error", { reason: reason(error_) }));
    } finally {
      busy.current = false;
      setWorking(false);
    }
  }

  return (
    <form className="lib-card lib-add" onSubmit={(event) => {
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
              onClick={() => { setMode(key); setError(undefined); }}>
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
