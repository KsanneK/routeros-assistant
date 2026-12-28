import { useState } from 'react';

import type { AnswerEvaluation, AnswerVote } from '@contracts';

interface Props {
  backendUrl: string;
  requestId: string;
  canInspect: boolean;
}

export function AnswerFeedback({ backendUrl, requestId, canInspect }: Props) {
  const [vote, setVote] = useState<AnswerVote>(null);
  const [saving, setSaving] = useState(false);
  const [notice, setNotice] = useState('');
  const [evaluation, setEvaluation] = useState<AnswerEvaluation | null>(null);
  const [loading, setLoading] = useState(false);
  const [status, setStatus] = useState('');

  async function rate(next: AnswerVote) {
    setSaving(true);
    setNotice('');
    try {
      const response = await fetch(`${backendUrl}/api/v1/feedback`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ request_id: requestId, vote: next }),
        signal: AbortSignal.timeout(10000),
      });
      if (response.status === 404) {
        setNotice('Answer expired or feedback unavailable.');
        return;
      }
      if (!response.ok) throw new Error();
      setVote(next);
      setNotice(next ? 'Rating saved' : 'Rating removed');
    } catch {
      setNotice('Could not confirm rating. Try again.');
    } finally {
      setSaving(false);
    }
  }

  async function inspect() {
    if (evaluation) {
      setEvaluation(null);
      return;
    }
    setLoading(true);
    setStatus('');
    try {
      const response = await fetch(`${backendUrl}/api/v1/quality/${encodeURIComponent(requestId)}`, {
        cache: 'no-store',
        signal: AbortSignal.timeout(10000),
      });
      if (!response.ok) throw new Error();
      const result: AnswerEvaluation = await response.json();
      if (result.scores) setEvaluation(result);
      else setStatus(result.status === 'pending' ? 'Still evaluating. Check again shortly.' : `Evaluation: ${result.status}`);
    } catch {
      setStatus('Evaluation unavailable or expired.');
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="answer-feedback">
      <span>Helpful?</span>
      {(['up', 'down'] as const).map((value) => (
        <button key={value} type="button" disabled={saving} aria-pressed={vote === value}
          aria-label={value === 'up' ? 'Helpful' : 'Not helpful'}
          title={vote === value ? 'Remove rating' : value === 'up' ? 'Helpful' : 'Not helpful'}
          onClick={() => void rate(vote === value ? null : value)}>
          {value === 'up' ? '👍' : '👎'}
        </button>
      ))}
      <span role="status">{saving ? 'Saving…' : notice}</span>
      {canInspect && (
        <button type="button" disabled={loading} onClick={() => void inspect()} aria-expanded={!!evaluation}>
          {evaluation ? 'Hide scores' : loading ? 'Checking…' : 'Check evaluation'}
        </button>
      )}
      {status && <span role="status">{status}</span>}
      {evaluation?.scores && (
        <div className="judge-scores">
          <strong>Model estimates · {evaluation.model}</strong>
          <span>Faithfulness {evaluation.scores.faithfulness.toFixed(2)}</span>
          <span>Answer relevance {evaluation.scores.answer_relevance.toFixed(2)}</span>
          <span>Context precision {evaluation.scores.context_precision.toFixed(2)}</span>
          <span>Relevant fraction {evaluation.scores.relevant_fraction.toFixed(2)}</span>
        </div>
      )}
    </div>
  );
}
