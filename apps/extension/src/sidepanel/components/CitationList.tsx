import { useState } from 'react';
import type { Citation } from '@contracts';

interface CitationListProps {
  citations: Citation[];
}

export function CitationList({ citations }: CitationListProps) {
  const [expanded, setExpanded] = useState(false);

  if (citations.length === 0) return null;

  return (
    <div className="citations">
      <button type="button" className="citation-toggle" onClick={() => setExpanded((prev) => !prev)}>
        {expanded ? '▾ Hide documentation sources' : `▸ Show sources (${citations.length})`}
      </button>
      {expanded &&
        citations.map((cit) => (
          <div key={cit.id} className="citation-card">
            <div>
              <strong>[{cit.id}]</strong>{' '}
              <a href={cit.source_url} target="_blank" rel="noreferrer">
                {cit.heading_path || cit.title}
              </a>{' '}
              <span style={{ color: 'var(--muted)' }}>({Math.round(cit.score * 100)}%)</span>
            </div>
            <div style={{ color: 'var(--muted)', marginTop: 3 }}>{cit.snippet}</div>
          </div>
        ))}
    </div>
  );
}
