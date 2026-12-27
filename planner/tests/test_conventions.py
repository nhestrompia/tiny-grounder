from grounder_planner import conventions
from grounder_planner.session import Limits, system_prompt


def test_prompt_v2_carries_platform_conventions():
    mac = system_prompt("desktop", "Use only the exposed tools. Finish with done.", "macos", conventions=True)
    assert conventions.MACOS in mac and "readback.value is authoritative" in mac
    win = system_prompt("desktop", "", "windows", conventions=True)
    assert conventions.WINDOWS in win and conventions.MACOS not in win
    assert conventions.WEB in system_prompt("web", "", conventions=True)


def test_prompt_v1_is_unchanged_and_no_duplicate_when_server_sends_them():
    assert "tiny-grounder conventions" not in system_prompt("desktop", "x", "macos")
    full = system_prompt("desktop", conventions.MACOS, "macos", conventions=True)
    assert full.count(conventions.MACOS) == 1 and "tiny-grounder conventions" not in full
    assert Limits().conventions is True
