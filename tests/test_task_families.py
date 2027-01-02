"""tools.task_families and tools.planner_data_freeze: normalization, family building, the frozen split rule,
rights classes and transcript features."""
from __future__ import annotations

import json

from tools.planner_data_freeze import assign_splits, family_rank, rights_of, transcript_features
from tools.task_families import (
    TaskSpec,
    attach_inventory_tasks,
    answer_hash,
    build_families,
    family_index,
    merge_specs,
    norm_scope,
    objective,
    task_stem,
    template_text,
)


def spec(task_id, goal, scope="File Explorer", platform="windows", **kw):
    return TaskSpec(platform, task_id, goal, scope, "test", **kw)


def families_of(specs):
    index = family_index(build_families(specs))
    return lambda task_id, platform="windows": index[(platform, task_id)]


def test_template_text_masks_values():
    a = template_text('Rename comet-draft.txt to comet-final.txt and type "Ada" at 10:30 on May 4, 2021.')
    assert "<file>" in a and "<q>" in a and "<num>" in a and "<month>" in a
    assert "comet" not in a and "ada" not in a


def test_objective_unwraps_webarena_prompt():
    prompt = "## Task Input\n- **Task Objective:** `Get the top-1 best-selling product name(s) in 2022`\n- **Start"
    assert objective(prompt) == "Get the top-1 best-selling product name(s) in 2022"
    assert objective("plain goal") == "plain goal"


def test_task_stem_and_scope_aliases():
    assert task_stem("v5-explorer-largest-file") == task_stem("v2-explorer-largest-file") == "explorer-largest-file"
    assert task_stem("preview-export-copper-v4") == "preview-export-copper"
    assert norm_scope("VLC media player") == norm_scope("VLC") == "vlc"
    assert norm_scope("Calculator + Notepad") == "calculator"
    assert norm_scope("Microsoft Edge") == "edge"
    assert norm_scope("webarena:shopping") == "webarena:shopping"


def test_version_variants_and_value_swaps_join_one_family():
    fam = families_of([
        spec("v3-explorer-largest-file", "In the open File Explorer window, determine which file is the largest by size."),
        spec("v5-explorer-largest-file", "Report the largest file by size in the folder."),
        spec("v2-explorer-move-three", "In the open File Explorer window, create a new folder named outbound and move "
             "the files parcel-red.txt, parcel-green.txt and parcel-gold.txt into it."),
        spec("v4-explorer-move-batch", "In the open File Explorer window, create a new folder named archive and move "
             "the files cedar-one.txt, cedar-two.txt and cedar-six.txt into it."),
        spec("explorer-rename-file", "In the open File Explorer window, rename comet-draft.txt to comet-final.txt."),
    ])
    assert fam("v3-explorer-largest-file") is fam("v5-explorer-largest-file")  # id stem
    assert fam("v2-explorer-move-three") is fam("v4-explorer-move-batch")  # value swap
    assert fam("explorer-rename-file") is not fam("v2-explorer-move-three")  # different intent
    assert fam("explorer-rename-file") is not fam("v3-explorer-largest-file")


def test_scopes_keep_families_apart():
    fam = families_of([
        spec("notepad-rename", "Rename comet-draft.txt to comet-final.txt.", scope="Notepad"),
        spec("explorer-rename", "Rename comet-draft.txt to comet-final.txt.", scope="File Explorer"),
    ])
    assert fam("notepad-rename") is not fam("explorer-rename")


def test_webarena_templates_are_authoritative():
    fam = families_of([
        spec("wa-1", "Get the top-1 best-selling product in 2022", "webarena:shopping_admin", "web", template="wa:s:279"),
        spec("wa-2", "Get the top-3 best-selling brand in Jan 2023", "webarena:shopping_admin", "web", template="wa:s:279"),
        spec("wa-3", "Get the top-1 best-selling product in 2022", "webarena:shopping_admin", "web", template="wa:s:280"),
    ])
    assert fam("wa-1", "web") is fam("wa-2", "web")
    assert fam("wa-1", "web") is not fam("wa-3", "web")  # identical wording, different template
    assert fam("wa-1", "web").family_id == "wa:s:279"


