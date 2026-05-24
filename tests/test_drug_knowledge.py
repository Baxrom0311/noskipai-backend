"""Tests for drug_knowledge_service pure functions (no network calls)."""
import pytest

from services.drug_knowledge_service import (
    _bounded_edit_distance,
    _clean_name,
    _latinize_cyrillic,
    _match_key,
    _review_dosage,
)


class TestCleanName:
    def test_lowercases_and_strips_special(self):
        assert _clean_name("Isoniazid (300mg)") == "isoniazid 300mg"

    def test_preserves_cyrillic(self):
        assert _clean_name("Изониазид") == "изониазид"

    def test_collapses_whitespace(self):
        assert _clean_name("  Rifampicin   600mg  ") == "rifampicin 600mg"


class TestLatinizeCyrillic:
    def test_basic_transliteration(self):
        assert _latinize_cyrillic("изониазид") == "izoniazid"

    def test_complex_chars(self):
        assert _latinize_cyrillic("рифампицин") == "rifampitsin"

    def test_mixed_latin_cyrillic(self):
        result = _latinize_cyrillic("warfarin")
        assert result == "warfarin"


class TestMatchKey:
    def test_cyrillic_to_normalized_latin(self):
        key = _match_key("Изониазид")
        assert "izoniazid" == key

    def test_strips_apostrophes(self):
        key = _match_key("ko'rsatma")
        assert "'" not in key


class TestBoundedEditDistance:
    def test_identical_strings(self):
        assert _bounded_edit_distance("abc", "abc", max_distance=3) == 0

    def test_one_char_diff(self):
        assert _bounded_edit_distance("abc", "abd", max_distance=3) == 1

    def test_exceeds_max(self):
        assert _bounded_edit_distance("abc", "xyz", max_distance=1) is None

    def test_length_diff_exceeds_max(self):
        assert _bounded_edit_distance("a", "abcde", max_distance=2) is None

    def test_empty_strings(self):
        assert _bounded_edit_distance("", "", max_distance=0) == 0

    def test_insertion(self):
        assert _bounded_edit_distance("abc", "abcd", max_distance=2) == 1


class TestReviewDosage:
    def test_empty_dosage(self):
        result = _review_dosage("")
        assert result["needs_review"] is True
        assert result["amounts"] == []

    def test_simple_mg(self):
        result = _review_dosage("500mg")
        assert result["needs_review"] is False
        assert result["amounts"] == ["500"]
        assert result["units"] == ["mg"]

    def test_ml_unit(self):
        result = _review_dosage("5ml")
        assert result["needs_review"] is False
        assert "ml" in result["units"]

    def test_no_unit_flags_review(self):
        result = _review_dosage("500")
        assert result["needs_review"] is True

    def test_multiple_numbers_flags_review(self):
        result = _review_dosage("2 tabletka 250mg")
        assert result["needs_review"] is True
        assert result["estimated_single_dose_amount_mg"] is not None
