"""Tests for the word-based memory ranking."""
import pytest

from agents.services.memory_retrieval import _token_cosine


def test_unrelated_texts_never_match():
    # Words used to share hashed slots, so unrelated texts could score above zero.
    left = [f'left{i}' for i in range(300)]
    right = [f'right{i}' for i in range(300)]
    assert _token_cosine(left, right) == 0


def test_similarity_values():
    assert _token_cosine(['seo', 'blog'], ['blog', 'seo']) == pytest.approx(1)
    assert _token_cosine(['seo', 'blog'], ['seo', 'sales']) == pytest.approx(0.5)
    assert _token_cosine([], ['seo']) == 0