def test_held_out_benchmark_pulls_near_duplicates_into_its_family():
    specs = [
        spec("mw-dark-theme", "Change the system to dark theme.", "System Settings", "mac", held_out="macosworld"),
        spec("systemsettings-dark-mode", "In System Settings > Appearance, switch the system appearance to Dark.",
             "System Settings", "mac"),
        spec("settings-read-version", "Open About and report the exact macOS version string.", "System Settings", "mac"),
        spec("settings-key-repeat", "In Keyboard settings, move the key repeat slider to the fastest setting.",
             "System Settings", "mac"),
    ]
    # IDF needs a corpus where "change", "theme", "system" and "switch" are common, as in the real specs
    verbs = ["change", "switch", "set", "update"]
    specs += [spec(f"filler-{i}", f"{verbs[i % 4]} the {w} theme in the system settings window", f"app{i}", "mac")
              for i, w in enumerate("font volume clock layout cursor mouse sound wallpaper dock menu grid lock".split())]
    fam = families_of(specs)
    assert fam("systemsettings-dark-mode", "mac") is fam("mw-dark-theme", "mac")
    assert fam("systemsettings-dark-mode", "mac").held_out == "macosworld"
    assert not fam("settings-read-version", "mac").held_out


def test_waa_prefix_is_held_out_even_without_a_spec_label():
    merged = merge_specs([spec("waa-fe-hide-file", "Hide the file notes.txt")])
    assert merged[0].held_out == "waa"
    families = attach_inventory_tasks([], [{"platform": "mac", "task_id": "mw-unknown-task"}])
    assert families[0].held_out == "macosworld"


def test_merge_specs_keeps_paraphrases_and_strongest_label():
    merged = merge_specs([
        spec("t1", "Rename the file", answers=("a",)),
        spec("t1", "Change the file name", tool_held_out=True, answers=("b",)),
    ])
    assert len(merged) == 1 and merged[0].tool_held_out
    assert merged[0].goal.split("\n") == ["Rename the file", "Change the file name"]
    assert merged[0].answers == ("a", "b")


def test_answer_hash_ignores_generic_answers():
    assert answer_hash('{"completed": true}') == ""
    assert answer_hash("Manual") == answer_hash("192") == answer_hash("yes") == ""
    assert answer_hash({"answered": "B. Kim"}) == answer_hash("b kim") != ""
    assert answer_hash("FORM-8842") != ""


def make_families(platform, n, prefix="t", held=0):
    specs = [spec(f"{prefix}{i}", f"unique intent number {i} {'x' * i}", f"app{i}", platform) for i in range(n)]
    for i in range(held):
        specs[i].held_out = "waa"
    return build_families(specs)


def test_assign_splits_is_deterministic_stratified_and_meets_confirmation_floor():
    families = make_families("windows", 40, held=10) + make_families("mac", 7, prefix="m")
    has_usable = {f.family_id: i % 2 == 0 for i, f in enumerate(families)}
    first = assign_splits(families, has_usable)
    assert first == assign_splits(list(reversed(families)), has_usable)
    for fam in families:
        if fam.held_out:
            assert first[fam.family_id] == "held_out"
    for platform in ("windows", "mac"):
        mine = [f for f in families if f.platform == platform]
        conf = sum(first[f.family_id] == "confirmation" for f in mine)
        assert conf >= 0.15 * len(mine)
        assert any(first[f.family_id] == "dev" for f in mine)
    usable_fams = [f for f in families if f.platform == "windows" and not f.held_out and has_usable[f.family_id]]
    assert any(first[f.family_id] == "confirmation" for f in usable_fams)  # stratum gets its share
    assert first != assign_splits(families, has_usable, salt="other-salt")
    assert family_rank("a") != family_rank("b")


