import { GoogleAuthProvider, signInWithPopup } from 'firebase/auth';
import { auth } from './firebase';

const LS_GDRIVE_TOKEN = 'krecap_gdrive_token';
const LS_GDRIVE_EXPIRY = 'krecap_gdrive_expiry';
const LS_GDRIVE_AUTOSAVE = 'krecap_gdrive_autosave';
const LS_GDRIVE_FOLDER = 'krecap_gdrive_folder_id';
const LS_FB_PAGE_ID = 'krecap_fb_page_id';
const LS_FB_PAGE_TOKEN = 'krecap_fb_page_token';

export async function connectGoogleDrive(): Promise<string> {
  const provider = new GoogleAuthProvider();
  provider.addScope('https://www.googleapis.com/auth/drive.file');
  provider.setCustomParameters({ prompt: 'consent' });

  const result = await signInWithPopup(auth, provider);
  const credential = GoogleAuthProvider.credentialFromResult(result);
  const accessToken = credential?.accessToken;

  if (!accessToken) {
    throw new Error('Google Drive Access Token မရရှိပါ။ ထပ်မံကြိုးစားကြည့်ပါ။');
  }

  try {
    // Google OAuth access tokens are valid for 3600s; store 55m expiry safety buffer
    const expiresAt = Date.now() + 55 * 60 * 1000;
    localStorage.setItem(LS_GDRIVE_TOKEN, accessToken);
    localStorage.setItem(LS_GDRIVE_EXPIRY, String(expiresAt));
    localStorage.setItem(LS_GDRIVE_AUTOSAVE, 'true');
  } catch {}

  return accessToken;
}

export function getValidGDriveToken(): string | null {
  try {
    const token = localStorage.getItem(LS_GDRIVE_TOKEN);
    const expiry = Number(localStorage.getItem(LS_GDRIVE_EXPIRY) || '0');
    if (token && expiry > Date.now()) {
      return token;
    }
    return null;
  } catch {
    return null;
  }
}

export function disconnectGoogleDrive(): void {
  try {
    localStorage.removeItem(LS_GDRIVE_TOKEN);
    localStorage.removeItem(LS_GDRIVE_EXPIRY);
    localStorage.setItem(LS_GDRIVE_AUTOSAVE, 'false');
  } catch {}
}

export function getGDriveAutoSave(): boolean {
  try {
    return localStorage.getItem(LS_GDRIVE_AUTOSAVE) === 'true';
  } catch {
    return false;
  }
}

export function setGDriveAutoSave(enabled: boolean): void {
  try {
    localStorage.setItem(LS_GDRIVE_AUTOSAVE, enabled ? 'true' : 'false');
  } catch {}
}

export function getGDriveFolderId(): string {
  try {
    return localStorage.getItem(LS_GDRIVE_FOLDER) || '';
  } catch {
    return '';
  }
}

export function setGDriveFolderId(folderId: string): void {
  try {
    const clean = folderId.trim();
    if (clean) localStorage.setItem(LS_GDRIVE_FOLDER, clean);
    else localStorage.removeItem(LS_GDRIVE_FOLDER);
  } catch {}
}

export function getFacebookPageConfig(): { pageId: string; pageToken: string } {
  try {
    return {
      pageId: localStorage.getItem(LS_FB_PAGE_ID) || '',
      pageToken: localStorage.getItem(LS_FB_PAGE_TOKEN) || '',
    };
  } catch {
    return { pageId: '', pageToken: '' };
  }
}

export function saveFacebookPageConfig(pageId: string, pageToken: string): void {
  try {
    if (pageId.trim()) localStorage.setItem(LS_FB_PAGE_ID, pageId.trim());
    else localStorage.removeItem(LS_FB_PAGE_ID);

    if (pageToken.trim()) localStorage.setItem(LS_FB_PAGE_TOKEN, pageToken.trim());
    else localStorage.removeItem(LS_FB_PAGE_TOKEN);
  } catch {}
}
