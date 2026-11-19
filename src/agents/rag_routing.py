"""Shared, backend-agnostic RAGWorker routing (Cache → KB → Web Search).

This module is the **single, mode-independent** implementation of the three-tier
answer-routing pipeline described in the serverless-deployment design
("Request Flow" sections and design §5). It is written purely against the shared
backend *protocols* defined in :mod:`src.tools.interfaces`:

- :class:`~src.tools.interfaces.LLMClient`      — ``embed_text`` / ``generate``
- :class:`~src.tools.interfaces.VectorStore`    — ``knn_search``
- :class:`~src.tools.interfaces.CacheBackend`   — ``get/set_embedding`` / ``get/set_search_results``
- :class:`~src.tools.interfaces.SemanticCache`  — ``search_semantic_cache`` / ``store_semantic_cache``

Because it never references a concrete client, the same routing function serves
both deployment modes. In Serverless Mode it is wired into the graph by
``create_rag_graph`` (task 8.1) and invoked by the Lambda handler (task 10). In
Local Mode also uses this function through
``StrandsGraphRAGAgent.answer_question``. Its local LLM client does not expose
the optional Bedrock input-screening capability.

Routing contract (Requirements 2.1–2.6, 3.6, 3.7)
-------------------------------------------------
Given a question that has already passed ``TopicChecker`` and
``SecurityChecker``, :func:`route_rag_query` decides the answer tier:

1. **force_web_search** (Req 2.6): bypass cache *and* KB, go straight to web
   search.
2. **Temporal-keyword bypass** (Req 2.3): queries containing temporal keywords
   ("latest", "recent", "2024", "today", "trending", …) skip the cache and do a
   fresh KB vector search.
3. **Cache check** (Req 2.1, 2.2): for non-temporal queries, check the Layer 2
   embedding cache, then the Layer 4 semantic cache. A semantic hit with
   similarity ≥ 0.92 **and non-empty answer** short-circuits and is returned
   without calling the LLM (Req 2.2). An entry that exists but has an **empty
   answer** triggers web search (Req 2.5).
4. **KB search** (Req 2.1): embed (cache-aware) and run a top-k vector search.
5. **Web-search fallback** (Req 2.4): when the average KB relevance is below
   0.15, invoke web search and return web-sourced results.
6. **Generation**: otherwise generate the answer from KB context via the LLM and
   populate the Layer 2/3/4 caches for subsequent hits.

Graceful degradation (Req 3.6, 3.7)
------------------------------------
If the Layer 2/3 cache backend (Redis) is unavailable the pipeline proceeds
without it and records ``cache/redis_unavailable``. If the Layer 4 semantic
cache (OpenSearch ``rag-cache``) is unreachable the pipeline skips Layer 4 and
proceeds directly to KB search, recording ``cache/opensearch_unavailable``.
Emitted metric names are collected on :class:`RoutingResult.metrics` so the
Lambda handler can forward them to CloudWatch; a caller-supplied
``metric_emitter`` callback is also invoked for live emission.
"""

from __future__ import annotations

import functools
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from src.agents.bedrock_guardrails import OutputGuardrailBlocked
from src.agents.history import FALLBACK_USER_TURNS, retrieval_text
from src.agents.topic_scope import OUT_OF_SCOPE_ANSWER

logger = logging.getLogger(__name__)

__all__ = [
    "RoutingResult",
    "route_rag_query",
    "is_time_sensitive_query",
    "average_relevance",
    "TEMPORAL_KEYWORDS",
    "CACHE_REDIS_UNAVAILABLE",
    "CACHE_OPENSEARCH_UNAVAILABLE",
    "ANSWER_LOW_GROUNDING",
    "ANSWER_LOW_CONFIDENCE",
    "ANSWER_GROUNDING_RETRY",
    "ANSWER_GUARDRAIL_BLOCKED",
    "NO_GROUNDING_ANSWER",
    "LOW_GROUNDING_CAVEAT",
    "LOW_CONFIDENCE_CAVEAT",
]

# CloudWatch warning metric names (Requirements 3.6, 3.7).
CACHE_REDIS_UNAVAILABLE = "cache/redis_unavailable"
CACHE_OPENSEARCH_UNAVAILABLE = "cache/opensearch_unavailable"

# Emitted when the post-generation grounding check finds the answer is poorly
# supported by the retrieved sources (possible hallucination), so dashboards can
# track how often low-grounding answers are produced.
ANSWER_LOW_GROUNDING = "answer/low_grounding"

# Emitted when the heuristic confidence score falls below its threshold (a
# softer signal than grounding), so dashboards can track low-confidence answers.
ANSWER_LOW_CONFIDENCE = "answer/low_confidence"

# Emitted when a KB answer fails the grounding check and a widened-retrieval
# retry is attempted (anti-hallucination soft steer), so dashboards can track
# how often the self-correction path runs.
ANSWER_GROUNDING_RETRY = "answer/grounding_retry"

# Emitted when the Bedrock OUTPUT Guardrail blocks a generated answer. The
# router returns the refusal without retrying generation or populating caches.
ANSWER_GUARDRAIL_BLOCKED = "answer/guardrail_blocked"

# Minimum fraction of the answer's content words that must also appear in the
# retrieved source text for the answer to be considered "grounded". Tuned
# conservatively: this is a cheap lexical safety net, not a semantic judge, so
# the bar is deliberately low to avoid false positives on paraphrased answers.
DEFAULT_GROUNDING_THRESHOLD = 0.35

# Appended to an answer when its grounding score falls below the threshold, so
# the user is told the answer may not be fully supported by the knowledge base
# instead of receiving an unqualified (possibly fabricated) response.
LOW_GROUNDING_CAVEAT = (
    "\n\n_Note: parts of this answer may not be fully supported by the "
    "available sources. Please verify against the cited documentation._"
)

# Heuristic confidence (source distance + answer shape) below which a softer
# caveat is appended. Applied only when the stronger grounding caveat did not
# already fire, so a user never sees two hedges stacked on one answer.
DEFAULT_CONFIDENCE_THRESHOLD = 0.45

# Appended when confidence is low but grounding was acceptable — a gentler hedge
# than the grounding caveat (the answer is supported by sources, but the
# retrieval match or answer shape was weak).
LOW_CONFIDENCE_CAVEAT = (
    "\n\n_Note: this answer is based on a weak match in the knowledge base and "
    "may be incomplete. Consider rephrasing for a more specific answer._"
)

# Default semantic-cache similarity threshold (Req 2.2) and web-search fallback
# threshold (Req 2.4). Callers normally pass the configured values from
# ``Settings``; these are the documented defaults.
DEFAULT_SEMANTIC_THRESHOLD = 0.92
DEFAULT_WEB_FALLBACK_THRESHOLD = 0.15
DEFAULT_TOP_K = 10

