import { useEffect, useRef, useState } from 'react';
import type { ActionProposal, Citation, HealthResponse, WebFigContext } from '@contracts';
import {
  DEFAULT_SETTINGS,
  type ContextResult,
  type ExtensionSettings,
  type HealthResult,
  type RuntimeResponse,
  type ThemePreference,
} from '../shared/messages';
import { AnswerFeedback } from './components/AnswerFeedback';
import { CitationList } from './components/CitationList';
import { MarkdownRenderer } from './components/MarkdownRenderer';
import { localOrigin, ProposalCard } from './components/ProposalCard';
import { SettingsModal } from './components/SettingsModal';
import { VlanTable, type VlanReport } from './components/VlanTable';

interface UiMessage {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  live?: boolean;
  vlanReport?: VlanReport;
  topic?: { scope: string | string[]; backend: string; router: string };
  evidence?: string;
  streaming?: boolean;
  grounded?: boolean;
  confidence?: number;
  citations?: Citation[];
  proposals?: ActionProposal[];
  warnings?: string[];
  latencyMs?: number;
  actionBackend?: string;
  feedback?: { requestId: string; backendUrl: string; canInspect: boolean };
}

type StreamEvent =
  | { type: 'citations'; citations: Citation[]; retrieval_count: number }
  | { type: 'token'; content: string }
  | {
      type: 'done';
      answer: string;
      grounded: boolean;
      confidence: number;
      warnings: string[];
      proposals: ActionProposal[];
      latency_ms: number;
      evaluation_available?: boolean;
    }
  | { type: 'error'; message: string };

const QUICK_PROMPTS = [
  'Which VLANs do I have, what are their IP addresses and does each have a DHCP server?',
  'Do I have WireGuard configured?',
  'How do I configure a site-to-site WireGuard tunnel?',
];

const THEME_ORDER: ThemePreference[] = ['system', 'light', 'dark'];
const THEME_LABEL: Record<ThemePreference, string> = {
  system: 'Auto',
  light: 'Light',
  dark: 'Dark',
};

function applyTheme(theme: ThemePreference) {
  const root = document.documentElement;
  if (theme === 'system') {
    root.removeAttribute('data-theme');
  } else {
    root.setAttribute('data-theme', theme);
  }
}

