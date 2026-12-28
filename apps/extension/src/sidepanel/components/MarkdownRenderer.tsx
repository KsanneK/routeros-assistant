import { useState, type ReactNode } from 'react';
import { extractWebFigRoutes, type WebFigRoute } from '../../shared/webfig-routes';

interface MarkdownRendererProps {
  content: string;
}

type Block =
  | { type: 'code'; lang: string; code: string }
  | { type: 'heading'; level: number; text: string }
  | { type: 'ul'; items: string[] }
  | { type: 'ol'; items: string[] }
  | { type: 'paragraph'; text: string };

function parseBlocks(markdown: string): Block[] {
  const lines = markdown.replace(/\r\n/g, '\n').split('\n');
  const blocks: Block[] = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i] ?? '';
    const trimmed = line.trim();

    if (!trimmed) {
      i += 1;
      continue;
    }

    // Fenced code block
    const fenceMatch = trimmed.match(/^```([a-zA-Z0-9_-]*)\s*$/);
    if (fenceMatch) {
      const lang = fenceMatch[1] || 'routeros';
      const codeLines: string[] = [];
      i += 1;
      while (i < lines.length && !(lines[i] ?? '').trim().startsWith('```')) {
        codeLines.push(lines[i] ?? '');
        i += 1;
      }
      i += 1; // skip closing fence
      blocks.push({ type: 'code', lang, code: codeLines.join('\n').trimEnd() });
      continue;
    }

    // Heading
    const headingMatch = trimmed.match(/^(#{1,4})\s+(.+)$/);
    if (headingMatch) {
      blocks.push({
        type: 'heading',
        level: headingMatch[1].length,
        text: headingMatch[2].trim(),
      });
      i += 1;
      continue;
    }

    // Unordered list
    if (/^[-*]\s+/.test(trimmed)) {
      const items: string[] = [];
      while (i < lines.length && /^[-*]\s+/.test((lines[i] ?? '').trim())) {
        items.push((lines[i] ?? '').trim().replace(/^[-*]\s+/, ''));
        i += 1;
      }
      blocks.push({ type: 'ul', items });
      continue;
    }

    // Ordered list
    if (/^\d+\.\s+/.test(trimmed)) {
      const items: string[] = [];
      while (i < lines.length && /^\d+\.\s+/.test((lines[i] ?? '').trim())) {
        items.push((lines[i] ?? '').trim().replace(/^\d+\.\s+/, ''));
        i += 1;
      }
      blocks.push({ type: 'ol', items });
      continue;
    }

    // Paragraph (gather until blank line or structural marker)
    const paraLines: string[] = [line];
    i += 1;
    while (i < lines.length) {
      const next = (lines[i] ?? '').trim();
      if (
        !next ||
        next.startsWith('```') ||
        /^#{1,4}\s+/.test(next) ||
        /^[-*]\s+/.test(next) ||
        /^\d+\.\s+/.test(next)
      ) {
        break;
      }
      paraLines.push(lines[i] ?? '');
      i += 1;
    }
    blocks.push({ type: 'paragraph', text: paraLines.join('\n') });
  }

  return blocks;
}

