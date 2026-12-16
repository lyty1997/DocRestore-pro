/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 */

import { useEffect, useMemo, useState } from "react";

import { newKey, type Material, type Preview } from "../../api/library";
import { choose, compare, type Admission, type Choice, type Comparison } from "../../api/revisions";
import { useTranslation } from "../../i18n";
import { useEntries } from "./useEntries";
import { useReadingError } from "./useReadingError";

interface Props {
  readonly item: Preview;
  readonly libraryId: string;
  readonly removing: readonly string[];
  readonly submit: (decision: Admission) => void;
  readonly cancel: () => void;
}

function toggle(ids: string[], value: string): string[] {
  return ids.includes(value) ? ids.filter((id) => id !== value) : [...ids, value];
}

function independent(assets: Material[], selected: string[]): string[] {
  const originals = new Set(assets.filter((a) => a.ref.role === "original" &&
    selected.includes(a.ref.id) && a.retainable).map((a) => a.ref.id));
  return assets.filter((a) => a.retainable && selected.includes(a.ref.id) &&
    (a.requires_original === null || originals.has(a.requires_original))).map((a) => a.ref.id);
}

interface ReviewProps extends Pick<Props, "item" | "submit" | "cancel"> {
  readonly choice: Choice;
}

function Review({ choice, item, submit, cancel }: ReviewProps): React.JSX.Element {
  const { t } = useTranslation();
  const report = useReadingError();
  const [comparison, setComparison] = useState<Comparison>();
  const [error, setError] = useState<string>();
  const [agreed, setAgreed] = useState(false);

  useEffect(() => {
    let closed = false;
    void compare(item.stage_id, choice).then((result) => {
      if (!closed) setComparison(result);
    }).catch((error_: unknown) => {
      if (!closed) setError(report(error_));
    });
    return () => { closed = true; };
  }, [choice, item.stage_id, report]);

  const same = comparison?.same_hashes ?? [];
  const allowed = comparison !== undefined && (same.length === 0 || agreed);
  function confirm(): void {
    if (!allowed) return;
    submit({
      item: { stage_id: item.stage_id, operation_id: item.operation_id },
      choice, hashes: same, key: newKey(),
    });
  }
  return (
    <div className="lib-stack">
      {comparison && choice.intent === "append" && (
        <p className="lib-warning" role="status">{comparison.reuse ? t("library.reuse") :
          t("library.changes", { list: comparison.changed.map((key) => t("library.diff." + key)).join(" · ") })}
        </p>
      )}
      {same.length > 0 && <label className="lib-option lib-warning">
        <input type="checkbox" checked={agreed}
          onChange={(event) => { setAgreed(event.target.checked); }} />
        <span>{t("library.sharedBytes")} {same.map((hash) => hash.slice(0, 10)).join(" · ")}</span>
      </label>}
      {error && <p role="alert">{t("library.error", { reason: error })}</p>}
      <div className="lib-row">
        <button type="button" onClick={cancel}>{t("common.cancel")}</button>
        <button className="lib-primary" type="button" disabled={!allowed} onClick={confirm}>
          {t("library.confirmAdmission")}
        </button>
      </div>
    </div>
  );
}

