/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 *
 * This file contains material from the public DocRestore baseline at
 * 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
 * DocRestore Pro modified this file after 2026-07-03.
 */

/**
 * 任务创建表单：统一来源选择（本地/服务器）+ 输出目录 + OCR/LLM/PII 配置
 */

import { useCallback, useEffect, useRef, useState } from "react";

import {
  ApiError,
  getNerSetupStatus,
  getNerStatus,
  getOcrStatus,
  listGpus,
  startNerSetup,
  warmupOcrEngine,
} from "../api/client";
import { retryUntilSuccess } from "../lib/retry";
import type {
  CropBox,
  GpuInfo,
  NerStatusResponse,
  OcrProvider,
} from "../api/schemas";
import { fromUnknown, renderLocalized, useTranslation } from "../i18n";
import { CropPanel } from "./CropPanel";
import { DirectoryPicker } from "./DirectoryPicker";
import { SourcePicker } from "./SourcePicker";
import type { SelectionKind } from "../features/task/fileKind";

/** OCR 引擎状态 */
type EngineStatus = "idle" | "warming" | "ready" | "error";
type PaddlePipeline = "basic" | "vl" | "structure";

interface OcrWarmupTarget {
  model: string;
  gpuId: string;
  paddlePipeline: PaddlePipeline | "";
  paddleUseDocUnwarping: boolean;
}

/** localStorage 持久化的 LLM 配置 */
const LLM_STORAGE_KEY = "docrestore_llm_config";

/** LLM provider 取值（与后端 LLMConfig.provider 对齐） */
export type LLMProvider = "cloud" | "local";

const LLM_PROVIDER_VALUES: readonly LLMProvider[] = ["cloud", "local"];

/** 默认 provider：保留与历史一致的云端行为 */
const DEFAULT_LLM_PROVIDER: LLMProvider = "cloud";

interface StoredLLMConfig {
  provider: LLMProvider;
  model: string;
  api_base: string;
  api_key: string;
}

/** 收窄未知值到合法 LLMProvider，无效时回退默认 */
function normalizeProvider(value: unknown): LLMProvider {
  return LLM_PROVIDER_VALUES.includes(value as LLMProvider)
    ? (value as LLMProvider)
    : DEFAULT_LLM_PROVIDER;
}

/** 从 localStorage 读取已保存的 LLM 配置 */
function loadLlmConfig(): StoredLLMConfig | undefined {
  try {
    const raw = localStorage.getItem(LLM_STORAGE_KEY);
    if (raw === null) return undefined;
    const parsed: unknown = JSON.parse(raw);
    if (typeof parsed !== "object" || parsed === null) return undefined;
    const obj = parsed as Record<string, unknown>;
    return {
      provider: normalizeProvider(obj["provider"]),
      model: typeof obj["model"] === "string" ? obj["model"] : "",
      api_base: typeof obj["api_base"] === "string" ? obj["api_base"] : "",
      api_key: typeof obj["api_key"] === "string" ? obj["api_key"] : "",
    };
  } catch {
    return undefined;
  }
}

/** 保存 LLM 配置到 localStorage */
function saveLlmConfig(config: StoredLLMConfig): void {
  localStorage.setItem(LLM_STORAGE_KEY, JSON.stringify(config));
}

/** 清除已保存的 LLM 配置 */
function clearLlmConfig(): void {
  localStorage.removeItem(LLM_STORAGE_KEY);
}

/** LLM 配置（传递给后端的请求级覆盖） */
export interface LLMConfig {
  provider?: LLMProvider | undefined;
  model?: string | undefined;
  api_base?: string | undefined;
  api_key?: string | undefined;
  /** 统一 LLM 精修总开关（文档分段 / 代码 / PPT 按页共用）；省略=后端默认 true */
  enable_refine?: boolean | undefined;
}

/** 自定义敏感词条目：word 必填，code 可选（为空时后端回退到默认占位符） */
export interface CustomSensitiveWord {
  word: string;
  code?: string | undefined;
}

/** PII 脱敏配置 */
export interface PIIConfig {
  enable: boolean;
  custom_sensitive_words?: readonly CustomSensitiveWord[] | undefined;
}

/** AGE-8 IDE 代码模式配置 */
export interface CodeRestoreConfig {
  enable: boolean;
  /** 代码栏定位后的分栏增强与二次 OCR；默认关闭。 */
  secondary_column_ocr?: boolean | undefined;
}

/** PPT 屏摄还原模式配置 */
export interface PowerPointRestoreConfig {
  enable: boolean;
  /** PPT 输入图的自动透视矫正；任务级显式传值。 */
  rectify?: boolean | undefined;
  /** 矫正时是否上扩以保留深色标题栏。 */
  rectify_top_extend_ratio?: number | undefined;
}

/** 处理模式三选一 */
type ProcessingMode = "doc" | "code" | "ppt";

/** OCR 引擎配置 */
export interface OCRConfig {
  model: string;
  gpu_id?: string | undefined;
  paddle_pipeline?: "basic" | "vl" | "structure" | undefined;
  /** PaddleOCR 曲面书页 UVDoc 矫正；任务级显式传值，避免依赖服务端默认。 */
  paddle_use_doc_unwarping?: boolean | undefined;
  /** 文档模式 OCR 前正文自动裁剪；文档任务显式传值，代码/PPT 模式省略。 */
  enable_content_crop?: boolean | undefined;
  /** 任务级排除的输入图（裁剪面板删除的图，相对 image_dir） */
  exclude_images?: readonly string[] | undefined;
}

/** provider 的开发环境 canonical 模型；部署默认 provider 以服务端精确值覆盖。 */
const DEVELOPMENT_MODEL_BY_PROVIDER: Record<OcrProvider, string> = {
  "paddle-ocr": "paddle-ocr/ppocr-v4",
  deepseek: "deepseek/ocr-2",
};

const OCR_PROVIDER_KEYS: Record<OcrProvider, { label: string; desc: string }> = {
  "paddle-ocr": {
    label: "taskForm.paddleOcrName",
    desc: "taskForm.paddleOcrDesc",
  },
  deepseek: {
    label: "taskForm.deepseekOcrName",
    desc: "taskForm.deepseekOcrDesc",
  },
};

interface OcrEngineOption {
  provider: OcrProvider;
  model: string;
}

function ocrProviderOf(model: string): string {
  return model.split("/", 1)[0] ?? "";
}

function buildOcrEngineOptions(
  defaultModel: string,
  availableProviders: readonly OcrProvider[],
): readonly OcrEngineOption[] {
  const defaultProvider = ocrProviderOf(defaultModel);
  return availableProviders.map((provider) => ({
    provider,
    model: provider === defaultProvider
      ? defaultModel
      : DEVELOPMENT_MODEL_BY_PROVIDER[provider],
  }));
}

/** GPU 下拉 "自动" 选项的 value；与后端 OCRConfig.gpu_id=None 对应 */
const GPU_AUTO_VALUE = "";

const MODE_LOCKED_PADDLE_PIPELINE = {
  code: "basic",
  ppt: "vl",
} as const;
type LockedPaddlePipeline =
  (typeof MODE_LOCKED_PADDLE_PIPELINE)[keyof typeof MODE_LOCKED_PADDLE_PIPELINE];

function getLockedPaddlePipeline(
  mode: ProcessingMode,
): LockedPaddlePipeline | undefined {
  if (mode === "code") return MODE_LOCKED_PADDLE_PIPELINE.code;
  if (mode === "ppt") return MODE_LOCKED_PADDLE_PIPELINE.ppt;
  return undefined;
}