# Upper bound on top_k, matching the handler's documented validation range
# (1–50). The grounding retry widens top_k but never past this cap.
MAX_TOP_K = 50

# Honest refusal returned when neither the KB nor web search produced usable
# grounding for the query. Returning this instead of generating from weak/empty
# context is the anti-hallucination safeguard: the model is never asked to
# answer a query it has no supporting sources for.
NO_GROUNDING_ANSWER = (
    "I couldn't find usable source information to support an answer to that "
    "request. Try rephrasing your question or asking about vector databases, "
    "embeddings, or RAG."
)

# Temporal keywords that force a cache bypass (Req 2.3). Mirrors the local
# ``StrandsGraphRAGAgent._is_time_sensitive_query`` keyword set so both modes
# classify time-sensitivity identically.
TEMPORAL_KEYWORDS: tuple[str, ...] = (
    "latest",
    "recent",
    "newest",
    "current",
    "trends",
    "trending",
    "emerging",
    "new",
    "upcoming",
    "2024",
    "2025",
    "2026",
    "this year",
    "today",
    "this month",
    "latest news",
    "breaking",
    "just released",
    "recently launched",
)


# Precompiled word-boundary matcher for the temporal keywords. Built once so
# every query reuses it. Keywords are matched as whole words/phrases so short
# terms like "new" do NOT match inside unrelated words ("renew", "newcomer").
_TEMPORAL_PATTERN = re.compile(
    r"\b(?:" + "|".join(re.escape(kw) for kw in TEMPORAL_KEYWORDS) + r")\b"
)


def is_time_sensitive_query(question: str) -> bool:
    """Return ``True`` when ``question`` contains a temporal keyword (Req 2.3).

    Case-insensitive, **word-boundary** match against :data:`TEMPORAL_KEYWORDS`
    (so "new" matches "what's new" but not "renew"), matching the Local Mode
    classifier so cache-bypass behaviour is identical in both modes.
    """
    match = _TEMPORAL_PATTERN.search(question.lower())
    if match:
        logger.debug("[ROUTING] Temporal keyword '%s' → cache bypass", match.group(0))
        return True
    return False


def average_relevance(sources: list[dict]) -> float:
    """Compute the average cosine-similarity relevance of KB ``sources``.

    Each source carries its similarity under the ``distance`` key (cosine
    similarity, higher = more relevant), matching the ``OpenSearchClient``
    result shape. Returns ``0.0`` when there are no scored sources so an
    empty/unscored result set triggers the web-search fallback.
    """
    scores = [float(s["distance"]) for s in sources if isinstance(s.get("distance"), (int, float))]
    if not scores:
        return 0.0
    return sum(scores) / len(scores)


def _has_usable_grounding(sources: list[dict]) -> bool:
    """Return ``True`` when ``sources`` contain non-empty text to ground on.

    Used by the anti-hallucination grounding gate: a list of sources with no
    usable ``text``/``snippet`` content cannot support a factual answer, so the
    router returns an honest refusal rather than generating from nothing.
    """
    for source in sources:
        if not isinstance(source, dict):
            continue
        text = source.get("text") or source.get("snippet")
        if isinstance(text, str) and text.strip():
            return True
    return False


# Short, high-frequency words carry no grounding signal; excluded from the
# overlap computation so paraphrasing/function words don't inflate the score.
_GROUNDING_STOPWORDS: frozenset[str] = frozenset(
    {
        "the",
        "a",
        "an",
        "and",
        "or",
        "but",
        "if",
        "then",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "being",
        "to",
        "of",
        "in",
        "on",
        "at",
        "for",
        "with",
        "as",
        "by",
        "that",
        "this",
        "these",
        "those",
        "it",
        "its",
        "you",
        "your",
        "can",
        "will",
        "would",
        "should",
        "may",
        "might",
        "do",
        "does",
        "did",
        "not",
        "no",
        "yes",
        "from",
        "into",
        "about",
        "which",
        "what",
        "when",
        "where",
        "how",
        "why",
        "who",
        "there",
        "here",
        "also",
        "such",
        "than",
        "they",
        "them",
        "their",
        "has",
        "have",
        "had",
        "we",
        "our",
        "i",
        "me",
        "my",
        "he",
        "she",
        "his",
        "her",
        "use",
        "used",
        "using",
        "some",
        "any",
        "all",
        "more",
        "most",
        "other",
        "one",
        "two",
        "both",
    }
)

# Word pattern for grounding tokenization; keeps hyphen/underscore technical
# terms (e.g. "vector-search", "ef_construction") whole.
_WORD_RE = re.compile(r"[a-z0-9]+(?:[-_][a-z0-9]+)*")


def _content_tokens(text: str) -> set[str]:
    """Lowercase, split, and drop stopwords/short tokens → set of content words.

    Keeps hyphenated/underscored technical terms (e.g. ``vector-search``,
    ``ef_construction``) whole so they count as single grounding signals.
    """
    tokens = _WORD_RE.findall(text.lower())
    return {t for t in tokens if len(t) > 2 and t not in _GROUNDING_STOPWORDS}


def _source_text(sources: list[dict]) -> str:
    """Concatenate all usable text/snippet content from ``sources``."""
    parts: list[str] = []
    for source in sources:
        if not isinstance(source, dict):
            continue
        text = source.get("text") or source.get("snippet") or ""
        if text:
            parts.append(str(text))
    return "\n".join(parts)


def compute_grounding_score(answer: str, sources: list[dict]) -> float:
    """Return the fraction of answer content words supported by ``sources``.

    A cheap, dependency-free lexical check: it computes the share of the
    answer's distinct content words (stopwords and very short tokens removed)
    that also appear in the combined retrieved source text. This is a safety net
    for *detecting* likely-ungrounded answers, not a semantic judge — a
    paraphrase using different wording will score lower, which is why the
    threshold is conservative and the consequence is a caveat, not a block.

    Returns ``1.0`` when the answer has no content words to verify (nothing to
    check) and ``0.0`` when there are no sources to verify against.
    """
    answer_tokens = _content_tokens(answer)
    if not answer_tokens:
        return 1.0

    source_tokens = _content_tokens(_source_text(sources))
    if not source_tokens:
        return 0.0

    supported = answer_tokens & source_tokens
    return len(supported) / len(answer_tokens)


_CAPITALIZED_NAME_RE = re.compile(r"\b[A-Z][a-zA-Z]{2,}\b")
_TERM_RE = re.compile(r"[a-z][a-z0-9_-]{3,}")
_ANY_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9_-]*")


