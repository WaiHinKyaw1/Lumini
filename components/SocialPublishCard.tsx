import React, { useEffect, useState } from 'react';
import { Calendar, CheckCircle2, Cloud, ExternalLink, Send } from 'lucide-react';
import toast from 'react-hot-toast';
import {
  connectGoogleDrive,
  getFacebookPageConfig,
  getGDriveFolderId,
  getValidGDriveToken,
} from '../services/publishService';
import {
  publishOneClickToFacebook,
  saveOneClickToGDrive,
} from '../services/oneclickApi';

interface SocialPublishCardProps {
  jobId: string;
  defaultCaption?: string;
  initialGdriveUrl?: string;
}

export const SocialPublishCard: React.FC<SocialPublishCardProps> = ({
  jobId,
  defaultCaption = '',
  initialGdriveUrl,
}) => {
  const [gdriveUrl, setGdriveUrl] = useState<string | undefined>(initialGdriveUrl);
  const [isSavingDrive, setIsSavingDrive] = useState(false);

  const [fbConfig, setFbConfig] = useState(() => getFacebookPageConfig());
  const [caption, setCaption] = useState(defaultCaption);
  const [publishMode, setPublishMode] = useState<'now' | 'schedule'>('now');
  const [scheduleDatetime, setScheduleDatetime] = useState('');
  const [isPublishingFb, setIsPublishingFb] = useState(false);
  const [fbPublishedResult, setFbPublishedResult] = useState<{ videoId: string; scheduled: boolean } | null>(null);

  useEffect(() => {
    if (initialGdriveUrl) setGdriveUrl(initialGdriveUrl);
  }, [initialGdriveUrl]);

  useEffect(() => {
    if (defaultCaption && !caption) setCaption(defaultCaption);
  }, [defaultCaption]);

  useEffect(() => {
    setFbConfig(getFacebookPageConfig());
  }, []);

  const handleSaveToDrive = async () => {
    setIsSavingDrive(true);
    try {
      let token = getValidGDriveToken();
      if (!token) {
        token = await connectGoogleDrive();
      }
      const res = await saveOneClickToGDrive(jobId, token, getGDriveFolderId() || undefined);
      setGdriveUrl(res.web_view_link);
      toast.success('Google Drive ထဲသို့ သိမ်းဆည်းပြီးပါပြီ!');
    } catch (err: unknown) {
      toast.error((err as { message?: string })?.message || 'Google Drive သို့ သိမ်းဆည်း၍ မရပါ');
    } finally {
      setIsSavingDrive(false);
    }
  };

  const handlePublishFacebook = async () => {
    const cfg = getFacebookPageConfig();
    if (!cfg.pageId || !cfg.pageToken) {
      toast.error('Profile & Settings ထဲတွင် Facebook Page ID နှင့် Page Access Token အရင်ထည့်ပေးပါ');
      return;
    }

    let scheduledTs: number | undefined;
    if (publishMode === 'schedule') {
      if (!scheduleDatetime) {
        toast.error('Schedule တင်မည့် နေ့စွဲနှင့် အချိန် ရွေးချယ်ပေးပါ');
        return;
      }
      const ms = new Date(scheduleDatetime).getTime();
      if (Number.isNaN(ms) || ms < Date.now() + 10 * 60 * 1000) {
        toast.error('Facebook Schedule သည် လက်ရှိအချိန်ထက် အနည်းဆုံး ၁၀ မိနစ် နောက်ကျရပါမည်');
        return;
      }
      scheduledTs = Math.floor(ms / 1000);
    }

    setIsPublishingFb(true);
    try {
      const res = await publishOneClickToFacebook(jobId, {
        pageId: cfg.pageId,
        pageAccessToken: cfg.pageToken,
        caption: caption.trim() || defaultCaption || 'K Recap Video',
        scheduledTimestamp: scheduledTs,
      });
      setFbPublishedResult({ videoId: res.video_id, scheduled: res.scheduled });
      toast.success(
        res.scheduled
          ? 'Facebook Page တွင် Schedule တင်ပြီးပါပြီ!'
          : 'Facebook Page သို့ တိုက်ရိုက် Post တင်ပြီးပါပြီ!'
      );
    } catch (err: unknown) {
      toast.error((err as { message?: string })?.message || 'Facebook Page သို့ တင်၍ မရပါ');
    } finally {
      setIsPublishingFb(false);
    }
  };

  return (
    <div className="rounded-2xl border border-slate-200 dark:border-zinc-800 bg-white/70 dark:bg-zinc-900/60 p-4 sm:p-5 space-y-4">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 pb-3 border-b border-slate-100 dark:border-zinc-800">
        <div>
          <h3 className="text-sm font-bold text-slate-900 dark:text-white flex items-center gap-2">
            <Cloud className="w-4 h-4 text-sky-500" />
            <span>Google Drive Save &amp; Facebook Page Auto-Post</span>
          </h3>
          <p className="text-[11px] text-slate-500 dark:text-zinc-400">
            Video ကို Google Drive ထဲသိမ်းခြင်း (သို့) Facebook Page သို့ တိုက်ရိုက်/Schedule တင်ခြင်း
          </p>
        </div>

        {gdriveUrl ? (
          <a
            href={gdriveUrl}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-emerald-500/10 border border-emerald-500/30 text-emerald-600 dark:text-emerald-400 text-xs font-bold hover:bg-emerald-500/20 transition-all"
          >
            <CheckCircle2 className="w-3.5 h-3.5" />
            <span>Saved in Google Drive</span>
            <ExternalLink className="w-3 h-3" />
          </a>
        ) : (
          <button
            type="button"
            onClick={handleSaveToDrive}
            disabled={isSavingDrive}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-sky-600 hover:bg-sky-500 disabled:opacity-50 text-white text-xs font-bold shadow-sm transition-all cursor-pointer"
          >
            <Cloud className="w-3.5 h-3.5" />
            <span>{isSavingDrive ? 'Google Drive သို့ တင်နေသည်...' : 'Save to Google Drive'}</span>
          </button>
        )}
      </div>

      {/* Facebook Page Publish / Schedule */}
      <div className="space-y-3">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2">
          <span className="text-xs font-bold text-slate-700 dark:text-zinc-300">
            Facebook Page Publish
            {fbConfig.pageId ? (
              <span className="ml-2 text-[10px] font-mono text-emerald-500">✓ Page Connected</span>
            ) : (
              <span className="ml-2 text-[10px] text-amber-500">(Profile &amp; Settings တွင် Page Token ထည့်ပါ)</span>
            )}
          </span>
          <div className="flex items-center gap-1 bg-slate-100 dark:bg-zinc-800 p-0.5 rounded-lg text-[10px] font-bold w-fit">
            <button
              type="button"
              onClick={() => setPublishMode('now')}
              className={`px-2.5 py-1 rounded-md transition-all ${
                publishMode === 'now' ? 'bg-indigo-600 text-white shadow-sm' : 'text-slate-500 dark:text-zinc-400'
              }`}
            >
              Post Now
            </button>
            <button
              type="button"
              onClick={() => setPublishMode('schedule')}
              className={`px-2.5 py-1 rounded-md transition-all flex items-center gap-1 ${
                publishMode === 'schedule' ? 'bg-indigo-600 text-white shadow-sm' : 'text-slate-500 dark:text-zinc-400'
              }`}
            >
              <Calendar className="w-3 h-3" />
              <span>Schedule</span>
            </button>
          </div>
        </div>

        <textarea
          rows={2}
          value={caption}
          onChange={(e) => setCaption(e.target.value)}
          placeholder="Facebook Post Caption / Hook စာသား ထည့်ပါ..."
          className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-zinc-800 bg-slate-50 dark:bg-zinc-950/60 text-xs text-slate-800 dark:text-zinc-200 focus:outline-none focus:ring-1 focus:ring-indigo-500"
        />

        <div className="flex flex-col sm:flex-row items-stretch sm:items-center gap-2">
          {publishMode === 'schedule' && (
            <input
              type="datetime-local"
              value={scheduleDatetime}
              onChange={(e) => setScheduleDatetime(e.target.value)}
              className="px-3 py-2 rounded-xl border border-slate-200 dark:border-zinc-800 bg-slate-50 dark:bg-zinc-950/60 text-xs text-slate-800 dark:text-zinc-200 focus:outline-none focus:ring-1 focus:ring-indigo-500"
            />
          )}

          <button
            type="button"
            onClick={handlePublishFacebook}
            disabled={isPublishingFb}
            className="px-4 py-2 rounded-xl bg-blue-600 hover:bg-blue-500 disabled:opacity-50 text-white text-xs font-bold shadow-sm flex items-center justify-center gap-1.5 transition-all cursor-pointer"
          >
            <Send className="w-3.5 h-3.5" />
            <span>
              {isPublishingFb
                ? 'Facebook သို့ တင်နေသည်...'
                : publishMode === 'schedule'
                  ? 'Schedule Facebook Post'
                  : 'Post to Facebook Page'}
            </span>
          </button>

          {fbPublishedResult && (
            <span className="text-[11px] font-bold text-emerald-500 flex items-center gap-1">
              <CheckCircle2 className="w-3.5 h-3.5" />
              {fbPublishedResult.scheduled ? 'Scheduled!' : 'Posted!'} (ID: {fbPublishedResult.videoId})
            </span>
          )}
        </div>
      </div>
    </div>
  );
};
