import React, { useEffect, useState } from 'react';
import toast from 'react-hot-toast';
import { Loader2, CheckCircle2, XCircle, ChevronUp, ChevronDown, X, ExternalLink } from 'lucide-react';
import {
  getQueueJobs,
  JOB_QUEUE_EVENT,
  removeQueueJob,
  setPendingRestoreJobId,
  updateQueueJob,
  type QueuedJob,
} from '../services/jobQueueService';
import { getOneClickJobStatus } from '../services/oneclickApi';

interface GlobalJobQueueBarProps {
  currentPath: string;
  onNavigate: (path: string) => void;
}

export const GlobalJobQueueBar: React.FC<GlobalJobQueueBarProps> = ({ currentPath, onNavigate }) => {
  const [jobs, setJobs] = useState<QueuedJob[]>(() => getQueueJobs());
  const [expanded, setExpanded] = useState(false);

  useEffect(() => {
    const sync = () => setJobs(getQueueJobs());
    window.addEventListener(JOB_QUEUE_EVENT, sync);
    window.addEventListener('storage', sync);
    return () => {
      window.removeEventListener(JOB_QUEUE_EVENT, sync);
      window.removeEventListener('storage', sync);
    };
  }, []);

  // Background polling for all queued/processing jobs regardless of active page
  useEffect(() => {
    const activeJobs = jobs.filter((j) => j.status === 'queued' || j.status === 'processing');
    if (activeJobs.length === 0) return;

    let cancelled = false;
    const poll = async () => {
      for (const job of activeJobs) {
        if (cancelled) break;
        try {
          const st = await getOneClickJobStatus(job.jobId);
          if (cancelled) break;
          const prevStatus = job.status;
          updateQueueJob(job.jobId, {
            status: st.status,
            progress: st.progress,
            step: st.step,
            message: st.message,
            gdrive_url: st.gdrive_url,
          });
          if (prevStatus !== 'completed' && st.status === 'completed') {
            toast.success(`🎬 "${job.title}" ပြီးဆုံးပါပြီ!`);
          } else if (prevStatus !== 'failed' && st.status === 'failed') {
            toast.error(`"${job.title}" မအောင်မြင်ပါ`);
          }
        } catch (err: any) {
          if (String(err?.message || '').includes('not found')) {
            updateQueueJob(job.jobId, {
              status: 'failed',
              message: 'Server restarted or job expired',
            });
          }
        }
      }
    };

    const timer = setInterval(poll, 3000);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [jobs]);

  if (jobs.length === 0) return null;

  const activeJobs = jobs.filter((j) => j.status === 'queued' || j.status === 'processing');
  const primaryJob = activeJobs[0] || jobs[0];

  // Hide compact pill if user is already viewing that single active job on its own page
  const isViewingSingleActive =
    !expanded &&
    jobs.length === 1 &&
    (currentPath === primaryJob.module);

  if (isViewingSingleActive) return null;

  const handleOpenJob = (job: QueuedJob) => {
    setPendingRestoreJobId(job.module, job.jobId);
    onNavigate(job.module);
    setExpanded(false);
  };

  return (
    <div className="fixed bottom-20 lg:bottom-5 right-4 z-50 w-72 sm:w-80">
      {expanded && (
        <div className="mb-2 rounded-2xl bg-white dark:bg-[#0c0c0e] border border-gray-200 dark:border-white/10 shadow-2xl p-3 space-y-2 max-h-72 overflow-y-auto">
          <div className="flex items-center justify-between pb-1.5 border-b border-gray-200 dark:border-white/10">
            <span className="text-xs font-bold text-slate-900 dark:text-white">
              Background Queue ({jobs.length})
            </span>
            <button
              type="button"
              onClick={() => setExpanded(false)}
              className="text-slate-400 hover:text-slate-600 dark:hover:text-zinc-200"
            >
              <ChevronDown className="w-4 h-4" />
            </button>
          </div>
          {jobs.map((job) => (
            <div
              key={job.jobId}
              className="p-2.5 rounded-xl bg-gray-50 dark:bg-white/[0.03] border border-gray-200/70 dark:border-white/10 space-y-1.5"
            >
              <div className="flex items-center justify-between gap-2">
                <button
                  type="button"
                  onClick={() => handleOpenJob(job)}
                  className="flex-1 text-left min-w-0"
                >
                  <div className="flex items-center gap-1.5">
                    {job.status === 'completed' ? (
                      <CheckCircle2 className="w-3.5 h-3.5 text-emerald-500 shrink-0" />
                    ) : job.status === 'failed' ? (
                      <XCircle className="w-3.5 h-3.5 text-rose-500 shrink-0" />
                    ) : (
                      <Loader2 className="w-3.5 h-3.5 text-indigo-500 animate-spin shrink-0" />
                    )}
                    <span className="text-xs font-semibold text-slate-800 dark:text-zinc-100 truncate">
                      {job.title}
                    </span>
                  </div>
                  <p className="text-[10px] text-slate-500 dark:text-zinc-400 truncate mt-0.5 !mb-0">
                    {job.message || job.status}
                  </p>
                </button>
                <div className="flex items-center gap-1 shrink-0">
                  <button
                    type="button"
                    onClick={() => handleOpenJob(job)}
                    title="ဖွင့်ကြည့်ရန်"
                    className="p-1 rounded-lg bg-indigo-500/10 text-indigo-500 hover:bg-indigo-500/20"
                  >
                    <ExternalLink className="w-3 h-3" />
                  </button>
                  <button
                    type="button"
                    onClick={() => removeQueueJob(job.jobId)}
                    title="ဖယ်ရှားရန်"
                    className="p-1 rounded-lg text-slate-400 hover:text-rose-500"
                  >
                    <X className="w-3 h-3" />
                  </button>
                </div>
              </div>
              {(job.status === 'queued' || job.status === 'processing') && (
                <div className="h-1.5 w-full rounded-full bg-gray-200 dark:bg-zinc-800 overflow-hidden">
                  <div
                    className="h-full bg-indigo-600 transition-all duration-300"
                    style={{ width: `${Math.max(5, Math.min(100, job.progress || 0))}%` }}
                  />
                </div>
              )}
            </div>
          ))}
        </div>
      )}

      <button
        type="button"
        onClick={() => setExpanded((v) => !v)}
        className="w-full flex items-center justify-between gap-2.5 px-3.5 py-2.5 rounded-2xl bg-white dark:bg-[#0c0c0e] border border-gray-200 dark:border-white/10 shadow-xl hover:border-indigo-500/40 transition-colors"
      >
        <div className="flex items-center gap-2 min-w-0">
          {activeJobs.length > 0 ? (
            <Loader2 className="w-4 h-4 text-indigo-500 animate-spin shrink-0" />
          ) : primaryJob.status === 'completed' ? (
            <CheckCircle2 className="w-4 h-4 text-emerald-500 shrink-0" />
          ) : (
            <XCircle className="w-4 h-4 text-rose-500 shrink-0" />
          )}
          <div className="text-left min-w-0">
            <div className="text-xs font-semibold text-slate-900 dark:text-white truncate">
              {activeJobs.length > 0
                ? `${activeJobs.length} Video Processing (${primaryJob.progress || 0}%)`
                : `${primaryJob.title} Ready`}
            </div>
            <div className="text-[10px] text-slate-500 dark:text-zinc-400 truncate">
              {primaryJob.message || primaryJob.status}
            </div>
          </div>
        </div>
        <ChevronUp className={`w-4 h-4 text-slate-400 shrink-0 transition-transform ${expanded ? 'rotate-180' : ''}`} />
      </button>
    </div>
  );
};
