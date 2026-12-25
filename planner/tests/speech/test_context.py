import os
import time

from grounder_planner.speech.context import ContextProvider, dedupe, folder_names, parse_lsappinfo, parse_tasklist

LSAPPINFO = '''
 1) "loginwindow" ASN:0x0-0x3003:
    bundleID="com.apple.loginwindow"
    pid = 405 type="UIElement" flavor=3 Version="3085.6.3" fileType="APPL" creator="lgnw" Arch=ARM64
 4) "Google Chrome" ASN:0x0-0xe00e: (in front)
    bundleID="com.google.Chrome"
    pid = 642 type="Foreground" flavor=3 Version="8127.89" fileType="APPL" creator="rimZ" Arch=ARM64
 5) "universalaccessd" ASN:0x0-0x8008:
    pid = 616 !signalled type="BackgroundOnly" flavor=3 Version=[ NULL ]  fileType="????" creator="????" Arch=ARM64
 6) "Finder" ASN:0x0-0x1001:
    pid = 700 type="Foreground" flavor=3
 7) "‎WhatsApp" ASN:0x0-0x1002:
    pid = 701 type="Foreground" flavor=3
'''


def test_parse_lsappinfo_keeps_foreground_apps():
    assert parse_lsappinfo(LSAPPINFO) == ["Google Chrome", "Finder", "‎WhatsApp"]


def test_parse_tasklist():
    out = '"explorer.exe","1234","Console","1","50,000 K"\n"Notepad.exe","99","Console","1","9,000 K"\n'
    assert parse_tasklist(out) == ["explorer", "Notepad"]


def test_dedupe_strips_invisible_marks_and_case_duplicates():
    assert dedupe(["‎WhatsApp", "whatsapp", "  Text   Edit ", ""]) == ["WhatsApp", "Text Edit"]


def test_folder_names_skip_dotfiles_newest_first(tmp_path):
    for i, name in enumerate(["old.txt", "new.pdf", ".DS_Store"]):
        p = tmp_path / name
        p.write_text("x")
        t = time.time() - 100 + i * 10
        os.utime(p, (t, t))
    (tmp_path / "sub").mkdir()
    names = folder_names(tmp_path)
    assert ".DS_Store" not in names and set(names) == {"old.txt", "new.pdf", "sub"}
    assert names.index("new.pdf") < names.index("old.txt")
    assert folder_names(tmp_path / "missing") == []


def test_provider_collects_apps_folders_and_extra(tmp_path):
    (tmp_path / "invoice 4471.pdf").write_text("x")
    calls = []

    def runner(argv):
        calls.append(argv)
        return LSAPPINFO

    p = ContextProvider(folders=[tmp_path], extra=["Finder", "Safari"], runner=runner)
    got = p.collect()
    import sys

    if sys.platform == "darwin":
        assert got[:3] == ["Google Chrome", "Finder", "WhatsApp"] and calls == [["lsappinfo", "list"]]
    assert "invoice 4471.pdf" in got and got.count("Finder") == 1 and "Safari" in got


def test_fixed_provider_and_limit():
    p = ContextProvider.fixed(["a", "b", "A", "c"])
    assert p.collect() == ["a", "b", "c"]
    p.max_strings = 2
    assert p.collect() == ["a", "b"]
