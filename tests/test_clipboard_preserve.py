# offline test: paste preserves prior clipboard text (win32-only functions are mocked)
import sys
from unittest import mock

# the uia module imports win32-only pieces lazily; test the logic with mocks
def test_paste_preserves_clipboard_text():
    writes = []
    reads = iter(["user-original-text"])

    import grounder_tool.server.uia as uia

    with mock.patch.object(uia, "_clipboard_text_exact", side_effect=lambda: next(reads, "user-original-text")), \
         mock.patch.object(uia, "_write_clipboard_text", side_effect=lambda t: writes.append(t) or True), \
         mock.patch.object(uia, "_send_key_sequence") as keys, \
         mock.patch("time.sleep"):
        ok = uia._paste_text_preserving_clipboard(object(), "injected")
    assert ok
    assert writes[0] == "injected", writes
    assert writes[-1] == "user-original-text", writes
    keys.assert_called()


def test_paste_returns_false_when_write_fails():
    import grounder_tool.server.uia as uia

    with mock.patch.object(uia, "_clipboard_text_exact", return_value="x"), \
         mock.patch.object(uia, "_write_clipboard_text", return_value=False), \
         mock.patch.object(uia, "_send_key_sequence") as keys:
        ok = uia._paste_text_preserving_clipboard(object(), "injected")
    assert not ok
    keys.assert_not_called()
