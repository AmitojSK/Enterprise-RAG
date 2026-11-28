"""Unit tests for query rewriting (multi-query expansion + RRF fusion).

Mirrors ``test_reranking.py``: ``RAGService`` is built with ``__new__`` to bypass
``__init__`` (which would construct OpenAI/Qdrant clients), and the only external
seams -- the chat model (``.llm``), embeddings (``.embeddings``) and the vector
store (``.store``) -- are replaced with fakes, so nothing leaves the process.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from enterprise_rag.config import Settings
from enterprise_rag.services.rag import RAGService
from enterprise_rag.services.vector_store import RetrievedChunk


def _chunk(doc: str, page: int, text: str, score: float = 0.5) -> RetrievedChunk:
    return RetrievedChunk(document_id=doc, filename="f.pdf", page_number=page, text=text, score=score)


def _service(**overrides) -> RAGService:
    # `_env_file=None` ignores the developer's real .env so these tests are
    # deterministic regardless of local config (e.g. QUERY_REWRITE set there).
    service = RAGService.__new__(RAGService)
    service.settings = Settings(_env_file=None, **overrides)
    return service


def _llm_returning(content: str) -> MagicMock:
    """A fake OpenAI client whose chat completion returns ``content``."""

    llm = MagicMock()
    llm.chat.completions.create.return_value = SimpleNamespace(
        usage=None,
        choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
    )
    return llm


class TestExpandQueries:
    def test_off_returns_only_the_question_and_calls_no_model(self):
        service = _service(query_rewrite="off")
        service.llm = MagicMock()
        assert service._expand_queries("what is the refund policy") == ["what is the refund policy"]
        service.llm.chat.completions.create.assert_not_called()

    def test_multi_prepends_original_to_rewrites(self):
        service = _service(query_rewrite="multi", query_rewrite_n=3)
        service.llm = _llm_returning('["refund rules", "money-back terms"]')
        with patch("enterprise_rag.services.rag.metrics.observe_query_rewrite") as observe:
            out = service._expand_queries("refund policy")
        assert out == ["refund policy", "refund rules", "money-back terms"]
        observe.assert_called_once_with("ok")

    def test_multi_with_no_usable_rewrites_falls_back_to_raw(self):
        service = _service(query_rewrite="multi")
        service.llm = _llm_returning("not json at all")
        with patch("enterprise_rag.services.rag.metrics.observe_query_rewrite") as observe:
            out = service._expand_queries("refund policy")
        assert out == ["refund policy"]
        observe.assert_called_once_with("fallback")


class TestRewriteQueries:
    def test_parses_array_dedupes_and_drops_echo_of_original(self):
        service = _service(query_rewrite="multi", query_rewrite_n=5)
        # Includes a case-different echo of the original and a duplicate rewrite.
        service.llm = _llm_returning('["Refund Policy", "refund rules", "refund rules", "chargeback terms"]')
        assert service._rewrite_queries("refund policy") == ["refund rules", "chargeback terms"]

    def test_caps_to_query_rewrite_n(self):
        service = _service(query_rewrite="multi", query_rewrite_n=2)
        service.llm = _llm_returning('["a", "b", "c", "d"]')
        assert service._rewrite_queries("q") == ["a", "b"]

    def test_bad_json_returns_empty(self):
        service = _service(query_rewrite="multi")
        service.llm = _llm_returning("sorry, I cannot do that")
        assert service._rewrite_queries("q") == []

    def test_object_wrapping_the_list_is_unwrapped(self):
        service = _service(query_rewrite="multi", query_rewrite_n=3)
        service.llm = _llm_returning('{"queries": ["alpha", "beta"]}')
        assert service._rewrite_queries("q") == ["alpha", "beta"]

    def test_non_string_items_are_ignored(self):
        service = _service(query_rewrite="multi", query_rewrite_n=5)
        service.llm = _llm_returning('["good query", 42, null, "  ", "another"]')
        assert service._rewrite_queries("q") == ["good query", "another"]


class TestFuse:
    def test_single_list_is_returned_unchanged(self):
        service = _service()
        results = [_chunk("d1", 1, "a"), _chunk("d2", 2, "b")]
        assert service._fuse([results]) is results

    def test_chunk_in_multiple_lists_outranks_a_single_list_top_hit(self):
        service = _service(top_k=20)
        shared = _chunk("d1", 1, "shared")
        # `shared` is rank 1 (index 1) in both lists; `solo` is rank 0 in one list.
        list_a = [_chunk("d9", 9, "solo"), shared]
        list_b = [_chunk("d8", 8, "other"), _chunk("d1", 1, "shared")]
        fused = service._fuse([list_a, list_b])
        # shared: 1/61 + 1/61 = 0.0328 ; solo: 1/60 = 0.0167 -> shared wins.
        assert fused[0].text == "shared"

    def test_fused_pool_is_capped_at_top_k(self):
        service = _service(top_k=2)
        list_a = [_chunk(f"d{i}", i, f"t{i}") for i in range(5)]
        list_b = [_chunk(f"e{i}", i, f"u{i}") for i in range(5)]
        assert len(service._fuse([list_a, list_b])) == 2

    def test_same_text_different_document_are_distinct(self):
        service = _service(top_k=20)
        a = [_chunk("d1", 1, "same text")]
        b = [_chunk("d2", 1, "same text")]
        fused = service._fuse([a, b])
        assert {c.document_id for c in fused} == {"d1", "d2"}


class TestCandidatePool:
    def test_off_path_does_one_embed_and_one_search(self):
        service = _service(query_rewrite="off", top_k=20)
        service.embeddings = MagicMock()
        service.embeddings.embed.return_value = [[0.1, 0.2]]
        service.store = MagicMock()
        results = [_chunk("d1", 1, "a")]
        service.store.search.return_value = results
        out = service._candidate_pool("the question", None)
        service.embeddings.embed.assert_called_once_with(["the question"])
        service.store.search.assert_called_once()
        assert out == results

    def test_multi_path_embeds_all_queries_in_one_batch_and_searches_each(self):
        service = _service(query_rewrite="multi", query_rewrite_n=2, top_k=20)
        service.llm = _llm_returning('["rewrite one", "rewrite two"]')
        service.embeddings = MagicMock()
        service.embeddings.embed.return_value = [[0.1], [0.2], [0.3]]  # 3 queries
        service.store = MagicMock()
        service.store.search.side_effect = [
            [_chunk("d1", 1, "from original")],
            [_chunk("d1", 1, "from original")],  # same chunk -> fused/deduped
            [_chunk("d2", 2, "from rewrite two")],
        ]
        out = service._candidate_pool("original question", ["doc-filter"])
        # One batched embedding call covering the original + both rewrites.
        service.embeddings.embed.assert_called_once_with(
            ["original question", "rewrite one", "rewrite two"]
        )
        assert service.store.search.call_count == 3
        # Deduped across lists: two distinct chunks, the repeated one fused.
        assert {(c.document_id, c.text) for c in out} == {
            ("d1", "from original"),
            ("d2", "from rewrite two"),
        }
        # The document filter is forwarded to every search.
        for call in service.store.search.call_args_list:
            assert call.args[2] == ["doc-filter"]
