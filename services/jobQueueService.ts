export type QueueModuleType = 'oneclick' | 'dramadubbing';

export interface QueuedJob {
  jobId: string;
  module: QueueModuleType;
  title: string;
  status: string;
  progress: number;
  step?: string;
  message?: string;
  gdrive_url?: string;
  createdAt: number;
  updatedAt: number;
}

const LS_QUEUE_KEY = 'lumini_active_jobs_v1';
const LS_RESTORE_KEY = 'lumini_pending_restore_job_v1';
export const JOB_QUEUE_EVENT = 'lumini-job-queue-updated';
export const JOB_RESTORE_EVENT = 'lumini-job-restore';

const MAX_AGE_MS = 24 * 60 * 60 * 1000;

function readRawJobs(): QueuedJob[] {
  try {
    const raw = localStorage.getItem(LS_QUEUE_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    const cutoff = Date.now() - MAX_AGE_MS;
    return parsed.filter(
      (j: QueuedJob) =>
        j &&
        typeof j.jobId === 'string' &&
        (j.status === 'queued' || j.status === 'processing' || (j.updatedAt || j.createdAt || 0) > cutoff)
    );
  } catch {
    return [];
  }
}

function writeRawJobs(jobs: QueuedJob[]): void {
  try {
    localStorage.setItem(LS_QUEUE_KEY, JSON.stringify(jobs.slice(0, 20)));
    window.dispatchEvent(new CustomEvent(JOB_QUEUE_EVENT));
  } catch {}
}

export function getQueueJobs(): QueuedJob[] {
  return readRawJobs().sort((a, b) => b.createdAt - a.createdAt);
}

export function registerQueueJob(job: {
  jobId: string;
  module: QueueModuleType;
  title: string;
  status?: string;
  progress?: number;
  message?: string;
}): void {
  const now = Date.now();
  const list = readRawJobs().filter((j) => j.jobId !== job.jobId);
  list.unshift({
    jobId: job.jobId,
    module: job.module,
    title: job.title || (job.module === 'dramadubbing' ? 'Drama Dubbing' : 'OneClick Recap'),
    status: job.status || 'queued',
    progress: job.progress ?? 0,
    message: job.message || 'Queued...',
    createdAt: now,
    updatedAt: now,
  });
  writeRawJobs(list);
}

export function updateQueueJob(
  jobId: string,
  patch: Partial<Pick<QueuedJob, 'status' | 'progress' | 'step' | 'message' | 'gdrive_url' | 'title'>>
): void {
  const list = readRawJobs();
  const idx = list.findIndex((j) => j.jobId === jobId);
  if (idx === -1) return;
  list[idx] = {
    ...list[idx],
    ...patch,
    updatedAt: Date.now(),
  };
  writeRawJobs(list);
}

export function removeQueueJob(jobId: string): void {
  const list = readRawJobs().filter((j) => j.jobId !== jobId);
  writeRawJobs(list);
}

export function getLatestActiveModuleJob(module: QueueModuleType): QueuedJob | null {
  const list = getQueueJobs().filter((j) => j.module === module);
  const active = list.find((j) => j.status === 'queued' || j.status === 'processing');
  return active || null;
}

export function setPendingRestoreJobId(module: QueueModuleType, jobId: string): void {
  try {
    sessionStorage.setItem(`${LS_RESTORE_KEY}_${module}`, jobId);
    window.dispatchEvent(new CustomEvent(JOB_RESTORE_EVENT, { detail: { module, jobId } }));
  } catch {}
}

export function consumePendingRestoreJobId(module: QueueModuleType): string | null {
  try {
    const key = `${LS_RESTORE_KEY}_${module}`;
    const val = sessionStorage.getItem(key);
    if (val) {
      sessionStorage.removeItem(key);
      return val;
    }
  } catch {}
  return null;
}
