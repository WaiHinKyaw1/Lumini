import React, { useEffect, useState } from 'react';
import { RefreshCw, Server, Settings2, X } from 'lucide-react';
import toast from 'react-hot-toast';
import {
  getActiveVoxCPMUrl,
  getVoxCPMStatus,
  pingVoxCPMUrl,
  resetVoxCPMUrlToEnv,
  setCustomVoxCPMUrl,
  type VoxCPMStatus,
} from '../services/voiceCloneApi';

interface VoxCPMStatusPillProps {
  compact?: boolean;
}

export const VoxCPMStatusPill: React.FC<VoxCPMStatusPillProps> = ({ compact = false }) => {
  const [online, setOnline] = useState(false);
  const [status, setStatus] = useState<VoxCPMStatus | null>(null);
  const [latency, setLatency] = useState<number | null>(null);
  const [isChecking, setIsChecking] = useState(false);
  const [isModalOpen, setIsModalOpen] = useState(false);
  const [inputUrl, setInputUrl] = useState('');
  const [checkMsg, setCheckMsg] = useState<{ text: string; ok: boolean } | null>(null);

  const checkStatus = async () => {
    setIsChecking(true);
    try {
      const res = await getVoxCPMStatus();
      setOnline(!!res?.online);
      setStatus(res || null);
      if (res?.latencyMs) setLatency(res.latencyMs);
    } catch {
      setOnline(false);
      setStatus(null);
    } finally {
      setIsChecking(false);
    }
  };

  useEffect(() => {
    void checkStatus();
  }, []);

  const handleTestAndSave = async (target?: string) => {
    const urlToTest = (target !== undefined ? target : inputUrl).trim();
    setIsChecking(true);
    setCheckMsg(null);
    try {
      const res = await pingVoxCPMUrl(urlToTest);
      if (res.online && res.status) {
        setCustomVoxCPMUrl(urlToTest);
        setInputUrl(urlToTest);
        setOnline(true);
        setStatus(res.status);
        setLatency(res.latencyMs || null);
        setCheckMsg({
          text: `ချိတ်ဆက်မှု အောင်မြင်ပါသည်! (${res.status.device} • ${res.latencyMs}ms)`,
          ok: true,
        });
        toast.success('VoxCPM2 GPU ချိတ်ဆက်မှု အောင်မြင်ပါသည်!');
      } else {
        setOnline(false);
        setStatus(null);
        setCheckMsg({
          text: res.error || 'မချိတ်ဆက်နိုင်သေးပါ။ Colab Notebook Run နေခြင်းရှိမရှိ စစ်ဆေးပါ။',
          ok: false,
        });
      }
    } catch (err: unknown) {
      setOnline(false);
      setStatus(null);
      setCheckMsg({
        text: (err as { message?: string })?.message || 'Server သို့ ချိတ်ဆက်၍ မရပါ',
        ok: false,
      });
    } finally {
      setIsChecking(false);
    }
  };

  const openModal = () => {
    setInputUrl(getActiveVoxCPMUrl());
    setCheckMsg(null);
    setIsModalOpen(true);
  };

  return (
    <>
      <button
        type="button"
        onClick={openModal}
        title="Click to check or configure VoxCPM2 GPU connection"
        className={`inline-flex items-center gap-1.5 rounded-lg border px-2 py-1 text-[10px] font-bold transition-all cursor-pointer ${
          online
            ? 'bg-emerald-500/10 border-emerald-500/30 text-emerald-600 dark:text-emerald-400 hover:bg-emerald-500/20'
            : 'bg-rose-500/10 border-rose-500/30 text-rose-600 dark:text-rose-400 hover:bg-rose-500/20'
        }`}
      >
        <span className={`w-2 h-2 rounded-full ${online ? 'bg-emerald-500 animate-pulse' : 'bg-rose-500'}`} />
        <span>
          {isChecking
            ? 'VoxCPM...'
            : online
              ? compact
                ? 'VoxCPM Active'
                : `VoxCPM Active${latency ? ` (${latency}ms)` : ''}`
              : 'VoxCPM Inactive'}
        </span>
        <Settings2 className="w-3 h-3 opacity-75" />
      </button>

      {isModalOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/60 backdrop-blur-sm">
          <div className="relative w-full max-w-md bg-white dark:bg-zinc-900 border border-slate-200 dark:border-white/10 rounded-2xl shadow-2xl p-5 space-y-4">
            <div className="flex items-center justify-between border-b border-slate-100 dark:border-white/10 pb-3">
              <div className="flex items-center gap-2">
                <div className="p-2 rounded-lg bg-indigo-500/10 text-indigo-500">
                  <Server className="w-4 h-4" />
                </div>
                <div>
                  <h3 className="text-sm font-bold text-slate-900 dark:text-white">
                    VoxCPM2 GPU ချိတ်ဆက်မှု မန်နေဂျာ
                  </h3>
                  <p className="text-[11px] text-slate-500 dark:text-zinc-400">
                    OpenBMB 48kHz Zero-Shot Voice Clone
                  </p>
                </div>
              </div>
              <button
                type="button"
                onClick={() => setIsModalOpen(false)}
                className="p-1.5 rounded-lg text-slate-400 hover:text-slate-600 dark:hover:text-white hover:bg-slate-100 dark:hover:bg-white/5"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            <div
              className={`p-3 rounded-xl border flex items-center justify-between ${
                online
                  ? 'bg-emerald-500/10 border-emerald-500/30 text-emerald-600 dark:text-emerald-400'
                  : 'bg-rose-500/10 border-rose-500/30 text-rose-600 dark:text-rose-400'
              }`}
            >
              <div className="flex items-center gap-2">
                <span className={`w-2.5 h-2.5 rounded-full ${online ? 'bg-emerald-500 animate-pulse' : 'bg-rose-500'}`} />
                <div className="flex flex-col">
                  <span className="text-xs font-bold">
                    {online ? 'VoxCPM Active (Online)' : 'VoxCPM Inactive (Offline)'}
                  </span>
                  {status && (
                    <span className="text-[10px] opacity-80">
                      {status.device} {latency ? `• ${latency}ms` : ''}
                    </span>
                  )}
                </div>
              </div>
              <button
                type="button"
                onClick={() => handleTestAndSave(inputUrl || getActiveVoxCPMUrl())}
                disabled={isChecking}
                className="px-2.5 py-1 text-[11px] font-bold rounded-lg border border-current hover:bg-current/10 flex items-center gap-1"
              >
                <RefreshCw className={`w-3 h-3 ${isChecking ? 'animate-spin' : ''}`} />
                <span>စစ်ဆေးမည်</span>
              </button>
            </div>

            <div className="space-y-2">
              <label className="text-[11px] font-bold text-slate-600 dark:text-zinc-300">
                VoxCPM Colab / ngrok Endpoint URL:
              </label>
              <div className="flex items-center gap-1.5">
                <input
                  type="url"
                  value={inputUrl}
                  onChange={(e) => setInputUrl(e.target.value)}
                  placeholder="https://actinally-whorled-rikki.ngrok-free.dev"
                  className="flex-1 px-3 py-2 rounded-xl border border-slate-200 dark:border-zinc-700 bg-slate-50 dark:bg-zinc-800/60 text-xs font-mono text-slate-800 dark:text-zinc-200 focus:outline-none focus:ring-1 focus:ring-indigo-500"
                />
                <button
                  type="button"
                  onClick={() => handleTestAndSave()}
                  disabled={isChecking}
                  className="px-3 py-2 rounded-xl bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-bold"
                >
                  Save &amp; Test
                </button>
              </div>
              <button
                type="button"
                onClick={() => {
                  const def = resetVoxCPMUrlToEnv();
                  setInputUrl(def);
                  void handleTestAndSave(def);
                }}
                className="text-[11px] font-semibold text-slate-500 hover:text-indigo-500 underline"
              >
                Default Static URL သို့ ပြန်သတ်မှတ်မည်
              </button>

              {checkMsg && (
                <div
                  className={`p-2.5 rounded-xl text-xs font-medium ${
                    checkMsg.ok
                      ? 'bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 border border-emerald-500/20'
                      : 'bg-rose-500/10 text-rose-600 dark:text-rose-400 border border-rose-500/20'
                  }`}
                >
                  {checkMsg.text}
                </div>
              )}
            </div>
          </div>
        </div>
      )}
    </>
  );
};
