import React, { useCallback, useEffect, useMemo, useState } from 'react';
import type { User as FirebaseUser } from 'firebase/auth';
import toast from 'react-hot-toast';
import {
  ShieldCheck,
  Server,
  Users,
  Trash2,
  RefreshCw,
  HardDrive,
  Activity,
  Plus,
  Search,
  ExternalLink,
  AlertTriangle,
  CheckCircle2,
  XCircle,
} from 'lucide-react';
import {
  adminCreateUserAccount,
  cleanupAdminJobs,
  fetchAdminJobs,
  fetchAllUsers,
  isAdminUser,
  updateUserCredits,
  type AdminJobItem,
  type AdminUserRecord,
} from '../services/adminService';
import { checkOneClickHealth, type OneClickHealthResponse } from '../services/oneclickApi';
import { getVoxCPMStatus, getActiveVoxCPMUrl } from '../services/voiceCloneApi';

interface AdminDashboardProps {
  user: FirebaseUser | null;
  firestoreRole?: unknown;
  onNavigate: (path: string) => void;
}

type AdminTab = 'jobs' | 'users' | 'health';

const AdminDashboard: React.FC<AdminDashboardProps> = ({ user, firestoreRole, onNavigate }) => {
  const authorized = isAdminUser(user, firestoreRole);

  const [activeTab, setActiveTab] = useState<AdminTab>('jobs');
  const [jobs, setJobs] = useState<AdminJobItem[]>([]);
  const [diskUsedMb, setDiskUsedMb] = useState<number>(0);
  const [tempDirs, setTempDirs] = useState<number>(0);
  const [loadingJobs, setLoadingJobs] = useState(false);
  const [cleaning, setCleaning] = useState(false);

  const [users, setUsers] = useState<AdminUserRecord[]>([]);
  const [loadingUsers, setLoadingUsers] = useState(false);
  const [usersError, setUsersError] = useState<string>('');
  const [userSearch, setUserSearch] = useState('');
  const [updatingUid, setUpdatingUid] = useState<string | null>(null);
  const [showCreateUser, setShowCreateUser] = useState(false);
  const [newUserEmail, setNewUserEmail] = useState('');
  const [newUserPassword, setNewUserPassword] = useState('');
  const [newUserName, setNewUserName] = useState('');
  const [newUserCredits, setNewUserCredits] = useState(100);
  const [creatingUser, setCreatingUser] = useState(false);

  const [ec2Health, setEc2Health] = useState<OneClickHealthResponse | null>(null);
  const [voxOnline, setVoxOnline] = useState<boolean>(false);
  const [voxDevice, setVoxDevice] = useState<string>('');
  const [loadingHealth, setLoadingHealth] = useState(false);

  const loadJobs = useCallback(async () => {
    setLoadingJobs(true);
    try {
      const res = await fetchAdminJobs();
      setJobs(res.jobs || []);
      setDiskUsedMb(res.disk_used_mb || 0);
      setTempDirs(res.temp_dirs || 0);
    } catch (err: any) {
      toast.error(err?.message || 'EC2 Jobs များ ရယူ၍မရပါ');
    } finally {
      setLoadingJobs(false);
    }
  }, []);

  const loadHealth = useCallback(async () => {
    setLoadingHealth(true);
    try {
      const [h, v] = await Promise.all([
        checkOneClickHealth().catch(() => null),
        getVoxCPMStatus(getActiveVoxCPMUrl()).catch(() => null),
      ]);
      setEc2Health(h);
      setVoxOnline(Boolean(v?.online));
      setVoxDevice(v?.device || '');
    } finally {
      setLoadingHealth(false);
    }
  }, []);

  const loadUsers = useCallback(async () => {
    setLoadingUsers(true);
    setUsersError('');
    try {
      const rows = await fetchAllUsers();
      setUsers(rows);
    } catch (err: any) {
      const msg = err?.message || 'Firestore users list ဖတ်ခွင့်မရှိပါ (firestore.rules စစ်ပါ)';
      setUsersError(msg);
    } finally {
      setLoadingUsers(false);
    }
  }, []);

  useEffect(() => {
    if (!authorized) return;
    loadJobs();
    loadHealth();
    loadUsers();
  }, [authorized, loadJobs, loadHealth, loadUsers]);

  const filteredUsers = useMemo(() => {
    const q = userSearch.trim().toLowerCase();
    if (!q) return users;
    return users.filter(
      (u) => u.email.toLowerCase().includes(q) || u.uid.toLowerCase().includes(q)
    );
  }, [users, userSearch]);

  const handleCleanup = async (maxAgeHours: number) => {
    setCleaning(true);
    try {
      const res = await cleanupAdminJobs(maxAgeHours);
      toast.success(`ဖိုင်ဟောင်း ${res.deleted_count} ခု (${res.freed_mb} MB) ရှင်းလင်းပြီးပါပြီ`);
      await loadJobs();
    } catch (err: any) {
      toast.error(err?.message || 'Cleanup မအောင်မြင်ပါ');
    } finally {
      setCleaning(false);
    }
  };

  const handleGrantCredits = async (target: AdminUserRecord, delta: number) => {
    setUpdatingUid(target.uid);
    try {
      const nextCredits = Math.max(0, target.credits + delta);
      await updateUserCredits(target.uid, nextCredits);
      setUsers((prev) =>
        prev.map((u) => (u.uid === target.uid ? { ...u, credits: nextCredits } : u))
      );
      toast.success(`${target.email || target.uid} အတွက် ${nextCredits} CR သတ်မှတ်ပြီးပါပြီ`);
    } catch (err: any) {
      toast.error(err?.message || 'Credits ပြင်ဆင်မှု မအောင်မြင်ပါ');
    } finally {
      setUpdatingUid(null);
    }
  };

  if (!authorized) {
    return (
      <div className="mx-auto max-w-xl py-12 px-4">
        <div className="rounded-2xl bg-white dark:bg-[#0c0c0e] border border-gray-200 dark:border-white/10 p-6 text-center space-y-3">
          <div className="mx-auto w-12 h-12 rounded-2xl bg-rose-500/10 text-rose-500 flex items-center justify-center">
            <AlertTriangle className="w-6 h-6" />
          </div>
          <h1 className="text-lg font-bold text-slate-900 dark:text-white">Admin Access Required</h1>
          <p className="text-xs text-slate-500 dark:text-zinc-400">
            ဤစာမျက်နှာကို Admin ခွင့်ပြုချက်ရှိသူများသာ ဝင်ရောက်နိုင်ပါသည်။
          </p>
          <button
            type="button"
            onClick={() => onNavigate('dashboard')}
            className="px-4 py-2 rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-semibold transition-colors"
          >
            Dashboard သို့ ပြန်သွားမည်
          </button>
        </div>
      </div>
    );
  }

  const activeJobsCount = jobs.filter((j) => j.status === 'processing' || j.status === 'queued').length;
  const completedJobsCount = jobs.filter((j) => j.status === 'completed').length;

  return (
    <div className="mx-auto max-w-6xl space-y-6 pb-10">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <div className="w-10 h-10 rounded-2xl bg-indigo-500/10 text-indigo-500 flex items-center justify-center">
            <ShieldCheck className="w-5 h-5" />
          </div>
          <div>
            <h1 className="text-xl font-bold tracking-tight text-slate-900 dark:text-white !mb-0">
              Admin Control Center
            </h1>
            <p className="text-xs text-slate-500 dark:text-zinc-400 !mb-0">
              EC2 Jobs, Disk Storage, Users & Credits နှင့် System Health များကို စီမံခန့်ခွဲပါ။
            </p>
          </div>
        </div>
        <button
          type="button"
          onClick={() => {
            loadJobs();
            loadHealth();
            loadUsers();
          }}
          className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-white dark:bg-[#0c0c0e] border border-gray-200 dark:border-white/10 text-xs font-semibold text-slate-700 dark:text-zinc-200 hover:bg-gray-50 dark:hover:bg-white/5 transition-colors"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${loadingJobs || loadingHealth || loadingUsers ? 'animate-spin' : ''}`} />
          Refresh All
        </button>
      </div>

      {/* Summary Cards */}
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3 sm:gap-4">
        <div className="rounded-2xl bg-white dark:bg-[#0c0c0e] border border-gray-200 dark:border-white/10 p-4">
          <span className="text-[11px] font-semibold text-slate-500 dark:text-zinc-400">AWS EC2 Engine</span>
          <div className="mt-1 flex items-center gap-2">
            {ec2Health?.online ? (
              <span className="inline-flex items-center gap-1.5 text-sm font-bold text-emerald-500">
                <CheckCircle2 className="w-4 h-4" /> Online
              </span>
            ) : (
              <span className="inline-flex items-center gap-1.5 text-sm font-bold text-rose-500">
                <XCircle className="w-4 h-4" /> Offline
              </span>
            )}
          </div>
        </div>

        <div className="rounded-2xl bg-white dark:bg-[#0c0c0e] border border-gray-200 dark:border-white/10 p-4">
          <span className="text-[11px] font-semibold text-slate-500 dark:text-zinc-400">EC2 Jobs (Active / Done)</span>
          <div className="mt-1 text-lg font-bold text-slate-900 dark:text-white">
            {activeJobsCount} <span className="text-xs font-normal text-slate-400">/ {completedJobsCount} done ({jobs.length} total)</span>
          </div>
        </div>

        <div className="rounded-2xl bg-white dark:bg-[#0c0c0e] border border-gray-200 dark:border-white/10 p-4">
          <span className="text-[11px] font-semibold text-slate-500 dark:text-zinc-400">EC2 Temp & Jobs Disk</span>
          <div className="mt-1 text-lg font-bold text-amber-500">
            {diskUsedMb.toFixed(1)} MB <span className="text-xs font-normal text-slate-400">({tempDirs} temp)</span>
          </div>
        </div>

        <div className="rounded-2xl bg-white dark:bg-[#0c0c0e] border border-gray-200 dark:border-white/10 p-4">
          <span className="text-[11px] font-semibold text-slate-500 dark:text-zinc-400">Registered Users</span>
          <div className="mt-1 text-lg font-bold text-indigo-500">
            {users.length}
          </div>
        </div>
      </div>

      {/* Tabs */}
      <div className="flex flex-wrap gap-2">
        {[
          { id: 'jobs' as const, label: 'EC2 Jobs & Storage', icon: Server },
          { id: 'users' as const, label: 'Users & Credits', icon: Users },
          { id: 'health' as const, label: 'System Health', icon: Activity },
        ].map((tab) => {
          const IconComp = tab.icon;
          const active = activeTab === tab.id;
          return (
            <button
              key={tab.id}
              type="button"
              onClick={() => setActiveTab(tab.id)}
              className={`inline-flex items-center gap-2 px-4 py-2 rounded-xl text-xs font-semibold transition-colors ${
                active
                  ? 'bg-indigo-600 text-white shadow-sm'
                  : 'bg-white dark:bg-[#0c0c0e] border border-gray-200 dark:border-white/10 text-slate-600 dark:text-zinc-300 hover:bg-gray-50 dark:hover:bg-white/5'
              }`}
            >
              <IconComp className="w-3.5 h-3.5" />
              {tab.label}
            </button>
          );
        })}
      </div>

      {/* Tab 1: EC2 Jobs & Storage */}
      {activeTab === 'jobs' && (
        <section className="rounded-2xl bg-white dark:bg-[#0c0c0e] border border-gray-200 dark:border-white/10 p-4 sm:p-5 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h2 className="text-sm font-semibold text-slate-900 dark:text-white !mb-0.5">
                AWS EC2 Jobs & Disk Cleanup
              </h2>
              <p className="text-xs text-slate-500 dark:text-zinc-400 !mb-0">
                Server ပေါ်ရှိ Video Job များနှင့် Temp ဖိုင်များကို ရှင်းလင်းနိုင်ပါသည်။
              </p>
            </div>
            <div className="flex items-center gap-2">
              <button
                type="button"
                disabled={cleaning}
                onClick={() => handleCleanup(6)}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-amber-500/10 hover:bg-amber-500/20 text-amber-600 dark:text-amber-400 text-xs font-semibold transition-colors"
              >
                <Trash2 className="w-3.5 h-3.5" /> Clean Old (&gt;6h)
              </button>
              <button
                type="button"
                disabled={cleaning}
                onClick={() => handleCleanup(0)}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-rose-500/10 hover:bg-rose-500/20 text-rose-600 dark:text-rose-400 text-xs font-semibold transition-colors"
              >
                <Trash2 className="w-3.5 h-3.5" /> Force Clean Done/Failed
              </button>
            </div>
          </div>

          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead>
                <tr className="border-b border-gray-200 dark:border-white/10 text-slate-500 dark:text-zinc-400">
                  <th className="py-2 pr-3 font-semibold">Job ID</th>
                  <th className="py-2 pr-3 font-semibold">Source</th>
                  <th className="py-2 pr-3 font-semibold">Status</th>
                  <th className="py-2 pr-3 font-semibold">Progress</th>
                  <th className="py-2 font-semibold">Google Drive</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-gray-100 dark:divide-white/5">
                {jobs.length === 0 ? (
                  <tr>
                    <td colSpan={5} className="py-6 text-center text-slate-400">
                      {loadingJobs ? 'Loading EC2 jobs...' : 'No jobs in memory'}
                    </td>
                  </tr>
                ) : (
                  jobs.map((job) => (
                    <tr key={job.job_id} className="text-slate-700 dark:text-zinc-200">
                      <td className="py-2.5 pr-3 font-mono text-[11px]">{job.job_id}</td>
                      <td className="py-2.5 pr-3 max-w-[200px] truncate">{job.source_file || '-'}</td>
                      <td className="py-2.5 pr-3">
                        <span
                          className={`inline-flex px-2 py-0.5 rounded-full text-[10px] font-semibold ${
                            job.status === 'completed'
                              ? 'bg-emerald-500/10 text-emerald-500'
                              : job.status === 'failed'
                              ? 'bg-rose-500/10 text-rose-500'
                              : 'bg-amber-500/10 text-amber-500'
                          }`}
                        >
                          {job.status}
                        </span>
                      </td>
                      <td className="py-2.5 pr-3">{job.progress ?? 0}%</td>
                      <td className="py-2.5">
                        {job.gdrive_url ? (
                          <a
                            href={job.gdrive_url}
                            target="_blank"
                            rel="noreferrer"
                            className="inline-flex items-center gap-1 text-sky-500 hover:underline"
                          >
                            <HardDrive className="w-3 h-3" /> Drive <ExternalLink className="w-3 h-3" />
                          </a>
                        ) : (
                          <span className="text-slate-400">-</span>
                        )}
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {/* Tab 2: Users & Credits */}
      {activeTab === 'users' && (
        <section className="rounded-2xl bg-white dark:bg-[#0c0c0e] border border-gray-200 dark:border-white/10 p-4 sm:p-5 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h2 className="text-sm font-semibold text-slate-900 dark:text-white !mb-0.5">
                Users & Credits Management
              </h2>
              <p className="text-xs text-slate-500 dark:text-zinc-400 !mb-0">
                Firestore User များ၏ Credit ကို တိုက်ရိုက် ထည့်ပေး/ပြင်ဆင်နိုင်ပါသည်။
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-2 w-full sm:w-auto">
              <div className="relative flex-1 sm:w-56">
                <Search className="w-3.5 h-3.5 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2" />
                <input
                  type="text"
                  value={userSearch}
                  onChange={(e) => setUserSearch(e.target.value)}
                  placeholder="Search email or UID..."
                  className="w-full pl-8 pr-3 py-1.5 rounded-lg bg-gray-50 dark:bg-black/30 border border-gray-200 dark:border-white/10 text-xs text-slate-900 dark:text-white focus:outline-none focus:ring-2 focus:ring-indigo-500/40"
                />
              </div>
              <button
                type="button"
                onClick={() => setShowCreateUser((v) => !v)}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-semibold transition-colors shrink-0"
              >
                <Plus className="w-3.5 h-3.5" /> Create User
              </button>
            </div>
          </div>

          {showCreateUser && (
            <form
              onSubmit={async (e) => {
                e.preventDefault();
                setCreatingUser(true);
                try {
                  const created = await adminCreateUserAccount({
                    email: newUserEmail,
                    password: newUserPassword,
                    displayName: newUserName,
                    initialCredits: newUserCredits,
                  });
                  setUsers((prev) => [created, ...prev]);
                  setNewUserEmail('');
                  setNewUserPassword('');
                  setNewUserName('');
                  setNewUserCredits(100);
                  setShowCreateUser(false);
                  toast.success(`User ${created.email} ဖွင့်ပြီးပါပြီ (${created.credits} CR)`);
                } catch (err: any) {
                  toast.error(err?.message || 'User ဖွင့်၍မရပါ');
                } finally {
                  setCreatingUser(false);
                }
              }}
              className="p-4 rounded-xl bg-gray-50 dark:bg-white/[0.02] border border-gray-200/80 dark:border-white/10 grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-2.5 items-end"
            >
              <div>
                <label className="block text-[10px] font-semibold text-slate-500 dark:text-zinc-400 mb-1">Email *</label>
                <input
                  type="email"
                  required
                  value={newUserEmail}
                  onChange={(e) => setNewUserEmail(e.target.value)}
                  placeholder="user@example.com"
                  className="w-full px-2.5 py-1.5 rounded-lg bg-white dark:bg-[#0c0c0e] border border-gray-200 dark:border-white/10 text-xs text-slate-900 dark:text-white"
                />
              </div>
              <div>
                <label className="block text-[10px] font-semibold text-slate-500 dark:text-zinc-400 mb-1">Password (6+) *</label>
                <input
                  type="password"
                  required
                  minLength={6}
                  value={newUserPassword}
                  onChange={(e) => setNewUserPassword(e.target.value)}
                  placeholder="Min 6 chars"
                  className="w-full px-2.5 py-1.5 rounded-lg bg-white dark:bg-[#0c0c0e] border border-gray-200 dark:border-white/10 text-xs text-slate-900 dark:text-white"
                />
              </div>
              <div>
                <label className="block text-[10px] font-semibold text-slate-500 dark:text-zinc-400 mb-1">Name</label>
                <input
                  type="text"
                  value={newUserName}
                  onChange={(e) => setNewUserName(e.target.value)}
                  placeholder="Display name"
                  className="w-full px-2.5 py-1.5 rounded-lg bg-white dark:bg-[#0c0c0e] border border-gray-200 dark:border-white/10 text-xs text-slate-900 dark:text-white"
                />
              </div>
              <div>
                <label className="block text-[10px] font-semibold text-slate-500 dark:text-zinc-400 mb-1">Credits</label>
                <input
                  type="number"
                  min={0}
                  max={1000000}
                  value={newUserCredits}
                  onChange={(e) => setNewUserCredits(Number(e.target.value))}
                  className="w-full px-2.5 py-1.5 rounded-lg bg-white dark:bg-[#0c0c0e] border border-gray-200 dark:border-white/10 text-xs text-slate-900 dark:text-white"
                />
              </div>
              <button
                type="submit"
                disabled={creatingUser}
                className="px-3 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-700 disabled:opacity-60 text-white text-xs font-semibold transition-colors"
              >
                {creatingUser ? 'Creating...' : 'Create Account'}
              </button>
            </form>
          )}

          {usersError && (
            <div className="p-3 rounded-xl bg-amber-500/10 border border-amber-500/20 text-xs text-amber-600 dark:text-amber-400">
              {usersError}
            </div>
          )}

          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead>
                <tr className="border-b border-gray-200 dark:border-white/10 text-slate-500 dark:text-zinc-400">
                  <th className="py-2 pr-3 font-semibold">Email</th>
                  <th className="py-2 pr-3 font-semibold">Credits</th>
                  <th className="py-2 pr-3 font-semibold">Generated</th>
                  <th className="py-2 font-semibold">Quick Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-gray-100 dark:divide-white/5">
                {filteredUsers.map((u) => (
                  <tr key={u.uid} className="text-slate-700 dark:text-zinc-200">
                    <td className="py-2.5 pr-3">
                      <div className="font-medium">{u.email || '(no email)'}</div>
                      <div className="font-mono text-[10px] text-slate-400">{u.uid}</div>
                    </td>
                    <td className="py-2.5 pr-3 font-bold text-orange-500">{u.credits} CR</td>
                    <td className="py-2.5 pr-3">{u.totalGenerated}</td>
                    <td className="py-2.5">
                      <div className="flex items-center gap-1.5">
                        <button
                          type="button"
                          disabled={updatingUid === u.uid}
                          onClick={() => handleGrantCredits(u, 100)}
                          className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-emerald-500/10 hover:bg-emerald-500/20 text-emerald-600 dark:text-emerald-400 text-[11px] font-semibold"
                        >
                          <Plus className="w-3 h-3" /> 100 CR
                        </button>
                        <button
                          type="button"
                          disabled={updatingUid === u.uid}
                          onClick={() => handleGrantCredits(u, 500)}
                          className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-indigo-500/10 hover:bg-indigo-500/20 text-indigo-600 dark:text-indigo-400 text-[11px] font-semibold"
                        >
                          <Plus className="w-3 h-3" /> 500 CR
                        </button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {/* Tab 3: System Health */}
      {activeTab === 'health' && (
        <section className="rounded-2xl bg-white dark:bg-[#0c0c0e] border border-gray-200 dark:border-white/10 p-4 sm:p-5 space-y-4">
          <h2 className="text-sm font-semibold text-slate-900 dark:text-white !mb-0">
            Backend Dependencies & GPU Status
          </h2>

          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div className="p-4 rounded-xl bg-gray-50 dark:bg-white/[0.02] border border-gray-200/80 dark:border-white/10 space-y-2 text-xs">
              <div className="font-semibold text-slate-900 dark:text-white">AWS EC2 OneClick Service</div>
              <div className="grid grid-cols-2 gap-2 pt-1">
                {Object.entries(ec2Health?.dependencies || {}).map(([k, ok]) => (
                  <div key={k} className="flex items-center justify-between px-2.5 py-1.5 rounded-lg bg-white dark:bg-black/30 border border-gray-200/60 dark:border-white/5">
                    <span className="uppercase font-mono text-[11px]">{k}</span>
                    <span className={ok ? 'text-emerald-500 font-bold' : 'text-rose-500 font-bold'}>
                      {ok ? 'OK' : 'MISSING'}
                    </span>
                  </div>
                ))}
              </div>
              {ec2Health?.tunnelUrl && (
                <div className="pt-2 text-[11px] font-mono text-slate-500 break-all">
                  Tunnel: {ec2Health.tunnelUrl}
                </div>
              )}
            </div>

            <div className="p-4 rounded-xl bg-gray-50 dark:bg-white/[0.02] border border-gray-200/80 dark:border-white/10 space-y-2 text-xs">
              <div className="font-semibold text-slate-900 dark:text-white">VoxCPM2 Voice Clone GPU</div>
              <div className="flex items-center gap-2 pt-1">
                <span className={`px-2.5 py-1 rounded-full font-semibold ${voxOnline ? 'bg-emerald-500/10 text-emerald-500' : 'bg-rose-500/10 text-rose-500'}`}>
                  {voxOnline ? `Online (${voxDevice || 'GPU'})` : 'Offline'}
                </span>
              </div>
              <div className="pt-1 text-[11px] font-mono text-slate-500 break-all">
                Endpoint: {getActiveVoxCPMUrl() || 'Not configured'}
              </div>
            </div>
          </div>
        </section>
      )}
    </div>
  );
};

export default AdminDashboard;
