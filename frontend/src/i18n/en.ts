/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 *
 * This file contains material from the public DocRestore baseline at
 * 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
 * DocRestore Pro modified this file after 2026-07-03.
 */

/**
 * English translations
 *
 * Type constraint: must implement all keys from zhCN.
 * Missing any key will cause a compile error.
 */

import type { TranslationKey } from "./zh-CN";

export const en: Record<TranslationKey, string> = {
  // ── Common ──
  "common.cancel": "Cancel",
  "common.confirm": "Confirm",
  "common.delete": "Delete",
  "common.save": "Save",
  "common.saving": "Saving...",
  "common.saveFailed": "Save failed",
  "common.retry": "Retry",
  "common.loading": "Loading...",
  "common.close": "Close",
  "common.clear": "Clear",
  "common.enabled": "Enabled",
  "common.disabled": "Disabled",
  "common.preview": "Preview",
  "common.edit": "Edit",
  "common.dateLocale": "en-US",

  // ── Status ──
  "status.pending": "Pending",
  "status.processing": "Processing",
  "status.completed": "Completed",
  "status.failed": "Failed",

  // ── Sidebar ──
  "sidebar.newTask": "New Task",
  "sidebar.expandSidebar": "Expand sidebar",
  "sidebar.collapseSidebar": "Collapse sidebar",
  "sidebar.expand": "Expand",
  "sidebar.collapse": "Collapse",
  "sidebar.switchDayMode": "Switch to light mode",
  "sidebar.switchNightMode": "Switch to dark mode",
  "sidebar.dayMode": "☀ Light",
  "sidebar.nightMode": "☾ Dark",
  "sidebar.apiTokenSettings": "API Token Settings",
  "sidebar.apiToken": "API Token",
  "sidebar.resizeSidebar": "Resize sidebar",
  "sidebar.copyright": "© 2026 DocRestore Pro",
  "sidebar.licenseSummary": "Apache License 2.0",

  // ── Task list ──
  "taskList.title": "Tasks",
  "taskList.empty": "No tasks yet",
  "taskList.loadMore": "Load More",
  "taskList.deleteItem": "Delete this task",
  "taskList.cannotDeleteRunning": "Task is running — cancel it first",
  "taskList.deleteConfirmTitle": "Delete task",
  "taskList.deleteConfirmMessage": "Delete task {id} and all its artifacts? This cannot be undone.",
  "taskList.clearFinished": "Clear finished",
  "taskList.clearFinishedTitle": "Clear finished tasks",
  "taskList.clearFinishedMessage": "This will delete {count} completed/failed task(s) and their artifacts. This cannot be undone. Continue?",
  "taskList.deleteFailed": "Delete failed",
  "taskList.clearFinishedResult": "Deleted {ok}, failed {fail}",

  // ── Input preprocessing and manual crop ──
  "crop.title": "Document crop",
  "crop.manualSectionTitle": "Manual crop",
  "crop.autoTitle": "Automatic document crop",
  "crop.autoDesc": "Detect and remove sidebars outside the document body. Turn this off for document photos that are already cropped.",
  "crop.manualTitle": "Manual preview and adjustment",
  "crop.manualDesc": "Draw and fine-tune a box for each image. A submitted manual box is used directly as that image's input region and has the highest priority.",
  "crop.recommendation": "Turn automatic document crop off for pre-cropped document photos; keep it on for full screenshots with navigation or outline sidebars.",
  "crop.hint": "Click a thumbnail to switch images; move and resize the box around the content area sent to OCR.",
  "crop.detecting": "Loading images and crop information…",
  "crop.detectFailed": "Failed to load images and crop information. Retry or turn off manual adjustment.",
  "crop.noneToCrop": "There are no images available for manual cropping.",
  "crop.prev": "Previous",
  "crop.next": "Next",
  "crop.delete": "Remove image",
  "crop.noBoxHint": "No manual box is set; this image follows the current mode's automatic processing.",
  "crop.addBox": "Crop manually",
  "crop.keepFullImage": "Keep full image",
  "crop.restoreAuto": "Restore automatic processing",
  "crop.excludedLabel": "{count} image(s) excluded from this task (click a name to restore): ",
  "pptPreprocess.title": "Slide correction and crop",
  "pptPreprocess.rectifyTitle": "Automatic perspective correction",
  "pptPreprocess.rectifyDesc": "Detect slide edges and correct perspective automatically. Turn this off for front-facing images.",
  "pptPreprocess.extendTitle": "Keep dark title bars",
  "pptPreprocess.extendDesc": "Extend the corrected area upward. Turn off for editor toolbars, and check that dark titles are not cropped.",

  // ── Task form ──
  "taskForm.sourceLabel": "Image Source",
  "taskForm.outputDirLabel": "Output Directory",
  "taskForm.outputDirPlaceholder":
    "Leave empty for auto-generated path (/tmp/docrestore_xxx)",
  "taskForm.browse": "Browse...",
  "taskForm.ocrEngine": "OCR Engine",
  "taskForm.gpu": "GPU",
  "taskForm.paddleOcrName": "PaddleOCR-VL (Recommended)",
  "taskForm.paddleOcrDesc":
    "Lightweight and fast, suitable for standard documents, runs on CPU/GPU",
  "taskForm.deepseekOcrName": "DeepSeek-OCR-2",
  "taskForm.deepseekOcrDesc":
    "High-precision large model, suitable for complex layouts, requires GPU",
  "taskForm.codeOcrLockedName": "PaddleOCR basic (locked for Code)",
  "taskForm.codeOcrLockedHint":
    "Code mode is locked to PaddleOCR basic for line-level text and coordinates. Preload and task execution use the same profile.",
  "taskForm.pptOcrLockedName": "PaddleOCR VL (locked for PPT)",
  "taskForm.docUnverifiedHint": "PP canvas preprocessing still runs. This engine does not support PP/VL correction or final verification.",
  "taskForm.pptOcrLockedHint":
    "PPT mode is locked to PaddleOCR VL to preserve formulas, structure, and reading order. Preload and task execution use the same profile.",
  "taskForm.engineWarmup": "Preload Engine",
  "taskForm.engineWarming": "Loading...",
  "taskForm.engineReady": "Ready",
  "taskForm.engineError": "Load Failed",
  "taskForm.engineDegraded":
    "PaddleOCR-VL was requested but will fall back to local inference (paddle_server_python unset or invalid); OCR results won't match VL mode — please check the config",
  "taskForm.docUnwarpingTitle": "Curved-page correction",
  "taskForm.docUnwarpingDesc":
    "For curved book pages only; keep off for screens, PDFs, scans, and flat pages, and retry off if edge text is lost.",
  "taskForm.docUnwarpingUnsupported":
    "The current OCR profile does not support curved-page correction. Use GPU VL or cpu_structure.",
  "taskForm.gpuAuto": "Auto (recommended)",
  "taskForm.gpuAutoWithHint": "Auto ({hint})",
  "taskForm.llmConfigExpanded": "▾ LLM Refinement Settings",
  "taskForm.llmConfigCollapsed": "▸ LLM Refinement Settings",
  "taskForm.providerLabel": "Provider",
  "taskForm.provider_cloud": "Cloud API",
  "taskForm.provider_local": "Local Service",
  "taskForm.providerHint_cloud":
    "Call cloud models via litellm, including LLM entity detection (PII enhancement). API Key required.",
  "taskForm.providerHint_local":
    "Call local OpenAI-compatible services (vLLM / ollama / llama.cpp); data stays local. LLM entity detection is skipped, only regex redaction runs. Set API Base to a local URL, e.g. http://localhost:11434/v1.",
  "taskForm.modelName": "Model Name",
  "taskForm.modelNamePlaceholder": "e.g. openai/gpt-4o, openai/glm-5",
  "taskForm.apiBaseUrl": "API Base URL",
  "taskForm.apiBaseUrlPlaceholder": "e.g. https://poloai.top/v1 (must include /v1 or similar)",
  "taskForm.apiBaseUrlWarning": "The URL usually ends with /v1 or a similar version segment; otherwise the gateway may return its home page. Continue anyway?",
  "taskForm.apiKey": "API Key",
  "taskForm.apiKeyPlaceholder": "Leave empty to use server default key",
  "taskForm.apiKeyToggleShow": "Show key",
  "taskForm.apiKeyToggleHide": "Hide key",
  "taskForm.rememberConfig": "Remember settings",
  "taskForm.llmHint":
    "Leave empty to skip LLM refinement and output raw OCR results. Model name uses litellm format (provider/model).",
  "taskForm.storageWarning":
    " Settings (including API Key) are stored in plaintext in your browser.",
  "taskForm.codeModeTitle": "IDE Code Mode",
  "taskForm.codeModeDesc":
    "Enable when uploading IDE editor screenshots; output independent source files (.cc/.h/.gn/.py/...) under files/ instead of merged Markdown.",
  "taskForm.codeAdvancedCollapsed": "▸ Advanced code recognition settings",
  "taskForm.codeAdvancedExpanded": "▾ Advanced code recognition settings",
  "taskForm.secondaryColumnOcrTitle": "Second OCR pass per code column",
  "taskForm.secondaryColumnOcrDesc":
    "After the first full-image OCR locates code columns, enhance and OCR each column again. This takes longer and is off by default.",
  "taskForm.piiTitle": "Privacy Redaction",
  "taskForm.piiDesc":
    "When enabled, automatically detects and masks phone numbers, emails, ID numbers, and other PII. Custom sensitive words can also be added and work even when this is off.",
  "taskForm.piiRiskNote":
    "Entity detection may miss or misidentify text, including names in code or formulas. Image pixels are not redacted. Review before sharing.",
  "taskForm.piiWordPlaceholder": "Enter a sensitive word, press Enter to add",
  "taskForm.piiCodePlaceholder": "Code (optional, falls back to default placeholder)",
  "taskForm.piiWordAdd": "Add",
  "taskForm.piiWordRemove": "Remove {word}",
  // ── Local NER (person/org redaction runs on-device) ──
  "taskForm.nerReady":
    "Local NER ready: person / organization names are redacted on-device",
  "taskForm.nerUnavailableTitle":
    "Person / organization redaction needs a local NER environment",
  "taskForm.nerUnavailableDesc":
    "Privacy redaction is on: person / organization names are detected by a local model (data never leaves this machine, never goes to the cloud). spaCy or the language models were not found. Set it up with one click to enable; processing is blocked until setup completes.",
  "taskForm.nerMissingModels": "Missing models: {models}",
  "taskForm.nerSetupBtn": "Set up local NER environment",
  "taskForm.nerSetupRetry": "Retry setup",
  "taskForm.nerSetupRunning":
    "Installing local NER environment (first run downloads language models, please wait)…",
  "taskForm.nerSetupFailed": "Setup failed: {error}",
  "taskForm.nerSetupHint":
    "Installs spaCy and the Chinese/English language models (~150MB) into the backend's current Python environment. One time only.",
  "taskForm.nerSetupUnavailable":
    "This production runtime is immutable and cannot install dependencies at runtime. Use a release that includes local NER.",
  "taskForm.nerBlockedSubmit":
    "Finish setting up the local NER environment first, or turn off privacy redaction if you don't need person / organization redaction.",
  "taskForm.startProcessing": "Start Processing",

  // ── Task progress ──
  "taskProgress.stageInit": "Engine Init",
  "taskProgress.stagePreprocess": "Canvas and layout",
  "taskProgress.stageOcr": "OCR Recognition",
  "taskProgress.stageClean": "Text Cleaning",
  "taskProgress.stageMerge": "Dedup & Merge",
  "taskProgress.stageRefine": "LLM Refinement",
  "taskProgress.stageRender": "Render Output",
  "taskProgress.waiting": "Waiting to start",
  "taskProgress.taskLabel": "Task: {taskId}",
  "taskProgress.polling": "Polling",
  "taskProgress.subtasksLabel": "Processing {count} subdocuments in parallel",
  "taskProgress.phaseOcr": "OCR",
  "taskProgress.phaseLlm": "LLM Refine",
  "taskProgress.phasePostprocess": "Post-processing",
  "taskProgress.mainLabel": "Main",
  "taskProgress.streamingCount": "Sub-segment {current} (streaming)",
  // Structured progress messages emitted by backend pipeline.
  "progress.waiting": "Waiting to start",
  "progress.canvasPreprocess": "Canvas and PP layout {current}/{total}",
  "progress.ocrPage": "OCR {current}/{total}...",
  "progress.refineStream": "Streaming refine, segment {index}",
  "progress.refineSegment": "Refining segment {current}/{total}...",
  "progress.gapFill": "Filling gap {current}/{total}...",
  "progress.finalRefine": "Final document refine...",
  "progress.finalRefineChunks": "Final document refine... ({chunks} chunks in parallel)",
  "progress.piiRedaction": "PII redaction...",
  "progress.render": "Rendering output...",
  "progress.completed": "Completed",
  "progress.cancelled": "Task cancelled",
  "progress.failed": "Failed",
  "progress.llmUnavailable":
    "LLM provider unavailable ({model}); circuit broken for {cool_down_s}s, affected segments fell back to raw",

  // ── Task result ──
  "taskResult.title": "Results",
  "taskResult.downloadZip": "Download Results (zip)",
  "taskResult.exportLabel": "Also export:",
  "taskResult.exportFormat_docx": "Word",
  "taskResult.exportFormat_pdf": "PDF",
  "taskResult.exportFormat_xlsx": "Excel",
  "taskResult.exportFormat_pptx": "PPT",
  "taskResult.docTab": "Document {index}",
  "taskResult.processNew": "Process New Document",
  "taskResult.resetBtn": "Start Over",

  // ── Task detail ──
  "taskDetail.title": "Task Detail",
  "taskDetail.idLabel": "ID: {taskId}",
  "taskDetail.cancelTask": "Cancel Task",
  "taskDetail.cancelConfirm":
    "Are you sure you want to cancel task {taskId}?",
  "taskDetail.deleteTask": "Delete Task",
  "taskDetail.deleteConfirm":
    "Are you sure you want to delete task {taskId} and all its outputs? This action cannot be undone.",
  "taskDetail.downloadZip": "Download Results (zip)",
  "taskDetail.errorLabel": "Error: ",
  "taskDetail.loadingResults": "Loading results...",
  "taskDetail.docPreview": "Document Preview",
  "taskDetail.noResults": "No results available",
  "taskDetail.resultsError": "Failed to load task results, please retry later",
  "taskDetail.docSummaryAll": "All {total} sub-documents completed",
  "taskDetail.docSummaryPartial": "Completed {done}/{total}, {failed} failed",
  "taskDetail.docFailedTitle": "This sub-document failed to process",
  "taskDetail.docFailedHint": "Click \"Resume\" in the header to reuse completed parts and retry only the failures.",
  "taskDetail.warnings.pdf_pages_missing": "Source PDF is missing {count} rendered page(s) (bad pages skipped); the document is incomplete",
  "taskDetail.warnings.pptx_slides_unavailable": "Slide previews unavailable (LibreOffice not installed); the restored Markdown is unaffected",
  "taskDetail.warnings.vl_fell_back_to_local": "PaddleOCR-VL was requested but fell back to local inference (paddle_server_python unset or invalid path); OCR output does not match VL mode",
  "taskDetail.warnings.engine_degraded": "OCR engine degraded: {reason}",
  "taskDetail.warnings.segment_truncated": "Segment {index} refined output appears truncated",
  "taskDetail.warnings.document_truncated": "Document-level refined output appears truncated",
  "taskDetail.warnings.pii_entity_check_incomplete": "The name and organization privacy check did not finish. The document may still contain sensitive content.",
  "taskDetail.warnings.pii_layout_unavailable": "Privacy edits could not be mapped on {count} page(s); some source locations are unavailable, and affected PPTX slides use a vertical layout.",
  "taskDetail.warnings.pii_reply_projection_failed": "A model reply could not be safely reconciled with the checked source and was discarded.",
  "taskDetail.warnings.pii_reply_redaction_fallback": "The model reply revealed sensitive source content; the affected refinement was replaced with the redacted source.",
  "taskDetail.warnings.pii_record_preservation_fallback": "The result could not be verified to preserve the source; the source was retained.",
  "taskDetail.warnings.pii_profiling_disabled": "Profiling is disabled for this privacy-enabled task to avoid recording source content.",
  "taskDetail.warnings.ppvl_review_required": "PP and VL found {count} review signals in {groups} groups; see the quality report.",
  "taskDetail.warnings.ppvl_audit_unavailable": "The selected OCR does not support PP/VL correction and final verification; this result has not received that verification.",
  "taskDetail.warnings.gap_unfilled": "Gap (after {after_image}) could not be auto-filled",
  "taskDetail.warnings.repeat_review_skipped": "A long repetition needs review. The source was kept and affected refinement or gap filling was skipped; check the original and quality report.",
  "taskDetail.warnings.repeat_review_required": "A long repetition needs review. The OCR result was kept; check the original and quality report.",
  "taskDetail.warnings.code_files_summary": "Code mode: {files} file(s), {skipped} skipped",
  "taskDetail.warnings.code_pages_missing_lines": "Code mode: {count} page(s) skipped for missing line-level OCR ({pages}); their code is absent from the output — check the OCR of these pages",
  "taskDetail.warnings.legacy": "{text}",
  "taskDetail.loadError": "Failed to load task info",
  "taskDetail.loadingTask": "Loading task info...",
  "taskDetail.cancelFailed": "Cancel failed",
  "taskDetail.deleteFailed": "Delete failed",
  "taskDetail.retryFailed": "Retry failed",
  "taskDetail.retryHint": "Start from scratch (no output-dir reuse, re-OCRs every image)",
  "taskDetail.resumeTask": "Resume",
  "taskDetail.resumeHint": "Reuse the original output dir; skip images already OCR'd and only finish the rest",
  "taskDetail.resumeFailed": "Resume failed",
  "taskDetail.viewModeDoc": "Document",
  "taskDetail.viewModeCode": "Code",

  // ── Code-mode viewer (AGE-50) ──
  "codeViewer.loadingIndex": "Loading file index...",
  "codeViewer.indexError": "Failed to load index",
  "codeViewer.empty": "No source files were generated in code mode",
  "codeViewer.filesTitle": "Source files ({count})",
  "codeViewer.lines": "lines",
  "codeViewer.flags": "{count} flag(s)",
  "codeViewer.lineConflicts": "{count} source line(s) differ; expand to review",
  "codeViewer.conflictLine": "Original line {line}",
  "codeViewer.mergeSelection": "Selected during merge",
  "codeViewer.selectionDirectAnchor": "Provisional choice: directly read line number; check the photo",
  "codeViewer.selectionConfidence": "Provisional choice: higher OCR confidence; check the photo",
  "codeViewer.selectionMajority": "Provisional choice: most sources agree; check the photo",
  "codeViewer.selectionFirst": "Provisional choice: first source observed; check the photo",
  "codeViewer.loadingFile": "Loading file...",
  "codeViewer.fileError": "Failed to load file",
  "codeViewer.sourcePagesTitle": "Source pages",
  "codeViewer.sourcePagesCount": "{count} source pages (click to expand)",
  "codeViewer.noSourceImages": "No matching source image",
  "codeViewer.magnifierHint": "Hover a code line to magnify its source photo",
  "codeViewer.editAreaLabel": "Edit code file content",
  "codeViewer.saveError": "Failed to save code file",
  "codeViewer.liveDiagnosticPending": "Checking...",
  "codeViewer.liveDiagnosticError": "Live syntax check failed",
  "codeViewer.diagnosticsTitle": "Current diagnostics ({count})",
  "codeViewer.acceptDiagnostic": "Accept diagnostic",
  "codeViewer.clearAcceptedDiagnostics": "Restore accepted diagnostics",
  "codeViewer.acceptedDiagnostics": "{count} diagnostic(s) accepted",
  "codeViewer.compile.passed": "Compile OK",
  "codeViewer.compile.failed": "Compile failed",
  "codeViewer.compile.skipped": "Compile skipped",

  // ── WYSIWYG editor ──
  "editor.placeholder": "Edit the document here…",
  "editor.paragraph": "Body",
  "editor.h1": "Heading 1",
  "editor.h2": "Heading 2",
  "editor.h3": "Heading 3",
  "editor.h4": "Heading 4",
  "editor.bold": "Bold (Ctrl+B)",
  "editor.italic": "Italic (Ctrl+I)",
  "editor.strike": "Strikethrough",
  "editor.inlineCode": "Inline code",
  "editor.bulletList": "Bullet list",
  "editor.orderedList": "Numbered list",
  "editor.blockquote": "Blockquote",
  "editor.hr": "Horizontal rule",
  "editor.insertTable": "Insert table",
  "editor.link": "Link",
  "editor.insertFigure": "Insert figure (re-crop from a source image)",
  "editor.insertMathInline": "Insert inline formula",
  "editor.insertMathBlock": "Insert block formula",
  "editor.mathEditSource": "Edit LaTeX source",
  "editor.mathEditVisual": "Visual editor",
  "editor.linkPrompt": "Enter URL (leave empty to remove)",
  "editor.undo": "Undo (Ctrl+Z)",
  "editor.redo": "Redo (Ctrl+Y)",

  // ── Re-crop figure dialog ──
  "figureCrop.title": "Re-crop figure",
  "figureCrop.hint": "Pick a source image, drag the box over the figure to insert, then confirm to insert at the cursor.",
  "figureCrop.loading": "Loading source images…",
  "figureCrop.noSources": "No source images available",
  "figureCrop.sourceLabel": "Source image",
  "figureCrop.fromCursorPage": "Auto-selected the source image for the page at your cursor; switch above if needed",
  "figureCrop.modeRect": "Rectangle",
  "figureCrop.modeQuad": "Four-corner correction",
  "figureCrop.quadHint": "Drag the 4 corner points to the figure's top-left / top-right / bottom-right / bottom-left; on confirm it is auto rotation- and perspective-corrected to a straight view.",  "figureCrop.confirm": "Crop & insert",
  "figureCrop.submitting": "Cropping…",

  // ── App-level ──
  "app.processingFailed": "Processing Failed",
  "app.unknownError": "Unknown error",

  // ── Back to top ──
  "backToTop.label": "Back to top",

  // ── Token settings ──
  "tokenSettings.title": "API Token",
  "tokenSettings.hintPrefix": "Corresponds to server environment variable ",
  "tokenSettings.hintSuffix": ". Leave empty if not configured.",
  "tokenSettings.placeholder": "Paste API Token",
  "tokenSettings.ariaLabel": "API Token Settings",
  "tokenSettings.howToTitle": "How to get your token",
  "tokenSettings.howToDeviceStep1":
    "On the machine running the backend, open a terminal",
  "tokenSettings.howToDeviceStep2":
    "Run this command to read the auto-generated token: ",
  "tokenSettings.howToDeviceStep3":
    "Copy the token and paste it into the field below, then save",
  "tokenSettings.howToDeviceNote":
    "The backend generates this token on first start and stores it in the " +
    "file above; it stays the same across restarts.",
  "tokenSettings.howToEnvStep1": "The token is set by the deployer via the ",
  "tokenSettings.howToEnvStep1Suffix": " environment variable",
  "tokenSettings.howToEnvStep2":
    "Ask whoever deployed the service for the token, or check the startup " +
    "config, then paste it below and save",
  "tokenSettings.insecureNote":
    "This service runs in local insecure mode; no token is required.",
  "tokenSettings.generate": "Generate New Token",
  "tokenSettings.generating": "Generating...",
  "tokenSettings.revoke": "Revoke Server Token",
  "tokenSettings.revoking": "Revoking...",
  "tokenSettings.deviceManageHint":
    "Rotate or revoke the backend-generated device token. A currently saved valid token is required.",
  "tokenSettings.manageNeedsSavedToken":
    "Save the current valid token before generating or revoking the backend device token from the UI.",
  "tokenSettings.envManagedNote":
    "This token is managed by the deployment environment and cannot be generated or deleted in the UI.",
  "tokenSettings.unmanagedNote":
    "This token source cannot be generated or deleted in the UI.",
  "tokenSettings.createSuccess":
    "A new token was generated and saved. The old token is no longer valid.",
  "tokenSettings.deleteSuccess":
    "The current token was revoked. Read the device token again on the deployment machine before saving it here.",
  "tokenSettings.deleteConfirm":
    "Revoking this token will immediately invalidate the token saved in this browser. You will need to read and save the new token again. Continue?",
  "tokenSettings.operationFailed": "Token operation failed",
  // ── Missing-token top banner ──
  "tokenBanner.message": "No API token set — set one to access the backend",
  "tokenBanner.action": "Set token",

  // ── File uploader ──
  "fileUploader.selectFiles": "Select Files",
  "fileUploader.selectDir": "Select Directory",
  "fileUploader.fileTypeHint":
    "Supports JPG, PNG, BMP, TIFF images, or PDF/PPTX documents. Each batch must be all images, all PDFs, or all PPTX files, not mixed. Selecting a directory traverses subdirectories automatically.",
  "fileUploader.mixedInputError":
    "Each batch must be all images, all PDFs, or all PPTX files, not mixed. Upload them separately.",
  "fileUploader.uploading": "Uploading... {uploaded} / {total}",
  "fileUploader.cancelUpload": "Cancel Upload",
  "fileUploader.uploadComplete": "Upload complete: {count} files",
  "fileUploader.skippedFiles": "Skipped {count} unsupported files",
  "fileUploader.useUploaded": "Use Uploaded Files",
  "fileUploader.confirmed": "Confirmed",
  "fileUploader.reselect": "Re-select",
  "fileUploader.uploadFailed": "Upload failed",

  // ── Directory picker ──
  "dirPicker.title": "Select Output Directory",
  "dirPicker.currentPath": "Current path: ",
  "dirPicker.parentDir": ".. (Parent directory)",
  "dirPicker.emptyDir": "(Empty directory)",
  "dirPicker.newDirPlaceholder":
    "Enter new directory name (optional, leave empty for current directory)",
  "dirPicker.selectWithDir": "Select: {path}/{dir}",
  "dirPicker.selectPath": "Select: {path}",
  "dirPicker.accessError": "Cannot access directory",

  // ── Source images ──
  "sourceImages.title": "Source Files",
  "sourceImages.lightboxAlt": "Enlarged view",
  "sourceImages.layoutOverlay": "Layout overview",

  // ── Upload preview ──
  "uploadPreview.title": "Upload Preview",
  "uploadPreview.photoCount": "{count} photos",
  "uploadPreview.groupCount": "{count} files",
  "uploadPreview.ungrouped": "Ungrouped",
  "uploadPreview.noImages": "No files available",
  "uploadPreview.deleting": "Deleting...",
  "uploadPreview.pptxDocument": "PPTX document (click to open in a new tab)",
  "uploadPreview.pdfDocument": "PDF document (click to open in a new tab)",

  // ── Source picker (local / server) ──
  "sourcePicker.localTab": "Local",
  "sourcePicker.serverTab": "Server",
  "sourcePicker.currentPath": "Current path: ",
  "sourcePicker.parentDir": ".. (Parent directory)",
  "sourcePicker.emptyDir": "(No images, PDFs, or subdirectories here)",
  "sourcePicker.useThisDir": "Use this directory",
  "sourcePicker.useSelectedFiles": "Use {count} selected file(s)",
  "sourcePicker.confirmed": "Selected: {path}",
  "sourcePicker.reset": "Re-select",
  "sourcePicker.browseError": "Failed to browse directory",
  "sourcePicker.stageError": "Failed to register server files",
  "sourcePicker.fileCheckboxAria": "Select {name}",
  "sourcePicker.pathPlaceholder": "Jump to a server path (optional)",
  "sourcePicker.goPath": "Go",
  "sourcePicker.sizeKB": "{size} KB",
  "sourcePicker.imageCount": "{count} images",

  // ── PPT 模式 i18n（taskForm / progress / errors 集中补充）──
  "taskForm.modeLabel": "Processing Mode",
  "taskForm.mode_doc": "Document",
  "taskForm.mode_code": "Code",
  "taskForm.mode_ppt": "PPT",
  "taskForm.docModeDesc":
    "Default: restore document photos to formatted Markdown, with cross-page dedup.",
  "taskForm.pptModeDesc":
    "Restore screen-shot slides to ordered Markdown: auto perspective rectify, text + formulas (LaTeX); chemical structures / charts cropped as images.",
  "taskForm.refineTitle": "LLM Refine",
  "taskForm.refineDesc":
    "Applies to all modes (Document / Code / PPT): when on, refine OCR results with the LLM (document by segment, PPT by page); when off, output cleaned OCR text only.",
  "progress.pptPage": "PPT mode: refining page {current}/{total}",
  "progress.pptPagePlain": "PPT mode: processing page {current}/{total}",
  "progress.pptRender": "PPT mode: assembling document...",
  "progress.codeLayout": "Code mode: analyzing layout {current}/{total}",
  "progress.codeGroup": "Code mode: grouped into {count} source file(s)",
  "progress.codeRefine": "Code mode: LLM refine {current}/{total}",
  "progress.codeRepairWindow":
    "Code mode: repairing file {current}/{total} (window {window}/{windows})",
  "progress.codeRender": "Code mode: wrote {count} file(s)",
  // ── API business errors ──
  "errors.api.mode_conflict":
    "Mode conflict: Document / Code / PPT are mutually exclusive",
  "errors.api.ocr_option_unsupported":
    "The current OCR configuration does not support curved-page correction. Use GPU VL or cpu_structure.",
  "errors.api.llm_api_base_rejected":
    "LLM api_base rejected by security policy: must be a public http(s) " +
    "address or in the server allowlist (private/internal/link-local " +
    "addresses are blocked)",
  "errors.api.output_dir_rejected":
    "output_dir rejected by security policy: must be under the server's " +
    "trusted work root (defaults to the system temp dir, configurable via " +
    "DOCRESTORE_WORK_ROOT) to prevent deleting arbitrary directories",
  "errors.api.unauthorized":
    "Missing or invalid API Token — set it in the sidebar under " +
    "\"API Token Settings\"",
  "errors.api.service_not_initialized": "Service not initialized",
  "errors.api.engine_manager_not_initialized": "OCR engine manager not initialized",
  "errors.api.task_not_found": "Task not found",
  "errors.api.task_result_not_ready": "Task is not completed or has failed",
  "errors.api.task_no_results": "Task has no results yet (not completed or root error)",
  "errors.api.task_result_index_out_of_range": "Result index out of range",
  "errors.api.task_action_conflict": "Task action conflict: {reason}",
  "errors.api.asset_not_found": "Asset not found",
  "errors.api.file_not_found": "File not found",
  "errors.api.image_not_found": "Image not found",
  "errors.api.code_dir_not_found": "Code directory not found",
  "errors.api.files_index_not_found":
    "Files index not generated (non-code mode or not finished)",
  "errors.api.files_index_parse_error": "Failed to parse files index: {reason}",
  "errors.api.files_index_bad_format": "Files index format invalid (not an array)",
  "errors.api.layout_not_found": "Layout data not found",
  "errors.api.code_layout_not_found": "Code layout data not found",
  "errors.api.read_failed": "Read failed: {reason}",
  "errors.api.invalid_filename": "Invalid filename",
  "errors.api.markdown_update_failed": "Save failed: {reason}",
  "errors.api.invalid_crop_region": "Invalid crop region (missing or degenerate box / corners)",
  "errors.api.upload_session_not_found": "Upload session not found",
  "errors.api.upload_session_completed": "Session is finalized, cannot continue",
  "errors.api.upload_session_no_files": "Session has no files",
  "errors.api.upload_file_not_found": "Upload file not found",
  "errors.api.cleanup_statuses_empty": "statuses must not be empty",
  "errors.api.cleanup_statuses_invalid":
    "Only completed / failed tasks may be cleaned up; invalid: {invalid}",
  "errors.api.stage_paths_empty": "paths must not be empty",
  "errors.api.stage_too_many_files": "At most {max} files per request",
  "errors.api.stage_path_not_absolute": "Path must be absolute: {path}",
  "errors.api.stage_path_unresolvable": "Path cannot be resolved: {path} ({reason})",
  "errors.api.stage_path_not_file": "Not a regular file: {path}",
  "errors.api.stage_path_bad_ext": "Unsupported file type: {path}",
  "errors.api.stage_symlink_failed": "Failed to create symlink: {path} → {reason}",
  "errors.api.browse_not_dir": "Path is not a directory: {path}",
  "errors.api.browse_permission_denied": "Permission denied: {path}",
  "errors.api.ner_backend_unavailable":
    "Local NER not ready: person/organization redaction is enabled but spaCy or the language models are not installed. Set up the local NER environment from the task form, or turn off privacy redaction.",
  "errors.api.ner_setup_in_progress":
    "Local NER environment installation is in progress, please wait.",
  "errors.api.ner_setup_invalid_model":
    "Invalid model name; installation rejected.",
  "errors.api.ner_setup_unavailable":
    "This production runtime is immutable; local NER must be included at build time.",
  "errors.api.export_format_unsupported": "Unsupported export format: {format}",
  "errors.api.json_not_available":
    "Structured JSON is not available for this result (code mode or missing document.md).",
  "errors.api.export_tool_unavailable":
    "Export dependency not installed: {tool}. Install it on the server and retry, or download the zip (markdown) instead.",
  "errors.api.export_failed":
    "Export failed ({format}). Please retry or download the zip instead.",

  // ── HTTP status diagnostic hints ──
  "errors.http.413":
    "Request body too large (HTTP 413). Check starlette MultiPartParser / reverse proxy max body size.",
  "errors.http.504":
    "Gateway timeout (HTTP 504). Backend exceeded proxy timeout; tune vite proxyTimeout or backend keep-alive.",
  "errors.http.5xx": "Backend error. Inspect backend logs for the stack trace.",

  // ── Client-side errors ──
  "errors.client.parseFailed": "Response parse failed: not valid JSON",
  "errors.client.parseFailedHint":
    "Backend may have returned HTML (502/504 gateway page) or been rewritten by middleware.",
  "errors.client.uploadNetworkFailed":
    "Upload failed ({count} files / {sizeMb} MB / {elapsedMs}ms): {detail}",
  "errors.client.uploadNetworkFailedHint":
    "Browser did not receive an HTTP response. Common causes: ① Vite proxy / reverse proxy timed out (raised to unlimited; older dev server needs restart); ② backend crashed or OOM (check backend logs); ③ /tmp full (df -h /tmp); ④ upload exceeded starlette MultiPartParser limit. Files in batch: {filenames}. Debug: open F12 Network for the exact net::ERR_*, or bypass the proxy via http://127.0.0.1:8000/api/v1.",

  // ── Task / upload hook fallback ──
  "errors.task.runFailed": "Task failed",
  "errors.task.runFailedWithReason": "Task failed: {reason}",
  "errors.task.resultFetchFailed": "Failed to fetch results, please retry",
  "errors.task.createFailed": "Failed to create task",
  "errors.upload.confirmFailed": "Failed to confirm upload",
  "errors.upload.deleteFailed": "Failed to delete image",
  "errors.upload.noneSucceeded": "No files uploaded successfully",
  "errors.upload.batchFailed":
    "Batch {batch}/{total} failed (succeeded {uploaded}/{count}):\n{cause}",
  "errors.unknown": "Unknown error",
};
