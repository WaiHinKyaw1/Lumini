import React, { useCallback, useEffect, useState } from 'react';
import toast from 'react-hot-toast';
import {
  HardDrive,
  RefreshCw,
  ExternalLink,
  Download,
  Trash2,
  Video,
  Clock,
  CheckCircle2,
  XCircle,
  Loader2,
} from 'lucide-react';
import {
  connectGoogleDrive,
  deleteGDriveVideo,
  getValidGDriveToken,
  listGDriveVideos,
  type DriveVideoItem,
} from '../services/publishService';
import {
  getQueueJobs,
  setPendingRestoreJobId,
  type QueuedJob,
} from '../services/jobQueueService';

interface HistoryProps {
  onNavigate: (path: string) => void;
}

const History: React.FC<HistoryProps> = ({ onNavigate }) => {
  const [connected, setConnected] = useState<boolean>(() => Boolean(getValidGDriveToken()));
  const [connecting, setConnecting] = useState(false);
  const [loading, setLoading] = useState(false);
  const [driveVideos, setDriveVideos] = useState<DriveVideoItem[]>([]);
  const [driveError, setDriveError] = useState<string>('');
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [recentJobs, setRecentJobs] = useState<QueuedJob[]>(() => getQueueJobs());

  const loadDrive = useCallback(async () => {
    const token = getValidGDriveToken();
    setConnected(Boolean(token));
    if (!token) {
      setDriveVideos([]);
      return;
    }
    setLoading(true);
    setDriveError('');
    try {
      const items = await listGDriveVideos();
      setDriveVideos(items);
    } catch (err: any) {
      setDriveError(err?.message || 'Google Drive မှ ဖိုင်များ ဖတ်၍မရပါ');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadDrive();
    setRecentJobs(getQueueJobs());
  }, [loadDrive]);

  const handleConnect = async () => {
    setConnecting(true);
    try {
      await connectGoogleDrive();
      setConnected(true);
      toast.success('Google Drive ချိတ်ဆက်ပြီးပါပြီ');
      await loadDrive();
    } catch (err: any) {
      toast.error(err?.message || 'Google Drive ချိတ်ဆက်မှု မအောင်မြင်ပါ');
    } finally {
      setConnecting(false);
    }
  };

  const handleDelete = async (item: DriveVideoItem) => {
    setDeletingId(item.id);
    try {
      await deleteGDriveVideo(item.id);
      setDriveVideos((prev) => prev.filter((v) => v.id !== item.id));
      toast.success(`"${item.name}" ကို Drive မှ ဖျက်ပြီးပါပြီ`);
    } catch (err: any) {
      toast.error(err?.message || 'ဖျက်၍မရပါ');
    } finally {
      setDeletingId(null);
    }
  };

  const formatMb = (bytes: number) => {
    if (!bytes) return '-';
    return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  };

  const formatDate = (iso: string) => {
    if (!iso) return '-';
    try {
      return new Date(iso).toLocaleString();
    } catch {
      return iso;
    }
  };

  return (
    <div className="mx-auto max-w-5xl space-y-6 pb-16">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <div className="w-10 h-10 rounded-2xl bg-sky-500/10 text-sky-500 flex items-center justify-center">
            <HardDrive className="w-5 h-5" />
          </div>
          <div>
            <h1 className="text-xl font-bold tracking-tight text-slate-900 dark:text-white !mb-0">
              Video History &amp; Google Drive Storage
            </h1>
            <p className="text-xs text-slate-500 dark:text-zinc-400 !mb-0">
              Google Drive (&quot;K Recap Videos&quot;) ထဲ သိမ်းထားသော Video များကို ပြန်ကြည့်/Download ဆွဲနိုင်ပါသည်။
            </p>
          </div>
        </div>
        <button
          type="button"
          onClick={() => {
            loadDrive();
            setRecentJobs(getQueueJobs());
          }}
          className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-white dark:bg-[#0c0c0e] border border-gray-200 dark:border-white/10 text-xs font-semibold text-slate-700 dark:text-zinc-200 hover:bg-gray-50 dark:hover:bg-white/5 transition-colors"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
          Refresh
        </button>
      </div>

      {/* Google Drive Videos */}
      <section className="rounded-2xl bg-white dark:bg-[#0c0c0e] border border-gray-200 dark:border-white/10 p-4 sm:p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Video className="w-4 h-4 text-sky-500" />
            <h2 className="text-sm font-semibold text-slate-900 dark:text-white !mb-0">
              Google Drive Saved Videos ({driveVideos.length})
            </h2>
          </div>
          {!connected && (
            <button
              type="button"
              disabled={connecting}
              onClick={handleConnect}
              className="px-4 py-1.5 rounded-lg bg-sky-600 hover:bg-sky-700 disabled:opacity-60 text-white text-xs font-semibold transition-colors"
            >
              {connecting ? 'Connecting...' : 'Connect Google Drive'}
            </button>
          )}
        </div>

        {!connected ? (
          <div className="p-6 rounded-xl bg-gray-50 dark:bg-white/[0.02] border border-gray-200/80 dark:border-white/10 text-center space-y-2">
            <p className="text-xs text-slate-500 dark:text-zinc-400 !mb-0">
              Google Drive ထဲက သိမ်းထားသော Video များကို ပြန်ကြည့်ရန် Google Drive ကို ချိတ်ဆက်ပေးပါ။
            </p>
          </div>
        ) : driveError ? (
          <div className="p-4 rounded-xl bg-rose-500/10 border border-rose-500/20 flex flex-wrap items-center justify-between gap-2 text-xs text-rose-500">
            <span>{driveError}</span>
            <button
              type="button"
              onClick={handleConnect}
              className="px-3 py-1 rounded-lg bg-rose-600 text-white font-semibold"
            >
              Reconnect Drive
            </button>
          </div>
        ) : loading ? (
          <div className="py-10 flex items-center justify-center gap-2 text-xs text-slate-400">
            <Loader2 className="w-4 h-4 animate-spin" /> Loading from Google Drive...
          </div>
        ) : driveVideos.length === 0 ? (
          <div className="p-6 rounded-xl bg-gray-50 dark:bg-white/[0.02] border border-gray-200/80 dark:border-white/10 text-center text-xs text-slate-500 dark:text-zinc-400">
            &quot;K Recap Videos&quot; Folder ထဲတွင် Video မရှိသေးပါ။
          </div>
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            {driveVideos.map((item) => (
              <div
                key={item.id}
                className="p-3.5 rounded-xl bg-gray-50 dark:bg-white/[0.02] border border-gray-200/80 dark:border-white/10 flex items-center justify-between gap-3"
              >
                <div className="min-w-0 flex-1">
                  <div className="text-xs font-semibold text-slate-900 dark:text-white truncate">
                    {item.name}
                  </div>
                  <div className="text-[11px] text-slate-500 dark:text-zinc-400 mt-0.5">
                    {formatMb(item.sizeBytes)} • {formatDate(item.createdTime)}
                  </div>
                </div>
                <div className="flex items-center gap-1.5 shrink-0">
                  <a
                    href={item.webViewLink}
                    target="_blank"
                    rel="noreferrer"
                    title="Watch on Google Drive"
                    className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-sky-500/10 text-sky-600 dark:text-sky-400 hover:bg-sky-500/20 text-[11px] font-semibold"
                  >
                    <ExternalLink className="w-3 h-3" /> Watch
                  </a>
                  {item.webContentLink && (
                    <a
                      href={item.webContentLink}
                      target="_blank"
                      rel="noreferrer"
                      title="Download MP4"
                      className="p-1.5 rounded-lg bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 hover:bg-emerald-500/20"
                    >
                      <Download className="w-3.5 h-3.5" />
                    </a>
                  )}
                  <button
                    type="button"
                    disabled={deletingId === item.id}
                    onClick={() => handleDelete(item)}
                    title="Delete from Drive"
                    className="p-1.5 rounded-lg text-slate-400 hover:text-rose-500 hover:bg-rose-500/10 transition-colors"
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}
      </section>

      {/* Recent Browser Queue History */}
      {recentJobs.length > 0 && (
        <section className="rounded-2xl bg-white dark:bg-[#0c0c0e] border border-gray-200 dark:border-white/10 p-4 sm:p-5 space-y-3">
          <div className="flex items-center gap-2">
            <Clock className="w-4 h-4 text-indigo-500" />
            <h2 className="text-sm font-semibold text-slate-900 dark:text-white !mb-0">
              Recent Jobs ({recentJobs.length})
            </h2>
          </div>
          <div className="space-y-2">
            {recentJobs.map((job) => (
              <div
                key={job.jobId}
                className="p-3 rounded-xl bg-gray-50 dark:bg-white/[0.02] border border-gray-200/80 dark:border-white/10 flex items-center justify-between gap-3"
              >
                <div className="flex items-center gap-2 min-w-0">
                  {job.status === 'completed' ? (
                    <CheckCircle2 className="w-4 h-4 text-emerald-500 shrink-0" />
                  ) : job.status === 'failed' ? (
                    <XCircle className="w-4 h-4 text-rose-500 shrink-0" />
                  ) : (
                    <Loader2 className="w-4 h-4 text-indigo-500 animate-spin shrink-0" />
                  )}
                  <div className="min-w-0">
                    <div className="text-xs font-semibold text-slate-900 dark:text-white truncate">
                      {job.title}
                    </div>
                    <div className="text-[11px] text-slate-500 dark:text-zinc-400 truncate">
                      {job.message || job.status}
                    </div>
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => {
                    setPendingRestoreJobId(job.module, job.jobId);
                    onNavigate(job.module);
                  }}
                  className="px-3 py-1.5 rounded-lg bg-indigo-500/10 hover:bg-indigo-500/20 text-indigo-500 text-xs font-semibold shrink-0"
                >
                  Open
                </button>
              </div>
            ))}
          </div>
        </section>
      )}
    </div>
  );
};

export default History;
