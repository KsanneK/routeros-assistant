import type {
  ApplyActionRequest,
  ApplyActionResponse,
  ChatRequest,
  ChatResponse,
  HealthResponse,
  WebFigContext,
} from '@contracts';

export type ThemePreference = 'system' | 'light' | 'dark';

export interface ExtensionSettings {
  backendUrl: string;
  routerUrl: string;
  routerUsername: string;
  routerPassword: string;
  theme: ThemePreference;
}

export const DEFAULT_SETTINGS: ExtensionSettings = {
  backendUrl: 'http://localhost:8000',
  routerUrl: '',
  routerUsername: '',
  routerPassword: '',
  theme: 'system',
};

export type RuntimeMessage =
  | { type: 'WEBFIG_CONTEXT_UPDATE'; payload: WebFigContext }
  | { type: 'GET_CURRENT_CONTEXT' }
  | { type: 'GET_SETTINGS' }
  | { type: 'SAVE_SETTINGS'; payload: ExtensionSettings }
  | { type: 'CHECK_HEALTH' }
  | { type: 'SEND_CHAT'; payload: ChatRequest }
  | { type: 'APPLY_ACTION'; payload: ApplyActionRequest }
  | { type: 'PASTE_TO_TERMINAL'; payload: { code: string } };

export type RuntimeResponse<T> =
  | { ok: true; data: T }
  | { ok: false; error: string };

export type HealthResult = RuntimeResponse<HealthResponse>;
export type ChatResult = RuntimeResponse<ChatResponse>;
export type ApplyResult = RuntimeResponse<ApplyActionResponse>;
export type ContextResult = RuntimeResponse<WebFigContext | null>;
