import React from 'react';
import './CachedResponsesList.css';

function CachedResponsesList({
  cachedResponses,
  onSelectResponse,
  isCollapsed,
  onToggleCollapse,
  status = 'ready',
  errorMessage = '',
}) {

  const getTimingLabel = (timing) => {
    if (!timing || !timing.total_time_ms) return '';
    const isCached = timing.is_cached ? '⚡ Cached' : '📡 Live';
    const time = timing.total_time_ms < 1000 ? `${timing.total_time_ms}ms` : `${(timing.total_time_ms / 1000).toFixed(1)}s`;
    return `${isCached} · ${time}`;
  };

  return (
    <div className={`cached-responses-sidebar`}>
      <div className="responses-list">
        {status === 'loading' ? (
          <div className="empty-state" role="status">
            <p>Loading cached questions...</p>
          </div>
        ) : status === 'error' ? (
          <div className="empty-state" role="alert">
            <p>{errorMessage || 'Cached questions are temporarily unavailable.'}</p>
          </div>
        ) : cachedResponses.length === 0 ? (
          <div className="empty-state">
            <p>No cached responses yet</p>
            <small>Responses will appear here</small>
          </div>
        ) : (
          cachedResponses.map((response) => {
            const questionText = String(response.question || '').trim();
            const displayQuestion = questionText.substring(0, 40);

            return (
            <div
              key={response.id}
              className="response-item"
            >
              <button
                className="response-button"
                onClick={() => {
                  onSelectResponse(response);
                  onToggleCollapse();
                }}
                title={questionText}
              >
                <div className="response-header">
                  <span className="response-question">
                    {displayQuestion}
                    {questionText.length > 40 ? '...' : ''}
                  </span>
                  <span className="response-timing">
                    {getTimingLabel(response.timing)}
                  </span>
                </div>
              </button>
            </div>
            );
          })
        )}
      </div>
    </div>
  );
}

export default CachedResponsesList;
