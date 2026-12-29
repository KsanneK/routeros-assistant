import { useEffect, useRef, useState } from 'react';
import type { ActionProposal, RouterReview } from '@contracts';

const unknownResult = 'Result unknown. Inspect the router before retrying.';

export function localOrigin(value: string) {
  const url = new URL(value);
  if (
    !['localhost', '127.0.0.1', '[::1]'].includes(url.hostname) ||
    !['http:', 'https:'].includes(url.protocol) ||
    url.username ||
    url.password ||
    url.pathname !== '/' ||
    url.search ||
    url.hash
  )
    return null;
  return url.origin;
}

async function post(
  origin: string,
  endpoint: 'review' | 'decision',
  body: unknown,
  key?: string,
) {
  const response = await fetch(origin + '/api/v1/actions/' + endpoint, {
    method: 'POST',
    credentials: 'omit',
    cache: 'no-store',
    redirect: 'error',
    headers: {
      'Content-Type': 'application/json',
      ...(key ? { 'X-Action-Key': key } : {}),
    },
    body: JSON.stringify(body),
    signal: AbortSignal.timeout(35000),
  });
  const result = await response.json();
  if (!response.ok) {
    if ([403, 409, 422, 429].includes(response.status)) {
      throw new Rejected(
        typeof result.detail === 'string'
          ? result.detail
          : 'Invalid action request.',
      );
    }
    throw new Error();
  }
  return result;
}

class Rejected extends Error {}

function describe(review: RouterReview) {
  const resource = review.path.split('/*')[0];
  const names: Record<string, string> = {
    '/rest/ip/dns/static': 'static DNS record',
    '/rest/ip/dhcp-server/lease': 'DHCP lease',
    '/rest/ip/firewall/address-list': 'firewall address list entry',
    '/rest/ip/firewall/filter': 'firewall filter rule',
  };
  const verb = {
    add: 'Add',
    set: 'Update',
    remove: 'Remove',
    enable: 'Enable',
    disable: 'Disable',
  }[review.operation];
  return (
    verb +
    ' ' +
    names[resource] +
    (review.current ? ' ' + review.current['.id'] : '') +
    '?'
  );
}

function ReviewDialog({
  review,
  busy,
  decide,
}: {
  review: RouterReview;
  busy: boolean;
  decide: (approved: boolean, phrase: string) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [phrase, setPhrase] = useState('');
  const [seconds, setSeconds] = useState(review.expires_in);
  useEffect(() => {
    dialog.current?.showModal();
    const end = Date.now() + review.expires_in * 1000;
    const timer = setInterval(
      () => setSeconds(Math.max(0, Math.ceil((end - Date.now()) / 1000))),
      500,
    );
    return () => clearInterval(timer);
  }, [review]);
  const ready = seconds > 0 && phrase === review.phrase && !busy;
  return (
    <dialog
      className="approval-dialog"
      ref={dialog}
      onCancel={(event) => {
        event.preventDefault();
        if (!busy) decide(false, '');
      }}
    >
      <h3>{describe(review)}</h3>
      <strong>Target · {review.router}</strong>
      <p>
        Account · {review.username}. This target may differ from the active
        WebFig tab.
      </p>
      <div className="warning-box">{review.impact} No automatic rollback.</div>
      <pre>
        {review.method} {review.path}
      </pre>
      {review.current && (
        <>
          <strong>Current item</strong>
          <pre>{JSON.stringify(review.current, null, 2)}</pre>
        </>
      )}
      {review.body ? (
        <>
          <strong>Exact request body</strong>
          <pre>{JSON.stringify(review.body, null, 2)}</pre>
          {review.current && (
            <details>
              <summary>Field changes</summary>
              <pre>{JSON.stringify(review.diff, null, 2)}</pre>
            </details>
          )}
        </>
      ) : (
        <strong>
          This will permanently delete the item above. No request body.
        </strong>
      )}
      <label className="field">
        <span>
          Type <b>{review.phrase}</b> to confirm
        </span>
        <input
          autoComplete="off"
          spellCheck={false}
          disabled={busy || !seconds}
          value={phrase}
          onChange={(event) => setPhrase(event.target.value)}
        />
      </label>
      <p>
        {busy
          ? 'Waiting for the backend…'
          : seconds
            ? 'Expires in ' + seconds + ' s'
            : 'Review expired. Cancel and review again.'}
      </p>
      <div className="proposal-actions">
        <button
          className="btn"
          disabled={busy}
          onClick={() => decide(false, '')}
        >
          Cancel
        </button>
        <button
          className="btn danger"
          disabled={!ready}
          onClick={() => decide(true, phrase)}
        >
          Approve &amp; apply
        </button>
      </div>
    </dialog>
  );
}

export function ProposalCard({
  proposal,
  backendUrl,
}: {
  proposal: ActionProposal;
  backendUrl: string;
}) {
  const [key, setKey] = useState('');
  const [review, setReview] = useState<RouterReview | null>(null);
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const [finished, setFinished] = useState(false);
  const pending = useRef(false);
  let origin: string | null;
  try {
    origin = localOrigin(backendUrl);
  } catch {
    origin = null;
  }

  async function act(approved = false, phrase = '') {
    if (!origin || pending.current || finished) return;
    pending.current = true;
    setBusy(true);
    setMessage('');
    setKey('');
    try {
      if (!review) {
        setReview(await post(origin, 'review', proposal, key));
      } else {
        const result = await post(origin, 'decision', {
          token: review.token,
          phrase,
          confirmed: approved,
        });
        if (approved && result.status !== 'applied') throw new Error();
        setFinished(approved);
        setMessage(
          result.message + (result.item_id ? ' Item ' + result.item_id : ''),
        );
      }
    } catch (error) {
      if (error instanceof Rejected) setMessage(error.message);
      else if (approved) {
        setFinished(true);
        setMessage(unknownResult);
      } else
        setMessage('Could not reach the approval service. No write requested.');
    } finally {
      if (review) setReview(null);
      pending.current = false;
      setBusy(false);
    }
  }

  return (
    <section className="proposal-card">
      <strong>AI proposal · {proposal.risk_level} risk</strong>
      <p>{proposal.summary}</p>
      {proposal.warnings.map((warning, i) => (
        <div className="warning-box" key={i}>
          {warning}
        </div>
      ))}
      <pre>
        {proposal.operation} {proposal.rest_path}
        {'\n'}
        {JSON.stringify(proposal.payload, null, 2)}
      </pre>
      {!finished &&
        (origin ? (
          <>
            <label className="field">
              Action key for {origin}
              <input
                type="password"
                autoComplete="off"
                placeholder="Backend key, never your router password"
                value={key}
                disabled={busy || !!review}
                onChange={(event) => setKey(event.target.value)}
              />
            </label>
            <p>
              Review sends no changes. Existing items are read from the
              backend’s configured router.
            </p>
            <button
              className="btn primary"
              disabled={!key || busy || !!review}
              onClick={() => act()}
            >
              {proposal.operation === 'add'
                ? 'Review change'
                : 'Read item & review'}
            </button>
          </>
        ) : (
          <p>Review requires a local backend origin.</p>
        ))}
      {message && <p role="status">{message}</p>}
      {review && <ReviewDialog review={review} busy={busy} decide={act} />}
    </section>
  );
}
