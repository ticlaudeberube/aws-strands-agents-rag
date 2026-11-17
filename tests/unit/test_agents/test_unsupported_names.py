"""Roadmap 36: names the model supplies that neither the question nor the sources contain."""

from __future__ import annotations

from src.agents import rag_routing

SOURCES = [{"text": "Milvus is an open-source vector database. It supports HNSW and IVF indexes."}]


def test_name_from_model_memory_is_unsupported() -> None:
    answer = "The US president is Joe Biden, according to the documentation."
    names = rag_routing.unsupported_names(answer, "Who is the US president", SOURCES)
    assert names == ["Joe", "Biden"]


def test_name_in_question_is_not_flagged() -> None:
    answer = "Pinecone is a managed vector database."
    assert rag_routing.unsupported_names(answer, "Tell me about Pinecone", SOURCES) == []


def test_name_in_sources_is_not_flagged_even_when_short() -> None:
    answer = "Milvus supports IVF indexes."
    assert rag_routing.unsupported_names(answer, "What indexes does Milvus support?", SOURCES) == []


def test_unsupported_name_turns_a_high_overlap_answer_into_a_caveat() -> None:
    answer = "Milvus is an open-source vector database. Joe Biden leads it."
    _, _, score, metric = rag_routing.evaluate_answer_quality(
        answer, SOURCES, 0.9, question="What is Milvus?"
    )
    assert score < rag_routing.DEFAULT_GROUNDING_THRESHOLD
    assert metric == rag_routing.ANSWER_LOW_GROUNDING


def test_check_is_off_without_a_question() -> None:
    answer = "Milvus is an open-source vector database. Joe Biden leads it."
    _, _, _, metric = rag_routing.evaluate_answer_quality(answer, SOURCES, 0.9)
    assert metric is None