export default function App() {
  const [messages, setMessages] = useState<UiMessage[]>([]);
  const [pairing, setPairing] = useState<{origin: string; token: string; router: string}>();
  const [pairError, setPairError] = useState('');
  const [connecting, setConnecting] = useState(false);
  const [liveKey, setLiveKey] = useState('');
  const [input, setInput] = useState('');
  const [sending, setSending] = useState(false);
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [context, setContext] = useState<WebFigContext | null>(null);
  const [settings, setSettings] = useState<ExtensionSettings>(DEFAULT_SETTINGS);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const pairRef = useRef<HTMLDetailsElement>(null);
  const endRef = useRef<HTMLDivElement>(null);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    void refreshState();
  }, []);

  useEffect(() => {
    applyTheme(settings.theme);
  }, [settings.theme]);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages, sending]);

  const backend = (settings.backendUrl || DEFAULT_SETTINGS.backendUrl).replace(/\/+$/, '');
  const active = pairing?.origin === backend ? pairing : undefined;

  useEffect(() => {
    void chrome.storage.local.get('livePair').then(({ livePair }) => setPairing(livePair));
  }, []);

  useEffect(() => {
    setLiveKey('');
    setPairError('');
  }, [backend]);

  async function pairLive() {
    setConnecting(true);
    setPairError('');
    setLiveKey('');
    try {
      const origin = localOrigin(backend);
      if (!origin || origin !== backend) throw new Error('Use a canonical local backend origin.');
      const result = await fetch(origin + '/api/v1/chat/live/pair', {
        method: 'POST', redirect: 'error', headers: { 'X-Action-Key': liveKey },
      });
      const data = await result.json();
      if (!result.ok || !data.token) throw new Error(data.detail || 'Pairing failed.');
      const livePair = { origin, token: data.token, router: data.router };
      await chrome.storage.local.setAccessLevel({ accessLevel: 'TRUSTED_CONTEXTS' });
      await chrome.storage.local.set({ livePair });
      setPairing(livePair);
    } catch (error) {
      setPairError(error instanceof Error ? error.message : 'Pairing failed.');
    } finally {
      setConnecting(false);
    }
  }

  async function forgetLive() {
    await chrome.storage.local.remove('livePair');
    setPairing(undefined);
  }

  async function refreshState() {
    try {
      const [hRes, cRes, sRes] = await Promise.all([
        chrome.runtime.sendMessage({ type: 'CHECK_HEALTH' }) as Promise<HealthResult>,
        chrome.runtime.sendMessage({ type: 'GET_CURRENT_CONTEXT' }) as Promise<ContextResult>,
        chrome.runtime.sendMessage({ type: 'GET_SETTINGS' }) as Promise<
          RuntimeResponse<ExtensionSettings>
        >,
      ]);
      if (hRes?.ok) setHealth(hRes.data);
      if (cRes?.ok) setContext(cRes.data);
      if (sRes?.ok) setSettings({ ...DEFAULT_SETTINGS, ...sRes.data });
    } catch {
      setHealth(null);
    }
  }

  function updateMessage(id: string, updater: (msg: UiMessage) => UiMessage) {
    setMessages((prev) => prev.map((m) => (m.id === id ? updater(m) : m)));
  }

  function handleStop() {
    abortRef.current?.abort();
    abortRef.current = null;
  }

  async function handleSend(textOverride?: string) {
    const question = (textOverride ?? input).trim();
    if (!question || sending || connecting) return;

    // Keep the exchange out of documentation history until routing succeeds.
    const topic = messages.at(-1)?.topic;
    const previousScope = active && topic?.backend === backend && topic.router === active.router
      ? topic.scope : undefined;
    const userMsg: UiMessage = {
      id: `u-${Date.now()}`,
      live: true,
      role: 'user',
      content: question,
    };
    const assistantId = `a-${Date.now() + 1}`;
    const assistantPlaceholder: UiMessage = {
      id: assistantId,
      role: 'assistant',
      content: '',
      live: true,
      streaming: true,
    };

    const nextHistory = [...messages, userMsg];
    setMessages([...nextHistory, assistantPlaceholder]);
    setInput('');
    setSending(true);

    const controller = new AbortController();
    abortRef.current = controller;

    try {
      const backendUrl = backend;
      const headers = new Headers({ 'Content-Type': 'application/json' });
      if (active) {
        if (localOrigin(backendUrl) !== backendUrl) throw new Error('Router reads require a local backend.');
        headers.set('X-Live-Token', active.token);
      }
      const result = await fetch(backendUrl + '/api/v1/chat/live', {
        method: 'POST',
        headers,
        redirect: 'error',
        signal: controller.signal,
        body: JSON.stringify({ question, scope: 'auto', previous_scope: previousScope }),
      });
      const data = await result.json();
      if (!result.ok) {
        if (result.status === 403 && !active && pairRef.current) {
          pairRef.current.open = true;
          setInput(question);
        }
        throw new Error(typeof data.detail === 'string' ? data.detail : 'Could not answer this question.');
      }
      if (data.route !== 'documentation') {
        if (!active || !data.snapshot || data.router !== active.router) {
          throw new Error('Unexpected router response. Check the pairing.');
        }
        updateMessage(assistantId, (m) => ({
          ...m, streaming: false,
          topic: { scope: data.scopes?.length > 1 ? data.scopes : data.scope, backend, router: data.router },
          vlanReport: data.vlan_report,
          content: [data.router, data.snapshot.source, data.snapshot.read_at].join(' · ') +
            (data.snapshot.truncated ? ' (raw data preview limited to 30 rows per source)' : '') + '\n\n' + data.answer,
          evidence: JSON.stringify({ counts: data.snapshot.counts, rows: data.snapshot.rows }, null, 2),
        }));
        return;
      }

      updateMessage(userMsg.id, (m) => ({ ...m, live: false }));
      updateMessage(assistantId, (m) => ({ ...m, live: false }));
      const response = await fetch(`${backendUrl}/api/v1/chat/stream`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        signal: controller.signal,
        body: JSON.stringify({
          question,
          history: messages.filter((m) => !m.live).slice(-6)
            .map((m) => ({ role: m.role, content: m.content })),
          context,
          include_proposals: true,
        }),
      });

      if (!response.ok || !response.body) {
        const text = await response.text().catch(() => '');
        throw new Error(`Backend HTTP ${response.status}: ${text || response.statusText}`);
      }

      const requestId = response.headers.get('X-Request-ID');
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = '';

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;

        buffer += decoder.decode(value, { stream: true });
        const frames = buffer.split('\n\n');
        buffer = frames.pop() ?? '';

        for (const frame of frames) {
          const line = frame
            .split('\n')
            .find((ln) => ln.startsWith('data:'));
          if (!line) continue;

          const jsonText = line.slice(5).trim();
          if (!jsonText) continue;

          const event = JSON.parse(jsonText) as StreamEvent;
          if (event.type === 'citations') {
            updateMessage(assistantId, (m) => ({ ...m, citations: event.citations }));
          } else if (event.type === 'token') {
            updateMessage(assistantId, (m) => ({ ...m, content: m.content + event.content }));
          } else if (event.type === 'done') {
            updateMessage(assistantId, (m) => ({
              ...m,
              content: event.answer || m.content,
              streaming: false,
              grounded: event.grounded,
              confidence: event.confidence,
              warnings: event.warnings,
              proposals: event.proposals,
              actionBackend: backendUrl,
              latencyMs: event.latency_ms,
              feedback: requestId ? { requestId, backendUrl, canInspect: !!event.evaluation_available } : undefined,
            }));
          } else if (event.type === 'error') {
            updateMessage(assistantId, (m) => ({
              ...m,
              streaming: false,
              grounded: false,
              warnings: [...(m.warnings ?? []), event.message],
            }));
          }
        }
      }

      updateMessage(assistantId, (m) => (m.streaming ? { ...m, streaming: false } : m));
    } catch (err) {
      if (controller.signal.aborted) {
        updateMessage(assistantId, (m) => ({
          ...m,
          streaming: false,
          warnings: [...(m.warnings ?? []), 'Generation stopped by user.'],
        }));
      } else {
        const errorText = err instanceof Error ? err.message : String(err);
        updateMessage(assistantId, (m) => ({
          ...m,
          content: m.content || (m.live ? errorText : `Failed to reach the backend: ${errorText}`),
          streaming: false,
          grounded: false,
          warnings: m.live ? [] : ['Make sure FastAPI, Qdrant, and Ollama are running.'],
        }));
      }
    } finally {
      abortRef.current = null;
      setSending(false);
    }
  }

  async function handleSaveSettings(next: ExtensionSettings) {
    const res = (await chrome.runtime.sendMessage({
      type: 'SAVE_SETTINGS',
      payload: next,
    })) as RuntimeResponse<ExtensionSettings>;
    if (res.ok) {
      setSettings(res.data);
      await refreshState();
    }
  }

  function handleCycleTheme() {
    const currentIndex = THEME_ORDER.indexOf(settings.theme);
    const nextTheme = THEME_ORDER[(currentIndex + 1) % THEME_ORDER.length];
    void handleSaveSettings({ ...settings, theme: nextTheme });
  }

  return (
    <div className="app">
      <header className="header">
        <div className="brand">
          <span
            className={`brand-dot ${health ? (health.status === 'ok' ? 'ok' : 'degraded') : ''}`}
          />
          <div>
            <div className="brand-title">RouterOS Assistant</div>
            <div className="brand-sub">{health ? health.llm_model : 'Backend offline'}</div>
          </div>
        </div>
        <div className="header-actions">
          <button
            type="button"
            className="icon-btn"
            title="Switch theme (Auto / Light / Dark)"
            onClick={handleCycleTheme}
          >
            {THEME_LABEL[settings.theme]}
          </button>
          <button type="button" className="icon-btn" onClick={() => setSettingsOpen(true)}>
            Settings
          </button>
        </div>
      </header>

      {context && (
        <div className="context-bar">
          <span>WebFig:</span>
          <span className="context-pill">
            {context.active_menu || context.active_path || context.router_host}
          </span>
          {context.routeros_version && <span>v{context.routeros_version}</span>}
        </div>
      )}

      <main className="messages">
        {messages.length === 0 ? (
          <div className="empty-state">
            <h3>RouterOS Assistant</h3>
            <div>
              Ask about RouterOS or your current settings. The assistant checks the manual or your paired router automatically.
            </div>
            <div className="quick-prompts">
              {QUICK_PROMPTS.map((q) => (
                <button key={q} type="button" className="quick-btn" onClick={() => void handleSend(q)}>
                  {q}
                </button>
              ))}
            </div>
          </div>
        ) : (
          messages.map((msg) => (
            <div key={msg.id} className={`bubble ${msg.role}`}>
              {msg.live ? (
                <div style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>
                  {msg.content || (msg.streaming ? 'Checking answer source…' : 'Live read stopped.')}
                  {msg.vlanReport && <VlanTable report={msg.vlanReport} />}
                  {msg.evidence && <details><summary>Router data</summary>{msg.evidence}</details>}
                </div>
              ) : msg.role === 'assistant' ? (
                <>
                  {msg.content ? (
                    <MarkdownRenderer content={msg.content} />
                  ) : (
                    <span className="stream-placeholder">Searching MikroTik documentation...</span>
                  )}
                  {msg.streaming && <span className="stream-cursor" aria-hidden="true" />}
                </>
              ) : (
                <div>{msg.content}</div>
              )}

              {msg.role === 'assistant' && msg.warnings && msg.warnings.length > 0 && (
                <div className="warning-box">{msg.warnings.join(' ')}</div>
              )}

              {msg.role === 'assistant' && msg.proposals && msg.proposals.length > 0 && (
                <div>
                  {msg.proposals.map((prop) => (
                    <ProposalCard key={prop.id} proposal={prop} backendUrl={msg.actionBackend ?? ''} />
                  ))}
                </div>
              )}

              {msg.role === 'assistant' && msg.citations && msg.citations.length > 0 && (
                <CitationList citations={msg.citations} />
              )}

              {msg.role === 'assistant' && !msg.live && !msg.streaming && (
                <div className="meta-row">
                  <span className={`badge ${msg.grounded ? 'ok' : 'warn'}`}>
                    {msg.grounded ? 'Grounded' : 'Low confidence'}
                  </span>
                  {typeof msg.confidence === 'number' && (
                    <span>score: {Math.round(msg.confidence * 100)}%</span>
                  )}
                  {typeof msg.latencyMs === 'number' && (
                    <span>{(msg.latencyMs / 1000).toFixed(1)}s</span>
                  )}
                  {msg.feedback && <AnswerFeedback {...msg.feedback} />}
                </div>
              )}
            </div>
          ))
        )}
        <div ref={endRef} />
      </main>

      <footer className="composer">
        {active ? (
          <small>{active.router} · Read only{' '}
            <button type="button" disabled={sending} onClick={() => void forgetLive()}>Forget</button>
          </small>
        ) : <details ref={pairRef}>
          <summary>Pair router for read-only access</summary>
          <small>Pair once with {backend}. Save a read-only token on this device.</small>
          <input type="password" autoComplete="off" placeholder="Action key"
            value={liveKey} disabled={connecting} onChange={(e) => setLiveKey(e.target.value)} />
          <button type="button" disabled={sending || connecting || !liveKey}
            onClick={() => void pairLive()}>Pair</button>
          {pairError && <div role="alert">{pairError}</div>}
        </details>}
        <textarea
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey) {
              e.preventDefault();
              void handleSend();
            }
          }}
          placeholder="Ask about RouterOS v7 (e.g. NAT, WireGuard, VLAN, firewall)..."
          disabled={sending}
        />
        <div className="composer-footer">
          <span>Enter = send · Shift+Enter = new line</span>
          {sending ? (
            <button type="button" className="btn danger" onClick={handleStop}>
              Stop
            </button>
          ) : (
            <button
              type="button"
              className="btn primary"
              disabled={!input.trim() || connecting}
              onClick={() => void handleSend()}
            >
              Send
            </button>
          )}
        </div>
      </footer>

      {settingsOpen && (
        <SettingsModal
          initial={settings}
          onClose={() => setSettingsOpen(false)}
          onSave={handleSaveSettings}
        />
      )}
    </div>
  );
}