def unsupported_names(answer: str, question: str, sources: list[dict]) -> list[str]:
    """Return capitalised names in ``answer`` that neither the question nor the sources contain.

    Only capitalised words that do not start a sentence count. A capital at the start of a
    sentence says nothing about whether the word is a name, so it is skipped without a word list.
    """
    question_terms = set(_ANY_TOKEN_RE.findall(question.lower()))
    source_terms = set(_ANY_TOKEN_RE.findall(_source_text(sources).lower()))
    names: list[str] = []
    for match in _CAPITALIZED_NAME_RE.finditer(answer):
        if _starts_sentence(answer, match.start()):
            continue
        name = match.group(0)
        lowered = name.lower()
        if lowered in question_terms or lowered in source_terms:
            continue
        if name not in names:
            names.append(name)
    return names


def _starts_sentence(text: str, index: int) -> bool:
    """Return True when the word at ``index`` begins a sentence, line, or list item."""
    before = text[:index].rstrip(" \t")
    return not before or before[-1] in ".!?:\n*-"


def evaluate_answer_quality(
    answer: str,
    sources: list[dict],
    confidence: float,
    grounding_threshold: float = DEFAULT_GROUNDING_THRESHOLD,
    confidence_threshold: float = DEFAULT_CONFIDENCE_THRESHOLD,
    question: str | None = None,
) -> tuple[str, float, float, str | None]:
    """Assess a freshly generated answer and return any quality caveat to apply.

    Shared by both the serverless router and the local generation tool so the
    two paths annotate answers identically. Computes the lexical grounding score
    and decides, in priority order, which single caveat (if any) to append:

    1. **Low grounding** (``grounding_score < grounding_threshold``): the stronger
       signal — the answer is not well supported by its sources. Appends
       :data:`LOW_GROUNDING_CAVEAT` and pulls confidence down to the grounding
       score. Metric: :data:`ANSWER_LOW_GROUNDING`.
    2. **Low confidence** (``confidence < confidence_threshold``), only when
       grounding passed: a softer signal (weak retrieval match / short answer).
       Appends :data:`LOW_CONFIDENCE_CAVEAT`. Metric: :data:`ANSWER_LOW_CONFIDENCE`.

    The two caveats are mutually exclusive, so a user never sees two stacked
    hedges on one answer. Empty answers are returned unchanged.

    Returns:
        ``(annotated_answer, adjusted_confidence, grounding_score, metric)``
        where ``metric`` is the warning-metric name to emit, or ``None``.
    """
    if not answer or not answer.strip():
        return answer, confidence, 1.0, None

    grounding_score = compute_grounding_score(answer, sources)
    if question is not None and unsupported_names(answer, question, sources):
        # A name the model supplied that neither the question nor the sources contain
        # is treated as unsupported, whatever the word overlap.
        grounding_score = min(grounding_score, grounding_threshold - 1e-6)

    if grounding_score < grounding_threshold:
        logger.warning(
            "[QUALITY] Low answer grounding: score=%.2f < threshold=%.2f "
            "(possible hallucination) → appending caveat",
            grounding_score,
            grounding_threshold,
        )
        return (
            answer + LOW_GROUNDING_CAVEAT,
            min(confidence, grounding_score),
            grounding_score,
            ANSWER_LOW_GROUNDING,
        )

    if confidence < confidence_threshold:
        logger.warning(
            "[QUALITY] Low answer confidence: %.2f < threshold=%.2f → appending caveat",
            confidence,
            confidence_threshold,
        )
        return (
            answer + LOW_CONFIDENCE_CAVEAT,
            confidence,
            grounding_score,
            ANSWER_LOW_CONFIDENCE,
        )

    return answer, confidence, grounding_score, None


def _apply_grounding_check(
    result: RoutingResult,
    answer: str,
    sources: list[dict],
    threshold: float,
    metric_emitter: Callable[[str], None] | None,
    confidence_threshold: float = DEFAULT_CONFIDENCE_THRESHOLD,
    question: str | None = None,
) -> RoutingResult:
    """Annotate ``result`` with grounding/confidence caveats (router binding).

    Thin wrapper over :func:`evaluate_answer_quality` that records the grounding
    score on the result, applies the chosen caveat, adjusts the surfaced
    confidence, and emits the corresponding warning metric. Empty answers (e.g.
    the system-message paths) are left untouched.
    """
    annotated, adjusted_confidence, grounding_score, metric = evaluate_answer_quality(
        answer,
        sources,
        result.confidence_score,
        grounding_threshold=threshold,
        confidence_threshold=confidence_threshold,
        question=question,
    )
    result.grounding_score = grounding_score
    result.answer = annotated
    result.confidence_score = adjusted_confidence
    if metric is not None:
        _emit(metric, result, metric_emitter)
    return result


@dataclass
class RoutingResult:
    """Outcome of :func:`route_rag_query`.

    Attributes:
        answer: The generated or cached answer text.
        sources: Source documents backing the answer (KB and/or web).
        tier_used: Which tier produced the answer — ``"cache"``, ``"kb"`` or
            ``"websearch"`` (matches the ``tier_used`` observability field).
        cache_hit: ``True`` when the answer came from the semantic cache.
        web_search_unavailable: ``True`` when a web search was attempted but
            returned no usable results (Req 10.3).
        confidence_score: Heuristic confidence (semantic-cache similarity or KB
            average relevance).
        grounding_score: Fraction (0.0–1.0) of the answer's content words also
            found in the retrieved source text, computed by the post-generation
            grounding check. ``1.0`` for cache hits and refusals (no fresh
            generation to verify). A low value flags a possible hallucination.
        metrics: Ordered list of CloudWatch warning-metric names emitted during
            routing (e.g. ``cache/redis_unavailable``), for the handler to
            forward.
    """

    answer: str
    sources: list[dict] = field(default_factory=list)
    tier_used: str = "kb"
    cache_hit: bool = False
    web_search_unavailable: bool = False
    confidence_score: float = 0.0
    grounding_score: float = 1.0
    metrics: list[str] = field(default_factory=list)


def _emit(
    metric: str,
    result: RoutingResult,
    metric_emitter: Callable[[str], None] | None,
) -> None:
    """Record a warning metric on the result and forward it to the emitter."""
    result.metrics.append(metric)
    logger.warning("[ROUTING] Emitting warning metric: %s", metric)
    if metric_emitter is not None:
        try:
            metric_emitter(metric)
        except Exception:  # noqa: BLE001 - metric emission must never break routing
            logger.warning("[ROUTING] metric_emitter failed for %s", metric)


