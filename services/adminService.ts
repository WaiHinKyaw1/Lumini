import { createUserWithEmailAndPassword, getAuth, signOut, updateProfile } from 'firebase/auth';
import type { User as FirebaseUser } from 'firebase/auth';
import { deleteApp, initializeApp } from 'firebase/app';
import { collection, doc, getDocs, serverTimestamp, setDoc, updateDoc } from 'firebase/firestore';
import firebaseConfig from '../firebase-applet-config.json';
import { db } from './firebase';
import { getBaseUrl } from './oneclickApi';

const DEFAULT_ADMIN_EMAILS = ['waihinkyaw2580@gmail.com'];

export function getAdminEmails(): string[] {
  try {
    const raw = (import.meta.env.VITE_ADMIN_EMAILS as string) || '';
    const extra = raw
      .split(',')
      .map((s) => s.trim().toLowerCase())
      .filter(Boolean);
    return Array.from(new Set([...DEFAULT_ADMIN_EMAILS, ...extra]));
  } catch {
    return DEFAULT_ADMIN_EMAILS;
  }
}

export function isAdminUser(user: FirebaseUser | null | undefined, firestoreRole?: unknown): boolean {
  if (!user) return false;
  if (firestoreRole === 'admin') return true;
  const email = (user.email || '').trim().toLowerCase();
  if (!email) return false;
  return getAdminEmails().includes(email);
}

export interface AdminJobItem {
  job_id: string;
  status: string;
  step?: string;
  progress?: number;
  message?: string;
  source_file?: string;
  source_size_mb?: number;
  gdrive_url?: string;
  error?: string;
  created_at?: number;
}

export interface AdminJobsResponse {
  jobs: AdminJobItem[];
  total_jobs: number;
  disk_used_mb: number;
  temp_dirs: number;
}

export async function fetchAdminJobs(): Promise<AdminJobsResponse> {
  const resp = await fetch(`${getBaseUrl()}/api/oneclick/admin/jobs`);
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.detail || `Failed to load admin jobs (${resp.status})`);
  }
  return data as AdminJobsResponse;
}

export async function cleanupAdminJobs(maxAgeHours = 6): Promise<{ deleted_count: number; freed_mb: number }> {
  const formData = new FormData();
  formData.append('max_age_hours', String(maxAgeHours));
  const resp = await fetch(`${getBaseUrl()}/api/oneclick/admin/cleanup`, {
    method: 'POST',
    body: formData,
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.detail || `Cleanup failed (${resp.status})`);
  }
  return data;
}

export interface AdminUserRecord {
  uid: string;
  email: string;
  credits: number;
  totalGenerated: number;
  role?: string;
}

export async function fetchAllUsers(): Promise<AdminUserRecord[]> {
  const snap = await getDocs(collection(db, 'users'));
  const rows: AdminUserRecord[] = [];
  snap.forEach((docSnap) => {
    const d = docSnap.data() as Record<string, unknown>;
    rows.push({
      uid: docSnap.id,
      email: typeof d.email === 'string' ? d.email : '',
      credits: typeof d.credits === 'number' ? d.credits : 0,
      totalGenerated: typeof d.totalGenerated === 'number' ? d.totalGenerated : 0,
      role: typeof d.role === 'string' ? d.role : undefined,
    });
  });
  return rows.sort((a, b) => b.totalGenerated - a.totalGenerated);
}

export async function updateUserCredits(uid: string, credits: number): Promise<void> {
  const safeCredits = Math.max(0, Math.min(1000000, Math.round(credits)));
  await updateDoc(doc(db, 'users', uid), {
    credits: safeCredits,
    updatedAt: serverTimestamp(),
  });
}

/**
 * Create a new Firebase Auth user + Firestore users/{uid} doc using a secondary app
 * so the currently signed-in Admin session is never interrupted.
 */
export async function adminCreateUserAccount(opts: {
  email: string;
  password: string;
  displayName?: string;
  initialCredits?: number;
}): Promise<AdminUserRecord> {
  const cleanEmail = opts.email.trim();
  const cleanPassword = opts.password.trim();
  const safeCredits = Math.max(0, Math.min(1000000, Math.round(opts.initialCredits ?? 100)));

  if (!cleanEmail || cleanPassword.length < 6) {
    throw new Error('အီးမေးလ်နှင့် အနည်းဆုံး ၆ လုံးရှိသော Password ထည့်သွင်းပေးပါ။');
  }

  const secondaryName = `admin-create-${Date.now()}`;
  const secondaryApp = initializeApp(firebaseConfig, secondaryName);
  try {
    const secondaryAuth = getAuth(secondaryApp);
    const cred = await createUserWithEmailAndPassword(secondaryAuth, cleanEmail, cleanPassword);
    const newUser = cred.user;
    if (opts.displayName?.trim()) {
      await updateProfile(newUser, { displayName: opts.displayName.trim() }).catch(() => {});
    }
    try {
      await setDoc(doc(db, 'users', newUser.uid), {
        id: newUser.uid,
        email: cleanEmail,
        credits: safeCredits,
        totalGenerated: 0,
        createdAt: serverTimestamp(),
        updatedAt: serverTimestamp(),
      });
    } catch {
      // Firestore rule fallback: user doc will be created on first login if admin write fails
    }
    await signOut(secondaryAuth).catch(() => {});
    return {
      uid: newUser.uid,
      email: cleanEmail,
      credits: safeCredits,
      totalGenerated: 0,
    };
  } finally {
    await deleteApp(secondaryApp).catch(() => {});
  }
}
