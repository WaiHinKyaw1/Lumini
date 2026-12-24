const DEFAULT_GDRIVE_CLIENT_ID =
  '71668815912-23kcmsbf3vrk88mk5eeemj1kojhgkp8d.apps.googleusercontent.com';

const LS_GDRIVE_TOKEN = 'krecap_gdrive_token';
const LS_GDRIVE_EXPIRY = 'krecap_gdrive_expiry';
const LS_GDRIVE_AUTOSAVE = 'krecap_gdrive_autosave';
const LS_GDRIVE_FOLDER = 'krecap_gdrive_folder_id';
const LS_FB_PAGE_ID = 'krecap_fb_page_id';
const LS_FB_PAGE_TOKEN = 'krecap_fb_page_token';

type GoogleTokenClient = {
  requestAccessToken: (overrideConfig?: { prompt?: string }) => void;
};

type GoogleAccountsOAuth2 = {
  initTokenClient: (config: {
    client_id: string;
    scope: string;
    callback: (resp: { access_token?: string; expires_in?: number; error?: string; error_description?: string }) => void;
    error_callback?: (err: { type?: string; message?: string }) => void;
  }) => GoogleTokenClient;
};

function getGsiOAuth2(): GoogleAccountsOAuth2 | undefined {
  return (window as unknown as { google?: { accounts?: { oauth2?: GoogleAccountsOAuth2 } } })?.google?.accounts?.oauth2;
}

function loadGsiScript(): Promise<void> {
  if (getGsiOAuth2()) return Promise.resolve();
  return new Promise((resolve, reject) => {
    const existing = document.querySelector<HTMLScriptElement>('script[src="https://accounts.google.com/gsi/client"]');
    if (existing) {
      existing.addEventListener('load', () => resolve(), { once: true });
      existing.addEventListener('error', () => reject(new Error('Google Identity Services script load failed')), { once: true });
      return;
    }
    const script = document.createElement('script');
    script.src = 'https://accounts.google.com/gsi/client';
    script.async = true;
    script.defer = true;
    script.onload = () => resolve();
    script.onerror = () => reject(new Error('Google Identity Services script load failed'));
    document.head.appendChild(script);
  });
}

function saveGDriveToken(accessToken: string, expiresInSec = 3500): void {
  try {
    const safeMs = Math.max(60, expiresInSec - 120) * 1000;
    const expiresAt = Date.now() + safeMs;
    localStorage.setItem(LS_GDRIVE_TOKEN, accessToken);
    localStorage.setItem(LS_GDRIVE_EXPIRY, String(expiresAt));
    localStorage.setItem(LS_GDRIVE_AUTOSAVE, 'true');
  } catch {}
}

export async function connectGoogleDrive(silent = false): Promise<string> {
  const clientId = ((import.meta.env.VITE_GOOGLE_DRIVE_CLIENT_ID as string) || DEFAULT_GDRIVE_CLIENT_ID).trim();

  await loadGsiScript();
  const oauth2 = getGsiOAuth2();
  if (!oauth2) {
    throw new Error('Google OAuth client ကို ဖွင့်၍မရပါ။ Browser popup blocker ကို စစ်ဆေးပါ။');
  }

  return new Promise<string>((resolve, reject) => {
    const tokenClient = oauth2.initTokenClient({
      client_id: clientId,
      scope: 'https://www.googleapis.com/auth/drive.file',
      callback: (resp) => {
        if (resp.error || !resp.access_token) {
          reject(new Error(resp.error_description || resp.error || 'Google Drive Access Token မရရှိပါ။'));
          return;
        }
        saveGDriveToken(resp.access_token, resp.expires_in || 3500);
        resolve(resp.access_token);
      },
      error_callback: (err) => {
        reject(new Error(err?.message || 'Google Drive ချိတ်ဆက်မှု ပယ်ဖျက်ခံရပါသည် (Popup blocked or closed)။'));
      },
    });
    tokenClient.requestAccessToken({ prompt: silent ? '' : 'consent' });
  });
}

/**
 * Attempt to renew the Google Drive access token silently without re-prompting consent.
 * Returns null if interactive reconnection is required.
 */
export async function refreshGDriveTokenIfNeeded(): Promise<string | null> {
  const existing = getValidGDriveToken();
  if (existing) return existing;
  if (!getGDriveAutoSave()) return null;
  try {
    return await connectGoogleDrive(true);
  } catch {
    return null;
  }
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

export interface DriveVideoItem {
  id: string;
  name: string;
  sizeBytes: number;
  createdTime: string;
  webViewLink: string;
  webContentLink?: string;
  thumbnailLink?: string;
}

export async function listGDriveVideos(customFolderId?: string): Promise<DriveVideoItem[]> {
  const token = getValidGDriveToken();
  if (!token) {
    throw new Error('Google Drive ချိတ်ဆက်မှု သက်တမ်းကုန်နေပါသည် (သို့) မချိတ်ရသေးပါ။');
  }

  const headers = { Authorization: `Bearer ${token}` };
  let folderId = (customFolderId ?? getGDriveFolderId()).trim();

  if (!folderId) {
    const folderQ = "name='K Recap Videos' and mimeType='application/vnd.google-apps.folder' and trashed=false";
    const folderRes = await fetch(
      `https://www.googleapis.com/drive/v3/files?q=${encodeURIComponent(folderQ)}&fields=files(id,name)&spaces=drive`,
      { headers }
    );
    if (!folderRes.ok) {
      const errText = await folderRes.text();
      throw new Error(`Drive folder list failed (${folderRes.status}): ${errText.slice(0, 180)}`);
    }
    const folderJson = await folderRes.json();
    const first = folderJson?.files?.[0];
    if (!first?.id) return [];
    folderId = first.id;
  }

  const filesQ = `'${folderId}' in parents and trashed=false and mimeType contains 'video/'`;
  const filesRes = await fetch(
    `https://www.googleapis.com/drive/v3/files?q=${encodeURIComponent(filesQ)}&orderBy=createdTime%20desc&pageSize=50&fields=${encodeURIComponent('files(id,name,size,createdTime,webViewLink,webContentLink,thumbnailLink)')}`,
    { headers }
  );
  if (!filesRes.ok) {
    const errText = await filesRes.text();
    throw new Error(`Drive files list failed (${filesRes.status}): ${errText.slice(0, 180)}`);
  }
  const filesJson = await filesRes.json();
  const raw = Array.isArray(filesJson?.files) ? filesJson.files : [];
  return raw.map((f: Record<string, unknown>) => ({
    id: String(f.id || ''),
    name: String(f.name || 'video.mp4'),
    sizeBytes: Number(f.size || 0),
    createdTime: String(f.createdTime || ''),
    webViewLink: String(f.webViewLink || `https://drive.google.com/file/d/${f.id}/view`),
    webContentLink: typeof f.webContentLink === 'string' ? f.webContentLink : undefined,
    thumbnailLink: typeof f.thumbnailLink === 'string' ? f.thumbnailLink : undefined,
  }));
}

export async function deleteGDriveVideo(fileId: string): Promise<void> {
  const token = getValidGDriveToken();
  if (!token) {
    throw new Error('Google Drive ချိတ်ဆက်မှု မရှိပါ။');
  }
  const res = await fetch(`https://www.googleapis.com/drive/v3/files/${encodeURIComponent(fileId)}`, {
    method: 'DELETE',
    headers: { Authorization: `Bearer ${token}` },
  });
  if (!res.ok && res.status !== 204) {
    const errText = await res.text();
    throw new Error(`Delete failed (${res.status}): ${errText.slice(0, 180)}`);
  }
}
