import pytest

from app.services.ai import assistant_guard as guard

EVIDENCE = {
    "E1": {"id": "E1", "text": "2A  2 HOUR RATED PARTITION w/ TWO LAYERS OF 5/8\" TYPE 'X' GWB on 3-5/8\" METAL STUDS"},
    "E2": {"id": "E2", "text": "Sheet A-401 shows wall detail 3A. 12 occurrences."},
}


def test_fixed_replies_are_the_exact_texts_the_product_promises():
    assert guard.GREETING == ("Hello! I'm QTO Assistant. What would you like to know about your project? "
                              "I answer from the saved context of your project drawings, so please ask me a question.")
    assert guard.NO_ANSWER == "I'm sorry, I don't have an answer to that."
    assert guard.OTHER_TRADE == "I'm currently a drywall assistant, so I can only help with drywall questions."
    assert guard.UNAVAILABLE.startswith("The assistant is temporarily unavailable")
    assert guard.NOT_READY.startswith("Your project documents are still being read")


def test_a_true_fact_about_another_wall_is_not_an_answer_to_the_requested_wall():
    evidence = [{"kind": "wall_definition", "tag": "K7", "text": "Wall K7 uses gypsum board."},
                {"kind": "wall_definition", "tag": "K8", "text": "Wall K8 is concrete."}]
    assert guard.unsupported_subject_claims("Wall K8 is concrete.", evidence, "What material is wall K7?")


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


def test_a_number_inside_a_longer_number_does_not_support_the_answer():
    # The reproduced case: the evidence says 12 ft, the answer says 2 ft. "2" is printed inside "12", not as itself.
    evidence = ["Floor 2 wall height: 12 ft (12'-0\")."]
    assert "2 ft" in guard.unsupported_tokens("The wall is 2 ft high.", evidence)
    assert guard.unsupported_tokens("The wall is 12 ft high.", evidence) == []
    assert guard.unsupported_tokens("The wall is 12'-0\" high.", evidence) == []
    # 5/8" board is not supported by a 3-5/8" stud, and 2 is not supported by 2.5.
    assert "5/8" in guard.unsupported_tokens('It uses 5/8" board.', ['3-5/8" METAL STUDS'])
    assert "2" in guard.unsupported_tokens("2 layers", ["2.5 layers"])


def test_a_value_must_carry_the_same_kind_of_unit_as_the_evidence():
    evidence = ["Wall 2A: 45.5 ft long, wall area 455 sq ft, 2 layers of 5/8\" GWB."]
    assert guard.unsupported_tokens("Wall 2A is 45.5 ft long with 455 sq ft of wall.", evidence) == []
    assert "455 ft" in guard.unsupported_tokens("Wall 2A is 455 ft long.", evidence)   # an area used as a length
    assert "2 ft" in guard.unsupported_tokens("Wall 2A is 2 ft long.", evidence)       # a layer count used as a length
    # "2 in the legend" is not 2 inches, and 45.50 ft is 45.5 ft.
    assert guard.unsupported_tokens("There are 2 in the legend; 45.50 ft.", evidence) == []


def test_drywall_facts_in_words_must_be_backed_by_the_evidence():
    evidence = ['Wall type 2A: Two-sided, same board: 2 layers of 5/8" Type X GWB on each face. 2 HOUR RATED PARTITION.']
    assert guard.unsupported_claims("2A has 5/8\" Type X board on each side and is 2 hour rated.", evidence) == []
    assert guard.unsupported_claims("2A is a double sided wall.", evidence) == ["double sided"]
    assert guard.unsupported_claims("2A is one-sided.", evidence) == ["one-sided"]
    assert guard.unsupported_claims("2A uses cement board.", evidence) == ["cement board"]
    assert "concrete" in guard.unsupported_claims("2A is a concrete wall.", evidence)


def test_a_denied_fact_needs_no_evidence():
    evidence = ['Wall type 2A: Two-sided, same board: 2 layers of 5/8" Type X GWB on each face.']
    assert guard.unsupported_claims("No, 2A is not double sided: it has the same board on both sides.", evidence) == []
    assert guard.unsupported_claims("2A is double sided.", evidence) == ["double sided"]



@pytest.mark.parametrize("first,second", [("A3", "A4"), ("2A", "2B"), ("WT-17", "WT-18"), ("1", "2"), ("A", "B")])
def test_wall_values_cannot_be_borrowed_from_another_cited_wall(first, second):
    evidence = [{"kind": "wall_definition", "tag": first, "text": f"Wall type {first}: 5/8 inch gypsum board."},
                {"kind": "wall_definition", "tag": second, "text": f"Wall type {second}: 1/2 inch gypsum board."}]
    question = f"What board does wall {first} use?"
    assert guard.unsupported_subject_claims(f"Wall {first} uses 1/2 inch gypsum board.", evidence, question)
    assert guard.unsupported_subject_claims(f"Wall {first} uses 5/8 inch gypsum board.", evidence, question) == []
    comparison = f"Wall {first} uses 5/8 inch gypsum board, whereas wall {second} uses 1/2 inch gypsum board."
    assert guard.unsupported_subject_claims(comparison, evidence, question) == []


def test_implicit_followup_sentence_keeps_the_same_wall_scope():
    evidence = [{"tag": "P7", "text": "Wall P7 uses gypsum board."},
                {"tag": "M9", "text": "Wall M9 uses concrete."}]
    assert "concrete" in str(guard.unsupported_subject_claims("Wall P7 is described here. It uses concrete.", evidence, known_tags=["P7", "M9"]))


def test_traced_quantities_keep_their_subject_inside_a_shared_evidence_block():
    first, second = "Wall R1: 40 ft traced.", "Wall R2: 70 ft traced."
    evidence = [{"kind": "traced_walls", "text": first + " " + second, "subjects": {"R1": first, "R2": second}}]
    assert guard.unsupported_subject_claims("Wall R1 is 70 ft long.", evidence, known_tags=["R1", "R2"])
    assert guard.unsupported_subject_claims("Wall R1 is 40 ft long.", evidence, known_tags=["R1", "R2"]) == []


def test_adjacent_untyped_legend_rows_cannot_lend_their_values_to_each_other():
    evidence = [{"kind": "page_text", "text": "Wall K1: 6 inch concrete. Wall K2: 4 inch gypsum."}]
    assert guard.unsupported_subject_claims("Wall K1 is 4 inch concrete.", evidence, known_tags=["K1", "K2"])
    assert guard.unsupported_subject_claims("Wall K1 is 6 inch concrete.", evidence, known_tags=["K1", "K2"]) == []
