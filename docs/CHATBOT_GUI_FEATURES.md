# Chatbot GUI Features

This document captures the user-facing features of the React chatbot and the current UI behaviors that are still relevant to the project.

## Overview

The React chat UI is a frontend for the Strands RAG API. It supports:

- chat input and message rendering
- streamed assistant responses
- source display and source links
- cache toggling behavior
- web search triggering
- API health/status handling
- automatic Cognito managed-login redirect in deployed auth mode

## Authentication behavior

In a deployed build with authentication enabled:

- **Signing in:** On an ordinary page load without a valid session, the app
  immediately redirects to Cognito managed login. It does not show a separate
  sign-in button.
- **Signing in state:** While the browser is leaving for Cognito, the app shows
  a redirecting status and disables chat input.
- **Signed-in state:** After the authorization-code + PKCE callback succeeds,
  the app enables chat and shows **Logout**. The ID token remains in memory.
- **Callback error:** If Cognito returns an error or the callback cannot produce
  a session, the app shows an error without redirecting repeatedly. This points
  to callback/client configuration or an incomplete Cognito flow, not an invalid
  password by itself.
- **Local mode:** When the serverless API URL is not configured, auth is off and
  the local unauthenticated behavior is unchanged.

### Cloud timing and errors

Serverless chat keeps the existing synchronous `POST /chat` browser contract.
API Gateway REST integrations allow at most 29,000 ms; the longer Lambda
execution timeout does not change that limit. A cloud 4xx is an authentication
or request problem. A sanitized 5xx is a backend/dependency problem, and the
browser should show the generic error while operators use its request ID in
CloudWatch/X-Ray. Cloud logs measure validation, history, routing, persistence,
Bedrock/Guardrail, Redis, and OpenSearch stages numerically without logging
questions, answers, retrieved text, tokens, cookies, credentials, or
authorization values. A 202/status-polling flow is a future, approval-gated
contract decision only if measured cloud p95/p99 remains above the limit.

The cloud cached-question drawer uses the authenticated `GET /cache/questions`
route and receives bounded question metadata, not answers or sources. Loading,
empty, and sanitized error states are distinct; an empty drawer does not prove
the production semantic-cache index has no records.


### Message sending

- Users can send messages through the input and send button.
- The app supports multi-line input and chat history.
- The send button is disabled when the input is empty or the app is busy.
- User messages are displayed in the chat and include timestamps.

### Message receiving

- Fresh local Ollama responses stream incrementally. The backend emits one
  OpenAI-shaped SSE delta per generated chunk in order, followed by sources,
  timing metadata, and the `[STREAM_END]` marker. The client buffers partial
  SSE lines so browser `ReadableStream` read boundaries cannot drop or merge
  chunks.
- Cache hits, guardrail/scope responses, and other synchronous fallbacks may
  still arrive as one answer chunk.
- The serverless-local GUI wrapper keeps the SSE envelope for compatibility,
  but synchronous Bedrock generation produces one complete answer chunk.
  Deployed AWS serverless chat remains a synchronous authenticated `POST /chat`
  JSON request; its client branch does not use local SSE parsing.
- Loading states are shown during generation.
- Auto-scroll keeps newer messages visible.
- Error responses are displayed with visible error markers.

### Chat history

- The app displays a welcome message on first load.
- Multiple exchanges are supported in the same conversation.
- Follow-up questions use earlier turns. In local mode the app sends the whole
  message list with each request. In serverless mode the session is stored and
  identified by `session_id`. See [API_SERVER.md](API_SERVER.md#follow-up-questions).
- Chat reset is available through the clear action.

## Response indicators

### Response types

The UI reflects the response source type:

- `cached` — response came from the cache
- `web_search` — response used web search results
- `rag` — response came from the knowledge base flow
- `out_of_scope` — the question was outside the vector database and RAG topics,
  so the app returned a fixed scope message without searching

### UI metadata

- Timing information is shown in the response area.
- Source counts appear for each answer.
- Web and KB results are visually distinguished.

## Source management

- The UI shows sources used for the answer.
- Source links remain clickable.
- KB documents and web links are displayed separately.
- Source relevance information is surfaced when available.

## Cache behavior

The frontend supports toggling cache behavior and responding to cache states, including:

- cache on/off behavior
- bypass-cache requests
- cached question handling
- no-cache override flows

These behaviors are still useful for testing and for developer understanding of the app UI layer.

## Web search behavior

The UI supports optional web search features, including:

- showing web-search availability based on the health check
- enabling a web-search request when configured
- surfacing time-sensitive or fallback web search results

This is a valid project feature and belongs in the active docs set when it reflects the current UI implementation.

## API status and health

The frontend checks backend health and exposes runtime status in the UI. This includes:

- API connected/offline state
- Health probes are serialized so a slow or aborted probe cannot overwrite a
  newer result. The UI keeps the last usable Connected or Warning state through
  one transient failure and requires consecutive failures before showing API
  Offline. During an active chat request, timeout, network, aborted, and non-OK
  health failures do not replace a known usable status or disable the chat
  controls. The client runs a fresh health probe after the request settles. If a scheduled
  probe is still in flight, the post-request probe waits for it to finish. A real outage is
  then detected and a successful probe restores the correct Connected or Warning state.
- health-check status updates
- A visible warning when the API is reachable but the local vector DB is unavailable;
  knowledge-base search and persistent cached questions will not be available
- The local answered-questions drawer and its toggle are hidden when no cached
  questions are available. Serverless mode shows loading, empty, or sanitized
  error states while the Cognito-protected cloud question list loads.
- Cloud question selection submits through the authenticated `/chat` route;
  local selection keeps the local full-response cache endpoint.
- web-search capability state from the backend

## Useful validation note

This document remains useful because it reflects the current frontend contract and UI expectations. It should be kept as a feature reference, while older historical architecture docs are the ones that should be removed or condensed.
