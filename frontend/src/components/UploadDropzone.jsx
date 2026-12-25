import { useEffect, useId, useRef, useState } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  FileImage,
  FileSpreadsheet,
  FileText,
  Loader2,
  Trash2,
  UploadCloud,
} from 'lucide-react';
import ActionErrorBanner from './ActionErrorBanner.jsx';
import { Link } from 'react-router-dom';
import { useSite } from '../context/siteContext.js';
import { getSession, subscribeToJobEvents, uploadSession } from '../api/client.js';

const BASE_EXTENSIONS = ['.jpg', '.jpeg', '.png', '.webp', '.pdf'];
const SLIDE_EXTENSIONS = ['.ppt', '.pptx'];

const STAGE_STEPS = [
  { id: 'stage1', label: 'Preparing your pages' },
  { id: 'stage2', label: 'Finding everything on the page' },
  { id: 'stage2_5', label: 'Reading maths and tables' },
];

function getExt(filename) {
  const idx = (filename || '').lastIndexOf('.');
  return idx >= 0 ? filename.slice(idx).toLowerCase() : '';
}

function formatBytes(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function FileTypeIcon({ filename }) {
  const ext = getExt(filename);
  if (ext === '.ppt' || ext === '.pptx') {
    return <FileSpreadsheet className="h-4 w-4 text-amber-600 shrink-0" />;
  }
  if (ext === '.pdf') {
    return <FileText className="h-4 w-4 text-rose-600 shrink-0" />;
  }
  return <FileImage className="h-4 w-4 text-indigo-600 shrink-0" />;
}

export default function UploadDropzone({
  maxPagesPerSession = 5,
  asyncJobsSupported = true,
  hasKey = false,
  onSessionReady,
  onOpenSettings,
}) {
  const { config } = useSite();
  // Until the config loads, let the server decide about slides.
  const slidesOk = !config.loaded || config.slides_supported;
  const accepted = slidesOk ? [...BASE_EXTENSIONS, ...SLIDE_EXTENSIONS] : BASE_EXTENSIONS;
  const formatNames = slidesOk ? 'JPG, PNG, WEBP, PDF or PowerPoint' : 'JPG, PNG, WEBP or PDF';
  const needsKey = config.loaded && !config.platform_ai_available && !hasKey;
  const inputId = useId();
  const titleId = useId();

  const [files, setFiles] = useState([]);
  const [title, setTitle] = useState('');
  const [isDragging, setIsDragging] = useState(false);

  const [uploading, setUploading] = useState(false);
  const [stageState, setStageState] = useState({
    stage1: 'pending',
    stage2: 'pending',
    stage2_5: 'pending',
  });
  const [statusMessage, setStatusMessage] = useState('');
  const [errorInfo, setErrorInfo] = useState(null);
  const [blurWarningSession, setBlurWarningSession] = useState(null);

  const totalBytes = files.reduce((sum, file) => sum + file.size, 0);
  const tooBig = config.loaded && totalBytes > config.max_upload_bytes;

  const abortRef = useRef(null);
  const unsubscribeRef = useRef(null);

  useEffect(() => {
    return () => {
      abortRef.current?.abort();
      unsubscribeRef.current?.();
    };
  }, []);

  function addFiles(fileList) {
    const incoming = Array.from(fileList || []);
    if (!incoming.length) return;

    const valid = [];
    const rejected = [];
    for (const file of incoming) {
      if (accepted.includes(getExt(file.name))) {
        valid.push(file);
      } else {
        rejected.push(file.name);
      }
    }

    if (rejected.length > 0) {
      setErrorInfo({
        message: `Can’t open ${rejected.join(', ')}. Use ${formatNames}.${
          !slidesOk && rejected.some((name) => SLIDE_EXTENSIONS.includes(getExt(name)))
            ? ' Export your slides as a PDF first.'
            : ''
        }`,
        status: 400,
      });
    } else {
      setErrorInfo(null);
    }

    if (valid.length > 0) {
      setFiles((prev) => {
        const seen = new Set(prev.map((f) => `${f.name}:${f.size}:${f.lastModified}`));
        const merged = [...prev];
        for (const file of valid) {
          const key = `${file.name}:${file.size}:${file.lastModified}`;
          if (!seen.has(key)) {
            seen.add(key);
            merged.push(file);
          }
        }
        return merged;
      });
    }
  }

  function handleRemoveFile(targetIdx) {
    setFiles((prev) => prev.filter((_, idx) => idx !== targetIdx));
  }

  function handleResetForRetake() {
    abortRef.current?.abort();
    unsubscribeRef.current?.();
    setUploading(false);
    setBlurWarningSession(null);
    setStageState({ stage1: 'pending', stage2: 'pending', stage2_5: 'pending' });
    setStatusMessage('');
    setErrorInfo(null);
    setFiles([]);
  }

  async function handleSubmit(event) {
    event.preventDefault();
    if (!files.length || uploading || tooBig) return;

    abortRef.current?.abort();
    unsubscribeRef.current?.();
    const controller = new AbortController();
    abortRef.current = controller;

    setUploading(true);
    setErrorInfo(null);
    setBlurWarningSession(null);
    setStageState({ stage1: 'active', stage2: 'pending', stage2_5: 'pending' });
    setStatusMessage('Uploading your notes…');

    try {
      const finalizeSession = (fullSession) => {
        setUploading(false);
        const blurryPages = (fullSession.pages || []).filter((p) => p.is_blurry);
        if (blurryPages.length > 0) {
          setBlurWarningSession(fullSession);
          return;
        }
        onSessionReady?.(fullSession);
      };

      if (!asyncJobsSupported) {
        setStageState({ stage1: 'active', stage2: 'active', stage2_5: 'pending' });
        setStatusMessage(
          'Reading your notes. This can take a minute or two.',
        );
        const fullSession = await uploadSession(files, title, {
          asyncMode: false,
          signal: controller.signal,
        });
        if (controller.signal.aborted) return;
        setStageState({ stage1: 'done', stage2: 'done', stage2_5: 'done' });
        finalizeSession(fullSession);
        return;
      }

      const job = await uploadSession(files, title, {
        asyncMode: true,
        signal: controller.signal,
      });
      if (controller.signal.aborted) return;

      const finishSession = async () => {
        const fullSession = await getSession(job.session_id, {
          signal: controller.signal,
        });
        if (controller.signal.aborted) return;
        finalizeSession(fullSession);
      };

      unsubscribeRef.current = subscribeToJobEvents(job.job_id, {
        onEvent: (evt) => {
          if (controller.signal.aborted) return;
          if (evt.message) {
            setStatusMessage(evt.message);
          }
          if (evt.event === 'stage1_started') {
            setStageState({ stage1: 'active', stage2: 'pending', stage2_5: 'pending' });
          } else if (evt.event === 'stage1_done') {
            setStageState({ stage1: 'done', stage2: 'active', stage2_5: 'pending' });
          } else if (evt.event === 'stage2_started') {
            setStageState({ stage1: 'done', stage2: 'active', stage2_5: 'pending' });
          } else if (evt.event === 'stage2_done') {
            setStageState({ stage1: 'done', stage2: 'done', stage2_5: 'active' });
          } else if (evt.event === 'stage2_5_started') {
            setStageState({ stage1: 'done', stage2: 'done', stage2_5: 'active' });
          } else if (evt.event === 'stage2_5_done') {
            setStageState({ stage1: 'done', stage2: 'done', stage2_5: 'done' });
          } else if (evt.event === 'completed') {
            setStageState({ stage1: 'done', stage2: 'done', stage2_5: 'done' });
            void finishSession().catch((err) => {
              if (err?.name !== 'AbortError') {
                setUploading(false);
                setErrorInfo({ message: err?.message || 'Failed to load processed session.' });
              }
            });
          } else if (evt.event === 'failed') {
            setUploading(false);
            setErrorInfo({
              message: evt.message || evt.data?.error || 'Session ingestion failed.',
              status: 400,
            });
          }
        },
        onError: () => {
          if (!controller.signal.aborted) {
            setUploading(false);
            setErrorInfo({
              message: 'The connection dropped while reading your notes. Please try again.',
            });
          }
        },
      });
    } catch (err) {
      if (err?.name !== 'AbortError') {
        setUploading(false);
        setStageState({ stage1: 'pending', stage2: 'pending', stage2_5: 'pending' });
        setErrorInfo({
          message: err?.message || 'Upload failed.',
          status: err?.status ?? 500,
          detail: err?.detail ?? null,
          retryAfter: err?.retryAfter ?? null,
        });
      }
    }
  }

  if (blurWarningSession) {
    const blurryPages = (blurWarningSession.pages || []).filter((p) => p.is_blurry);
    const pageLabels = blurryPages.map((p) => `Page ${p.page_number}`).join(', ');
    return (
      <div className="w-full max-w-xl rounded-2xl border border-amber-300 bg-white p-6 shadow-sm space-y-4">
        <div className="flex items-start gap-3">
          <div className="h-10 w-10 rounded-xl bg-amber-100 text-amber-700 flex items-center justify-center shrink-0">
            <AlertTriangle className="h-5 w-5" />
          </div>
          <div className="space-y-1">
            <h2 className="text-sm font-semibold text-slate-900">
              {pageLabels} looks blurry
            </h2>
            <p className="text-xs text-slate-600 leading-relaxed">
              Small symbols and minus signs may be misread. A sharper photo usually fixes this.
            </p>
          </div>
        </div>

        <div className="rounded-lg bg-amber-50/70 border border-amber-200 px-3 py-2 text-xs text-amber-900 space-y-1">
          {blurryPages.map((p) => (
            <div key={p.page_number} className="flex items-center justify-between">
              <span className="font-medium">Page {p.page_number}</span>
              <span>Sharpness score: {p.sharpness_score}</span>
            </div>
          ))}
        </div>

        <div className="flex flex-wrap items-center justify-end gap-2">
          <button
            type="button"
            onClick={handleResetForRetake}
            className="rounded-lg border border-slate-300 bg-white px-3.5 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50 cursor-pointer"
          >
            Use another photo
          </button>
          <button
            type="button"
            onClick={() => onSessionReady?.(blurWarningSession)}
            className="rounded-lg bg-indigo-600 px-4 py-2 text-xs font-semibold text-white hover:bg-indigo-700 cursor-pointer"
          >
            Continue anyway
          </button>
        </div>
      </div>
    );
  }

  return (
    <form
      onSubmit={handleSubmit}
      className="w-full max-w-xl rounded-2xl border border-slate-200 bg-white p-6 shadow-xs space-y-4"
    >
      <div className="space-y-1">
        <h1 className="text-base font-semibold text-slate-900">Add your notes</h1>
        <p className="text-xs text-slate-500">
          Photos of handwritten notes, lecture PDFs{slidesOk ? ' or slides' : ''}, up to{' '}
          {maxPagesPerSession} pages.
        </p>
      </div>

      {needsKey && (
        <div
          role="status"
          className="rounded-lg border border-amber-400 bg-amber-50 p-3 text-sm leading-relaxed text-amber-950"
        >
          Included credits are off right now, so reading notes needs your own Gemini key.{' '}
          <button
            type="button"
            onClick={onOpenSettings}
            className="font-semibold underline cursor-pointer"
          >
            Add your key
          </button>{' '}
          or{' '}
          <Link to="/demo" className="font-semibold underline">
            try the sample
          </Link>
          .
        </div>
      )}

      <div>
        <label htmlFor={titleId} className="block text-xs font-medium text-slate-700 mb-1">
          Title (optional)
        </label>
        <input
          id={titleId}
          type="text"
          maxLength={120}
          disabled={uploading}
          value={title}
          onChange={(e) => setTitle(e.target.value)}
          placeholder="e.g. Dual simplex, lecture 4"
          className="w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm text-slate-900 placeholder:text-slate-400 focus:outline-none focus:ring-2 focus:ring-indigo-500/30 focus:border-indigo-500 disabled:bg-slate-50"
        />
      </div>

      <div
        onDragOver={(e) => {
          e.preventDefault();
          if (!uploading) setIsDragging(true);
        }}
        onDragLeave={(e) => {
          e.preventDefault();
          setIsDragging(false);
        }}
        onDrop={(e) => {
          e.preventDefault();
          setIsDragging(false);
          if (!uploading) addFiles(e.dataTransfer.files);
        }}
        className={`rounded-xl border-2 border-dashed p-6 text-center transition-colors ${
          isDragging
            ? 'border-indigo-500 bg-indigo-50/70'
            : 'border-slate-300 bg-slate-50/60 hover:border-slate-400'
        }`}
      >
        <input
          id={inputId}
          type="file"
          multiple
          accept={accepted.join(',')}
          disabled={uploading}
          onChange={(e) => {
            addFiles(e.target.files);
            e.target.value = '';
          }}
          className="sr-only"
        />
        <label
          htmlFor={inputId}
          className={`flex flex-col items-center gap-2 ${
            uploading ? 'cursor-not-allowed opacity-60' : 'cursor-pointer'
          }`}
        >
          <div className="h-11 w-11 rounded-xl bg-indigo-100 text-indigo-600 flex items-center justify-center">
            <UploadCloud className="h-5 w-5" />
          </div>
          <div className="space-y-0.5">
            <p className="text-sm font-medium text-slate-800">
              Drag &amp; drop files here, or{' '}
              <span className="text-indigo-600 underline underline-offset-2">browse</span>
            </p>
            <p className="text-[11px] text-slate-500">{formatNames}</p>
          </div>
        </label>
      </div>

      {files.length > 0 && (
        <ul className="space-y-1.5 max-h-36 overflow-y-auto pr-1">
          {files.map((file, idx) => (
            <li
              key={`${file.name}:${file.size}:${file.lastModified}`}
              className="flex items-center justify-between gap-2 rounded-lg border border-slate-200 bg-slate-50 px-3 py-1.5 text-xs"
            >
              <div className="flex items-center gap-2 min-w-0">
                <FileTypeIcon filename={file.name} />
                <span className="font-medium text-slate-800 truncate">{file.name}</span>
                <span className="text-slate-400 shrink-0">{formatBytes(file.size)}</span>
              </div>
              <button
                type="button"
                disabled={uploading}
                aria-label={`Remove ${file.name}`}
                onClick={() => handleRemoveFile(idx)}
                className="text-slate-400 hover:text-rose-600 disabled:opacity-40 cursor-pointer"
              >
                <Trash2 className="h-3.5 w-3.5" />
              </button>
            </li>
          ))}
        </ul>
      )}

      {files.length > maxPagesPerSession && (
        <div
          role="status"
          className="flex items-start gap-2 rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-900"
        >
          <AlertTriangle className="h-4 w-4 text-amber-600 shrink-0 mt-0.5" />
          <span>
            That’s {files.length} files, and the limit is {maxPagesPerSession} pages. Remove some
            {maxPagesPerSession < config.byok_max_pages
              ? `, or add your own Gemini key for up to ${config.byok_max_pages}.`
              : '.'}
          </span>
        </div>
      )}

      {files.length <= maxPagesPerSession &&
        files.some(
          (f) => ['.pdf', '.ppt', '.pptx'].includes(getExt(f.name)) && f.size > 2 * 1024 * 1024,
        ) && (
          <p className="text-[11px] text-amber-800 bg-amber-50/70 border border-amber-200 rounded-lg px-2.5 py-1.5">
            Large file. Only documents of up to {maxPagesPerSession} pages can be read.
          </p>
        )}

      {tooBig && (
        <p role="alert" className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-800">
          These files are {formatBytes(totalBytes)} together, and the limit here is{' '}
          {formatBytes(config.max_upload_bytes)}. Remove some, or use smaller photos.
        </p>
      )}

      {uploading && (
        <div
          role="status"
          aria-live="polite"
          className="rounded-xl border border-indigo-200 bg-indigo-50/60 p-3.5 space-y-2.5"
        >
          <p className="text-xs font-medium text-indigo-900">{statusMessage}</p>
          <div className="space-y-1.5">
            {STAGE_STEPS.map((step) => {
              const state = stageState[step.id];
              return (
                <div key={step.id} className="flex items-center gap-2 text-xs">
                  {state === 'done' ? (
                    <CheckCircle2 className="h-3.5 w-3.5 text-emerald-600 shrink-0" />
                  ) : state === 'active' ? (
                    <Loader2 className="h-3.5 w-3.5 text-indigo-600 animate-spin shrink-0" />
                  ) : (
                    <span className="h-3.5 w-3.5 rounded-full border border-slate-300 shrink-0" />
                  )}
                  <span
                    className={
                      state === 'done'
                        ? 'text-emerald-800 font-medium'
                        : state === 'active'
                          ? 'text-indigo-900 font-semibold'
                          : 'text-slate-500'
                    }
                  >
                    {step.label}
                  </span>
                </div>
              );
            })}
          </div>
        </div>
      )}

      <ActionErrorBanner
        errorInfo={errorInfo}
        loading={uploading}
        onOpenSettings={onOpenSettings}
      />

      <div className="flex items-center justify-end gap-2 pt-1">
        <button
          type="submit"
          disabled={!files.length || uploading || tooBig}
          className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-xs font-semibold text-white hover:bg-indigo-700 disabled:opacity-45 cursor-pointer disabled:cursor-not-allowed"
        >
          {uploading ? (
            <>
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
              <span>Reading…</span>
            </>
          ) : (
            <>
              <UploadCloud className="h-3.5 w-3.5" />
              <span>Read my notes</span>
            </>
          )}
        </button>
      </div>
    </form>
  );
}
