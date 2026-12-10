from southbridged.platform_io.keys import diff_typed


def test_fresh_field_types_everything():
    back, units = diff_typed("", "hello")
    assert back == 0
    assert len(units) == 5


def test_no_change_is_a_noop():
    back, units = diff_typed("hello", "hello")
    assert (back, units) == (0, [])


def test_append_only_types_the_suffix():
    back, units = diff_typed("hello ", "hello world")
    assert back == 0
    assert "".join(chr(u) for u in units) == "world"


def test_clear_sends_one_backspace_per_unit():
    back, units = diff_typed("hello", "")
    assert back == 5
    assert units == []


def test_mid_string_edit_deletes_then_types():
    back, units = diff_typed("hello world", "hello brave world")
    assert back == 0
    assert "".join(chr(u) for u in units) == "brave "


def test_persian_text_types_one_unit_per_letter():
    back, units = diff_typed("", "سلام")
    assert back == 0
    assert units == [ord(c) for c in "سلام"]

    back, units = diff_typed("سلام", "س")
    assert back == 3
    assert units == []


def test_emoji_surrogate_pairs_count_in_utf16_units():
    emoji = "😀"  # one code point, two UTF-16 units
    back, units = diff_typed("", emoji)
    assert back == 0
    assert len(units) == 2

    back, units = diff_typed(emoji, "")
    assert back == 2
    assert units == []


def test_mixed_language_edit():
    back, units = diff_typed("hello سلام", "hello ع")
    assert back == 4  # سلام stops matching at س, so the whole word is retyped
    assert "".join(chr(u) for u in units) == "ع"
