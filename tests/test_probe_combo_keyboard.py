import json
from pathlib import Path

from tools.winapps.probe_combo_guest_helpers import (
    envelope_data,
    privacy_continue_ref,
    surface_rows,
)


FIXTURE = Path(__file__).parent / "fixtures/windows/r65_vlc_privacy_snapshot.json"


def test_recorded_r65_privacy_snapshot_envelope_supplies_continue_ref():
    recorded = json.loads(FIXTURE.read_text(encoding="utf-8"))
    envelope = recorded["envelope"]
    assert envelope_data(envelope)["surface"]["title"] == "Privacy and Network Access Policy"
    assert privacy_continue_ref(envelope, recorded["text_block"]) == "u00:005"


def test_surfaces_reads_rows_from_the_envelope_data_object():
    envelope = {
        "surface": "",
        "revision": 0,
        "kind": "surfaces",
        "data": {"surfaces": [{"id": "uia-1", "title": "VLC"}]},
    }
    assert surface_rows(envelope) == [{"id": "uia-1", "title": "VLC"}]


def test_guest_script_embeds_the_tested_envelope_helpers():
    from tools.winapps.probe_combo_keyboard import GUEST_SOURCE

    compile(GUEST_SOURCE, "<probe_combo_keyboard_guest>", "exec")
    assert "def surface_rows(" in GUEST_SOURCE
    assert "def privacy_continue_ref(" in GUEST_SOURCE