def _cache_available(cache: Any) -> bool:
    """Return whether the Layer 2/3 cache backend is usable (Req 3.6).

    A backend exposing ``redis_available`` (the ``RedisCache`` soft
    circuit-breaker) is considered available only when that flag is truthy;
    otherwise the mere presence of a backend means it is available (the local
    ``InMemoryCache`` is always available).
    """
    if cache is None:
        return False
    return bool(getattr(cache, "redis_available", True))


def _run_web_search(
    question: str,
    web_search: Any,
    kb_sources: list[dict],
    max_results: int = 3,
) -> tuple[list[dict], bool]:
    """Run a web search and normalise results to the shared source schema.

    Returns ``(web_sources, unavailable)``. ``unavailable`` is ``True`` when no
    usable web results were produced (API unavailable, timeout, or empty), per
    Requirement 10.3. Each returned source includes a non-empty ``url`` and a
    ``source_type`` of ``"web_search"`` to match the response schema (Req 10.5).
    """
    if web_search is None:
        return [], True

    try:
        results, status = web_search.search(query=question, max_results=max_results)
    except Exception:  # noqa: BLE001 - degrade gracefully (Req 10.3)
        logger.warning("[ROUTING] Web search failed")
        return [], True

    if status != "success" or not results:
        logger.info("[ROUTING] Web search produced no usable results (status=%s)", status)
        return [], True

    web_sources: list[dict] = []
    for item in results:
        web_sources.append(
            {
                "source_type": "web_search",
                "url": item.get("url", ""),
                "title": item.get("title", "Web Result"),
                "text": item.get("snippet", ""),
                "snippet": item.get("snippet", ""),
                "distance": 0.7,
                "metadata": {"source": "web", "title": item.get("title", "")},
            }
        )
    return web_sources, False


def _build_web_result(
    question: str,
    web_search: Any,
    kb_sources: list[dict],
    confidence: float,
) -> RoutingResult:
    """Produce a web-sourced :class:`RoutingResult`, degrading to KB on failure."""
    web_sources, unavailable = _run_web_search(question, web_search, kb_sources)
    if unavailable:
        # Req 10.3: return the best available KB answer with the unavailable flag.
        return RoutingResult(
            answer="",
            sources=kb_sources,
            tier_used="websearch",
            cache_hit=False,
            web_search_unavailable=True,
            confidence_score=confidence,
        )
    return RoutingResult(
        answer="",
        sources=web_sources,
        tier_used="websearch",
        cache_hit=False,
        web_search_unavailable=False,
        confidence_score=0.7,
    )


def _in_scope(
    scope_gate: Callable[..., bool],
    question: str,
    query_vector: list[float] | None,
    metric_emitter: Callable[[str], None] | None,
    standalone_question: str | None = None,
) -> bool:
    """Call the scope gate with the optional keywords that are set.

    Gates without these keyword arguments keep working unchanged.
    """
    kwargs: dict[str, Any] = {}
    if metric_emitter is not None:
        kwargs["metric_emitter"] = metric_emitter
    if standalone_question is not None:
        kwargs["standalone_question"] = standalone_question
    return scope_gate(question, query_vector, None, **kwargs)


def _scope_rejection(result_metrics: RoutingResult) -> RoutingResult:
    """Return the out-of-scope refusal used when the scope gate rejects a query."""
    logger.info("[ROUTING] Scope gate rejected query before retrieval")
    return RoutingResult(
        answer=OUT_OF_SCOPE_ANSWER,
        tier_used="topic",
        confidence_score=0.0,
        grounding_score=0.0,
        metrics=result_metrics.metrics,
    )


class _TimedBackend:
    """Measure backend calls without copying arguments into logs."""

    def __init__(
        self,
        backend: Any,
        component: str,
        recorder: Callable[[str, float, bool], None],
    ) -> None:
        self._backend = backend
        self._component = component
        self._recorder = recorder

    def __getattr__(self, name: str) -> Any:
        attribute = getattr(self._backend, name)
        if not callable(attribute):
            return attribute

        def timed_call(*args: Any, **kwargs: Any) -> Any:
            started = time.perf_counter()
            failed = False
            try:
                return attribute(*args, **kwargs)
            except Exception:
                failed = True
                raise
            finally:
                stage = self._component
                if self._component == "bedrock" and (
                    "guardrail" in name.lower() or name == "screen_input"
                ):
                    stage = "guardrail"
                try:
                    self._recorder(stage, (time.perf_counter() - started) * 1000, failed)
                except Exception:
                    # Observability must never change the routing contract.
                    pass

        return timed_call


def _timed_backend(
    backend: Any,
    component: str,
    recorder: Callable[[str, float, bool], None] | None,
) -> Any:
    """Wrap an optional backend for sanitized duration/error callbacks."""
    if backend is None or recorder is None:
        return backend
    return _TimedBackend(backend, component, recorder)


def _guardrail_block_boundary(func: Callable[..., RoutingResult]) -> Callable[..., RoutingResult]:
    """Turn an OUTPUT Guardrail block into a refusal result.

    Raised from any generation call site, so no retry, grounding caveat, or
    cache write runs on a blocked answer.
    """

    @functools.wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> RoutingResult:
        try:
            return func(*args, **kwargs)
        except OutputGuardrailBlocked as blocked:
            logger.warning("[ROUTING] Bedrock output Guardrail blocked the answer")
            emitter = kwargs.get("metric_emitter")
            if callable(emitter):
                try:
                    emitter(ANSWER_GUARDRAIL_BLOCKED)
                except Exception:  # noqa: BLE001 - metrics must never break routing
                    logger.warning("[ROUTING] metric_emitter failed")
            return RoutingResult(
                answer=blocked.message,
                tier_used="guardrail",
                confidence_score=0.0,
                grounding_score=0.0,
                metrics=[ANSWER_GUARDRAIL_BLOCKED],
            )

    return wrapper


