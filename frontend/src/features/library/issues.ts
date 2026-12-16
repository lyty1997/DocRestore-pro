/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 */

import type { Preview } from "../../api/library";
import type { TranslationFn } from "../../i18n";

export function issues(item: {
  readonly units: { missing: string[] }[];
  readonly quality?: Preview["quality"];
}, t: TranslationFn): string[] {
  const notes = new Set<string>();
  for (const unit of item.units) {
    for (const missing of unit.missing) {
      notes.add(t("library." + missing));
    }
  }
  for (const gap of item.quality?.gaps ?? []) {
    notes.add(t("library.gap", { page: gap.after_image }));
  }
  for (const warning of item.quality?.warnings ?? []) {
    const key = "taskDetail.warnings." + warning.code;
    const localized = t(key, warning.params);
    if (localized === key) {
      const params = Object.entries(warning.params)
        .map(([name, value]) => name + "=" + String(value));
      notes.add([warning.code, ...params].join(" · "));
    } else {
      notes.add(localized);
    }
  }
  for (const issue of item.quality?.issues ?? []) notes.add(issue.code);
  return [...notes];
}
