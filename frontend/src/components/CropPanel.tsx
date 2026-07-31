/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0 AND LicenseRef-DocRestore-Commercial
 *
 * This file contains material from the public DocRestore baseline at
 * 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
 * DocRestore Pro modifications made after 2026-07-03 are proprietary.
 */

/**
 * 输入图手动裁剪面板：拉取 image_dir 的图片清单与尺寸 → 缩略图条 / 左右
 * 切换键选图 → 单张 CropEditor 拖拽微调 → 把最终框（图名 → 框）与删除
 * （任务级排除）清单上报给 TaskForm，提交时分别作为 crop_boxes 与
 * ocr.exclude_images。文档模式可播种检测建议框，代码 / PPT 模式从空框开始。
 *
 * - 列出**全部**图（含没有建议框的）：无框图只预览不裁剪，但同样可删除；
 * - 同屏只挂一个编辑器：多图全量渲染会把表单撑出上万像素；
 * - "删除"是任务级排除（跳过处理），绝不动磁盘上的源文件，可随时恢复。
 */

import { useEffect, useRef, useState } from "react";

import { detectCropBoxes, getCropImageUrl } from "../api/client";
import type { CropBox, CropDetectItem } from "../api/schemas";
import { useTranslation } from "../i18n";
import { CropEditor } from "./CropEditor";
import {
  CropZoomViewport,
  type CropZoomViewportHandle,
} from "./CropZoomViewport";

interface CropPanelProps {
  readonly imageDir: string;
  readonly enabled: boolean;
  /** 是否用检测结果播种建议框；false 时只使用返回的图片清单与尺寸。 */
  readonly seedSuggestedBoxes?: boolean;
  /** 框变化时上报（图名 → 框）；提交时 TaskForm 作为 crop_boxes 传给后端。 */
  readonly onBoxesChange: (boxes: Record<string, CropBox>) => void;
  /** 删除（任务级排除）清单变化时上报；提交时作为 ocr.exclude_images。 */
  readonly onExcludeChange: (names: readonly string[]) => void;
}