export function AdmissionForm({ item, libraryId, removing, cancel, submit }: Props): React.JSX.Element {
  const { t } = useTranslation();
  const { page, error, more, loading, retry } = useEntries(libraryId);
  const assets = useMemo(() => item.units.flatMap((unit) => unit.assets), [item.units]);
  const originals = assets.filter((a) => a.retainable && a.ref.role === "original");
  const [ids, setIds] = useState(() => independent(assets, assets.filter((a) =>
    a.ref.role === "original" || a.ref.role === "attachment").map((a) => a.ref.id)));
  const [collections, setCollections] = useState<string[]>([]);
  const [source, setSource] = useState("");
  // 清单可能先于删除送达。晚到的删除回执不能让当前表单中的旧来源重新可选。
  const [excluded] = useState(removing);
  const available = useMemo(() => page?.items.filter((row) => !excluded.includes(row.source_id)), [excluded, page]);
  const prior = available?.find((row) => row.source_id === source);
  const missing = (source !== "" && prior === undefined) ||
    collections.some((id) => !page?.collections.some((row) => row.id === id));
  const choice = useMemo(() => choose(libraryId, item, ids, page?.collections.filter((c) =>
    collections.includes(c.id)) ?? [], prior), [collections, ids, item, libraryId, page, prior]);
  const allOriginals = originals.every((a) => ids.includes(a.ref.id));
  return (
    <section className="lib-stack lib-actions lib-admission" aria-label={t("library.import")}>
      {error && <p role="alert">{t("library.error", { reason: error })}</p>}
      {error && !page && <button type="button" onClick={retry}>{t("common.retry")}</button>}
      {loading && <p role="status">{t("common.loading")}</p>}
      {page && <>
        <fieldset className="lib-stack">
          <label>
            {t("library.destination")}
            <select value={source} onChange={(event) => { setSource(event.target.value); }}>
              {source && !prior && <option disabled value={source}>{t("library.refreshNeeded")}</option>}
              <option value="">{t("library.newSource")}</option>
              {available?.map((row) => <option key={row.source_id} value={row.source_id}>
                {t("library.appendTo", { name: row.name, id: row.current_revision_id.slice(0, 10) })}
              </option>)}
            </select>
          </label>
          {page.next_cursor && <button type="button" onClick={more} disabled={loading}>{t("library.more")}</button>}
          <div className="lib-stack lib-list">
            <strong>{t("library.collections")}</strong>
            {page.collections.map((c) => {
              const existing = prior?.collections.includes(c.id) === true;
              return <label key={c.id} className="lib-option">
                <input type="checkbox" disabled={existing} checked={existing || collections.includes(c.id)}
                  onChange={() => { setCollections(toggle(collections, c.id)); }} />
                {c.name}
              </label>;
            })}
            {(prior?.collections.length ?? 0) === 0 && collections.length === 0 &&
              <p className="lib-note">{t("library.unfiled")}</p>}
          </div>
          <div className="lib-stack lib-list">
            <div className="lib-row">
              <strong>{t("library.keep")}</strong>
              {originals.length > 0 && <button type="button" onClick={() => {
                setIds(independent(assets, allOriginals ?
                  ids.filter((id) => !originals.some((a) => a.ref.id === id)) :
                  [...ids, ...originals.map((a) => a.ref.id)]));
              }}>{t(allOriginals ? "library.uncheckOriginals" : "library.checkOriginals")}</button>}
            </div>
            <p className="lib-note">{t("library.retentionHint")}</p>
            {assets.length === 0 && <span>{t("library.onlyBody")}</span>}
            {assets.map((a) => <label key={a.ref.id} className="lib-option">
              <input type="checkbox" checked={ids.includes(a.ref.id)}
                disabled={!a.retainable || (a.requires_original !== null && !ids.includes(a.requires_original))}
                onChange={() => { setIds(independent(assets, toggle(ids, a.ref.id))); }} />
              <span>{t("library." + a.ref.role)} · {a.name} · {a.ref.size.toLocaleString()} B
                {a.requires_original && " · " + t("library.depends")}
                {!a.retainable && " · " + t("library.unavailable")}
              </span>
            </label>)}
          </div>
        </fieldset>
        {missing ? <>
          <p role="alert">{t("library.refreshNeeded")}</p>
          <button type="button" onClick={cancel}>{t("common.cancel")}</button>
        </> : <Review key={JSON.stringify(choice)} choice={choice} item={item}
          submit={submit} cancel={cancel} />}
      </>}
      {!page && <button type="button" onClick={cancel}>{t("common.cancel")}</button>}
    </section>
  );
}
