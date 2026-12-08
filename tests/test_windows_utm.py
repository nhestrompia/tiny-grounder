from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
UTM = ROOT / "runs" / "windows" / "utm"
SHELL_SCRIPTS = [UTM / "_common.sh", UTM / "connect.sh", UTM / "sync.sh", UTM / "run.sh"]
POWERSHELL_SCRIPTS = [UTM / "bootstrap.ps1", UTM / "sync-guest.ps1"]

UTM_MISSING = not UTM.is_dir()
utm_artifact = pytest.mark.skipif(UTM_MISSING, reason="requires ignored runs/windows/utm artifacts")


def find_pwsh() -> str | None:
    pwsh = os.environ.get("PWSH") or shutil.which("pwsh")
    cached = ROOT / ".cache" / "pwsh-validation" / "pwsh"
    if pwsh is None and cached.exists():
        pwsh = str(cached)
    return pwsh


@utm_artifact
def test_shell_scripts_have_valid_bash_syntax() -> None:
    subprocess.run(["bash", "-n", *map(str, SHELL_SCRIPTS)], check=True)


@utm_artifact
def test_shell_scripts_pass_shellcheck_when_available() -> None:
    shellcheck = shutil.which("shellcheck")
    if shellcheck is None:
        pytest.skip("shellcheck is not installed")
    subprocess.run([shellcheck, *map(str, SHELL_SCRIPTS)], check=True)


@utm_artifact
def test_powershell_scripts_parse_with_real_powershell_when_available(tmp_path: Path) -> None:
    pwsh = find_pwsh()
    if pwsh is None:
        pytest.skip("pwsh is not installed")
    harness = tmp_path / "parse-check.ps1"
    harness.write_text(
        """param([Parameter(Mandatory=$true)][string]$Path)
$tokens = $null
$errors = $null
[void][System.Management.Automation.Language.Parser]::ParseFile($Path, [ref]$tokens, [ref]$errors)
if ($errors.Count -gt 0) {
    foreach ($parseError in $errors) { Write-Host $parseError.Message }
    exit 1
}
""",
        encoding="utf-8",
    )
    for script in POWERSHELL_SCRIPTS:
        subprocess.run([pwsh, "-NoLogo", "-NoProfile", "-File", str(harness), "-Path", str(script)], check=True)


