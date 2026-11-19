import React, { useState, useRef, useEffect } from 'react';
import './App.css';
import MessageContainer from './components/MessageContainer';
import ChatInput from './components/ChatInput';
import CachedResponsesList from './components/CachedResponsesList';
import { API_BASE_URL, isAuthEnabled, isServerlessMode } from './config/api';
import { authFetch } from './auth/authFetch';
import { ensureSignedIn, redirectToSignIn, signOut as cognitoSignOut } from './auth/cognito';
import { startAuthSession } from './auth/authStartup';
import { serverlessChat } from './config/serverlessChat';

// Stable per-browser-session id so serverless multi-turn history (DynamoDB)
// accumulates across messages. Local mode ignores this.
const CHAT_SESSION_ID =
  (typeof crypto !== 'undefined' && crypto.randomUUID && crypto.randomUUID()) ||
  `sess-${Date.now()}-${Math.random().toString(36).slice(2)}`;

// API base URL + auth behavior are resolved in src/config/api.js:
//   - Serverless builds set REACT_APP_API_URL (full HTTPS API Gateway URL) and
//     Cognito env vars -> auth enabled, JWT held in memory and attached via
//     authFetch on the /chat request.
//   - Local dev leaves those unset -> API_BASE_URL falls back to
//     REACT_APP_API_HOST/REACT_APP_API_PORT (localhost:8000) and no auth runs.

// Helper function to create consistent timing objects (DRY principle)
const createTimingData = (totalTimeMs = 0, responseType = 'rag', isCached = false) => ({
  total_time_ms: totalTimeMs,
  is_cached: isCached,
  response_type: responseType,
  _populated: true
});