const INLINE_TOKEN_RE = /(`[^`]+`|\*\*[^*]+\*\*|\*[^*\n]+\*|\[C\d+\])/g;

function renderInline(text: string, keyPrefix: string): ReactNode[] {
  const nodes: ReactNode[] = [];
  let lastIndex = 0;
  let idx = 0;

  for (const match of text.matchAll(INLINE_TOKEN_RE)) {
    const start = match.index ?? 0;
    if (start > lastIndex) {
      nodes.push(text.slice(lastIndex, start));
    }
    const token = match[0];
    const key = `${keyPrefix}-${idx++}`;

    if (token.startsWith('`') && token.endsWith('`')) {
      nodes.push(
        <code key={key} className="inline-code">
          {token.slice(1, -1)}
        </code>,
      );
    } else if (token.startsWith('**') && token.endsWith('**')) {
      nodes.push(<strong key={key}>{token.slice(2, -2)}</strong>);
    } else if (token.startsWith('*') && token.endsWith('*')) {
      const inner = token.slice(1, -1);
      if (/^\[C\d+\]$/.test(inner)) {
        nodes.push(
          <span key={key} className="cite-pill">
            {inner}
          </span>,
        );
      } else {
        nodes.push(<em key={key}>{inner}</em>);
      }
    } else if (/^\[C\d+\]$/.test(token)) {
      nodes.push(
        <span key={key} className="cite-pill">
          {token}
        </span>,
      );
    } else {
      nodes.push(token);
    }

    lastIndex = start + token.length;
  }

  if (lastIndex < text.length) {
    nodes.push(text.slice(lastIndex));
  }
  return nodes;
}

const TERMINAL_LANGS = new Set(['ros', 'routeros', 'rsc', 'cli', 'shell', 'bash', 'sh', 'mikrotik']);

function CodeBlock({ lang, code }: { lang: string; code: string }) {
  const [copied, setCopied] = useState(false);
  const [termStatus, setTermStatus] = useState<string | null>(null);
  const [navStatus, setNavStatus] = useState<string | null>(null);

  const webfigRoutes = extractWebFigRoutes(code);

  async function handleCopy() {
    try {
      await navigator.clipboard.writeText(code);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      // Clipboard API may be unavailable in restricted contexts
    }
  }

  async function sendToActiveTab(message: Record<string, unknown>) {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    if (!tab?.id) return undefined;

    try {
      return (await chrome.tabs.sendMessage(tab.id, message)) as
        | { ok: boolean; status: string }
        | undefined;
    } catch {
      await chrome.scripting.executeScript({
        target: { tabId: tab.id },
        files: ['content/webfig-detector.js'],
      });
      return (await chrome.tabs.sendMessage(tab.id, message)) as
        | { ok: boolean; status: string }
        | undefined;
    }
  }

  async function handleOpenWebFig(route: WebFigRoute) {
    try {
      const res = await sendToActiveTab({
        type: 'NAVIGATE_WEBFIG',
        payload: { hash: route.hash },
      });
      setNavStatus(res?.ok ? `→ ${route.label}` : res?.status || 'Open WebFig tab');
    } catch {
      setNavStatus('Refresh WebFig tab');
    }
    window.setTimeout(() => setNavStatus(null), 2000);
  }

  async function handlePasteToTerminal() {
    // Always copy first as a safe fallback so Ctrl+V works even if WebFig blocks synthetic paste.
    try {
      await navigator.clipboard.writeText(code);
    } catch {
      // Ignore clipboard failure and still attempt tab injection
    }

    try {
      const res = await sendToActiveTab({
        type: 'PASTE_TO_TERMINAL',
        payload: { code: code.trim() },
      });
      setTermStatus(res?.status || 'Copied — press Ctrl+V');
    } catch {
      setTermStatus('Copied — refresh WebFig');
    }
    window.setTimeout(() => setTermStatus(null), 2800);
  }

  const showTerminalBtn = TERMINAL_LANGS.has(lang.toLowerCase()) && !/[\x00-\x1f\x7f-\x9f\u2028\u2029]/.test(code.trim());

  return (
    <div className="md-code-wrap">
      <div className="md-code-header">
        <span className="md-code-lang">{lang}</span>
        <div className="md-code-actions">
          {showTerminalBtn && (
            <button
              type="button"
              className="md-copy-btn"
              title="Open WebFig terminal and paste without executing"
              onClick={() => void handlePasteToTerminal()}
            >
              {termStatus ?? 'To terminal'}
            </button>
          )}
          <button type="button" className="md-copy-btn" onClick={() => void handleCopy()}>
            {copied ? 'Copied' : 'Copy'}
          </button>
        </div>
      </div>
      <pre className="md-code-pre">
        <code>{code}</code>
      </pre>
      {webfigRoutes.length > 0 && (
        <div className="md-webfig-bar">
          {webfigRoutes.map((route) => (
            <button
              key={route.hash}
              type="button"
              className="md-webfig-btn"
              title={`Open ${route.label} in WebFig (${route.hash})`}
              onClick={() => void handleOpenWebFig(route)}
            >
              ↗ {route.label}
            </button>
          ))}
          {navStatus && <span className="md-webfig-status">{navStatus}</span>}
        </div>
      )}
    </div>
  );
}

export function MarkdownRenderer({ content }: MarkdownRendererProps) {
  const blocks = parseBlocks(content);

  return (
    <div className="md-root">
      {blocks.map((block, idx) => {
        const key = `b-${idx}`;
        switch (block.type) {
          case 'code':
            return <CodeBlock key={key} lang={block.lang} code={block.code} />;
          case 'heading': {
            const cls = `md-heading md-h${Math.min(block.level, 4)}`;
            return (
              <div key={key} className={cls}>
                {renderInline(block.text, key)}
              </div>
            );
          }
          case 'ul':
            return (
              <ul key={key} className="md-list">
                {block.items.map((item, j) => (
                  <li key={`${key}-${j}`}>{renderInline(item, `${key}-${j}`)}</li>
                ))}
              </ul>
            );
          case 'ol':
            return (
              <ol key={key} className="md-list">
                {block.items.map((item, j) => (
                  <li key={`${key}-${j}`}>{renderInline(item, `${key}-${j}`)}</li>
                ))}
              </ol>
            );
          case 'paragraph':
            return (
              <p key={key} className="md-p">
                {renderInline(block.text, key)}
              </p>
            );
        }
      })}
    </div>
  );
}
