"""tools/prepare_drive.ps1: it erases disks, so its refusals are checked wherever PowerShell is installed. Nothing here
touches a disk: loading the script with a dot only defines its functions."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "prepare_drive.ps1"
TEXT = SCRIPT.read_text("utf-8")
SHELLS = [s for s in ("powershell", "pwsh") if shutil.which(s)]


def ps(shell, code):
    r = subprocess.run([shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
                        f"$ErrorActionPreference='Stop'; . '{SCRIPT}'; {code}"], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def test_plain_ascii_for_windows_powershell():
    assert TEXT.isascii() and re.search(r"\$Label = '([^']+)'", TEXT).group(1) == "HANDDOWN"


def test_nothing_is_erased_before_the_typed_yes():
    ask, clear = TEXT.index('Read-Host "Type ERASE'), TEXT.index("Clear-Disk -Number")
    assert TEXT.index("$no = Get-Refusal $disk") < ask < TEXT.index("Test-SameDisk $disk $again") < clear
    for word in ("Initialize-Disk -Number", "Set-Disk -Number", "New-Partition -DiskNumber", "Format-Volume -FileSystem"):
        assert TEXT.index(word) > clear
    assert "Remove-Item -Recurse" not in TEXT and TEXT.index("doesn't match GitHub's SHA-256") < ask


@pytest.mark.parametrize("shell", SHELLS or [pytest.param("", marks=pytest.mark.skip(reason="no PowerShell here"))])
def test_the_script_parses(shell):
    out = subprocess.run([shell, "-NoProfile", "-Command",
                          "$e = $null; [void][Management.Automation.Language.Parser]::ParseFile("
                          f"'{SCRIPT}', [ref]$null, [ref]$e); $e | ForEach-Object {{ $_.ToString() }}"],
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0 and out.stdout.strip() == "", out.stdout + out.stderr


@pytest.mark.parametrize("shell", SHELLS or [pytest.param("", marks=pytest.mark.skip(reason="no PowerShell here"))])
def test_which_disks_it_refuses(shell, tmp_path):
    good = {"IsSystem": False, "IsBoot": False, "BusType": "USB", "IsReadOnly": False, "IsOffline": False, "Size": 2 * 10**12}
    disks = [good, {**good, "IsSystem": True}, {**good, "IsBoot": True}, {**good, "IsBoot": None}, {**good, "BusType": "NVMe"},
             {**good, "BusType": "SATA"}, {**good, "IsReadOnly": True}, {**good, "IsOffline": True}, {**good, "Size": 0}]
    f = tmp_path / "disks.json"
    f.write_text(json.dumps(disks), "utf-8")
    out = ps(shell, f"(Get-Content -Raw '{f}' | ConvertFrom-Json) | ForEach-Object {{ if (Get-Refusal $_) {{ 'no' }} else {{ 'yes' }} }};"
                    " if (Get-Refusal $null) { 'no' }")
    assert out.split() == ["yes"] + ["no"] * 9


@pytest.mark.parametrize("shell", SHELLS or [pytest.param("", marks=pytest.mark.skip(reason="no PowerShell here"))])
def test_labels_release_files_and_leftovers(shell, tmp_path):
    out = ps(shell, "foreach ($l in 'HANDDOWN','TWELVELETTER','a b','') { [string](Test-Label $l) }")
    assert out.split() == ["True", "False", "False", "False"]
    sha = "sha256:" + "ab" * 32
    exe = {"name": "HandDownDrive.exe", "digest": sha}

    def files(*assets):
        f = tmp_path / "rel.json"
        f.write_text(json.dumps({"assets": list(assets)}), "utf-8")
        return ps(shell, f"$r = Get-Content -Raw '{f}' | ConvertFrom-Json;"
                         " try { (Get-ReleaseFiles $r | ForEach-Object { $_.name }) -join ',' } catch { 'STOP' }")
    assert files(exe) == "HandDownDrive.exe"
    assert files(exe, {"name": "THIRD-PARTY-NOTICES.txt", "digest": sha}, {"name": "source.zip", "digest": sha}) \
        == "HandDownDrive.exe,THIRD-PARTY-NOTICES.txt"
    assert files({**exe, "digest": None}) == files({**exe, "name": "Other.exe"}) == files(exe, exe) == files() == "STOP"
    for name in ("HandDownDrive.exe", "START HERE.txt", "Start_Here_Mac.pkg"):
        (tmp_path / "drive").mkdir(exist_ok=True)
        (tmp_path / "drive" / name).write_text("x")
    assert ps(shell, f"Get-Extra '{tmp_path / 'drive'}' @('HandDownDrive.exe', 'START HERE.txt')") == "Start_Here_Mac.pkg"


@pytest.mark.parametrize("shell", SHELLS or [pytest.param("", marks=pytest.mark.skip(reason="no PowerShell here"))])
def test_the_test_data_reads_back(shell, tmp_path):
    f = tmp_path / "t.bin"
    out = ps(shell, f"$w = Write-TestFile '{f}' 3; [string]($w -eq (Get-Sha256 '{f}'))")
    assert out == "True" and f.stat().st_size == 3 << 20
