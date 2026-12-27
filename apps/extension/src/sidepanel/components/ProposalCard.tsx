import { useState } from 'react';
import type { ActionProposal, ApplyActionResponse } from '@contracts';
import type { ApplyResult } from '../../shared/messages';

interface ProposalCardProps {
  proposal: ActionProposal;
}

export function ProposalCard({ proposal }: ProposalCardProps) {
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<ApplyActionResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function runAction(dryRun: boolean) {
    setBusy(true);
    setError(null);
    try {
      const response = (await chrome.runtime.sendMessage({
        type: 'APPLY_ACTION',
        payload: {
          proposal,
          confirmed: !dryRun,
          dry_run: dryRun,
        },
      })) as ApplyResult;

      if (!response.ok) {
        setError(response.error);
      } else {
        setResult(response.data);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  const riskBadgeClass =
    proposal.risk_level === 'high' ? 'danger' : proposal.risk_level === 'medium' ? 'warn' : 'ok';

  return (
    <div className="proposal-card">
      <div className="proposal-header">
        <span>{proposal.summary}</span>
        <span className={`badge ${riskBadgeClass}`}>risk: {proposal.risk_level}</span>
      </div>

      <div style={{ fontSize: 11, color: 'var(--muted)' }}>
        REST: <code>{proposal.operation.toUpperCase()} {proposal.rest_path}</code>
      </div>

      {proposal.cli_command && <div className="code-block">{proposal.cli_command}</div>}

      <div style={{ fontSize: 10, color: 'var(--muted)', marginTop: 4 }}>Rollback:</div>
      <div className="code-block">{proposal.rollback_command}</div>

      {proposal.warnings.length > 0 && (
        <div className="warning-box">{proposal.warnings.join(' ')}</div>
      )}

      <div className="proposal-actions">
        <button type="button" className="btn" disabled={busy} onClick={() => void runAction(true)}>
          Dry-run (diff)
        </button>
        <button
          type="button"
          className={proposal.risk_level === 'high' ? 'btn danger' : 'btn primary'}
          disabled={busy}
          onClick={() => void runAction(false)}
        >
          Apply to router
        </button>
      </div>

      {error && <div className="warning-box">{error}</div>}
      {result && (
        <div className="citation-card" style={{ marginTop: 8 }}>
          <div>
            <strong>Status: {result.status}</strong> — {result.message}
          </div>
          {Object.keys(result.diff).length > 0 && (
            <div className="code-block">{JSON.stringify(result.diff, null, 2)}</div>
          )}
        </div>
      )}
    </div>
  );
}
