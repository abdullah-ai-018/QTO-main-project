import pytest

from app.services.ai import assistant_guard as guard

EVIDENCE = {
    "E1": {"id": "E1", "text": "2A  2 HOUR RATED PARTITION w/ TWO LAYERS OF 5/8\" TYPE 'X' GWB on 3-5/8\" METAL STUDS"},
    "E2": {"id": "E2", "text": "Sheet A-401 shows wall detail 3A. 12 occurrences."},
}


def test_fixed_replies_are_the_exact_texts_the_product_promises():
    assert guard.GREETING == ("Hello! I'm QTO Assistant. What would you like to know about your project? "
                              "I have all the context of your project, so please ask me a question.")
    assert guard.NO_ANSWER == "I'm sorry, I don't have an answer to that."
    assert guard.OTHER_TRADE == "I'm currently a drywall assistant, so I can only help with drywall questions."
    assert guard.UNAVAILABLE.startswith("The assistant is temporarily unavailable")
    assert guard.NOT_READY.startswith("Your project documents are still being read")


@pytest.mark.parametrize("message", ["hi", "Hello!", "salam", "Assalam o alaikum", "good morning", "hey there"])
def test_pure_greetings_are_recognised(message):
    assert guard.is_greeting(message)


@pytest.mark.parametrize("message", ["hello what is wall 2A", "2A material?", "tell me a joke", "", "hi " * 6])
def test_real_questions_are_not_greetings(message):
    assert not guard.is_greeting(message)


def test_tags_are_kept_only_when_the_project_has_them_whatever_separators_were_typed():
    known = ["2A", "WT-10", "LTB. 1", "GL1"]
    assert guard.filter_tags(["2a", "wt 10", "ltb1", "ZZ9", 7, "2A"], known) == ["2A", "WT-10", "LTB. 1"]
    assert guard.filter_tags("2A", known) == []


def test_a_citation_must_quote_its_evidence_after_case_and_whitespace_normalisation():
    ok = guard.verify_citations([
        {"evidence_id": "E1", "quote": "two layers of 5/8\" type 'x'   gwb"},
        {"evidence_id": "E1", "quote": "two layers of 5/8\" type 'x' gwb"},
        {"evidence_id": "E2", "quote": "wall detail 3A"},
    ], EVIDENCE)
    assert [item["evidence_id"] for item in ok] == ["E1", "E2"]


@pytest.mark.parametrize("citation", [
    {"evidence_id": "E9", "quote": "wall detail 3A"},   # unknown evidence
    {"evidence_id": "E1", "quote": "sheet A-401"},      # a quote from another block
    {"evidence_id": "E2", "quote": "3A"},               # too short to prove anything
    {"evidence_id": "E1", "quote": 12345},              # not text
    "E1",                                               # not an object
])
def test_invalid_citations_are_dropped(citation):
    assert guard.verify_citations([citation], EVIDENCE) == []


def test_numbers_in_the_answer_must_be_printed_in_the_evidence():
    texts = [item["text"] for item in EVIDENCE.values()]
    assert guard.unsupported_tokens("Wall 2A is a 2 hour rated partition on 3-5/8\" studs (sheet A-401).", texts) == []
    assert guard.unsupported_tokens("It uses 5/8\" board and 7 layers.", texts) == ["7"]
    assert guard.unsupported_tokens("Tag 3A appears 15 times on A-401.", texts) == ["15"]


def test_list_markers_and_spelled_numbers_are_ignored_and_the_users_own_tokens_may_be_echoed():
    texts = ["Partition 2A uses gypsum board."]
    answer = "1. Partition 2A uses gypsum board.\n2. Two layers are not stated.\n- Nothing about 9Z."
    assert guard.unsupported_tokens(answer, texts) == ["9z"]
    assert guard.unsupported_tokens("You asked about 9Z.", texts, allowed_text="what is 9Z?") == []


def test_answers_are_trimmed_and_collapsed():
    assert guard.clean_answer("  one\n\n\n\ntwo  ") == "one\n\ntwo"
    assert len(guard.clean_answer("x" * 5000)) == guard.MAX_ANSWER_CHARS