def test_rights_classes_follow_data_licenses():
    assert rights_of("mac", "Finder") == "ours"
    assert rights_of("web", "fixture") == "ours"
    assert rights_of("web", "webarena:shopping") == "eval_only"
    assert rights_of("web", "webarena:shopping_admin") == "train_ok"
    for site in ("reddit", "gitlab", "map", "wikipedia"):
        assert rights_of("web", f"webarena:{site}") == "eval_only"
    assert rights_of("web", "webarena:shopping_admin+reddit") == "eval_only"
    assert rights_of("web", "webarena:shopping_admin+unknown_site") == "unclear"
    assert rights_of("web", "webarena:") == "unclear"
    assert rights_of("web", "kubernetes.io") == "train_ok"
    assert rights_of("web", "doc.rust-lang.org") == "train_ok"
    assert rights_of("web", "en.wikipedia.org") == "eval_only"
    assert rights_of("web", "saucedemo.com") == "unclear"


def write_lines(path, events):
    path.write_text("\n".join(json.dumps(e) for e in events) + "\n")
    return str(path)


def test_transcript_features_claude_recovery_abstain_and_changed_goal(tmp_path):
    events = [
        {"type": "system", "subtype": "init", "tools": ["mcp__ui__snapshot", "mcp__ui__act", "mcp__ui__done"]},
        {"type": "user", "message": {"content": "Do the task"}},
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "1", "name": "mcp__ui__act", "input": {}}]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "1",
                                                  "content": [{"type": "text", "text": '{"error": {"code": "stale_ref"}}'}]}]}},
        {"type": "user", "message": {"content": [{"type": "text", "text": "Actually, use the other file."}]}},
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "2", "name": "mcp__ui__snapshot", "input": {}}]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "2",
                                                  "content": '{"data": {"url": "http://a/1"}}'}]}},
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "3", "name": "mcp__ui__done",
                                                       "input": {"result": {"blocked": "Which file did you mean?"}}}]}},
    ]
    f = transcript_features(write_lines(tmp_path / "c.jsonl", events))
    assert f["surface"] == "current" and f["calls"] == 3 and f["errors"] == 1 and f["recovered"]
    assert set(f["done_kinds"]) == {"blocked", "ask"}
    assert f["extra_user_turns"] == 1


def test_transcript_features_codex_and_outdated_surface(tmp_path):
    codex = [
        {"type": "thread.started"},
        {"type": "item.completed", "item": {"type": "mcp_tool_call", "tool": "read_rows", "arguments": {},
                                            "result": {"content": [{"type": "text", "text": "{}"}]}}},
        {"type": "item.completed", "item": {"type": "mcp_tool_call", "tool": "done",
                                            "arguments": {"result": {"answered": {"status": "NOT_FOUND_ERROR"}}}}},
    ]
    f = transcript_features(write_lines(tmp_path / "x.jsonl", codex))
    assert f["surface"] == "current" and f["uses_read_rows"] and "not_found" in f["done_kinds"]
    old = [{"type": "system", "subtype": "init", "tools": ["mcp__ui__click", "mcp__ui__type", "mcp__ui__done"]}]
    assert transcript_features(write_lines(tmp_path / "o.jsonl", old))["surface"] == "outdated"
    assert transcript_features(write_lines(tmp_path / "e.jsonl", [{"type": "rate_limit_event"}]))["surface"] == "unknown"
    assert transcript_features(str(tmp_path / "missing.jsonl")) == {"readable": False}


def test_research_only_rights_block_promotion(tmp_path, capsys):
    from tools import planner_data_freeze as fz

    assert "research_only" in fz.RIGHTS_VALUES and fz.PUBLIC_DATASET_RIGHTS["mind2web"] == "research_only"
    assert fz.promotable("ours") and fz.promotable("train_ok")
    for rights in ("research_only", "eval_only", "unclear", None):
        assert not fz.promotable(rights)
    assert "research_only" in fz.EXPERIMENT_RIGHTS and "eval_only" not in fz.EXPERIMENT_RIGHTS
    rows = [{"source": "native"}, {"source": "public:screen2ax", "rights": "train_ok"},
            {"source": "public:mind2web", "rights": "research_only"}, {"source": "public:x"}]
    assert fz.promotion_problems(rows) == {"research_only": 1, "unclear": 1}
    path = tmp_path / "train.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    assert fz.main(["--check-promotable", str(path)]) == 1
    path.write_text("".join(json.dumps(r) + "\n" for r in rows[:2]))
    assert fz.main(["--check-promotable", str(path)]) == 0
    capsys.readouterr()