@_guardrail_block_boundary
def route_rag_query(
    question: str,
    *,
    llm: Any,
    vector_store: Any,
    cache: Any,
    semantic_cache: Any,
    web_search: Any = None,
    kb_index: str,
    top_k: int = DEFAULT_TOP_K,
    force_web_search: bool = False,
    semantic_threshold: float = DEFAULT_SEMANTIC_THRESHOLD,
    web_fallback_threshold: float = DEFAULT_WEB_FALLBACK_THRESHOLD,
    grounding_threshold: float = DEFAULT_GROUNDING_THRESHOLD,
    confidence_threshold: float = DEFAULT_CONFIDENCE_THRESHOLD,
    grounding_retry_enabled: bool = True,
    grounding_retry_top_k_multiplier: int = 2,
    temperature: float = 0.3,
    max_tokens: int | None = None,
    chunk_callback: Callable[[str], None] | None = None,
    metric_emitter: Callable[[str], None] | None = None,
    timing_recorder: Callable[[str, float, bool], None] | None = None,
    history: list[dict] | None = None,
    scope_gate: Callable[[str, list[float] | None, list[dict] | None], bool] | None = None,
    join_turns: int = FALLBACK_USER_TURNS,
) -> RoutingResult:
    """Route a (validated) query through Cache → KB → Web Search.

    This is the shared, backend-agnostic RAGWorker routing. It operates purely
    through the injected backend protocol clients, so it is identical in both
    deployment modes. ``TopicChecker``/``SecurityChecker`` run *before* this
    function; a rejected query never reaches here.

    Args:
        question: The user query (already in-scope and safe).
        llm: :class:`LLMClient` (``embed_text``/``generate``).
        vector_store: :class:`VectorStore` (``knn_search``).
        cache: :class:`CacheBackend` Layer 2/3 (may be unavailable → Req 3.6).
        semantic_cache: :class:`SemanticCache` Layer 4 (may be unavailable → Req 3.7).
        web_search: Optional web-search client (``search(query, max_results)``).
        kb_index: KB index/collection name for ``knn_search`` (e.g. ``rag-kb``).
        top_k: Vector-search top-k (validated by the handler to be 1–50).
        force_web_search: When ``True``, bypass cache + KB (Req 2.6).
        semantic_threshold: Layer 4 cache-hit similarity threshold (Req 2.2).
        web_fallback_threshold: KB relevance below which web search runs (Req 2.4).
        grounding_threshold: Minimum fraction of answer content words that must
            be supported by the retrieved sources for a freshly generated KB
            answer to be considered grounded. Below this, the answer is kept but
            annotated with a caveat and ``answer/low_grounding`` is emitted.
        confidence_threshold: Heuristic-confidence floor below which a softer
            low-confidence caveat is appended (only when the grounding caveat did
            not already fire). Below this, ``answer/low_confidence`` is emitted.
        grounding_retry_enabled: When ``True`` (default), a KB answer that fails
            the grounding check triggers exactly one retrieval retry with a
            widened ``top_k`` before the low-grounding caveat is applied. The
            better-grounded of the two attempts is kept. A "steer, don't block"
            self-correction for the common case where the supporting chunk was
            just outside the original ``top_k``; set ``False`` to disable.
        grounding_retry_top_k_multiplier: Factor applied to ``top_k`` on the
            retry (result capped at :data:`MAX_TOP_K`). Only used when
            ``grounding_retry_enabled``.
        temperature: LLM sampling temperature for generation.
        max_tokens: Optional max-token cap for generation.
        chunk_callback: Optional callback invoked with each local streaming
            generation chunk. When absent, generation remains synchronous.
        metric_emitter: Optional callback invoked with each warning-metric name.
        timing_recorder: Optional callback receiving ``(stage, milliseconds,
            failed)`` for backend calls. It receives no request or response data.
        scope_gate: Optional ``(question, query_vector_or_None, history) -> in_scope``.
            Called after the query is embedded, so the vector is reused when there
            is no prior turn. On the force-web path it is called with ``None``.
            A False result returns the out-of-scope answer before any retrieval.
        history: Optional prior conversation turns (``{"question","answer"}`` or
            ``{"role","content"}`` dicts). When supplied, a compact transcript of
            the most recent turns is prepended to the generation prompt so
            multi-turn references resolve. With Bedrock Guardrails enabled, an
            anonymized query is used for embeddings, cache keys, and generation;
            otherwise the original question is used.

    Returns:
        A :class:`RoutingResult` describing the chosen tier and the answer.
    """
    # Wrap only the injected backend methods. Arguments and return values stay
    # out of telemetry, while Bedrock/Guardrail, Redis, and OpenSearch calls get
    # numeric duration and failure signals when cloud instrumentation is enabled.
    llm = _timed_backend(llm, "bedrock", timing_recorder)
    vector_store = _timed_backend(vector_store, "opensearch", timing_recorder)
    cache = _timed_backend(cache, "redis", timing_recorder)
    semantic_cache = _timed_backend(semantic_cache, "opensearch", timing_recorder)

    result_metrics: RoutingResult = RoutingResult(answer="")  # scratch for early metrics

    # Bedrock screens the raw user query before cache lookup, so a semantic
    # cache hit cannot bypass input Guardrails. Local LLM clients do not expose
    # this optional capability.
    screen_input = getattr(llm, "screen_input", None)
    if callable(screen_input):
        screened = screen_input(question)
        if (
            not isinstance(screened, tuple)
            or len(screened) != 2
            or not isinstance(screened[0], str)
            or not isinstance(screened[1], bool)
        ):
            raise TypeError("LLM screen_input must return a (str, bool) tuple.")
        question, input_blocked = screened
        if input_blocked:
            logger.info("[ROUTING] Bedrock input Guardrail intervened; skipping routing")
            return RoutingResult(
                answer=question,
                tier_used="guardrail",
                confidence_score=0.0,
                grounding_score=0.0,
                metrics=result_metrics.metrics,
            )

    # A follow-up carries prior turns. Its standalone search text (scope check,
    # embedding, KB search, web search) resolves references such as "it" using
    # the conversation, and every cache layer is skipped so answers never leak
    # across conversations.
    is_follow_up = bool(history)
    search_question = _search_text(question, history, join_turns)

    # ---- Tier 0: force_web_search bypasses cache AND KB (Req 2.6) ----------
    if (
        force_web_search
        and scope_gate is not None
        and not _in_scope(
            scope_gate,
            search_question,
            None,
            metric_emitter,
            question if history else None,
        )
    ):
        return _scope_rejection(result_metrics)
    if force_web_search:
        logger.info("[ROUTING] force_web_search=True → bypassing cache and KB")
        web_result = _build_web_result(search_question, web_search, kb_sources=[], confidence=0.0)
        web_result.metrics = result_metrics.metrics
        if not _has_usable_grounding(web_result.sources):
            web_result.answer = NO_GROUNDING_ANSWER
            return web_result
        web_result.answer = _generate_from_sources(
            llm, question, web_result.sources, temperature, max_tokens, history, chunk_callback
        )
        return web_result

    is_temporal = is_time_sensitive_query(question)
    skip_cache = is_temporal or is_follow_up

    # ---- Compute (cache-aware) query embedding ----------------------------
    query_vector, redis_up = _get_query_embedding(
        search_question, llm, cache, bypass_cache=skip_cache
    )
    if cache is not None and not redis_up:
        _emit(CACHE_REDIS_UNAVAILABLE, result_metrics, metric_emitter)

    # ---- Scope gate: reuses the query vector, so no second embedding call ---
    # The vector is for the standalone search text, so the gate judges the same
    # text that retrieval uses.
    if scope_gate is not None and not _in_scope(
        scope_gate,
        search_question,
        query_vector,
        metric_emitter,
        question if history else None,
    ):
        return _scope_rejection(result_metrics)

    # ---- Tier 1: cache check for non-temporal queries (Req 2.1, 2.2, 2.5) --
    if not skip_cache:
        cache_result = _check_semantic_cache(
            question,
            query_vector,
            semantic_cache,
            semantic_threshold,
            result_metrics,
            metric_emitter,
        )
        if cache_result is not None:
            cached_entry, opensearch_up = cache_result
            if cached_entry is not None:
                answer = (cached_entry.get("response") or "").strip()
                if answer:
                    cached_sources = cached_entry.get("sources", [])
                    if not isinstance(cached_sources, list):
                        cached_sources = []

                    # Bedrock cache hits need the same output/contextual check
                    # as fresh answers. Without source text, refuse the hit
                    # rather than returning an ungrounded cached answer.
                    if getattr(llm, "bedrock_guardrails_enabled", False):
                        if not _has_usable_grounding(cached_sources):
                            logger.warning(
                                "[ROUTING] Cached answer has no usable grounding; "
                                "returning honest refusal"
                            )
                            return RoutingResult(
                                answer=NO_GROUNDING_ANSWER,
                                sources=cached_sources,
                                tier_used="cache",
                                cache_hit=True,
                                confidence_score=float(
                                    cached_entry.get("similarity", semantic_threshold)
                                ),
                                grounding_score=0.0,
                                metrics=result_metrics.metrics,
                            )

                        apply_output_guardrail = getattr(llm, "apply_output_guardrail", None)
                        if not callable(apply_output_guardrail):
                            raise TypeError(
                                "Bedrock Guardrails are enabled but the LLM client does not "
                                "provide apply_output_guardrail."
                            )
                        answer = apply_output_guardrail(question, answer, cached_sources)

                    # Req 2.2: cache hit ≥ threshold with non-empty answer →
                    # return without generating a new answer.
                    logger.info("[ROUTING] Semantic cache hit → returning cached answer")
                    return RoutingResult(
                        answer=answer,
                        sources=cached_sources,
                        tier_used="cache",
                        cache_hit=True,
                        confidence_score=float(cached_entry.get("similarity", semantic_threshold)),
                        metrics=result_metrics.metrics,
                    )
                # Req 2.5: entry exists but empty answer → web search.
                logger.info("[ROUTING] Cached entry has empty answer → web search (Req 2.5)")
                web_result = _build_web_result(
                    search_question, web_search, kb_sources=[], confidence=0.0
                )
                web_result.metrics = result_metrics.metrics
                if not _has_usable_grounding(web_result.sources):
                    web_result.answer = NO_GROUNDING_ANSWER
                    return web_result
                web_result.answer = _generate_from_sources(
                    llm,
                    question,
                    web_result.sources,
                    temperature,
                    max_tokens,
                    history,
                    chunk_callback,
                )
                return web_result

    # ---- Tier 2: KB vector search (Req 2.1, 4.2) --------------------------
    kb_sources = _kb_search(
        search_question,
        query_vector,
        vector_store,
        cache,
        kb_index,
        top_k,
        skip_cache,
        result_metrics,
        metric_emitter,
    )
    relevance = average_relevance(kb_sources)
    logger.info(
        "[ROUTING] KB search: %d sources, avg relevance=%.3f (fallback threshold=%.3f)",
        len(kb_sources),
        relevance,
        web_fallback_threshold,
    )

    # ---- Tier 3: web-search fallback on low KB relevance (Req 2.4) --------
    if relevance < web_fallback_threshold:
        logger.info("[ROUTING] KB relevance below threshold → web search fallback (Req 2.4)")
        web_result = _build_web_result(
            search_question, web_search, kb_sources, confidence=relevance
        )
        web_result.metrics = result_metrics.metrics

        # Anti-hallucination grounding gate: when the KB was not relevant enough
        # AND web search produced no usable sources, there is nothing to ground
        # an answer on. Return an honest refusal instead of asking the LLM to
        # generate from weak/empty context (which invites fabrication).
        grounding_sources = web_result.sources or kb_sources
        if not _has_usable_grounding(grounding_sources):
            logger.warning(
                "[ROUTING] No usable KB or web grounding (relevance=%.3f) → "
                "returning honest 'no results' instead of generating",
                relevance,
            )
            web_result.answer = NO_GROUNDING_ANSWER
            return web_result

        web_result.answer = _generate_from_sources(
            llm, question, grounding_sources, temperature, max_tokens, history, chunk_callback
        )
        return web_result

    # ---- Generation from KB context ---------------------------------------
    if not _has_usable_grounding(kb_sources):
        logger.warning(
            "[ROUTING] No usable KB grounding (relevance=%.3f) → "
            "returning honest 'no results' instead of generating",
            relevance,
        )
        return RoutingResult(
            answer=NO_GROUNDING_ANSWER,
            sources=kb_sources,
            tier_used="kb",
            confidence_score=relevance,
            metrics=result_metrics.metrics,
        )

    answer = _generate_from_sources(
        llm, question, kb_sources, temperature, max_tokens, history, chunk_callback
    )
    grounding_score = compute_grounding_score(answer, kb_sources)

    # ---- Soft-steer: one widened-retrieval retry on weak grounding --------
    # Before accepting a low-grounding caveat, re-run the KB search once with a
    # widened top_k and regenerate. The supporting chunk is often just outside
    # the original top_k; a cheap deterministic retry recovers it without a
    # reflection loop. Keep whichever attempt grounds better; if neither clears
    # the bar, the existing caveat path below handles it exactly as before.
    retry_eligible = (
        grounding_retry_enabled
        and grounding_score < grounding_threshold
        and bool(answer.strip())
        and top_k < MAX_TOP_K
    )
    if retry_eligible:
        widened_top_k = min(top_k * max(1, grounding_retry_top_k_multiplier), MAX_TOP_K)
        if widened_top_k > top_k:
            logger.info(
                "[ROUTING] Low grounding (%.2f < %.2f) → retrying KB search with "
                "widened top_k=%d (was %d)",
                grounding_score,
                grounding_threshold,
                widened_top_k,
                top_k,
            )
            _emit(ANSWER_GROUNDING_RETRY, result_metrics, metric_emitter)
            retry_sources = _kb_search(
                search_question,
                query_vector,
                vector_store,
                cache,
                kb_index,
                widened_top_k,
                skip_cache,
                result_metrics,
                metric_emitter,
            )
            if retry_sources:
                retry_answer = _generate_from_sources(
                    llm,
                    question,
                    retry_sources,
                    temperature,
                    max_tokens,
                    history,
                    chunk_callback,
                )
                retry_grounding = compute_grounding_score(retry_answer, retry_sources)
                # Keep the retry only if it grounds at least as well.
                if retry_grounding >= grounding_score:
                    answer = retry_answer
                    kb_sources = retry_sources
                    grounding_score = retry_grounding
                    relevance = average_relevance(retry_sources)

    kb_result = RoutingResult(
        answer=answer,
        sources=kb_sources,
        tier_used="kb",
        cache_hit=False,
        confidence_score=relevance,
        metrics=result_metrics.metrics,
    )

    # Post-generation quality check (anti-hallucination): verify the answer is
    # actually supported by the retrieved KB context, and flag weak grounding or
    # low confidence with a single (mutually exclusive) caveat + metric rather
    # than hard-blocking. (Runs on the better of the original/retry attempts.)
    _apply_grounding_check(
        kb_result,
        answer,
        kb_sources,
        grounding_threshold,
        metric_emitter,
        confidence_threshold=confidence_threshold,
        question=search_question,
    )

    # Cache the answer as generated (without the advisory caveat) so cache hits
    # stay clean; the caveat is a presentation-time signal, not part of the KB
    # answer. Only populate when grounding passed to avoid caching weak answers.
    if not is_follow_up and kb_result.grounding_score >= grounding_threshold:
        _populate_caches(
            question,
            query_vector,
            kb_sources,
            answer,
            cache,
            semantic_cache,
            top_k,
            result_metrics,
            metric_emitter,
        )

    return kb_result


