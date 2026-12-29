from backend.services.prompt_sections import (
    PROMPT_DYNAMIC_BOUNDARY,
    estimate_prompt_part_chars,
    join_static_and_dynamic,
    split_prompt_static_dynamic,
)


def test_join_and_split_prompt_boundary():
    combined = join_static_and_dynamic("static block", "dynamic block")
    assert PROMPT_DYNAMIC_BOUNDARY in combined
    static, dynamic = split_prompt_static_dynamic(combined)
    assert static == "static block"
    assert dynamic == "dynamic block"
    parts = estimate_prompt_part_chars(combined)
    assert parts["promptCharsStatic"] == len("static block")
    assert parts["promptCharsDynamic"] == len("dynamic block")