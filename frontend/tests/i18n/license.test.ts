/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 */

import { describe, expect, it } from "vitest";

import { lookupTranslation, type Language } from "../../src/i18n/config";

describe("sidebar license", () => {
  it.each<Language>(["zh-CN", "zh-TW", "en"])(
    "shows the Apache license in %s",
    (language) => {
      expect(lookupTranslation(language, "sidebar.licenseSummary")).toBe(
        "Apache License 2.0",
      );
    },
  );
});