# ---------------------------------------------------------------------------
# Internal helpers (each operates only through the shared protocols)
# ---------------------------------------------------------------------------


def _search_text(
    question: str,
    history: list[dict] | None,
    join_turns: int,
) -> str:
    """Return the text used for scope, embedding, and search.

    Without history the question is used as-is. With history, the last
    ``join_turns`` user questions are joined to it (see :func:`retrieval_text`).
    """
    if not history:
        return question
    return retrieval_text(question, history, turns=join_turns)


def _get_query_embedding(
    question: str,
    llm: Any,
    cache: Any,
    bypass_cache: bool,
) -> tuple[list[float], bool]:
    """Return ``(embedding, redis_available)`` using the L2 cache when possible.

    Checks the Layer 2 embedding cache first (Req 3.4) unless ``bypass_cache``
    (temporal query). On a miss, embeds via the LLM and stores to L2. If the
    cache backend errors / is unavailable, ``redis_available`` is ``False`` so
    the caller can emit ``cache/redis_unavailable`` (Req 3.6).
    """
    redis_available = _cache_available(cache)
    cache_key = _embedding_cache_key(cache, question)

    if not bypass_cache and redis_available and cache_key is not None:
        try:
            cached = cache.get_embedding(cache_key)
        except Exception:  # noqa: BLE001
            logger.warning("[ROUTING] L2 get_embedding failed")
            cached = None
            redis_available = False
        if cached:
            logger.debug("[ROUTING] L2 embedding cache hit")
            return [float(x) for x in cached], _cache_available(cache)

    vector = [float(x) for x in llm.embed_text(question)]

    if not bypass_cache and redis_available and cache_key is not None:
        try:
            cache.set_embedding(cache_key, vector)
        except Exception:  # noqa: BLE001
            logger.warning("[ROUTING] L2 set_embedding failed")
            redis_available = False

    return vector, _cache_available(cache) and redis_available