function App() {
  const nextIdRef = useRef(2);

  // Helper function to create consistent message objects (DRY principle)
  const createMessage = (text, role, options = {}) => ({
    id: options.id || nextIdRef.current++,
    text: typeof text === 'string' ? text : String(text || ''),
    role: role,
    isStreaming: options.isStreaming || false,
    sources: options.sources || [],
    timing: options.timing || createTimingData(),
    timestamp: options.timestamp || new Date().toISOString(),
  });
  const [messages, setMessages] = useState([
    {
      id: 1,
      text: "Hi! I'm a vector database documentation assistant. Ask me about vector search, embeddings, or RAG systems.",
      role: 'assistant',
      isStreaming: false,
      sources: [],
      timing: createTimingData(0, 'system', false),
      timestamp: new Date().toISOString(),
    },
  ]);
  const [isLoading, setIsLoading] = useState(false);
  const [apiStatus, setApiStatus] = useState('checking');
  const [apiWarning, setApiWarning] = useState('');
  const [webSearchEnabled, setWebSearchEnabled] = useState(false);
  const [bypassCache, setBypassCache] = useState(false);
  const [cachedResponses, setCachedResponses] = useState([]);
  const [cacheStatus, setCacheStatus] = useState('idle');
  const [cacheError, setCacheError] = useState('');
  const [cacheDrawerOpen, setCacheDrawerOpen] = useState(false);
  const messagesEndRef = useRef(null);
  const [authStatus, setAuthStatus] = useState(isAuthEnabled() ? 'checking' : 'disabled');
  const [authError, setAuthError] = useState('');
  const apiStatusRef = useRef('checking');
  const healthCheckInFlightRef = useRef(false);
  const healthCheckIdRef = useRef(0);
  const componentMountedRef = useRef(true);
  const healthFailureCountRef = useRef(0);
  const requestActiveRef = useRef(false);
  const healthRecheckPendingRef = useRef(false);

  const updateApiStatus = (status) => {
    apiStatusRef.current = status;
    setApiStatus(status);
  };

  // Scroll to bottom when messages change
  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages]);

  // Check API status on mount
  useEffect(() => {
    componentMountedRef.current = true;
    let cancelled = false;
    const init = async () => {
      // Serverless mode: establish a Cognito session (silent refresh) before
      // hitting the API. No-op in local mode where auth is disabled.
      let canLoadCache = !isAuthEnabled();
      if (isAuthEnabled()) {
        try {
          const startup = await startAuthSession({
            authEnabled: true,
            ensureSignedIn,
            redirectToSignIn,
          });
          if (!cancelled && startup.status === 'signedIn') {
            setAuthStatus('signedIn');
            canLoadCache = true;
          } else if (!cancelled && startup.status === 'callbackError') {
            setAuthStatus('error');
            setAuthError(startup.error);
          } else if (!cancelled && startup.status === 'redirecting') {
            setAuthStatus('signingIn');
            await startup.redirectPromise;
          }
        } catch (error) {
          console.error('[auth] Unable to initialize Cognito auth:', error);
          if (!cancelled) {
            setAuthStatus('error');
            setAuthError(error.message || 'Unable to initialize sign-in.');
          }
        }
      }
      if (!cancelled) {
        checkApiStatus();
        if (canLoadCache) {
          loadCachedResponses();
        }
      }
    };
    init();

    return () => {
      cancelled = true;
      componentMountedRef.current = false;
    };
    // checkApiStatus is intentionally stable through refs for the interval.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const checkApiStatus = async ({ queueIfInFlight = false } = {}) => {
    // Do not allow a slow probe to overlap the next scheduled probe. This also
    // prevents an older response from overwriting a newer status.
    if (healthCheckInFlightRef.current || !componentMountedRef.current) {
      if (queueIfInFlight && healthCheckInFlightRef.current) {
        healthRecheckPendingRef.current = true;
      }
      return;
    }

    healthCheckInFlightRef.current = true;
    const healthCheckId = ++healthCheckIdRef.current;
    const controller = new AbortController();
    const timeoutId = window.setTimeout(() => controller.abort(), 8000);
    try {
      const response = await fetch(`${API_BASE_URL}/health`, {
        signal: controller.signal,
      });
      if (!componentMountedRef.current || healthCheckId !== healthCheckIdRef.current) return;

      if (response.ok) {
        const data = await response.json();
        healthFailureCountRef.current = 0;
        if (data.status === 'error') {
          updateApiStatus('error');
          setApiWarning('');
          setWebSearchEnabled(false);
          return;
        }
        const vectorDbUnavailable =
          data.vector_db_available === false || data.status === 'warning';
        updateApiStatus(vectorDbUnavailable ? 'warning' : 'connected');
        setApiWarning(
          vectorDbUnavailable
            ? data.warning || 'The vector database is unavailable. Knowledge-base search and persistent cached questions are unavailable.'
            : ''
        );
        setWebSearchEnabled(data.web_search_enabled === true);
        console.log('[App] Web search enabled:', data.web_search_enabled);
      } else {
        const hasKnownUsableStatus =
          apiStatusRef.current === 'connected' || apiStatusRef.current === 'warning';
        if (requestActiveRef.current && hasKnownUsableStatus) {
          return;
        }
        healthFailureCountRef.current += 1;
        // Keep a confirmed status through one transient probe failure. The
        // initial check still reports an unavailable API immediately.
        if (
          hasKnownUsableStatus &&
          healthFailureCountRef.current < 2
        ) {
          return;
        }
        updateApiStatus('error');
        setWebSearchEnabled(false);
      }
    } catch {
      if (!componentMountedRef.current || healthCheckId !== healthCheckIdRef.current) return;
      const hasKnownUsableStatus =
        apiStatusRef.current === 'connected' || apiStatusRef.current === 'warning';
      if (requestActiveRef.current && hasKnownUsableStatus) {
        return;
      }
      healthFailureCountRef.current += 1;
      // A timeout, abort, or network blip is not enough to overturn a status
      // confirmed by the last successful probe, especially during a chat.
      if (
        hasKnownUsableStatus &&
        healthFailureCountRef.current < 2
      ) {
        return;
      }
      updateApiStatus('error');
      setWebSearchEnabled(false);
    } finally {
      window.clearTimeout(timeoutId);
      healthCheckInFlightRef.current = false;
      if (healthRecheckPendingRef.current && componentMountedRef.current) {
        healthRecheckPendingRef.current = false;
        void checkApiStatus();
      }
    }
  };

  useEffect(() => {
    const healthCheckInterval = window.setInterval(checkApiStatus, 10000);
    return () => window.clearInterval(healthCheckInterval);
    // checkApiStatus is intentionally read from the initial render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const loadCachedResponses = async () => {
    const serverless = isServerlessMode();
    setCacheStatus('loading');
    setCacheError('');
    try {
      // Fetch just the questions list (lightweight). Cloud requests stay behind
      // the Cognito-authenticated API; local mode keeps its existing endpoint.
      const response = await (serverless
        ? authFetch(`${API_BASE_URL}/cache/questions`, { method: 'GET' })
        : fetch(`${API_BASE_URL}/v1/cache/questions`));
      if (!response.ok) {
        throw new Error('Cached questions request failed.');
      }
      const data = await response.json();
      if (!Array.isArray(data.questions)) {
        throw new Error('Cached questions response was invalid.');
      }

      // Keep only the metadata needed by the list and local response lookup.
      const questions = data.questions
        .filter((item) => item && typeof item === 'object' && typeof item.question === 'string')
        .map((item) => ({
          id: item.id == null ? '' : String(item.id),
          question: item.question.trim(),
        }))
        .filter((item) => item.question);
      setCachedResponses(questions);
      setCacheStatus(questions.length > 0 ? 'ready' : 'empty');
    } catch (error) {
      const message = serverless
        ? 'Cached questions are temporarily unavailable.'
        : 'Could not load cached questions from server.';
      setCachedResponses([]);
      setCacheError(message);
      setCacheStatus('error');
      if (serverless) {
        console.error('[cache] Cached question list unavailable.');
      } else {
        console.error(message, error);
      }
    }
  };

  const handleSendMessage = async (text, forceWebSearch = false) => {
    if (!text.trim() || isLoading) return;
    if (isAuthEnabled() && authStatus !== 'signedIn') return;

    // Add user message with timestamp (AgentCore compatibility)
    const userMessage = createMessage(text, 'user');
    setMessages((prev) => [...prev, userMessage]);
    setIsLoading(true);

    // Add assistant message placeholder
    const assistantMessageId = nextIdRef.current++;
    const assistantMessage = createMessage('', 'assistant', {
      id: assistantMessageId,
      isStreaming: true
    });
    setMessages((prev) => [...prev, assistantMessage]);
    requestActiveRef.current = true;

    try {
      const startTime = Date.now();
      // Build conversation history for context awareness (Strands Agent standard format)
      // MIGRATION: When integrating AgentCore, keep this frontend message format.
      // AgentCore's SessionManager will handle server-side persistence automatically.
      // Content format matches Strands Agent/AgentCore signature: [{ text: "..." }]
      const conversationMessages = messages
        .filter(m => m.role && m.text)
        .map(m => ({
          role: m.role,
          content: [{ text: m.text }],  // Strands standard: content is list of ContentBlocks
          timestamp: m.timestamp,
        }))
        .concat([{
          role: 'user',
          content: [{ text: text }],  // Strands standard: wrap in ContentBlock
          timestamp: new Date().toISOString(),
        }]);

      // ---- Serverless mode: single-JSON POST /chat (no SSE) --------------
      // The deployed Lambda returns one JSON body, not an OpenAI/SSE stream, so
      // branch here and finalize the message from that response. Local-dev
      // streaming below is unchanged.
      if (isServerlessMode()) {
        console.log('☁️ Serverless mode: POST /chat (single JSON response)');
        const result = await serverlessChat({
          baseUrl: API_BASE_URL,
          question: text,
          sessionId: CHAT_SESSION_ID,
          forceWebSearch,
          temperature: 0.1,
          doFetch: authFetch,
        });

        const totalTimeMs = Date.now() - startTime;
        const isCached = result.responseType === 'cached';
        setMessages((prev) => {
          const newMessages = [...prev];
          const idx = newMessages.findIndex((m) => m.id === assistantMessageId);
          if (idx !== -1) {
            newMessages[idx].text = result.answer || '(no content generated)';
            newMessages[idx].sources = [...result.sources];
            newMessages[idx].timing = createTimingData(
              totalTimeMs,
              result.responseType,
              isCached
            );
            newMessages[idx].isStreaming = false;
          }
          return newMessages;
        });
        return; // serverless path complete
      }

      const url = new URL(`${API_BASE_URL}/v1/chat/completions`);
      if (bypassCache) {
        url.searchParams.append('bypass_cache', 'true');
        console.log('🚫 BYPASS CACHE ACTIVE - Fresh KB query (no response cache)');
      } else {
        console.log('💾 Cache enabled - Using cached responses when available');
      }
      console.log('Request URL:', url.toString());

      if (forceWebSearch) {
        console.log('🌐 FORCE WEB SEARCH ACTIVE - Searching web only (no KB)');
      }

      // Use authFetch for the authenticated /chat endpoint: in serverless mode
      // it attaches the in-memory Cognito JWT (Authorization: Bearer <token>)
      // and transparently refreshes/redirects on 401; in local mode it is a
      // plain fetch passthrough with no auth header.
      const response = await authFetch(url, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
        },
        body: JSON.stringify({
          messages: conversationMessages,
          model: 'rag-agent',
          temperature: 0.1,  // Low temperature for factual responses
          top_p: 0.9,
          stream: true,  // Enable streaming
          force_web_search: forceWebSearch,  // NEW: Force web search parameter
        }),
      });

      if (!response.ok) {
        throw new Error(`API error: ${response.status}`);
      }

      console.log('🚀 Starting to read response stream...');
      const contentType = response.headers.get('content-type') || '';
      console.log('📊 Response content-type:', contentType);

      // Helper function to parse streaming chunks
      const parseStreamChunk = (line, fullText, setFullText, assistantMessageId, sourcesRef) => {
        // Skip empty lines and comment lines
        if (!line || line.startsWith(':')) return fullText;

        // Parse SSE format: "data: {json}"
        if (line.startsWith('data: ')) {
          const jsonStr = line.substring(6).trim();
          if (!jsonStr) return fullText;

          if (jsonStr === '[STREAM_END]') {
            console.log('✅ [STREAM_END] marker received, total accumulated text:', fullText.length, 'chars');
            return fullText;
          }

          try {
            const data = JSON.parse(jsonStr);

            // Extract sources if present in this chunk
            if (data.sources) {
              if (Array.isArray(data.sources)) {
                console.log('📚 Sources received:', data.sources.length, 'sources');
                sourcesRef.current = data.sources;
              } else {
                console.warn('⚠️ Sources is not an array:', typeof data.sources);
              }
            }

            // Extract text chunk from streaming response
            if (data.choices && data.choices[0]) {
              const delta = data.choices[0].delta || {};
              // Handle content chunks (may be empty string for final chunk, still needs update)
              if ('content' in delta) {
                // Ensure delta.content is always a string to prevent object concatenation
                const safeContent = typeof delta.content === 'string' ? delta.content :
                  (delta.content && typeof delta.content === 'object') ? JSON.stringify(delta.content) : String(delta.content || '');
                const newText = fullText + safeContent;
                console.log(`📝 Chunk received (len=${safeContent.length}), total=${newText.length}`);

                // Update message with new text while streaming (even if content is empty)
                setMessages((prev) => {
                  const newMessages = [...prev];
                  const messageIndex = newMessages.findIndex(m => m.id === assistantMessageId);
                  if (messageIndex !== -1) {
                    // Ensure text is always a string to prevent "[object Object]" errors
                    const safeText = typeof newText === 'string' ? newText :
                      (newText && typeof newText === 'object') ? JSON.stringify(newText) : String(newText || '');
                    newMessages[messageIndex].text = safeText || '(no content generated)';
                    newMessages[messageIndex].isStreaming = true;

                    // ALWAYS update sources if available (critical for system messages)
                    if (sourcesRef.current && sourcesRef.current.length > 0) {
                      newMessages[messageIndex].sources = [...sourcesRef.current]; // Use spread to ensure new array reference
                      console.log('📚 Sources updated in message:', sourcesRef.current.length);

                      // Special handling for system messages - don't show as text content if it's a system warning
                      const hasSystemMessage = sourcesRef.current.some(s => s.source_type === 'system_message');
                      console.log('🔍 System message check:', { hasSystemMessage });
                      if (hasSystemMessage) {
                        // For system messages, the text should be empty since content comes from sources
                        newMessages[messageIndex].text = '';
                        console.log('🎯 System message detected - clearing text content, sources will handle display');
                      }
                    }
                  }
                  return newMessages;
                });

                return newText;
              }
            } else {
              // Log if format is unexpected
              console.warn('⚠️ Unexpected SSE format:', data);
            }
          } catch (e) {
            console.error('Failed to parse SSE data:', jsonStr, e);
          }
        }
        return fullText;
      };

      // Process streaming response using Server-Sent Events (SSE). A ReadableStream
      // read may end in the middle of an SSE line, so retain that partial line
      // until the next read instead of dropping or parsing it prematurely.
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let fullText = '';
      const sourcesRef = { current: [] };  // Use ref to track sources
      const responseTypeRef = { current: 'rag' };  // Track response type from API
      let chunkCount = 0;
      let pendingLine = '';

      const processStreamLine = (line) => {
        if (line.trim().length === 0) return;

        // Parse response_type and timing if present in this chunk
        if (line.startsWith('data: ')) {
          const jsonStr = line.substring(6).trim();
          if (!jsonStr) return;
          try {
            const data = JSON.parse(jsonStr);
            // Check for timing data in the streaming response
            if (data.timing?.response_type) {
              responseTypeRef.current = data.timing.response_type;
              console.log('📊 Response type from API timing:', data.timing.response_type,
                        'is_cached:', data.timing.is_cached);
            }
            // Fallback: check root level for backward compatibility
            else if (data.response_type) {
              responseTypeRef.current = data.response_type;
              console.log('📊 Response type from API root:', data.response_type);
            }
          } catch (e) {
            // Ignore parse errors, continue with chunk parsing
          }
        }

        fullText = parseStreamChunk(line, fullText, setMessages, assistantMessageId, sourcesRef);
      };

      try {
        while (true) {
          const { done, value } = await reader.read();
          const chunk = decoder.decode(value || new Uint8Array(), { stream: !done });
          if (chunk) {
            chunkCount++;
            console.log(`📦 Response chunk #${chunkCount} (${chunk.length} bytes)`);
            const lines = (pendingLine + chunk).split('\n');
            pendingLine = lines.pop() || '';
            console.log(`   Split into ${lines.length} complete lines`);
            lines.forEach(processStreamLine);
          }

          if (done) {
            // TextDecoder may flush a final partial UTF-8 sequence on EOF. The
            // pending line is complete once the stream has ended.
            if (pendingLine) processStreamLine(pendingLine);
            console.log(`✓ Stream ended. Total chunks read: ${chunkCount}, final text length: ${fullText.length}`);
            break;
          }
        }
      } finally {
        reader.releaseLock();
        console.log(`✅ Stream reader released. Final accumulated text: ${fullText.length} chars`);
      }

      const endTime = Date.now();
      const totalTime = (endTime - startTime) / 1000;

      // Finalize message when streaming completes
      setMessages((prev) => {
        const newMessages = [...prev];
        const messageIndex = newMessages.findIndex(m => m.id === assistantMessageId);
        if (messageIndex !== -1) {
          // Use accumulated fullText; provide helpful diagnostic if empty
          let finalText = fullText && fullText.trim() ? fullText : null;

          if (!finalText) {
            console.warn('[EMPTY_RESPONSE] No content generated. Check server logs and Ollama status');
            finalText =
              '❌ No response generated.\n\n' +
              'This can happen if:\n' +
              '1. Ollama model is not running\n' +
              '2. Model is not loaded (try: ollama pull llama3.2:1b)\n' +
              '3. Model ran out of memory\n' +
              '4. API server crashed\n\n' +
              'Check the server logs for details.';
          }

          // Ensure finalText is always a string to prevent "[object Object]" errors
          const safeFinalText = typeof finalText === 'string' ? finalText :
            (finalText && typeof finalText === 'object') ? JSON.stringify(finalText) : String(finalText || '');

          // Set sources first, then determine if this is a system message
          newMessages[messageIndex].sources = [...(sourcesRef.current || [])]; // Use spread for new reference

          // Check if this is a system message that should display via warning banner instead of text
          const hasSystemMessage = sourcesRef.current && sourcesRef.current.some(s => s.source_type === 'system_message');

          if (hasSystemMessage) {
            // For system messages, clear the text content - the warning banner will display the message
            newMessages[messageIndex].text = '';
            console.log('🎯 System message finalized - text cleared, warning banner will display');
          } else {
            // For regular messages, set the accumulated text
            newMessages[messageIndex].text = safeFinalText;
          }
          console.log('✅ Message finalized:', {
            sourcesLength: sourcesRef.current?.length || 0,
            sourcesType: typeof sourcesRef.current,
            sourcesIsArray: Array.isArray(sourcesRef.current),
            textLength: finalText.length,
          });

          // Use response_type from API instead of guessing based on timing
          const isCached = responseTypeRef.current === 'cached';

          newMessages[messageIndex].timing = createTimingData(
            Math.round(totalTime * 1000),
            responseTypeRef.current,
            isCached
          );
          newMessages[messageIndex].isStreaming = false;

          // Add to cached responses only if it's actually a cache hit (API says so)
          if (isCached && fullText) {
            const cachedResponse = {
              id: assistantMessageId,
              question: text,
              answer: fullText,
              sources: sourcesRef.current,
              timing: createTimingData(
                Math.round(totalTime * 1000),
                responseTypeRef.current,
                isCached
              ),
              timestamp: new Date().toISOString(),
            };
            setCachedResponses((prev) => [cachedResponse, ...prev.slice(0, 19)]); // Keep last 20
          }
        }
        return newMessages;
      });
      if (!bypassCache && !forceWebSearch && !isServerlessMode()) {
        await loadCachedResponses();
      }
    } catch (error) {
      console.error('Error:', error);
      // Cloud errors are already sanitized by serverlessChat. Do not replace
      // them with local Ollama diagnostics.
      const serverlessError = isServerlessMode()
        ? `❌ Cloud request failed: ${String(error?.message || 'The cloud API returned an error.')}`
        : null;
      // TODO: Implement structured GlobalErrorResponse parsing
      // Currently shows generic errors. Should parse and display:
      // - error_code: VALIDATION_MIN_LENGTH, SECURITY_SCRIPT_INJECTION, etc.
      // - category: validation_error, security_error, service_error, system_error
      // - details: Field-level validation info
      // - suggestion: User-friendly recovery hint
      // See docs/ERROR_HANDLING.md for full schema
      setMessages((prev) => {
        const newMessages = [...prev];
        const messageIndex = newMessages.findIndex(m => m.id === assistantMessageId);
        if (messageIndex !== -1) {
          // Use the same generic error message as when no response is generated
          console.warn('[NETWORK_ERROR] API request failed. Check server and Ollama status');
          const genericErrorMessage = serverlessError ||
            '❌ No response generated.\n\n' +
            'This can happen if:\n' +
            '1. Ollama model is not running\n' +
            '2. Model is not loaded (try: ollama pull llama3.2:1b)\n' +
            '3. Model ran out of memory\n' +
            '4. API server crashed\n\n' +
            'Check the server logs for details.';

          newMessages[messageIndex].text = genericErrorMessage;
          newMessages[messageIndex].sources = [];
          newMessages[messageIndex].timing = createTimingData();
          newMessages[messageIndex].isStreaming = false;
        }
        return newMessages;
      });
    } finally {
      requestActiveRef.current = false;
      setIsLoading(false);
      checkApiStatus({ queueIfInFlight: true });
    }
  };

  const handleClearChat = () => {
    setMessages([
      createMessage("Chat cleared! Ask me about vector databases, vector search, or RAG systems.", 'assistant'),
    ]);
  };

  const handleSelectCachedResponse = async (response) => {
    const questionText = String(response.question || '').trim();
    if (!questionText) return;

    // Cloud cache entries expose metadata only. Re-submit the question through
    // the authenticated chat route so the server performs the cache lookup.
    if (isServerlessMode()) {
      handleSendMessage(questionText);
      return;
    }

    // Local mode keeps its existing bypass and full-response endpoint behavior.
    if (bypassCache) {
      console.log('🚫 Bypass cache enabled - sending as fresh query');
      handleSendMessage(questionText);
      return;
    }

    try {
      const fullResponseData = await fetch(`${API_BASE_URL}/v1/cache/responses/${response.id}`);
      if (!fullResponseData.ok) {
        throw new Error(`Failed to fetch response: ${fullResponseData.status}`);
      }

      const responseData = await fullResponseData.json();

      // Handle empty cached answers - re-ask the question instead
      if (!responseData.answer || responseData.answer.trim() === '') {
        handleSendMessage(questionText);
        return;
      }

      const answerText = responseData.answer;
      const sources = responseData.sources || [];
      const responseType = responseData.response_type || 'cached';

      // Ensure answerText is always a string to prevent "[object Object]" errors
      const safeAnswerText = typeof answerText === 'string' ? answerText :
        (answerText && typeof answerText === 'object') ? JSON.stringify(answerText) : String(answerText || '');

      const userMessage = createMessage(String(questionText || '').trim(), 'user');

      const assistantMessage = createMessage(
        safeAnswerText.trim() || '(No content available)',
        'assistant',
        {
          sources: sources,
          timing: createTimingData(
            responseData.metadata?.response_time || 0,
            responseType,
            true
          )
        }
      );

      setMessages((prev) => [...prev, userMessage, assistantMessage]);
    } catch (error) {
      console.error('Error loading cached response:', error);
      // Fallback: try to use the question from the list
      const userMessage = createMessage(questionText, 'user');

      const assistantMessage = createMessage(
        `❌ Error loading cached response: ${error.message}`,
        'assistant'
      );

      setMessages((prev) => [...prev, userMessage, assistantMessage]);
    }
  };

  const handleToggleCacheDrawer = () => {
    // Cached responses are pre-loaded on app startup, just toggle the drawer
    setCacheDrawerOpen(!cacheDrawerOpen);
  };

  const handleSignOut = async () => {
    setAuthError('');
    setAuthStatus('signingOut');
    try {
      await cognitoSignOut();
      setAuthStatus('signedOut');
    } catch (error) {
      console.error('[auth] Cognito sign-out failed:', error);
      setAuthStatus('signedOut');
      setAuthError(error.message || 'Unable to complete sign-out.');
    }
  };

  return (
    <div className="app">
      <div className="app-layout">
        <div className="chat-column">
          <div className="chat-container">
            <div className="chat-header">
              <div className="header-content">
                <h1>🔍 Vector Database RAG Chatbot</h1>
                <p>Ask questions about vector databases, vector search, and RAG</p>
              </div>
              <div className="header-controls">
                <div className={`api-status ${apiStatus}`}>
                  <span className="status-dot"></span>
                  {apiStatus === 'connected' && 'API Connected'}
                  {apiStatus === 'warning' && 'API Warning'}
                  {apiStatus === 'checking' && 'Checking...'}
                  {apiStatus === 'error' && 'API Offline'}
                </div>
                <button
                  className={`cache-toggle-btn ${bypassCache ? 'active' : ''}`}
                  onClick={() => setBypassCache(!bypassCache)}
                  disabled={apiStatus === 'error' || isLoading}
                  title={bypassCache ? 'Cache bypassed (direct KB query)' : 'Click to bypass cache'}
                >
                  {bypassCache ? '🚫 No Cache' : '💾 Cache On'}
                </button>
                {isAuthEnabled() && authStatus === 'signedIn' && (
                  <button
                    className="auth-button"
                    onClick={handleSignOut}
                    disabled={authStatus === 'signingOut'}
                  >
                    Logout
                  </button>
                )}
              </div>
            </div>

            {apiWarning && (
              <div className="api-warning" role="status">
                {apiWarning}
              </div>
            )}

            {isAuthEnabled() && authStatus !== 'signedIn' && (
              <div className="auth-prompt" role="status">
                {authStatus === 'checking' && 'Checking your Cognito session...'}
                {authStatus === 'signingIn' && 'Redirecting to secure sign-in...'}
                {authStatus === 'signingOut' && 'Signing out...'}
                {authStatus === 'signedOut' && 'Redirecting to secure sign-in...'}
                {authStatus === 'error' && authError && (
                  <span className="auth-error">{authError}</span>
                )}
              </div>
            )}

            <MessageContainer
              messages={messages}
              isLoading={isLoading}
              messagesEndRef={messagesEndRef}
              onClearChat={handleClearChat}
            />

            {(cachedResponses.length > 0 || (isServerlessMode() && cacheStatus !== 'idle')) && (
              <div className={`cache-drawer ${cacheDrawerOpen || (isServerlessMode() && cacheStatus !== 'ready') ? 'open' : 'closed'}`}>
                <CachedResponsesList
                  cachedResponses={cachedResponses}
                  onSelectResponse={handleSelectCachedResponse}
                  isCollapsed={false}
                  onToggleCollapse={handleToggleCacheDrawer}
                  status={cacheStatus}
                  errorMessage={cacheError}
                />
              </div>
            )}

            <div className="chat-footer">
              <div className="footer-top">
                {cachedResponses.length > 0 && (
                  <button
                    className="cache-drawer-btn"
                    onClick={handleToggleCacheDrawer}
                    title={cacheDrawerOpen ? 'Hide answered questions' : 'Show previously answered questions'}
                  >
                    {cacheDrawerOpen ? '▼ Answered Questions' : '▲ Answered Questions'} ({cachedResponses.length})
                  </button>
                )}
              </div>
              <ChatInput
                onSendMessage={handleSendMessage}
                disabled={
                  isLoading ||
                  apiStatus === 'error' ||
                  (isAuthEnabled() && authStatus !== 'signedIn')
                }
                webSearchEnabled={webSearchEnabled}
                placeholder={
                  apiStatus === 'error'
                    ? 'API not available - start the API server'
                    : isAuthEnabled() && authStatus !== 'signedIn'
                      ? 'Sign in to ask a question'
                      : 'Ask about vector databases...'
                }
              />

            </div>
          </div>
        </div>
      </div>
    </div>
  );
}

export default App;