export function CropPanel({
  imageDir,
  enabled,
  seedSuggestedBoxes = true,
  onBoxesChange,
  onExcludeChange,
}: CropPanelProps): React.JSX.Element | undefined {
  const { t } = useTranslation();
  const [items, setItems] = useState<readonly CropDetectItem[]>([]);
  const [boxes, setBoxes] = useState<Record<string, CropBox>>({});
  const [excluded, setExcluded] = useState<readonly string[]>([]);
  const [selected, setSelected] = useState<string>("");
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState(false);
  const thumbsRef = useRef<HTMLDivElement>(null);
  // 缩放视口句柄：拖拽松手后按最新框重新落位（图随框缩放铺开）
  const zoomRef = useRef<CropZoomViewportHandle>(null);

  // 切图（侧边键 / 缩略图）后把激活缩略图滚进可视区，条与编辑器保持对应
  useEffect(() => {
    const active = thumbsRef.current?.querySelector(".crop-thumb.active");
    active?.scrollIntoView({ block: "nearest", inline: "nearest" });
  }, [selected]);

  useEffect(() => {
    if (!enabled || imageDir.trim() === "") {
      setItems([]);
      setBoxes({});
      setExcluded([]);
      setSelected("");
      return;
    }
    let cancelled = false;
    setLoading(true);
    setFailed(false);
    const run = async (): Promise<void> => {
      try {
        /* 代码/PPT 仅取图片清单与尺寸，避免先运行文档正文检测再丢弃结果。 */
        const resp = await detectCropBoxes(imageDir, seedSuggestedBoxes);
        if (cancelled) return;
        const init: Record<string, CropBox> = {};
        if (seedSuggestedBoxes) {
          for (const it of resp.images) {
            if (it.box !== null) init[it.name] = it.box;
          }
        }
        setItems(resp.images);
        setBoxes(init);
        setExcluded([]);
        setSelected(resp.images[0]?.name ?? "");
      } catch {
        if (!cancelled) setFailed(true);
      } finally {
        if (!cancelled) setLoading(false);
      }
    };
    void run();
    return (): void => {
      cancelled = true;
    };
  }, [enabled, imageDir, seedSuggestedBoxes]);

  // 框 / 排除清单变化统一上报；被删除图的框不上报（不该预裁剪它）
  useEffect(() => {
    if (!enabled) {
      onBoxesChange({});
      return;
    }
    const kept = Object.fromEntries(
      Object.entries(boxes).filter(([name]) => !excluded.includes(name)),
    );
    onBoxesChange(kept);
  }, [boxes, excluded, enabled, onBoxesChange]);

  useEffect(() => {
    onExcludeChange(enabled ? excluded : []);
  }, [excluded, enabled, onExcludeChange]);

  if (!enabled) return undefined;

  const updateBox = (name: string, box: CropBox): void => {
    setBoxes((prev) => ({ ...prev, [name]: box }));
  };

  // 无裁剪框的图手动开启裁剪：初始框居中 80% 宽 × 整高。
  const addManualBox = (it: CropDetectItem): void => {
    updateBox(it.name, {
      x0: Math.round(it.width * 0.1),
      y0: 0,
      x1: Math.round(it.width * 0.9),
      y1: it.height,
    });
  };

  // 删除该图的显式框，恢复当前模式的自动处理链路。
  const restoreAutoProcessing = (name: string): void => {
    setBoxes((prev) => {
      const next = { ...prev };
      delete next[name];  // eslint-disable-line @typescript-eslint/no-dynamic-delete
      return next;
    });
  };

  // 全幅框是“显式保持整图” sentinel：该页不再交回自动裁剪/透视矫正。
  const keepFullImage = (it: CropDetectItem): void => {
    const fullBox: CropBox = {
      x0: 0,
      y0: 0,
      x1: it.width,
      y1: it.height,
    };
    updateBox(it.name, fullBox);
    // 当前视口不会因 initialRegion prop 更新而自动重算；直接沿用命令式
    // refit，避免框已切成全幅、画面仍停在旧局部缩放直到 resize/拖拽。
    zoomRef.current?.refit(fullBox);
  };

  const visible = items.filter((it) => !excluded.includes(it.name));
  const currentIdx = visible.findIndex((it) => it.name === selected);
  const current = currentIdx === -1 ? undefined : visible[currentIdx];
  const currentBox = current === undefined ? undefined : boxes[current.name];
  const currentKeepsFullImage =
    currentBox?.x0 === 0 &&
    currentBox.y0 === 0 &&
    currentBox.x1 === current?.width &&
    currentBox.y1 === current.height;

  // 上一张 / 下一张（到边界禁用，不回绕）
  const goTo = (delta: number): void => {
    const next = visible[currentIdx + delta];
    if (next !== undefined) setSelected(next.name);
  };

  // 删除当前图（任务级排除）：选中位移到下一张（末张则前移）
  const removeCurrent = (): void => {
    if (current === undefined) return;
    const fallback = visible[currentIdx + 1] ?? visible[currentIdx - 1];
    setExcluded((prev) => [...prev, current.name]);
    setSelected(fallback?.name ?? "");
  };

  const restore = (name: string): void => {
    setExcluded((prev) => prev.filter((n) => n !== name));
    setSelected(name);
  };

  return (
    <div className="crop-panel">
      <p className="crop-panel-hint">{t("crop.hint")}</p>
      {loading && <p className="crop-panel-hint">{t("crop.detecting")}</p>}
      {failed && <p className="crop-panel-error">{t("crop.detectFailed")}</p>}
      {!loading && !failed && items.length === 0 && (
        <p className="crop-panel-hint">{t("crop.noneToCrop")}</p>
      )}

      {visible.length > 0 && (
        <div className="crop-thumbs" role="listbox" ref={thumbsRef}>
          {visible.map((it) => (
            <button
              type="button"
              key={it.name}
              role="option"
              aria-selected={it.name === selected}
              className={`crop-thumb${it.name === selected ? " active" : ""}`}
              onClick={() => {
                setSelected(it.name);
              }}
              title={it.name}
            >
              {/* lazy：多图时只加载滚进视口的缩略图 */}
              <img
                src={getCropImageUrl(imageDir, it.name)}
                alt={it.name}
                loading="lazy"
              />
              <span className="crop-thumb-name">{it.name}</span>
            </button>
          ))}
        </div>
      )}

      {excluded.length > 0 && (
        <p className="crop-excluded">
          {t("crop.excludedLabel", { count: excluded.length })}
          {excluded.map((name) => (
            <button
              type="button"
              key={name}
              className="crop-excluded-item"
              onClick={() => {
                restore(name);
              }}
            >
              {name}
            </button>
          ))}
        </p>
      )}

      {current !== undefined && (
        <div className="crop-panel-item">
          <div className="crop-panel-nav">
            <div className="crop-panel-name">
              {`${(currentIdx + 1).toString()} / ${visible.length.toString()} · ${current.name}`}
            </div>
            {currentBox === undefined ? (
              // 当前没有裁剪框的图改在同一位置放手动裁剪按钮。
              // 手动裁剪按钮，紧邻"删除此图"，方便直接框选开启人工裁剪。
              <button
                type="button"
                className="crop-action-btn"
                onClick={() => {
                  addManualBox(current);
                }}
                title={t("crop.addBox")}
              >
                {t("crop.addBox")}
              </button>
            ) : (
              <button
                type="button"
                className="crop-action-btn"
                onClick={() => {
                  if (currentKeepsFullImage) {
                    restoreAutoProcessing(current.name);
                  } else {
                    keepFullImage(current);
                  }
                }}
                title={t(
                  currentKeepsFullImage
                    ? "crop.restoreAuto"
                    : "crop.keepFullImage",
                )}
              >
                {t(
                  currentKeepsFullImage
                    ? "crop.restoreAuto"
                    : "crop.keepFullImage",
                )}
              </button>
            )}
            <button
              type="button"
              className="crop-delete-btn"
              onClick={removeCurrent}
              title={t("crop.delete")}
            >
              {`✕ ${t("crop.delete")}`}
            </button>
          </div>
          <div className="crop-stage">
            <button
              type="button"
              className="crop-side-btn"
              onClick={() => {
                goTo(-1);
              }}
              disabled={currentIdx <= 0}
              title={t("crop.prev")}
              aria-label={t("crop.prev")}
            >
              ‹
            </button>
            <div className="crop-stage-main">
              {currentBox === undefined ? (
                <>
                  {/* 没有手动框：按当前模式设置处理，可用上方按钮显式框选。 */}
                  <img
                    className="crop-plain-img"
                    src={getCropImageUrl(imageDir, current.name)}
                    alt={current.name}
                  />
                  <p className="crop-panel-hint">{t("crop.noBoxHint")}</p>
                </>
              ) : (
                <CropZoomViewport
                  key={current.name}
                  ref={zoomRef}
                  className="crop-panel-viewport"
                  naturalWidth={current.width}
                  naturalHeight={current.height}
                  initialRegion={currentBox}
                >
                  <CropEditor
                    imageUrl={getCropImageUrl(imageDir, current.name)}
                    naturalWidth={current.width}
                    naturalHeight={current.height}
                    box={currentBox}
                    onChange={(b): void => {
                      updateBox(current.name, b);
                    }}
                    onDragEnd={(): void => {
                      const b = boxes[current.name];
                      if (b !== undefined) zoomRef.current?.refit(b);
                    }}
                  />
                </CropZoomViewport>
              )}
            </div>
            <button
              type="button"
              className="crop-side-btn"
              onClick={() => {
                goTo(1);
              }}
              disabled={currentIdx >= visible.length - 1}
              title={t("crop.next")}
              aria-label={t("crop.next")}
            >
              ›
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