def _check_semantic_cache(
    question: str,
    query_vector: list[float],
    semantic_cache: Any,
    threshold: float,
    result: RoutingResult,
    metric_emitter: Callable[[str], None] | None,
) -> tuple[dict | None, bool] | None:
    """Query the Layer 4 semantic cache, degrading gracefully (Req 3.7).

    Returns:
        - ``(entry, True)`` where ``entry`` is the best cache entry (or ``None``
          on a clean miss) when the cache was reachable, or
        - ``None`` when the semantic cache is unavailable/unreachable, after
          emitting ``cache/opensearch_unavailable``.
    """
    if semantic_cache is None:
        return (None, True)

    try:
        entry = _call_search_semantic_cache(semantic_cache, question, query_vector, threshold)
    except Exception:  # noqa: BLE001 - Req 3.7 graceful degradation
        logger.warning("[ROUTING] Layer 4 semantic cache unavailable")
        _emit(CACHE_OPENSEARCH_UNAVAILABLE, result, metric_emitter)
        return None

    return (entry, True)


def _call_search_semantic_cache(
    semantic_cache: Any,
    question: str,
    query_vector: list[float],
    threshold: float,
) -> dict | None:
    """Call ``search_semantic_cache`` tolerating both protocol signatures.

    The ``SemanticCache`` protocol (and ``SemanticCacheAdapter``) expose
    ``search_semantic_cache(question, query_vector, threshold)`` while the
    serverless ``OpenSearchClient`` exposes
    ``search_semantic_cache(query_vector, threshold)`` (no ``question``). This
    helper adapts to whichever signature the injected client provides so the
    shared routing works unchanged in both modes.
    """
    result: dict | None
    try:
        result = semantic_cache.search_semantic_cache(
            question=question, query_vector=query_vector, threshold=threshold
        )
    except TypeError:
        # Serverless OpenSearchClient signature: (query_vector, threshold).
        result = semantic_cache.search_semantic_cache(query_vector, threshold)
    return result


def _kb_search(
    question: str,
    query_vector: list[float],
    vector_store: Any,
    cache: Any,
    kb_index: str,
    top_k: int,
    bypass_cache: bool,
    result: RoutingResult,
    metric_emitter: Callable[[str], None] | None,
) -> list[dict]:
    """Run the KB vector search with L3 result caching (Req 2.1, 3.5, 4.2).

    For non-temporal queries the Layer 3 search-result cache is consulted first
    and populated on a miss. The vector search itself returns sources ranked by
    cosine similarity (``distance`` key). On any vector-store failure an empty
    list is returned so the caller falls back to web search.
    """
    search_key = _search_cache_key(cache, question, top_k)

    if not bypass_cache and _cache_available(cache) and search_key is not None:
        try:
            cached = cache.get_search_results(search_key)
        except Exception:  # noqa: BLE001
            logger.warning("[ROUTING] L3 get_search_results failed")
            cached = None
            if cache is not None:
                _emit(CACHE_REDIS_UNAVAILABLE, result, metric_emitter)
        if cached:
            logger.debug("[ROUTING] L3 search-result cache hit")
            return list(cached)

    try:
        sources = vector_store.knn_search(
            kb_index,
            query_vector,
            top_k,
            query_text=question,
        )
    except Exception:  # noqa: BLE001 - degrade to web fallback
        logger.warning("[ROUTING] KB vector search failed")
        return []

    sources = list(sources or [])

    if not bypass_cache and _cache_available(cache) and search_key is not None and sources:
        try:
            cache.set_search_results(search_key, sources)
        except Exception:  # noqa: BLE001
            logger.warning("[ROUTING] L3 set_search_results failed")

    return sources


