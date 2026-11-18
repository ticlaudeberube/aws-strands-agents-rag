import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import CachedResponsesList from './CachedResponsesList';

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

let container;
let root;

beforeEach(() => {
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

function renderList(props = {}) {
  act(() => {
    root.render(
      <CachedResponsesList
        cachedResponses={[]}
        onSelectResponse={jest.fn()}
        onToggleCollapse={jest.fn()}
        {...props}
      />
    );
  });
}

test('shows the loading state without rendering cache data', () => {
  renderList({ status: 'loading' });

  expect(container.textContent).toContain('Loading cached questions...');
  expect(container.textContent).not.toContain('private answer');
});

test('shows a sanitized error state', () => {
  renderList({
    status: 'error',
    errorMessage: 'Cached questions are temporarily unavailable.',
  });

  expect(container.textContent).toContain('Cached questions are temporarily unavailable.');
  expect(container.textContent).not.toContain('private backend details');
});

test('renders question metadata and selects a question', () => {
  const onSelectResponse = jest.fn();
  const onToggleCollapse = jest.fn();
  const question = { id: 'cache-1', question: 'What is vector search?' };

  renderList({
    cachedResponses: [question],
    onSelectResponse,
    onToggleCollapse,
  });

  const button = container.querySelector('.response-button');
  expect(button.textContent).toContain(question.question);
  expect(button.textContent).not.toContain('answer');

  act(() => button.click());

  expect(onSelectResponse).toHaveBeenCalledWith(question);
  expect(onToggleCollapse).toHaveBeenCalledTimes(1);
});
