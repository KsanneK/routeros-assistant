import type { WebFigContext } from '@contracts';

/**
 * Lightweight WebFig detector.
 * Only activates when the page clearly looks like a MikroTik RouterOS WebFig panel.
 */
function isWebFigPage(): boolean {
  const url = window.location.href.toLowerCase();
  const title = (document.title || '').toLowerCase();

  if (url.includes('/webfig')) return true;
  if (title.includes('routeros') || title.includes('mikrotik') || title.includes('webfig')) return true;
  if (document.querySelector('#menu, #content, #topline, .webfig')) {
    const bodyText = (document.body?.innerText || '').slice(0, 1200).toLowerCase();
    return bodyText.includes('routeros') || bodyText.includes('mikrotik') || bodyText.includes('webfig');
  }
  return false;
}

function detectContext(): WebFigContext | null {
  if (!isWebFigPage()) return null;

  const hash = window.location.hash.replace(/^#/, '').trim();
  const activeMenuEl = document.querySelector('#menu .selected, .selected-menu, .active');
  const activeMenu = activeMenuEl?.textContent?.trim() || (hash ? hash.replace(/[:.]/g, ' > ') : null);

  const titleMatch = (document.title || '').match(/RouterOS\s*v?([0-9]+\.[0-9]+(?:\.[0-9]+)?)/i);
  const versionText = titleMatch?.[1] ?? null;

  const headingEl = document.querySelector('#content h1, #content h2, .header');
  const selectedItem = headingEl?.textContent?.trim() || null;

  return {
    url: window.location.href,
    router_host: window.location.host,
    active_menu: activeMenu,
    active_path: hash || activeMenu,
    routeros_version: versionText,
    selected_item: selectedItem,
    page_title: document.title || null,
  };
}

let lastSignature = '';

function reportContext(): void {
  const ctx = detectContext();
  if (!ctx) return;

  const signature = `${ctx.url}|${ctx.active_menu}|${ctx.selected_item}`;
  if (signature === lastSignature) return;
  lastSignature = signature;

  chrome.runtime.sendMessage({ type: 'WEBFIG_CONTEXT_UPDATE', payload: ctx }).catch(() => {
    // Background worker might be asleep or sidepanel closed — ignore safely.
  });
}

reportContext();
window.addEventListener('hashchange', reportContext);
window.addEventListener('popstate', reportContext);

// Re-check periodically on SPA-like WebFig DOM transitions (lightweight, every 4s)
window.setInterval(reportContext, 4000);

function findTerminalMenuLink(): HTMLElement | null {
  const candidates = Array.from(
    document.querySelectorAll<HTMLElement>(
      '#menu a, #menu li, #menu div, a, button, [role="button"], [title*="Terminal" i]',
    ),
  );
  for (const el of candidates) {
    const label = (el.textContent || el.getAttribute('title') || '').trim().toLowerCase();
    if (label === 'new terminal' || label === 'terminal') {
      return el;
    }
  }
  return null;
}

function searchRootForInput(root: Document): HTMLElement | null {
  const selectors = [
    'textarea.xterm-helper-textarea',
    '.terminal textarea',
    '#terminal textarea',
    '#content textarea',
    'textarea',
    '[contenteditable="true"]',
  ];
  for (const sel of selectors) {
    const el = root.querySelector<HTMLElement>(sel);
    if (el) return el;
  }

  // Check same-origin iframes (some WebFig builds isolate Terminal in a frame)
  for (const frame of Array.from(root.querySelectorAll<HTMLIFrameElement>('iframe'))) {
    try {
      const innerDoc = frame.contentDocument;
      if (innerDoc) {
        const found = searchRootForInput(innerDoc);
        if (found) return found;
      }
    } catch {
      // Cross-origin iframe — ignore safely
    }
  }
  return null;
}

function findTerminalInput(): HTMLElement | null {
  return searchRootForInput(document);
}

function findTerminalContainer(): HTMLElement | null {
  return document.querySelector<HTMLElement>(
    '#terminal, .terminal, .xterm, canvas.xterm-text-layer, #content canvas, #content',
  );
}

function waitForTerminalInput(timeoutMs = 2500): Promise<HTMLElement | null> {
  const existing = findTerminalInput();
  if (existing) return Promise.resolve(existing);

  return new Promise((resolve) => {
    const start = Date.now();
    const timer = window.setInterval(() => {
      const el = findTerminalInput();
      if (el) {
        window.clearInterval(timer);
        resolve(el);
      } else if (Date.now() - start >= timeoutMs) {
        window.clearInterval(timer);
        resolve(null);
      }
    }, 100);
  });
}

function dispatchPaste(target: EventTarget, code: string): boolean {
  const dt = new DataTransfer();
  dt.setData('text/plain', code);
  const pasteEvent = new ClipboardEvent('paste', {
    bubbles: true,
    cancelable: true,
    composed: true,
    clipboardData: dt,
  });
  return target.dispatchEvent(pasteEvent);
}

async function pasteIntoWebFigTerminal(code: string): Promise<{ ok: boolean; status: string }> {
  if (!isWebFigPage()) {
    return { ok: false, status: 'Open WebFig tab first' };
  }

  if (/[\x00-\x1f\x7f-\x9f\u2028\u2029]/.test(code)) {
    return { ok: false, status: 'Only single-line commands can be pasted.' };
  }
  let terminalOpened = false;
  let input = findTerminalInput();
  if (!input) {
    const menuLink = findTerminalMenuLink();
    if (menuLink) {
      menuLink.click();
      terminalOpened = true;
      input = await waitForTerminalInput(2500);
    }
  }

  // Case 1: Found a real input/textarea (xterm.js / WebFig terminal)
  if (input) {
    input.focus();
    const notCancelled = dispatchPaste(input, code);
    if (notCancelled && input instanceof HTMLTextAreaElement) {
      const start = input.selectionStart ?? input.value.length;
      const end = input.selectionEnd ?? input.value.length;
      input.setRangeText(code, start, end, 'end');
      input.dispatchEvent(new Event('input', { bubbles: true }));
    }
    return { ok: true, status: 'Pasted (review & Enter)' };
  }

  // Case 2: Canvas/custom WebFig terminal listening on container or document
  const container = findTerminalContainer();
  if (container) {
    container.focus?.();
    const notCancelled = dispatchPaste(container, code);
    if (!notCancelled) {
      return { ok: true, status: 'Pasted (review & Enter)' };
    }
  }

  return {
    ok: false,
    status: terminalOpened ? 'Terminal opened — Ctrl+V' : 'Copied — press Ctrl+V',
  };
}

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  if (message?.type === 'PASTE_TO_TERMINAL' && typeof message.payload?.code === 'string') {
    void pasteIntoWebFigTerminal(message.payload.code).then(sendResponse);
    return true;
  }
  if (message?.type === 'NAVIGATE_WEBFIG' && typeof message.payload?.hash === 'string') {
    if (!isWebFigPage()) {
      sendResponse({ ok: false, status: 'Open WebFig tab first' });
      return false;
    }
    const targetHash = message.payload.hash.startsWith('#')
      ? message.payload.hash
      : `#${message.payload.hash}`;
    if (window.location.pathname.toLowerCase().includes('/webfig')) {
      window.location.hash = targetHash;
    } else {
      window.location.href = `${window.location.origin}/webfig/${targetHash}`;
    }
    window.setTimeout(reportContext, 300);
    sendResponse({ ok: true, status: 'Opened' });
    return false;
  }
  return false;
});