def _populate_caches(
    question: str,
    query_vector: list[float],
    kb_sources: list[dict],
    answer: str,
    cache: Any,
    semantic_cache: Any,
    top_k: int,
    result: RoutingResult,
    metric_emitter: Callable[[str], None] | None,
) -> None:
    """Store the fresh answer in the Layer 4 semantic cache (best-effort)."""
    if not answer or semantic_cache is None:
        return
    try:
        semantic_cache.store_semantic_cache(
            question=question,
            query_vector=query_vector,
            answer=answer,
            sources=kb_sources,
        )
    except Exception:  # noqa: BLE001 - never fail the request on cache write
        logger.warning("[ROUTING] Layer 4 store_semantic_cache failed")


# Multi-turn history: how many prior turns to include in the generation prompt.
_HISTORY_PROMPT_TURNS = 6


def _format_history(history: list[dict] | None) -> str:
    """Format recent conversation turns into a prompt preamble.

    Accepts turns in either DynamoDB shape (``{"question","answer"}``) or the
    api_server/chat shape (``{"role","content"}``). Returns an empty string when
    there is no usable history, otherwise a compact ``User:``/``Assistant:``
    transcript of the most recent :data:`_HISTORY_PROMPT_TURNS` turns. Only the
    *generation* prompt uses this; embeddings and cache keys stay keyed on the
    raw question so cache hits are unaffected.
    """
    if not history:
        return ""

    lines: list[str] = []
    for turn in history[-_HISTORY_PROMPT_TURNS:]:
        if not isinstance(turn, dict):
            continue
        q = turn.get("question")
        a = turn.get("answer")
        if q is not None or a is not None:
            if q:
                lines.append(f"User: {str(q).strip()}")
            if a:
                lines.append(f"Assistant: {str(a).strip()}")
            continue
        # Fallback: {role, content} shape.
        role = turn.get("role")
        content = turn.get("content")
        if isinstance(content, list):  # Strands content blocks: [{"text": ...}]
            content = " ".join(b.get("text", "") for b in content if isinstance(b, dict)).strip()
        if role and content:
            speaker = "User" if role == "user" else "Assistant"
            lines.append(f"{speaker}: {str(content).strip()}")

    if not lines:
        return ""
    return "Previous conversation (most recent last):\n" + "\n".join(lines)


def _apply_history(question: str, history: list[dict] | None) -> str:
    """Prepend formatted history to the question for the generation prompt."""
    preamble = _format_history(history)
    if not preamble:
        return question
    return (
        f"{preamble}\n\n"
        "Using the previous conversation above for context (resolve pronouns and "
        "references to it), answer the current question.\n\n"
        f"Current question: {question}"
    )


def _generate_from_sources(
    llm: Any,
    question: str,
    sources: list[dict],
    temperature: float,
    max_tokens: int | None,
    history: list[dict] | None = None,
    chunk_callback: Callable[[str], None] | None = None,
) -> str:
    """Generate an answer from retrieved ``sources`` via the LLM (Req 5.6).

    Uses the LLM client's own prompt formatting when available
    (``BedrockClient.format_rag_prompt``), otherwise falls back to the shared
    prompt template, so the retrieved context is always included in the prompt.
    When ``history`` is supplied, a compact transcript of recent turns is
    prepended to the question so the model has conversational context.
    """
    prompt = _format_prompt(llm, question, sources, history)
    generate_from_sources = getattr(llm, "generate_from_sources", None)
    if callable(generate_from_sources):
        return str(
            generate_from_sources(
                prompt=prompt,
                question=question,
                sources=sources,
                temperature=temperature,
                max_tokens=max_tokens,
            )
        )

    generate_stream = getattr(llm, "generate_stream", None)
    if chunk_callback is not None and callable(generate_stream):
        try:
            chunks = generate_stream(prompt=prompt, temperature=temperature, max_tokens=max_tokens)
        except TypeError:
            # Protocol-minimal streaming clients may accept only the prompt.
            chunks = generate_stream(prompt)
        answer_chunks: list[str] = []
        for chunk in chunks:
            text = str(chunk)
            if text:
                answer_chunks.append(text)
                chunk_callback(text)
        return "".join(answer_chunks)

    try:
        return str(llm.generate(prompt=prompt, temperature=temperature, max_tokens=max_tokens))
    except TypeError:
        # Protocol-minimal LLMs may not accept max_tokens=None kwargs.
        return str(llm.generate(prompt))


def _format_prompt(
    llm: Any, question: str, sources: list[dict], history: list[dict] | None = None
) -> str:
    """Build the RAG prompt, preferring the LLM client's own formatter.

    When ``history`` is present, the question passed to the formatter is
    augmented with a recent-conversation preamble so multi-turn references
    resolve. The retrieved ``sources`` context is unchanged.
    """
    effective_question = _apply_history(question, history)

    formatter = getattr(llm, "format_rag_prompt", None)
    if callable(formatter):
        return str(formatter(effective_question, sources))

    # Fallback: shared prompt template (same structure as Local Mode).
    from src.agents import prompts

    context_parts = []
    for i, source in enumerate(sources, 1):
        text = source.get("text") or source.get("snippet") or ""
        metadata = source.get("metadata") or {}
        title = metadata.get("title") or source.get("title") or ""
        context_parts.append(f"[{i}] {title}\n{text}" if title else f"[{i}] {text}")
    context = "\n\n".join(context_parts)

    system_instructions = prompts.RAGPrompts.SYSTEM_INSTRUCTIONS.format(
        formatting_rules=prompts.FORMATTING_RULES
    )
    return prompts.format_rag_prompt(
        system_instructions=system_instructions,
        question=effective_question,
        context=context,
    )


def _embedding_cache_key(cache: Any, question: str) -> str | None:
    """Build the L2 cache key, using the backend's hasher when available."""
    if cache is None:
        return None
    key_fn = getattr(cache, "embedding_key", None)
    if callable(key_fn):
        return str(key_fn(question))
    return f"emb:{question.strip().lower()}"


def _search_cache_key(cache: Any, question: str, top_k: int) -> str | None:
    """Build the L3 cache key, using the backend's hasher when available."""
    if cache is None:
        return None
    key_fn = getattr(cache, "search_results_key", None)
    if callable(key_fn):
        return str(key_fn(question, top_k))
    return f"srch:{question.strip().lower()}:{top_k}"
