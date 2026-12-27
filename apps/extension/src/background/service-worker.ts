import type {
  ApplyActionResponse,
  ChatResponse,
  HealthResponse,
  WebFigContext,
} from '@contracts';
import {
  DEFAULT_SETTINGS,
  type ExtensionSettings,
  type RuntimeMessage,
  type RuntimeResponse,
} from '../shared/messages';

const SETTINGS_KEY = 'mikrotik_copilot_settings';
const CONTEXT_KEY = 'mikrotik_copilot_context';

async function getSettings(): Promise<ExtensionSettings> {
  const stored = await chrome.storage.local.get(SETTINGS_KEY);
  return { ...DEFAULT_SETTINGS, ...(stored[SETTINGS_KEY] || {}) };
}

async function saveSettings(settings: ExtensionSettings): Promise<ExtensionSettings> {
  const normalized: ExtensionSettings = {
    ...settings,
    backendUrl: settings.backendUrl.trim().replace(/\/+$/, ''),
  };
  await chrome.storage.local.set({ [SETTINGS_KEY]: normalized });
  return normalized;
}

async function backendFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const settings = await getSettings();
  const res = await fetch(`${settings.backendUrl}${path}`, {
    ...init,
    headers: {
      'Content-Type': 'application/json',
      ...(init?.headers || {}),
    },
  });
  if (!res.ok) {
    const text = await res.text();
    throw new Error(`Backend HTTP ${res.status}: ${text || res.statusText}`);
  }
  return (await res.json()) as T;
}

chrome.runtime.onInstalled.addListener(() => {
  chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true }).catch(() => undefined);
});

chrome.runtime.onMessage.addListener(
  (message: RuntimeMessage, _sender, sendResponse: (res: RuntimeResponse<unknown>) => void) => {
    void (async () => {
      try {
        switch (message.type) {
          case 'WEBFIG_CONTEXT_UPDATE': {
            await chrome.storage.session.set({ [CONTEXT_KEY]: message.payload });
            sendResponse({ ok: true, data: message.payload });
            return;
          }
          case 'GET_CURRENT_CONTEXT': {
            const stored = await chrome.storage.session.get(CONTEXT_KEY);
            sendResponse({ ok: true, data: (stored[CONTEXT_KEY] as WebFigContext) ?? null });
            return;
          }
          case 'GET_SETTINGS': {
            sendResponse({ ok: true, data: await getSettings() });
            return;
          }
          case 'SAVE_SETTINGS': {
            sendResponse({ ok: true, data: await saveSettings(message.payload) });
            return;
          }
          case 'CHECK_HEALTH': {
            const health = await backendFetch<HealthResponse>('/health');
            sendResponse({ ok: true, data: health });
            return;
          }
          case 'SEND_CHAT': {
            const data = await backendFetch<ChatResponse>('/api/v1/chat', {
              method: 'POST',
              body: JSON.stringify(message.payload),
            });
            sendResponse({ ok: true, data });
            return;
          }
          case 'APPLY_ACTION': {
            const settings = await getSettings();
            const payload = {
              ...message.payload,
              router_url: message.payload.router_url || settings.routerUrl || null,
              username: message.payload.username || settings.routerUsername || null,
              password: message.payload.password || settings.routerPassword || null,
            };
            const data = await backendFetch<ApplyActionResponse>('/api/v1/actions/apply', {
              method: 'POST',
              body: JSON.stringify(payload),
            });
            sendResponse({ ok: true, data });
            return;
          }
          default:
            sendResponse({ ok: false, error: 'Unsupported message type.' });
        }
      } catch (err) {
        const errorMsg = err instanceof Error ? err.message : String(err);
        sendResponse({ ok: false, error: errorMsg });
      }
    })();

    return true; // keep message channel open for async response
  },
);