/** 是否为支持任务级 UVDoc 开关的 PaddleOCR 引擎。 */
function isPaddleOcrModel(model: string): boolean {
  return model.startsWith("paddle-ocr/");
}

/** 拼 "0 - RTX 4070 SUPER (12 GB)" 标签；缺信息时退化为 "GPU 0" */
function formatGpuLabel(
  info: GpuInfo | undefined,
  fallbackIndex: string,
): string {
  if (info === undefined) return `GPU ${fallbackIndex}`;
  const gib = (info.memory_total_mb / 1024).toFixed(1);
  return `${info.index} - ${info.name} (${gib} GB)`;
}

interface TaskFormProps {
  readonly onSubmit: (
    imageDir: string,
    outputDir?: string,
    llm?: LLMConfig,
    pii?: PIIConfig,
    ocr?: OCRConfig,
    code?: CodeRestoreConfig,
    ppt?: PowerPointRestoreConfig,
    cropBoxes?: Record<string, CropBox>,
  ) => void;
  readonly disabled: boolean;
}

/** api_base 是否以 /v{数字} 结尾（允许末尾带斜杠）。 */
function hasVersionSuffix(apiBase: string): boolean {
  return /\/v\d+\/?$/.test(apiBase.trim());
}

export function TaskForm({ onSubmit, disabled }: TaskFormProps): React.JSX.Element {
  const { t } = useTranslation();
  /* 从 localStorage 恢复已保存的 LLM 配置 */
  const [stored] = useState(loadLlmConfig);

  const [imageDir, setImageDir] = useState("");
  const [outputDir, setOutputDir] = useState("");
  const [showDirPicker, setShowDirPicker] = useState(false);

  /* LLM 配置（有已保存值时自动填充） */
  const [showLlmConfig, setShowLlmConfig] = useState(stored !== undefined);
  const [llmProvider, setLlmProvider] = useState<LLMProvider>(
    stored?.provider ?? DEFAULT_LLM_PROVIDER,
  );
  const [llmModel, setLlmModel] = useState(stored?.model ?? "");
  const [llmApiBase, setLlmApiBase] = useState(stored?.api_base ?? "");
  const [llmApiKey, setLlmApiKey] = useState(stored?.api_key ?? "");
  /** 是否明文显示 API Key */
  const [showApiKey, setShowApiKey] = useState(false);
  /** 是否记住 LLM 配置 */
  const [rememberLlm, setRememberLlm] = useState(stored !== undefined);

  /* OCR 引擎选择 + 预热状态 */
  const [ocrModel, setOcrModel] = useState("");
  const [defaultOcrModel, setDefaultOcrModel] = useState("");
  const [ocrEngineOptions, setOcrEngineOptions] = useState<
    readonly OcrEngineOption[]
  >([]);
  const [ocrCapabilitiesReady, setOcrCapabilitiesReady] = useState(false);
  /** 曲面书页 UVDoc 矫正默认关；仅文档模式 + PaddleOCR 可开启。 */
  const [paddleUseDocUnwarping, setPaddleUseDocUnwarping] = useState(false);
  /** 服务端文档任务默认 pipeline；明确为 basic 时禁用 UVDoc 开关。 */
  const [paddlePipeline, setPaddlePipeline] = useState<PaddlePipeline | "">("");
  /** "" = 自动（后端 pick_best_gpu）；其余为显式物理索引 */
  const [gpuId, setGpuId] = useState<string>(GPU_AUTO_VALUE);
  const [gpus, setGpus] = useState<readonly GpuInfo[]>([]);
  const [recommendedGpu, setRecommendedGpu] = useState<string | undefined>();
  const [engineStatus, setEngineStatus] = useState<EngineStatus>("idle");
  // #96：引擎降级原因码（空=未降级）。请求 VL 但退回本地推理时提示用户先修配置。
  const [degradedReason, setDegradedReason] = useState("");
  const pollRef = useRef<ReturnType<typeof setInterval> | undefined>(undefined);
  const pollTimeoutRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const selectedWarmupTargetRef = useRef<OcrWarmupTarget>({
    model: "",
    gpuId: GPU_AUTO_VALUE,
    paddlePipeline: "vl",
    paddleUseDocUnwarping: false,
  });

  const stopWarmupPolling = useCallback((): void => {
    if (pollRef.current !== undefined) {
      clearInterval(pollRef.current);
      pollRef.current = undefined;
    }
    if (pollTimeoutRef.current !== undefined) {
      clearTimeout(pollTimeoutRef.current);
      pollTimeoutRef.current = undefined;
    }
  }, []);

  const isCurrentWarmupTarget = useCallback((target: OcrWarmupTarget): boolean => {
    const current = selectedWarmupTargetRef.current;
    return current.model === target.model &&
      current.gpuId === target.gpuId &&
      current.paddlePipeline === target.paddlePipeline &&
      current.paddleUseDocUnwarping === target.paddleUseDocUnwarping;
  }, []);

  /* 挂载时拉取 GPU 列表；后端未就绪时退避重试，就绪后自动恢复，无需重启前端。
     失败序列由 retryUntilSuccess 摊成少量间隔重试而非瞬间猛刷一串错误。 */
  useEffect(
    () =>
      retryUntilSuccess(async (isCancelled) => {
        const resp = await listGpus();
        if (isCancelled()) return;
        setGpus(resp.gpus);
        setRecommendedGpu(resp.recommended ?? undefined);
      }),
    [],
  );

  /* 处理模式三选一：doc（默认）/ code（IDE 代码）/ ppt（屏摄幻灯片） */
  const [mode, setMode] = useState<ProcessingMode>("doc");
  const [sourceKind, setSourceKind] = useState<SelectionKind>("empty");
  /** 文档 OCR 前正文自动裁剪默认开启；已裁剪好的输入可显式关闭。 */
  const [docContentCropEnabled, setDocContentCropEnabled] = useState(true);
  /** PPT 输入图自动透视矫正默认开启，与文档正文裁剪互不影响。 */
  const [pptRectifyEnabled, setPptRectifyEnabled] = useState(true);
  const [pptExtendTopEnabled, setPptExtendTopEnabled] = useState(true);
  /** 代码分栏增强 + 二次 OCR 默认关闭，归入代码识别高级设置。 */
  const [secondaryColumnOcrEnabled, setSecondaryColumnOcrEnabled] =
    useState(false);
  const [showCodeAdvanced, setShowCodeAdvanced] = useState(false);
  const [manualCropEnabled, setManualCropEnabled] = useState(false);
  const [cropBoxes, setCropBoxes] = useState<Record<string, CropBox>>({});
  /* 裁剪面板中删除（任务级排除）的图，相对 image_dir */
  const [cropExcluded, setCropExcluded] = useState<readonly string[]>([]);
  const paddleOcrModel =
    ocrEngineOptions.find((option) => option.provider === "paddle-ocr")
      ?.model ?? "";
  const lockedPaddlePipeline = getLockedPaddlePipeline(mode);
  const lockedModeOcr =
    lockedPaddlePipeline === undefined
      ? undefined
      : { model: paddleOcrModel, pipeline: lockedPaddlePipeline };
  /* 显示、预热与提交共用所选引擎；代码和 PPT 使用各自锁定的档位。 */
  const effectiveOcrModel = lockedModeOcr?.model ?? ocrModel;
  const effectivePaddlePipeline =
    lockedModeOcr?.pipeline ?? paddlePipeline;
  const paddleSelected = isPaddleOcrModel(effectiveOcrModel);
  const docUnwarpingUnsupported = paddlePipeline === "basic";
  const effectivePaddleUseDocUnwarping =
    mode === "doc" &&
    (sourceKind === "pdf" || sourceKind === "pptx") &&
    lockedModeOcr === undefined &&
    paddleSelected &&
    !docUnwarpingUnsupported &&
    paddleUseDocUnwarping;
  /* 统一 LLM 精修开关：对所有模式生效（文档分段 / 代码 / PPT 按页）。
     默认开，保持文档/代码模式既有行为；关闭时所有模式只输出 OCR 清洗结果。 */
  const [refineEnabled, setRefineEnabled] = useState(true);

  /* 脱敏开关 + 敏感词（每条可选独立代号） */
  const [piiEnabled, setPiiEnabled] = useState(false);
  const [sensitiveWords, setSensitiveWords] = useState<CustomSensitiveWord[]>(
    [],
  );
  const [wordDraft, setWordDraft] = useState("");
  const [codeDraft, setCodeDraft] = useState("");

  /* 本地 NER 环境：开 PII 后人名/机构名脱敏走本地模型（数据不出本机）。
     nerStatus=undefined 表示尚未探测；available=false 时弹一键配置入口并禁止提交。
     nerSetupState 镜像后端安装状态机（idle/running/done/failed）。 */
  const [nerStatus, setNerStatus] = useState<NerStatusResponse | undefined>();
  const [nerSetupState, setNerSetupState] = useState<
    "idle" | "running" | "done" | "failed"
  >("idle");
  const [nerSetupLog, setNerSetupLog] = useState<readonly string[]>([]);
  const [nerSetupError, setNerSetupError] = useState("");
  const nerPollRef = useRef<ReturnType<typeof setInterval> | undefined>(
    undefined,
  );

  /** 将当前 LLM 配置同步到 localStorage */
  const persistLlmConfig = useCallback(
    (
      provider: LLMProvider,
      model: string,
      apiBase: string,
      apiKey: string,
    ): void => {
      saveLlmConfig({
        provider,
        model,
        api_base: apiBase,
        api_key: apiKey,
      });
    },
    [],
  );

  /** rememberLlm / LLM 字段变更时自动同步 */
  useEffect(() => {
    if (rememberLlm) {
      persistLlmConfig(llmProvider, llmModel, llmApiBase, llmApiKey);
    }
  }, [
    rememberLlm,
    llmProvider,
    llmModel,
    llmApiBase,
    llmApiKey,
    persistLlmConfig,
  ]);

  const handleToggleRemember = (checked: boolean): void => {
    setRememberLlm(checked);
    if (checked) {
      persistLlmConfig(llmProvider, llmModel, llmApiBase, llmApiKey);
    } else {
      clearLlmConfig();
    }
  };

  const handleAddWord = (): void => {
    const trimmedWord = wordDraft.trim();
    const trimmedCode = codeDraft.trim();
    if (trimmedWord === "") return;
    if (sensitiveWords.some((w) => w.word === trimmedWord)) return;
    setSensitiveWords((prev) => [
      ...prev,
      trimmedCode === ""
        ? { word: trimmedWord }
        : { word: trimmedWord, code: trimmedCode },
    ]);
    setWordDraft("");
    setCodeDraft("");
  };

  const handleRemoveWord = (word: string): void => {
    setSensitiveWords((prev) => prev.filter((w) => w.word !== word));
  };

  /** 停止本地 NER 安装进度轮询。 */
  const stopNerPolling = useCallback((): void => {
    if (nerPollRef.current !== undefined) {
      clearInterval(nerPollRef.current);
      nerPollRef.current = undefined;
    }
  }, []);

  /** 重新探测本地 NER 可用性（安装完成后调用，available→true 自动清告警）。 */
  const refreshNerStatus = useCallback(async (): Promise<void> => {
    const s = await getNerStatus();
    setNerStatus(s);
  }, []);

  /** 轮询安装进度直至 done/failed；done 后重新探测，failed 暴露错误。 */
  const startNerSetupPolling = useCallback((): void => {
    stopNerPolling();
    const id = setInterval(() => {
      void (async (): Promise<void> => {
        try {
          const st = await getNerSetupStatus();
          setNerSetupState(st.state);
          setNerSetupLog(st.log);
          if (st.state === "done") {
            stopNerPolling();
            setNerSetupError("");
            await refreshNerStatus();
          } else if (st.state === "failed") {
            stopNerPolling();
            setNerSetupError(st.error);
          }
        } catch {
          /* 轮询静默重试，下一拍再查 */
        }
      })().catch((): void => {
        /* 异常已在轮询体内处理；兜底满足 Promise 消费约束 */
      });
    }, 1500);
    nerPollRef.current = id;
  }, [stopNerPolling, refreshNerStatus]);

  /** 一键配置本地 NER 环境：POST /ner/setup 后轮询进度（409=已在跑 → 直接轮询）。 */
  const handleNerSetup = useCallback((): void => {
    setNerSetupState("running");
    setNerSetupError("");
    setNerSetupLog([]);
    void (async (): Promise<void> => {
      try {
        const accepted = await startNerSetup();
        setNerSetupState(accepted.state);
        setNerSetupLog(accepted.log);
      } catch (error_: unknown) {
        if (
          error_ instanceof ApiError &&
          error_.code === "NER_SETUP_IN_PROGRESS"
        ) {
          /* 已有安装在跑 → 转入轮询即可 */
          setNerSetupState("running");
        } else {
          setNerSetupState("failed");
          setNerSetupError(renderLocalized(fromUnknown(error_), t));
          return;
        }
      }
      startNerSetupPolling();
    })().catch((): void => {
      /* 异常已在配置流程内处理；兜底满足 Promise 消费约束 */
    });
  }, [startNerSetupPolling, t]);

  useEffect(() => {
    selectedWarmupTargetRef.current = {
      model: effectiveOcrModel,
      gpuId,
      // 后端状态轮询会刷新文档默认 pipeline；那不是用户改目标，不能把正在
      // 等待的 structure/vl 目标中途改写后误停轮询。
      paddlePipeline: selectedWarmupTargetRef.current.paddlePipeline,
      paddleUseDocUnwarping: effectivePaddleUseDocUnwarping,
    };
  }, [effectiveOcrModel, effectivePaddleUseDocUnwarping, gpuId]);

  /* basic 不提供 UVDoc；状态从后端明确后立即清掉不可执行的旧勾选。 */
  useEffect(() => {
    if (!docUnwarpingUnsupported || !paddleUseDocUnwarping) return;
    stopWarmupPolling();
    setPaddleUseDocUnwarping(false);
    setEngineStatus("idle");
  }, [
    docUnwarpingUnsupported,
    paddleUseDocUnwarping,
    stopWarmupPolling,
  ]);

  /* 挂载时查询 OCR 能力与默认引擎状态。选项、预热和提交必须
     共用后端 default_model + available_providers，能力未就绪时表单 fail closed。 */
  useEffect(
    () =>
      retryUntilSuccess(async (isCancelled) => {
        const s = await getOcrStatus();
        if (isCancelled()) return;
        const options = buildOcrEngineOptions(
          s.default_model,
          s.available_providers,
        );
        if (!options.some((option) => option.model === s.default_model)) {
          throw new Error("OCR default_model 未包含在 available_providers 中");
        }
        setDefaultOcrModel(s.default_model);
        setOcrEngineOptions(options);
        setOcrModel(s.default_model);
        setOcrCapabilitiesReady(true);
        setDegradedReason(s.degraded_reason);  // #96：透出 VL 退本地等降级
        setPaddlePipeline(s.default_paddle_pipeline);
        const selected = selectedWarmupTargetRef.current;
        const targetPipeline = selected.paddlePipeline || s.default_paddle_pipeline;
        const targetModel = selected.model || (selected.paddlePipeline === ""
          ? s.default_model
          : options.find((option) => option.provider === "paddle-ocr")?.model);
        if (
          s.current_model === targetModel &&
          (targetPipeline === "" || s.paddle_pipeline === targetPipeline) &&
          (selected.gpuId === GPU_AUTO_VALUE || selected.gpuId === s.current_gpu) &&
          s.paddle_use_doc_unwarping === selected.paddleUseDocUnwarping
        ) {
          setEngineStatus(
            s.is_ready ? "ready" : (s.is_switching ? "warming" : "idle"),
          );
        }
      }),
    [],
  );

  /* 清理轮询定时器 */
  useEffect(() => {
    return (): void => {
      stopWarmupPolling();
    };
  }, [stopWarmupPolling]);

  /* 开启 PII 时探测本地 NER（人名/机构名脱敏依赖本地模型）；后端未就绪退避重试。
     仅在尚未探测（nerStatus===undefined）时拉取，避免 setState 触发重复请求；
     安装完成后的复检走 refreshNerStatus 直调。 */
  useEffect(() => {
    if (!piiEnabled) return;
    if (nerStatus !== undefined) return;
    return retryUntilSuccess(async (isCancelled) => {
      const s = await getNerStatus();
      if (isCancelled()) return;
      setNerStatus(s);
    });
  }, [piiEnabled, nerStatus]);

  /* 卸载时停止 NER 安装轮询 */
  useEffect(() => {
    return (): void => {
      stopNerPolling();
    };
  }, [stopNerPolling]);

  /** 轮询引擎状态直到就绪或超时 */
  const pollEngineReady = useCallback(
    (
      targetModel: string,
      targetGpu: string,
      targetPaddlePipeline: PaddlePipeline | "",
      targetPaddleUseDocUnwarping: boolean,
      retryWhenIdle: boolean,
    ): void => {
      stopWarmupPolling();
      const target: OcrWarmupTarget = {
        model: targetModel,
        gpuId: targetGpu,
        paddlePipeline: targetPaddlePipeline,
        paddleUseDocUnwarping: targetPaddleUseDocUnwarping,
      };
      let retryingWarmup = false;
      let shouldRetryWarmup = retryWhenIdle;
      const id = setInterval(() => {
        void (async (): Promise<void> => {
          if (!isCurrentWarmupTarget(target)) {
            stopWarmupPolling();
            return;
          }
          try {
            const s = await getOcrStatus();
            setDegradedReason(s.degraded_reason);  // #96
            setPaddlePipeline(s.default_paddle_pipeline);
            const gpuMatches =
              targetGpu === GPU_AUTO_VALUE || s.current_gpu === targetGpu;
            if (
              s.current_model === targetModel &&
              gpuMatches &&
              (targetPaddlePipeline === "" ||
                s.paddle_pipeline === targetPaddlePipeline) &&
              s.paddle_use_doc_unwarping === targetPaddleUseDocUnwarping &&
              s.is_ready
            ) {
              setEngineStatus("ready");
              stopWarmupPolling();
              return;
            }
            if (shouldRetryWarmup && !s.is_switching && !retryingWarmup) {
              retryingWarmup = true;
              try {
                const resp = await warmupOcrEngine(
                  targetModel,
                  targetGpu,
                  targetPaddleUseDocUnwarping,
                  targetPaddlePipeline,
                );
                shouldRetryWarmup = resp.status === "switching";
              } finally {
                retryingWarmup = false;
              }
            }
          } catch {
            /* 静默重试 */
          }
        })().catch((): void => {
          /* 异常已在轮询体内处理；这里兜底满足 Promise 消费约束。 */
        });
      }, 3000);
      pollRef.current = id;
      /* 120s 超时自动停止；PaddleOCR-VL 冷启动可能超过 60s */
      pollTimeoutRef.current = setTimeout(() => {
        if (pollRef.current === id) {
          stopWarmupPolling();
          if (isCurrentWarmupTarget(target)) setEngineStatus("error");
        }
      }, 120_000);
    },
    [isCurrentWarmupTarget, stopWarmupPolling],
  );

  /** 预加载引擎：调 warmup API 并启动轮询 */
  const handleWarmup = useCallback((): void => {
    if (!ocrCapabilitiesReady || effectiveOcrModel === "") return;
    const target: OcrWarmupTarget = {
      model: effectiveOcrModel,
      gpuId,
      paddlePipeline: effectivePaddlePipeline,
      paddleUseDocUnwarping: effectivePaddleUseDocUnwarping,
    };
    selectedWarmupTargetRef.current = target;
    setEngineStatus("warming");
    void (async (): Promise<void> => {
      try {
        const resp = await warmupOcrEngine(
          effectiveOcrModel,
          gpuId,
          effectivePaddleUseDocUnwarping,
          effectivePaddlePipeline,
        );
        if (!isCurrentWarmupTarget(target)) return;
        if (resp.status === "ready") {
          setEngineStatus("ready");
          return;
        }
        /* accepted 或 switching → 开始轮询 */
        pollEngineReady(
          effectiveOcrModel,
          gpuId,
          effectivePaddlePipeline,
          effectivePaddleUseDocUnwarping,
          resp.status === "switching",
        );
      } catch {
        if (isCurrentWarmupTarget(target)) setEngineStatus("error");
      }
    })().catch((): void => {
      /* 异常已在预加载流程内处理；这里兜底满足 Promise 消费约束。 */
    });
  }, [
    effectivePaddleUseDocUnwarping,
    effectiveOcrModel,
    effectivePaddlePipeline,
    gpuId,
    isCurrentWarmupTarget,
    ocrCapabilitiesReady,
    pollEngineReady,
  ]);

  const handleOcrModelChange = (value: string): void => {
    if (mode !== "doc") return;
    if (!ocrEngineOptions.some((option) => option.model === value)) return;
    stopWarmupPolling();
    const nextUseDocUnwarping =
      isPaddleOcrModel(value) &&
      (sourceKind === "pdf" || sourceKind === "pptx") &&
      !docUnwarpingUnsupported &&
      paddleUseDocUnwarping;
    selectedWarmupTargetRef.current = {
      model: value,
      gpuId,
      paddlePipeline,
      paddleUseDocUnwarping: nextUseDocUnwarping,
    };
    if (!isPaddleOcrModel(value)) setPaddleUseDocUnwarping(false);
    setOcrModel(value);
    setEngineStatus("idle");
  };

  const handleGpuIdChange = (value: string): void => {
    stopWarmupPolling();
    selectedWarmupTargetRef.current = {
      model: effectiveOcrModel,
      gpuId: value,
      paddlePipeline: effectivePaddlePipeline,
      paddleUseDocUnwarping: effectivePaddleUseDocUnwarping,
    };
    setGpuId(value);
    setEngineStatus("idle");
  };

  const handleModeChange = (nextMode: ProcessingMode): void => {
    if (nextMode !== "doc" && paddleOcrModel === "") return;
    stopWarmupPolling();
    if (nextMode !== "doc") setPaddleUseDocUnwarping(false);
    const nextLockedPipeline = getLockedPaddlePipeline(nextMode);
    selectedWarmupTargetRef.current = {
      model: nextLockedPipeline === undefined ? ocrModel : paddleOcrModel,
      gpuId,
      paddlePipeline: nextLockedPipeline ?? paddlePipeline,
      paddleUseDocUnwarping:
        nextMode === "doc" ? effectivePaddleUseDocUnwarping : false,
    };
    /* 手动框属于当前模式的输入预处理，切换模式时必须清空，避免跨模式串框。 */
    setManualCropEnabled(false);
    setCropBoxes({});
    setCropExcluded([]);
    setMode(nextMode);
    setEngineStatus("idle");
  };

  const handleSourceComplete = useCallback((dir: string, kind: SelectionKind): void => {
    /* 新来源代表新批次：清旧框，并恢复各模式输入预处理/增强项的安全默认。 */
    setManualCropEnabled(false);
    setCropBoxes({});
    setCropExcluded([]);
    setDocContentCropEnabled(true);
    setPptRectifyEnabled(true);
    setSecondaryColumnOcrEnabled(false);
    setShowCodeAdvanced(false);
    setImageDir(dir);
    setSourceKind(kind);
    const lock = getLockedPaddlePipeline(mode);
    selectedWarmupTargetRef.current = {
      model: lock === undefined ? ocrModel : paddleOcrModel,
      gpuId,
      paddlePipeline: lock ?? paddlePipeline,
      paddleUseDocUnwarping: lock === undefined && (kind === "pdf" || kind === "pptx")
        && paddleUseDocUnwarping
        && isPaddleOcrModel(ocrModel) && !docUnwarpingUnsupported,
    };
    stopWarmupPolling();
    setEngineStatus("idle");
  }, [mode, ocrModel, paddleOcrModel, gpuId, paddlePipeline, paddleUseDocUnwarping,
    docUnwarpingUnsupported, stopWarmupPolling]);

  const handleSubmit = (): void => {
    const trimmed = imageDir.trim();
    if (
      trimmed === "" ||
      !ocrCapabilitiesReady ||
      effectiveOcrModel === ""
    ) return;

    /* 构建 LLM 配置，全部为空时不传 */
    const model = llmModel.trim();
    const apiBase = llmApiBase.trim();
    const apiKey = llmApiKey.trim();

    /* api_base 防呆：缺 /v1 之类版本号时先弹确认，避免命中网关 SPA 首页 */
    if (apiBase !== "" && !hasVersionSuffix(apiBase)) {
      const proceed = globalThis.confirm(t("taskForm.apiBaseUrlWarning"));
      if (!proceed) return;
    }

    /* provider 非默认值（local）也算"显式覆盖"，需要透传给后端 */
    const providerOverridden = llmProvider !== DEFAULT_LLM_PROVIDER;
    /* refine 关闭时即使无其它覆盖也必须发 llm（携带 enable_refine=false）；
       开启且无其它覆盖时 llm=undefined，后端用默认 enable_refine=true */
    const llm: LLMConfig | undefined =
      model || apiBase || apiKey || providerOverridden || !refineEnabled
        ? {
            provider: providerOverridden ? llmProvider : undefined,
            model: model || undefined,
            api_base: apiBase || undefined,
            api_key: apiKey || undefined,
            enable_refine: refineEnabled,
          }
        : undefined;

    const pii: PIIConfig | undefined =
      piiEnabled || sensitiveWords.length > 0
        ? {
            enable: piiEnabled,
            custom_sensitive_words:
              sensitiveWords.length > 0 ? sensitiveWords : undefined,
          }
        : undefined;

    /* OCR 任务始终显式传 UVDoc true/false，避免 UI 关闭态依赖服务端默认；
       DeepSeek 固定传 false，防止配置合并继承服务端的 Paddle true 后被拒绝。
       gpuId="" 表示自动（不覆盖）。 */
    const excludeActive =
      manualCropEnabled && cropExcluded.length > 0;
    const hasOcrOverride =
      effectiveOcrModel !== defaultOcrModel ||
      gpuId !== GPU_AUTO_VALUE ||
      lockedModeOcr !== undefined ||
      excludeActive ||
      mode === "doc" ||
      paddleSelected;
    const ocr: OCRConfig | undefined = hasOcrOverride
      ? {
          model: effectiveOcrModel,
          gpu_id: gpuId === GPU_AUTO_VALUE ? undefined : gpuId,
          paddle_pipeline: lockedModeOcr?.pipeline,
          paddle_use_doc_unwarping: effectivePaddleUseDocUnwarping,
          ...(mode === "doc"
            ? { enable_content_crop: docContentCropEnabled }
            : {}),
          exclude_images: excludeActive ? cropExcluded : undefined,
        }
      : undefined;

    const code: CodeRestoreConfig | undefined =
      mode === "code"
        ? {
            enable: true,
            secondary_column_ocr: secondaryColumnOcrEnabled,
          }
        : undefined;
    const ppt: PowerPointRestoreConfig | undefined =
      mode === "ppt"
        ? {
            enable: true,
            rectify: pptRectifyEnabled,
            rectify_top_extend_ratio: pptExtendTopEnabled ? 0.2 : 0,
          }
        : undefined;

    onSubmit(
      trimmed,
      outputDir.trim() || undefined,
      llm,
      pii,
      ocr,
      code,
      ppt,
      manualCropEnabled ? cropBoxes : undefined,
    );
  };

  /* 开了 PII 但本地 NER 明确不可用 → 禁止提交（与后端 fail-fast 一致，名字不裸送云端）。
     探测中（nerStatus===undefined）不拦，由后端 400 兜底。 */
  const nerBlocksSubmit =
    piiEnabled && nerStatus !== undefined && !nerStatus.available;
  const canSubmit =
    !disabled &&
    ocrCapabilitiesReady &&
    effectiveOcrModel !== "" &&
    imageDir.trim() !== "" &&
    !nerBlocksSubmit;
  let cropSectionTitle = t("crop.manualSectionTitle");
  if (mode === "doc") {
    cropSectionTitle = t("crop.title");
  } else if (mode === "ppt") {
    cropSectionTitle = t("pptPreprocess.title");
  }
  let lockedOcrName: string | undefined;
  const selectedOcrProvider = ocrEngineOptions.find(
    (option) => option.model === effectiveOcrModel,
  )?.provider;
  let ocrEngineHint = selectedOcrProvider === undefined
    ? ""
    : t(OCR_PROVIDER_KEYS[selectedOcrProvider].desc);
  if (mode === "code") {
    lockedOcrName = t("taskForm.codeOcrLockedName");
    ocrEngineHint = t("taskForm.codeOcrLockedHint");
  } else if (mode === "ppt") {
    lockedOcrName = t("taskForm.pptOcrLockedName");
    ocrEngineHint = t("taskForm.pptOcrLockedHint");
  } else if (imageDir.trim() !== "" && sourceKind !== "pdf" && sourceKind !== "pptx" &&
      (!paddleSelected || effectivePaddlePipeline !== "vl")) {
    ocrEngineHint = t("taskForm.docUnverifiedHint");
  }

  return (
    <div className="task-form">
      {/* 处理模式三选一：文档 / 代码 / PPT 互斥 */}
      <div className="form-group pii-section">
        <div className="pii-header">
          <span className="pii-title">{t("taskForm.modeLabel")}</span>
        </div>
        <div className="mode-radio-group">
          <label
            className={
              mode === "doc"
                ? "mode-radio-option mode-radio-option--active"
                : "mode-radio-option"
            }
            htmlFor="mode-doc"
          >
            <input
              id="mode-doc"
              type="radio"
              name="processing-mode"
              checked={mode === "doc"}
              onChange={() => {
                handleModeChange("doc");
              }}
              disabled={disabled}
            />
            <span>{t("taskForm.mode_doc")}</span>
          </label>
          <label
            className={
              mode === "code"
                ? "mode-radio-option mode-radio-option--active"
                : "mode-radio-option"
            }
            htmlFor="mode-code"
          >
            <input
              id="mode-code"
              type="radio"
              name="processing-mode"
              checked={mode === "code"}
              onChange={() => {
                handleModeChange("code");
              }}
              disabled={disabled || paddleOcrModel === ""}
            />
            <span>{t("taskForm.mode_code")}</span>
          </label>
          <label
            className={
              mode === "ppt"
                ? "mode-radio-option mode-radio-option--active"
                : "mode-radio-option"
            }
            htmlFor="mode-ppt"
          >
            <input
              id="mode-ppt"
              type="radio"
              name="processing-mode"
              checked={mode === "ppt"}
              onChange={() => {
                handleModeChange("ppt");
              }}
              disabled={disabled || paddleOcrModel === ""}
            />
            <span>{t("taskForm.mode_ppt")}</span>
          </label>
        </div>
        {mode === "doc" && (
          <p className="pii-desc">{t("taskForm.docModeDesc")}</p>
        )}
        {mode === "code" && (
          <p className="pii-desc">{t("taskForm.codeModeDesc")}</p>
        )}
        {mode === "ppt" && (
          <p className="pii-desc">{t("taskForm.pptModeDesc")}</p>
        )}
        {mode === "code" && (
          <div className="code-advanced-section">
            <button
              type="button"
              className="llm-toggle-btn"
              aria-expanded={showCodeAdvanced}
              onClick={() => {
                setShowCodeAdvanced((value) => !value);
              }}
              disabled={disabled}
            >
              {showCodeAdvanced
                ? t("taskForm.codeAdvancedExpanded")
                : t("taskForm.codeAdvancedCollapsed")}
            </button>
            {showCodeAdvanced && (
              <div className="crop-option-row">
                <div className="crop-option-copy">
                  <span
                    id="secondary-column-ocr-title"
                    className="crop-option-title"
                  >
                    {t("taskForm.secondaryColumnOcrTitle")}
                  </span>
                  <p id="secondary-column-ocr-desc" className="pii-desc">
                    {t("taskForm.secondaryColumnOcrDesc")}
                  </p>
                </div>
                <label
                  className="toggle-switch"
                  htmlFor="secondary-column-ocr-toggle"
                >
                  <input
                    id="secondary-column-ocr-toggle"
                    type="checkbox"
                    checked={secondaryColumnOcrEnabled}
                    aria-labelledby="secondary-column-ocr-title"
                    aria-describedby="secondary-column-ocr-desc"
                    onChange={(event) => {
                      setSecondaryColumnOcrEnabled(event.target.checked);
                    }}
                    disabled={disabled}
                  />
                  <span className="toggle-slider" />
                  <span className="toggle-label">
                    {secondaryColumnOcrEnabled
                      ? t("common.enabled")
                      : t("common.disabled")}
                  </span>
                </label>
              </div>
            )}
          </div>
        )}
      </div>

      {/* 统一来源选择：本地上传 / 服务器浏览 */}
      <div className="form-group">
        <div className="source-heading-row">
          <span className="source-heading-label">
            {t("taskForm.sourceLabel")}
          </span>
          {mode === "doc" && (sourceKind === "pdf" || sourceKind === "pptx") &&
            lockedModeOcr === undefined && paddleSelected && (
            <div className="source-unwarping-option">
              <div className="source-unwarping-title-row">
                <span
                  id="paddle-doc-unwarping-title"
                  className="source-unwarping-title"
                >
                  {t("taskForm.docUnwarpingTitle")}
                </span>
                <label
                  className="toggle-switch"
                  htmlFor="paddle-doc-unwarping-toggle"
                >
                  <input
                    id="paddle-doc-unwarping-toggle"
                    type="checkbox"
                    checked={paddleUseDocUnwarping}
                    aria-labelledby="paddle-doc-unwarping-title"
                    aria-describedby="paddle-doc-unwarping-desc"
                    onChange={(event) => {
                      stopWarmupPolling();
                      setPaddleUseDocUnwarping(event.target.checked);
                      setEngineStatus("idle");
                    }}
                    disabled={disabled || docUnwarpingUnsupported}
                  />
                  <span className="toggle-slider" />
                  <span className="toggle-label">
                    {paddleUseDocUnwarping
                      ? t("common.enabled")
                      : t("common.disabled")}
                  </span>
                </label>
              </div>
              <p
                id="paddle-doc-unwarping-desc"
                className={
                  docUnwarpingUnsupported
                    ? "source-unwarping-desc source-unwarping-desc--unsupported"
                    : "source-unwarping-desc"
                }
                role={docUnwarpingUnsupported ? "status" : undefined}
              >
                {docUnwarpingUnsupported
                  ? t("taskForm.docUnwarpingUnsupported")
                  : t("taskForm.docUnwarpingDesc")}
              </p>
            </div>
          )}
        </div>
        <SourcePicker
          onComplete={handleSourceComplete}
          disabled={disabled}
        />
      </div>

      {/* 输入预处理：文档自动正文裁剪、PPT 自动透视矫正各自独立；
          三种模式都可手动框选，显式手动框始终由后端优先执行。 */}
      {imageDir.trim() !== "" && (
        <div className="form-group pii-section">
          <div className="pii-header">
            <span className="pii-title">{cropSectionTitle}</span>
          </div>
          {mode === "doc" && (
            <div className="crop-option-row">
              <div className="crop-option-copy">
                <span id="auto-crop-title" className="crop-option-title">
                  {t("crop.autoTitle")}
                </span>
                <p id="auto-crop-desc" className="pii-desc">
                  {t("crop.autoDesc")}
                </p>
              </div>
              <label className="toggle-switch" htmlFor="auto-crop-toggle">
                <input
                  id="auto-crop-toggle"
                  type="checkbox"
                  checked={docContentCropEnabled}
                  aria-labelledby="auto-crop-title"
                  aria-describedby="auto-crop-desc"
                  onChange={(event) => {
                    setDocContentCropEnabled(event.target.checked);
                  }}
                  disabled={disabled}
                />
                <span className="toggle-slider" />
                <span className="toggle-label">
                  {docContentCropEnabled
                    ? t("common.enabled")
                    : t("common.disabled")}
                </span>
              </label>
            </div>
          )}
          {mode === "ppt" && (
            <div className="crop-option-row">
              <div className="crop-option-copy">
                <span id="ppt-rectify-title" className="crop-option-title">
                  {t("pptPreprocess.rectifyTitle")}
                </span>
                <p id="ppt-rectify-desc" className="pii-desc">
                  {t("pptPreprocess.rectifyDesc")}
                </p>
              </div>
              <label className="toggle-switch" htmlFor="ppt-rectify-toggle">
                <input
                  id="ppt-rectify-toggle"
                  type="checkbox"
                  checked={pptRectifyEnabled}
                  aria-labelledby="ppt-rectify-title"
                  aria-describedby="ppt-rectify-desc"
                  onChange={(event) => {
                    setPptRectifyEnabled(event.target.checked);
                  }}
                  disabled={disabled}
                />
                <span className="toggle-slider" />
                <span className="toggle-label">
                  {pptRectifyEnabled
                    ? t("common.enabled")
                    : t("common.disabled")}
                </span>
              </label>
            </div>
          )}
          {mode === "ppt" && pptRectifyEnabled && (
            <div className="crop-option-row">
              <div className="crop-option-copy">
                <span id="ppt-extend-title" className="crop-option-title">
                  {t("pptPreprocess.extendTitle")}
                </span>
                <p id="ppt-extend-desc" className="pii-desc">
                  {t("pptPreprocess.extendDesc")}
                </p>
              </div>
              <label className="toggle-switch" htmlFor="ppt-extend-toggle">
                <input
                  id="ppt-extend-toggle"
                  type="checkbox"
                  checked={pptExtendTopEnabled}
                  aria-labelledby="ppt-extend-title"
                  aria-describedby="ppt-extend-desc"
                  onChange={(event) => {
                    setPptExtendTopEnabled(event.target.checked);
                  }}
                  disabled={disabled}
                />
                <span className="toggle-slider" />
                <span className="toggle-label">
                  {pptExtendTopEnabled ? t("common.enabled") : t("common.disabled")}
                </span>
              </label>
            </div>
          )}
          <div className="crop-option-row">
            <div className="crop-option-copy">
              <span id="manual-crop-title" className="crop-option-title">
                {t("crop.manualTitle")}
              </span>
              <p id="manual-crop-desc" className="pii-desc">
                {t("crop.manualDesc")}
              </p>
            </div>
            <label className="toggle-switch" htmlFor="manual-crop-toggle">
              <input
                id="manual-crop-toggle"
                type="checkbox"
                checked={manualCropEnabled}
                aria-labelledby="manual-crop-title"
                aria-describedby="manual-crop-desc"
                onChange={(event) => {
                  const on = event.target.checked;
                  setManualCropEnabled(on);
                  if (!on) {
                    setCropBoxes({});
                    setCropExcluded([]);
                  }
                }}
                disabled={disabled}
              />
              <span className="toggle-slider" />
              <span className="toggle-label">
                {manualCropEnabled
                  ? t("common.enabled")
                  : t("common.disabled")}
              </span>
            </label>
          </div>
          {mode === "doc" && (
            <p className="pii-risk-note">{t("crop.recommendation")}</p>
          )}
          <CropPanel
            imageDir={imageDir}
            enabled={manualCropEnabled}
            onBoxesChange={setCropBoxes}
            onExcludeChange={setCropExcluded}
          />
        </div>
      )}

      {/* 输出目录 */}
      <div className="form-group">
        <label htmlFor="output-dir">{t("taskForm.outputDirLabel")}</label>
        <div className="output-dir-field">
          <input
            id="output-dir"
            type="text"
            value={outputDir}
            onChange={(event) => {
              setOutputDir(event.target.value);
            }}
            placeholder={t("taskForm.outputDirPlaceholder")}
            disabled={disabled}
          />
          <button
            type="button"
            className="btn-browse"
            onClick={() => {
              setShowDirPicker(true);
            }}
            disabled={disabled}
          >
            {t("taskForm.browse")}
          </button>
        </div>
      </div>

      {/* OCR 引擎 + GPU 选择 */}
      <div className="form-group ocr-engine-section">
        <div className="ocr-engine-row">
          <div className="ocr-engine-field">
            <label htmlFor="ocr-engine">{t("taskForm.ocrEngine")}</label>
            <select
              id="ocr-engine"
              className="ocr-engine-select"
              value={effectiveOcrModel}
              aria-describedby="ocr-engine-hint"
              onChange={(e) => {
                handleOcrModelChange(e.target.value);
              }}
              disabled={
                disabled ||
                !ocrCapabilitiesReady ||
                lockedModeOcr !== undefined
              }
            >
              {lockedOcrName === undefined ? (
                ocrEngineOptions.length === 0 ? (
                  <option value="">{t("common.loading")}</option>
                ) : (
                  ocrEngineOptions.map((option) => (
                    <option key={option.provider} value={option.model}>
                      {t(OCR_PROVIDER_KEYS[option.provider].label)}
                    </option>
                  ))
                )
              ) : (
                <option value={effectiveOcrModel}>
                  {lockedOcrName}
                </option>
              )}
            </select>
          </div>
          <div className="ocr-gpu-field">
            <label htmlFor="gpu-select">{t("taskForm.gpu")}</label>
            <select
              id="gpu-select"
              className="gpu-select"
              value={gpuId}
              onChange={(e) => {
                handleGpuIdChange(e.target.value);
              }}
              disabled={disabled}
            >
              <option value={GPU_AUTO_VALUE}>
                {recommendedGpu !== undefined && gpus.length > 0
                  ? t("taskForm.gpuAutoWithHint").replace(
                      "{hint}",
                      formatGpuLabel(
                        gpus.find((g) => g.index === recommendedGpu),
                        recommendedGpu,
                      ),
                    )
                  : t("taskForm.gpuAuto")}
              </option>
              {gpus.map((g) => (
                <option key={g.index} value={g.index}>
                  {formatGpuLabel(g, g.index)}
                </option>
              ))}
            </select>
          </div>
          <div className="ocr-warmup-area">
            <button
              type="button"
              className="btn-warmup"
              onClick={handleWarmup}
              disabled={
                disabled ||
                !ocrCapabilitiesReady ||
                effectiveOcrModel === "" ||
                engineStatus === "warming" ||
                engineStatus === "ready"
              }
            >
              {engineStatus === "warming"
                ? t("taskForm.engineWarming")
                : t("taskForm.engineWarmup")}
            </button>
            <span className={`engine-status engine-status--${engineStatus}`}>
              {engineStatus === "ready" && t("taskForm.engineReady")}
              {engineStatus === "error" && t("taskForm.engineError")}
            </span>
          </div>
        </div>
        <p id="ocr-engine-hint" className="ocr-engine-hint">
          {ocrEngineHint}
        </p>
        {degradedReason !== "" && effectivePaddlePipeline === "vl" && (
          <p className="ocr-engine-degraded" role="alert">
            ⚠ {t("taskForm.engineDegraded")}
          </p>
        )}
      </div>

      {/* 统一 LLM 精修开关：对文档 / 代码 / PPT 三模式均生效 */}
      <div className="form-group pii-section">
        <div className="pii-header">
          <span className="pii-title">{t("taskForm.refineTitle")}</span>
          <label className="toggle-switch" htmlFor="refine-toggle">
            <input
              id="refine-toggle"
              type="checkbox"
              checked={refineEnabled}
              onChange={(e) => {
                setRefineEnabled(e.target.checked);
              }}
              disabled={disabled}
            />
            <span className="toggle-slider" />
            <span className="toggle-label">
              {refineEnabled ? t("common.enabled") : t("common.disabled")}
            </span>
          </label>
        </div>
        <p className="pii-desc">{t("taskForm.refineDesc")}</p>
      </div>

      {/* LLM 配置 */}
      <div className="form-group llm-config-section">
        <button
          type="button"
          className="llm-toggle-btn"
          onClick={() => {
            setShowLlmConfig((prev) => !prev);
          }}
          disabled={disabled}
        >
          {showLlmConfig ? t("taskForm.llmConfigExpanded") : t("taskForm.llmConfigCollapsed")}
        </button>

        {showLlmConfig && (
          <div className="llm-config-fields">
            <div className="llm-field llm-provider-field">
              <span className="llm-provider-label">
                {t("taskForm.providerLabel")}
              </span>
              <div className="llm-provider-options" role="radiogroup">
                {LLM_PROVIDER_VALUES.map((value) => (
                  <label
                    key={value}
                    className={
                      llmProvider === value
                        ? "llm-provider-option llm-provider-option--active"
                        : "llm-provider-option"
                    }
                  >
                    <input
                      type="radio"
                      name="llm-provider"
                      value={value}
                      checked={llmProvider === value}
                      onChange={() => {
                        setLlmProvider(value);
                      }}
                      disabled={disabled}
                    />
                    <span>{t(`taskForm.provider_${value}`)}</span>
                  </label>
                ))}
              </div>
              <p className="llm-provider-hint">
                {t(`taskForm.providerHint_${llmProvider}`)}
              </p>
            </div>
            <div className="llm-field">
              <label htmlFor="llm-model">{t("taskForm.modelName")}</label>
              <input
                id="llm-model"
                type="text"
                value={llmModel}
                onChange={(e) => {
                  setLlmModel(e.target.value);
                }}
                placeholder={t("taskForm.modelNamePlaceholder")}
                disabled={disabled}
              />
            </div>
            <div className="llm-field">
              <label htmlFor="llm-api-base">{t("taskForm.apiBaseUrl")}</label>
              <input
                id="llm-api-base"
                type="text"
                value={llmApiBase}
                onChange={(e) => {
                  setLlmApiBase(e.target.value);
                }}
                placeholder={t("taskForm.apiBaseUrlPlaceholder")}
                disabled={disabled}
              />
            </div>
            <div className="llm-field">
              <label htmlFor="llm-api-key">{t("taskForm.apiKey")}</label>
              <div className="api-key-input">
                <input
                  id="llm-api-key"
                  type={showApiKey ? "text" : "password"}
                  value={llmApiKey}
                  onChange={(e) => {
                    setLlmApiKey(e.target.value);
                  }}
                  placeholder={t("taskForm.apiKeyPlaceholder")}
                  disabled={disabled}
                />
                <button
                  type="button"
                  className="btn-toggle-key"
                  onClick={() => {
                    setShowApiKey((prev) => !prev);
                  }}
                  disabled={disabled}
                >
                  {showApiKey
                    ? t("taskForm.apiKeyToggleHide")
                    : t("taskForm.apiKeyToggleShow")}
                </button>
              </div>
            </div>
            <label className="llm-remember" htmlFor="llm-remember">
              <input
                id="llm-remember"
                type="checkbox"
                checked={rememberLlm}
                onChange={(e) => {
                  handleToggleRemember(e.target.checked);
                }}
                disabled={disabled}
              />
              {t("taskForm.rememberConfig")}
            </label>
            <p className="llm-hint">
              {t("taskForm.llmHint")}
              {rememberLlm && t("taskForm.storageWarning")}
            </p>
          </div>
        )}
      </div>

      {/* 脱敏功能 */}
      <div className="form-group pii-section">
        <div className="pii-header">
          <span className="pii-title">{t("taskForm.piiTitle")}</span>
          <label className="toggle-switch" htmlFor="pii-toggle">
            <input
              id="pii-toggle"
              type="checkbox"
              checked={piiEnabled}
              onChange={(e) => {
                setPiiEnabled(e.target.checked);
              }}
              disabled={disabled}
            />
            <span className="toggle-slider" />
            <span className="toggle-label">
              {piiEnabled ? t("common.enabled") : t("common.disabled")}
            </span>
          </label>
        </div>

        <p className="pii-desc">
          {t("taskForm.piiDesc")}
        </p>
        <p className="pii-risk-note">
          {t("taskForm.piiRiskNote")}
        </p>

        {/* 本地 NER：开 PII 后人名/机构名走本地模型；未就绪则一键配置并禁止提交 */}
        {piiEnabled && nerStatus !== undefined && nerStatus.available && (
          <p className="ner-ready">✓ {t("taskForm.nerReady")}</p>
        )}
        {piiEnabled && nerStatus !== undefined && !nerStatus.available && (
          <div className="ner-warning" role="alert">
            <p className="ner-warning-title">
              {t("taskForm.nerUnavailableTitle")}
            </p>
            <p className="ner-warning-desc">
              {t("taskForm.nerUnavailableDesc")}
            </p>
            {nerStatus.missing_models.length > 0 && (
              <p className="ner-missing">
                {t("taskForm.nerMissingModels", {
                  models: nerStatus.missing_models.join(", "),
                })}
              </p>
            )}
            {nerStatus.setup_available ? undefined : (
              <p className="ner-setup-hint">
                {t("taskForm.nerSetupUnavailable")}
              </p>
            )}
            {nerStatus.setup_available && nerSetupState === "running" && (
              <div className="ner-setup-progress">
                <span className="ner-spinner" aria-hidden="true" />
                <span className="ner-setup-running">
                  {t("taskForm.nerSetupRunning")}
                </span>
                {nerSetupLog.length > 0 && (
                  <pre className="ner-setup-log">{nerSetupLog.at(-1)}</pre>
                )}
              </div>
            )}
            {nerStatus.setup_available && nerSetupState !== "running" && (
              <div className="ner-setup-actions">
                <button
                  type="button"
                  className="btn-ner-setup"
                  onClick={handleNerSetup}
                  disabled={disabled}
                >
                  {nerSetupState === "failed"
                    ? t("taskForm.nerSetupRetry")
                    : t("taskForm.nerSetupBtn")}
                </button>
                {nerSetupState === "failed" && nerSetupError !== "" && (
                  <p className="ner-setup-error">
                    {t("taskForm.nerSetupFailed", { error: nerSetupError })}
                  </p>
                )}
              </div>
            )}
            {nerStatus.setup_available && (
              <p className="ner-setup-hint">{t("taskForm.nerSetupHint")}</p>
            )}
          </div>
        )}

        {/* 自定义敏感词（word + 可选代号） */}
        <div className="sensitive-word-input">
          <input
            type="text"
            value={wordDraft}
            onChange={(e) => {
              setWordDraft(e.target.value);
            }}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                handleAddWord();
              }
            }}
            placeholder={t("taskForm.piiWordPlaceholder")}
            disabled={disabled}
          />
          <input
            type="text"
            className="sensitive-word-code"
            value={codeDraft}
            onChange={(e) => {
              setCodeDraft(e.target.value);
            }}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                handleAddWord();
              }
            }}
            placeholder={t("taskForm.piiCodePlaceholder")}
            disabled={disabled}
          />
          <button
            type="button"
            className="btn-add-word"
            onClick={handleAddWord}
            disabled={disabled || wordDraft.trim() === ""}
          >
            {t("taskForm.piiWordAdd")}
          </button>
        </div>
        {sensitiveWords.length > 0 && (
          <div className="sensitive-word-tags">
            {sensitiveWords.map((entry) => (
              <span key={entry.word} className="word-tag">
                {entry.word}
                {entry.code !== undefined && entry.code !== "" && (
                  <span className="word-tag-code">→ {entry.code}</span>
                )}
                <button
                  type="button"
                  className="word-tag-remove"
                  onClick={() => {
                    handleRemoveWord(entry.word);
                  }}
                  disabled={disabled}
                  aria-label={t("taskForm.piiWordRemove", { word: entry.word })}
                >
                  &times;
                </button>
              </span>
            ))}
          </div>
        )}
      </div>

      <button
        type="button"
        onClick={handleSubmit}
        disabled={!canSubmit}
      >
        {t("taskForm.startProcessing")}
      </button>
      {nerBlocksSubmit && (
        <p className="submit-blocked-hint" role="status">
          {t("taskForm.nerBlockedSubmit")}
        </p>
      )}

      {/* 目录选择器弹窗 */}
      {showDirPicker && (
        <DirectoryPicker
          initialPath={outputDir || undefined}
          onSelect={(path) => {
            setOutputDir(path);
            setShowDirPicker(false);
          }}
          onClose={() => {
            setShowDirPicker(false);
          }}
        />
      )}
    </div>
  );
}