@utm_artifact
def test_sshd_config_insert_stays_global_before_match_and_is_idempotent(tmp_path: Path) -> None:
    pwsh = find_pwsh()
    if pwsh is None:
        pytest.skip("pwsh is not installed")
    harness = tmp_path / "sshd-config-test.ps1"
    harness.write_text(
        r"""param([Parameter(Mandatory=$true)][string]$WorkPath)
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile('runs/windows/utm/bootstrap.ps1', [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw 'parse failed' }
$func = $ast.Find({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Set-SshdConfigOption' }, $true)
if ($null -eq $func) { throw 'function not found' }
. ([ScriptBlock]::Create($func.Extent.Text))
$path = Join-Path $WorkPath 'sshd_config'
@('# comment', 'Match Group administrators', '    AuthorizedKeysFile __PROGRAMDATA__/ssh/administrators_authorized_keys') | Set-Content -LiteralPath $path -Encoding Ascii
$first = Set-SshdConfigOption -Path $path -Keyword 'PubkeyAuthentication' -Value 'yes'
$second = Set-SshdConfigOption -Path $path -Keyword 'PasswordAuthentication' -Value 'no'
$third = Set-SshdConfigOption -Path $path -Keyword 'PubkeyAuthentication' -Value 'yes'
$fourth = Set-SshdConfigOption -Path $path -Keyword 'PasswordAuthentication' -Value 'no'
$lines = Get-Content -LiteralPath $path
if (-not $first -or -not $second -or $third -or $fourth) { throw "unexpected change flags $first/$second/$third/$fourth" }
if ($lines[0] -ne '# comment' -or $lines[1] -ne 'PubkeyAuthentication yes' -or $lines[2] -ne 'PasswordAuthentication no' -or $lines[3] -notmatch '^Match\s+') { throw ($lines -join '|') }
if (@($lines | Where-Object { $_ -match '^PasswordAuthentication\s+' }).Count -ne 1) { throw 'duplicate password setting' }
if (@($lines | Where-Object { $_ -match '^PubkeyAuthentication\s+' }).Count -ne 1) { throw 'duplicate pubkey setting' }
Write-Output 'sshd-config-helper-ok'
""",
        encoding="utf-8",
    )
    completed = subprocess.run(
        [pwsh, "-NoLogo", "-NoProfile", "-File", str(harness), "-WorkPath", str(tmp_path)],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    assert "sshd-config-helper-ok" in completed.stdout


@utm_artifact
def test_bootstrap_pins_and_verifies_only_official_artifacts() -> None:
    script = (UTM / "bootstrap.ps1").read_text(encoding="utf-8")
    assert "https://www.python.org/ftp/python/$pythonVersion/python-$pythonVersion-arm64.exe" in script
    assert "377ac8fd478987940088e879441e702a71b53164d2a1e6f1d51ff77a7e470258" in script
    assert "pywinauto==0.6.9" in script
    assert "comtypes==1.4.10" in script
    assert "pywin32==310" in script
    assert "six==1.17.0" in script
    assert "--require-hashes" in script
    assert "2349cc906eae872d0663d4d6290d13b90621eaf78964bb1578632ff20e152966" in script
    assert "https://builds.dotnet.microsoft.com/dotnet/Sdk/$sdkVersion/dotnet-sdk-$sdkVersion-win-arm64.exe" in script
    assert "2463e1384646e4b4f7f2cdd9f3bbeb0055dd54e4ed73f4bf4907293bce27e2cacf50729391a988a62144e335a425e2b9a4078b65f00164f114d40ae841a101e4" in script
    assert "Get-FileHash" in script
    assert "OpenSSH.Server" in script
    assert "PasswordAuthentication' -Value 'no" in script
    assert "-RemoteAddress $RemoteCidr" in script
    assert "^\\s*Match\\s+" in script
    assert "C:\\tg-scratch" in script


def test_generated_key_directory_is_gitignored() -> None:
    assert subprocess.run(["git", "check-ignore", "--no-index", "-q", "--", "runs/windows/ssh/id_ed25519"], cwd=ROOT).returncode == 0
    assert subprocess.run(["git", "check-ignore", "--no-index", "-q", "--", "runs/relevance-finetune-v2/captures/attempts.jsonl"], cwd=ROOT).returncode == 0
    assert subprocess.run(["git", "check-ignore", "--no-index", "-q", "--", "runs/roadmap/relevance-finetune-v2.md"], cwd=ROOT).returncode == 1


@utm_artifact
def test_readme_contains_exact_one_guest_command_and_agent_sequence() -> None:
    readme = (UTM / "README.md").read_text(encoding="utf-8")
    command = "powershell -NoProfile -ExecutionPolicy Bypass -File C:\\tg-bootstrap\\bootstrap.ps1"
    assert command in readme
    assert "connect.sh --test" in readme
    assert "sync.sh --build-fixture" in readme
    assert "run.sh --check" in readme
    assert "VM_USER=invented-local-user-name" in readme


@utm_artifact
def test_guest_sync_fails_closed_outside_dedicated_target() -> None:
    script = (UTM / "sync-guest.ps1").read_text(encoding="utf-8")
    assert "OrdinalIgnoreCase" in script
    assert "only C:\\tg is allowed" in script
    assert "ReparsePoint" in script


def test_windows_fixture_is_deterministic_and_offline() -> None:
    fixture_dir = ROOT / "grounder" / "extract" / "windows" / "Fixtures" / "GrounderFixture"
    project = (fixture_dir / "GrounderFixture.csproj").read_text(encoding="utf-8")
    source = (fixture_dir / "MainForm.cs").read_text(encoding="utf-8")
    assert "net8.0-windows" in project
    assert "<UseWindowsForms>true</UseWindowsForms>" in project
    for label in (
        "Fixture text",
        "Enable fixture mode",
        "Choice Alpha",
        "Choice Beta",
        "Fixture popup",
        "Fixture parent",
        "Fixture child one",
        "Open Fixture Sheet",
        "Close Sheet",
        "Mark Ready",
    ):
        assert label in source
    assert "index <= 50" in source
    assert "System.Net" not in source
    assert "HttpClient" not in source


def test_live_check_privacy_scope_latency_and_fail_closed_behaviour() -> None:
    source = (ROOT / "tools" / "uia_live_check.py").read_text(encoding="utf-8")
    assert 'sys.platform != "win32"' in source
    assert '"p50"' in source and '"p95"' in source
    assert "ms-settings:multitasking" in source
    assert "This PC" in source
    assert "user_documents" in source
    assert "browser" in source
    assert "accounts" in source
    assert "C:\\tg-scratch" in source
    assert "action_coverage" in source
    assert "missing" in source
    assert "Chrome" not in source


def test_latency_percentile_interpolates_deterministically() -> None:
    sys.path.insert(0, str(ROOT / "tools"))
    try:
        import uia_live_check
    finally:
        sys.path.remove(str(ROOT / "tools"))
    assert uia_live_check.percentile([], 95) is None
    assert uia_live_check.percentile([10], 95) == 10
    assert uia_live_check.percentile([40, 10, 30, 20], 50) == 25
    assert uia_live_check.percentile([10, 20, 30, 40], 95) == 38.5


@utm_artifact
def test_vm_env_parser_accepts_spaces_and_environment_precedence(tmp_path: Path) -> None:
    config = tmp_path / "vm.env"
    config.write_text("VM_NAME=Windows 11 ARM64\nVM_IP=192.168.64.99\nVM_USER=Invented User\nVM_PORT=2222\n", encoding="utf-8")
    script = "source runs/windows/utm/_common.sh; tg_load_config; printf '%s|%s|%s|%s' \"$VM_NAME\" \"$VM_IP\" \"$VM_USER\" \"$VM_PORT\""
    env = {**os.environ, "TG_UTM_CONFIG": str(config)}
    parsed = subprocess.run(["bash", "-c", script], cwd=ROOT, env=env, check=True, capture_output=True, text=True).stdout
    assert parsed == "Windows 11 ARM64|192.168.64.99|Invented User|2222"
    env["VM_IP"] = "192.168.64.1"
    env["VM_PORT"] = "22"
    parsed = subprocess.run(["bash", "-c", script], cwd=ROOT, env=env, check=True, capture_output=True, text=True).stdout
    assert parsed == "Windows 11 ARM64|192.168.64.1|Invented User|22"


def test_live_check_lookup_uses_uia_collection_backing_elements() -> None:
    import json

    from grounder.extract.uia import page_from_tree

    sys.path.insert(0, str(ROOT / "tools"))
    try:
        import uia_live_check
    finally:
        sys.path.remove(str(ROOT / "tools"))
    raw = json.loads((ROOT / "tests" / "fixtures" / "uia" / "explorer_details.json").read_text(encoding="utf-8"))
    page = page_from_tree(raw, page_id="uia-test", site="fixture")
    element = uia_live_check.find_page_element(page, "alpha.txt")
    assert element is not None
    assert element.node_id == "uia-file-alpha"

def test_uia_closed_known_surface_is_unavailable_for_core_settlement() -> None:
    from grounder_tool.server.adapter import AdapterError
    from grounder_tool.server.uia import UIAutomationAdapter

    class EmptyDesktop:
        def windows(self):
            return []

    adapter = object.__new__(UIAutomationAdapter)
    adapter._desktop = EmptyDesktop()
    adapter._surfaces = {"uia-123": {"id": "uia-123"}}
    with pytest.raises(AdapterError) as closed:
        adapter._window_for("uia-123")
    assert closed.value.code == "unavailable"
    with pytest.raises(AdapterError) as unknown:
        adapter._window_for("uia-456")
    assert unknown.value.code == "unknown_surface"

def test_live_uia_patterns_support_pinned_pywinauto_legacy_module(monkeypatch: pytest.MonkeyPatch) -> None:
    import types

    from grounder.extract import uia as uia_extract

    calls = []

    class FakePattern:
        CurrentValue = 7
        CurrentIsReadOnly = False
        CurrentIsSelected = True
        CurrentToggleState = 1
        CurrentExpandCollapseState = 1
        CurrentMinimum = 0
        CurrentMaximum = 10
        CurrentVerticallyScrollable = True
        CurrentHorizontallyScrollable = False

    fake_defines = types.ModuleType("pywinauto.uia_defines")

    def get_elem_interface(element: object, name: str) -> FakePattern:
        calls.append((element, name))
        return FakePattern()

    fake_defines.get_elem_interface = get_elem_interface
    fake_package = types.ModuleType("pywinauto")
    fake_package.uia_defines = fake_defines
    monkeypatch.setitem(sys.modules, "pywinauto", fake_package)
    monkeypatch.setitem(sys.modules, "pywinauto.uia_defines", fake_defines)
    monkeypatch.delitem(sys.modules, "pywinauto.windows", raising=False)

    element = object()
    info = type("Info", (), {"element": element})()
    patterns = uia_extract._live_uia_patterns(info)
    assert patterns["Value"]["value"] == "7"
    assert ("Value" in {name for _element, name in calls})

def test_uia_active_window_uses_wrapper_active_state_without_desktop_active_window() -> None:
    from grounder_tool.server.uia import UIAutomationAdapter

    class FakeWindow:
        def __init__(self, title: str, active: bool):
            self._title = title
            self._active = active

        def window_text(self) -> str:
            return self._title

        def is_active(self) -> bool:
            return self._active

    class FakeDesktop:
        def windows(self):
            return [FakeWindow("inactive", False), FakeWindow("active", True)]

    adapter = object.__new__(UIAutomationAdapter)
    adapter._desktop = FakeDesktop()
    adapter._surfaces = {}
    assert adapter._active_window().window_text() == "active"

