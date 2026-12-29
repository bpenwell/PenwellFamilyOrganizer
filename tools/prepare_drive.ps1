<#
.SYNOPSIS
  Sets up a new USB drive to ship: erases it, puts the newest Hand-Down Drive on it, and checks it by reading it back.

.DESCRIPTION
  NOT YET TRIED ON A REAL WINDOWS COMPUTER. Try it on a spare drive first (website/PRODUCTION.md, Drives).

  Start PowerShell as administrator, in the repository folder:

    powershell -ExecutionPolicy Bypass -File tools\prepare_drive.ps1 -Order ord_abc123

  1. downloads the newest release and checks it against GitHub's own SHA-256, before any drive is touched
  2. lists the USB drives, shows everything about the one you select, and erases it only after you type ERASE and its number
  3. formats it exFAT (Windows and Mac read it), copies the app, START HERE.txt and the notices file if the release has one
  4. asks you to unplug the drive and plug it back in, then reads everything again, so the check can't come from memory
  5. saves a small log with the drive's serial number, for the order

  It refuses any drive that isn't USB, that Windows runs or starts from, or that has a photo library on it.
  A quick format doesn't wipe old files for good: only use it on new drives, never to sell a returned one again.

.PARAMETER Order
  The order id, for the log. Leave it out for a test.
.PARAMETER DiskNumber
  The disk's number, when you know it. You still have to type ERASE and the number.
.PARAMETER Label
  The drive's name in File Explorer: at most 11 letters, digits, dashes or underscores (exFAT allows no more).
.PARAMETER TestMB
  How much test data to write and read back.
.PARAMETER LogFolder
  Where the logs and the downloaded app are kept. Never on the drive being prepared.
#>
[CmdletBinding()]
param(
    [string]$Order = '',
    [int]$DiskNumber = -1,
    [string]$Label = 'HANDDOWN',
    [int]$TestMB = 2048,
    [string]$LogFolder = ''
)

# Plain ASCII on purpose: Windows PowerShell 5.1 misreads anything else in a file without a byte order mark.
Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'   # the progress bar makes 5.1 downloads many times slower

$ReleaseUrl = 'https://api.github.com/repos/bpenwell/PenwellFamilyOrganizer/releases/latest'
$ExeName = 'HandDownDrive.exe'
$GuideName = 'START HERE.txt'
$TestName = 'drive-test.bin'
$NoticePattern = '^(third.?party.?|open.?source.?)?(notices?|licen[cs]es?)[\w.\- ]*\.(txt|html?|md|pdf)$'
$WindowsOwn = @('System Volume Information', '$RECYCLE.BIN')   # Windows makes these by itself on every drive

$Guide = @'
HAND-DOWN DRIVE: START HERE

1. On a Windows 10 or 11 computer, double-click HandDownDrive (it may show as HandDownDrive.exe).
   On a Mac or Linux, get the app free at https://handdowndrive.com/download, open it and select this drive.

2. Windows may say "Windows protected your PC". It says that about programs it doesn't know yet.
   Click "More info", then "Run anyway".

3. Put your photos on the drive:
   - New to Hand-Down Drive? Copy your photo folders onto this drive as they are.
   - Already use it on another drive? Open that one, click Manage, Share and back up, then Hand down, and choose this
     drive. Every name, tag and story comes along.

4. Keep your originals until you've looked through the copy. One copy is never enough: drives can fail.

Looking, searching and playing videos is free, for everyone, for good. If you also bought a product key, it is in
an email of its own. Paste it under Manage, Settings and help, Product key.

Before you unplug the drive: close Hand-Down Drive, then click the "Safely remove" icon near the clock (on a Mac, Eject).

Help, returns and refunds: https://handdowndrive.com/refunds, or reply to your order email.
'@

function Get-Refusal($Disk) {
    # why this disk must not be touched, or '' when it may be
    if ($null -eq $Disk) { return 'There is no such disk.' }
    if ($Disk.IsSystem -ne $false -or $Disk.IsBoot -ne $false) { return 'Windows runs or starts from this disk.' }
    if ("$($Disk.BusType)" -ne 'USB') { return "This disk isn't connected by USB ($($Disk.BusType))." }
    if ($Disk.IsReadOnly) { return 'This disk is read-only.' }
    if ($Disk.IsOffline) { return 'This disk is offline.' }
    if ($Disk.Size -le 0) { return 'This disk has no size (an empty card reader?).' }
    return ''
}

function Test-SameDisk($A, $B) {
    # disk numbers get handed out again when drives are plugged in and out, so compare what belongs to the drive
    return ($null -ne $A) -and ($null -ne $B) -and ("$($A.UniqueId)" -eq "$($B.UniqueId)") -and
        ("$($A.SerialNumber)".Trim() -eq "$($B.SerialNumber)".Trim()) -and ($A.Size -eq $B.Size)
}

function Test-Label([string]$Name) { return $Name -cmatch '^[A-Za-z0-9_-]{1,11}$' }

function Get-ReleaseFiles($Release) {
    # the app, and the notices file when there is one; stops when GitHub gives no SHA-256 to check against
    $exes = @($Release.assets | Where-Object { $_.name -like '*.exe' })
    if ($exes.Count -ne 1 -or $exes[0].name -ne $ExeName) { throw "The newest release should have exactly one $ExeName." }
    $files = @($exes) + @($Release.assets | Where-Object { $_.name -match $NoticePattern })
    foreach ($f in $files) {
        if ("$($f.digest)" -notmatch '^sha256:[0-9a-fA-F]{64}$') { throw "GitHub gave no SHA-256 for $($f.name)." }
        if ($f.name -ne [IO.Path]::GetFileName($f.name)) { throw "Odd file name in the release: $($f.name)" }
    }
    return $files
}

function Get-Sha256([string]$Path) {
    # not Get-FileHash: Windows PowerShell can't find it when it's started from PowerShell 7
    $sha = [Security.Cryptography.SHA256]::Create()
    $file = [IO.File]::OpenRead($Path)
    try { return ([BitConverter]::ToString($sha.ComputeHash($file)) -replace '-', '').ToLowerInvariant() }
    finally { $file.Dispose(); $sha.Dispose() }
}

function Get-Extra([string]$Root, [string[]]$Expected) {
    # anything at the top of the drive that we didn't put there
    return @(Get-ChildItem -LiteralPath $Root -Force | ForEach-Object { $_.Name } |
        Where-Object { ($Expected -notcontains $_) -and ($WindowsOwn -notcontains $_) })
}

function Write-TestFile([string]$Path, [int]$MB) {
    # random data (no drive can shrink or guess it); returns the SHA-256 of what was meant to be written
    $random = [Security.Cryptography.RandomNumberGenerator]::Create()
    $sha = [Security.Cryptography.SHA256]::Create()
    $block = New-Object byte[] (1MB)
    $file = New-Object IO.FileStream($Path, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None, 1MB, [IO.FileOptions]::WriteThrough)
    try {
        for ($i = 0; $i -lt $MB; $i++) {
            $random.GetBytes($block)
            $file.Write($block, 0, $block.Length)
            [void]$sha.TransformBlock($block, 0, $block.Length, $null, 0)
        }
        $file.Flush($true)
    } finally { $file.Dispose() }
    [void]$sha.TransformFinalBlock($block, 0, 0)
    return ([BitConverter]::ToString($sha.Hash) -replace '-', '').ToLowerInvariant()
}

if ($MyInvocation.InvocationName -eq '.') { return }   # loaded by the tests for its functions only


# ---- before anything is touched ----
if ($env:OS -ne 'Windows_NT') { throw 'This only works on Windows.' }
$me = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $me.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Right-click PowerShell, choose "Run as administrator", and run this again.'
}
if (-not (Test-Label $Label)) { throw 'The label can be at most 11 letters, digits, dashes or underscores.' }
if ($TestMB -lt 1) { throw 'TestMB has to be at least 1.' }
if ($Order -notmatch '^[A-Za-z0-9_-]{0,64}$') { throw "That doesn't look like an order id." }
if (-not $LogFolder) { $LogFolder = Join-Path ([Environment]::GetFolderPath('MyDocuments')) 'Hand-Down Drive orders' }
$LogFolder = (New-Item -ItemType Directory -Force -Path $LogFolder).FullName

Write-Host 'Getting the newest Hand-Down Drive...'
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
$release = Invoke-RestMethod -Uri $ReleaseUrl -UseBasicParsing -Headers @{ 'User-Agent' = 'HandDownDrive-prepare'; 'Accept' = 'application/vnd.github+json' }
$version = "$($release.tag_name)"
if ($version -notmatch '^v[0-9.]+$') { throw "Odd version name: $version" }
$downloads = (New-Item -ItemType Directory -Force -Path (Join-Path $LogFolder "app $version")).FullName
$toCopy = @()   # name, path here, SHA-256
foreach ($f in (Get-ReleaseFiles $release)) {
    $want = $f.digest.Substring(7).ToLowerInvariant()
    $here = Join-Path $downloads $f.name
    if (-not (Test-Path -LiteralPath $here) -or (Get-Sha256 $here) -ne $want) {
        Invoke-WebRequest -Uri $f.browser_download_url -OutFile $here -UseBasicParsing -Headers @{ 'User-Agent' = 'HandDownDrive-prepare' }
    }
    if ((Get-Sha256 $here) -ne $want) {
        Remove-Item -LiteralPath $here
        throw "$($f.name) doesn't match GitHub's SHA-256, so it wasn't used. Run this again."
    }
    $toCopy += New-Object PSObject -Property @{ Name = $f.name; Path = $here; Sha = $want }
}
$signed = "$((Get-AuthenticodeSignature -LiteralPath (Join-Path $downloads $ExeName)).Status)"
Write-Host "Version $version, matches GitHub's SHA-256. Signature: $signed"
if ($toCopy.Count -eq 1) { Write-Host 'This release has no notices file to put on the drive.' }

# ---- which drive ----
if ($DiskNumber -lt 0) {
    $usb = @(Get-Disk | Where-Object { (Get-Refusal $_) -eq '' })
    if ($usb.Count -eq 0) { throw 'No USB drive found. Plug it in, wait a few seconds, and run this again.' }
    $usb | Format-Table Number, FriendlyName, SerialNumber, @{ n = 'GB'; e = { [math]::Round($_.Size / 1e9) } } -AutoSize | Out-Host
    $typed = "$(Read-Host 'Number of the drive to prepare')".Trim()
    if ($typed -notmatch '^\d{1,3}$') { throw "That isn't a number. Nothing was changed." }
    $DiskNumber = [int]$typed
}
$disk = Get-Disk -Number $DiskNumber -ErrorAction SilentlyContinue
$no = Get-Refusal $disk
if ($no) { throw "$no Nothing was changed." }

Write-Host ''
Write-Host "Disk $($disk.Number): $($disk.FriendlyName)"
Write-Host "  Serial number: $("$($disk.SerialNumber)".Trim())   (compare it with the sticker)"
Write-Host "  Size: $([math]::Round($disk.Size / 1e9)) GB"
$volumes = @(Get-Partition -DiskNumber $DiskNumber -ErrorAction SilentlyContinue | Get-Volume -ErrorAction SilentlyContinue)
foreach ($v in $volumes) {
    $used = [math]::Round(($v.Size - $v.SizeRemaining) / 1e9, 1)
    Write-Host "  On it now: '$($v.FileSystemLabel)' $($v.DriveLetter) $($v.FileSystem), $used GB used"
    if (-not $v.DriveLetter) { continue }
    $root = "$($v.DriveLetter):\"
    if (Test-Path -LiteralPath (Join-Path $root '_PhotoLibrary')) {
        throw "There is a family photo library on this drive ($root). Nothing was changed. If it really may go, delete it in File Explorer first."
    }
    if ($LogFolder.StartsWith($root, [StringComparison]::OrdinalIgnoreCase)) { throw 'The log folder is on this drive. Nothing was changed.' }
    $names = @(Get-ChildItem -LiteralPath $root -Force -ErrorAction SilentlyContinue | Select-Object -First 12 | ForEach-Object { $_.Name })
    if ($names.Count) { Write-Host "    $($names -join ', ')" }
}
Write-Host ''
Write-Host 'EVERYTHING ON THIS DRIVE WILL BE ERASED.' -ForegroundColor Yellow
if ((Read-Host "Type ERASE $DiskNumber to go on") -cne "ERASE $DiskNumber") { Write-Host 'Nothing was changed.'; exit 1 }

# still the same drive? Somebody may have swapped cables while the question was open
$again = Get-Disk -Number $DiskNumber -ErrorAction SilentlyContinue
$no = Get-Refusal $again
if ($no -or -not (Test-SameDisk $disk $again)) { throw "The drive changed while waiting. $no Nothing was changed." }

# ---- erase and format ----
Write-Host 'Erasing and formatting...'
if ("$($again.PartitionStyle)" -ne 'RAW') { Clear-Disk -Number $DiskNumber -RemoveData -RemoveOEM -Confirm:$false }
if ("$((Get-Disk -Number $DiskNumber).PartitionStyle)" -eq 'RAW') {
    Initialize-Disk -Number $DiskNumber -PartitionStyle GPT   # MBR stops at 2 TB
} else {
    Set-Disk -Number $DiskNumber -PartitionStyle GPT
}
# no letter until it's formatted, or File Explorer pops up a "format this disk?" question
$part = New-Partition -DiskNumber $DiskNumber -UseMaximumSize
$null = $part | Format-Volume -FileSystem exFAT -NewFileSystemLabel $Label -Confirm:$false
$part | Add-PartitionAccessPath -AssignDriveLetter
# formatting can change how Windows names the disk; its number can't change while it stays plugged in
$fresh = Get-Disk -Number $DiskNumber
if ("$($fresh.SerialNumber)" -ne "$($disk.SerialNumber)" -or $fresh.Size -ne $disk.Size) { throw "The drive changed. DON'T SHIP it; start again." }
$disk = $fresh

function Wait-ForDrive {
    # the drive letter of our drive, once it's plugged in and ready; it can be another letter than before
    for ($i = 0; $i -lt 60; $i++) {
        $d = @(Get-Disk | Where-Object { (Get-Refusal $_) -eq '' -and (Test-SameDisk $disk $_) })
        if ($d.Count -eq 1) {
            $v = @(Get-Partition -DiskNumber $d[0].Number -ErrorAction SilentlyContinue | Get-Volume -ErrorAction SilentlyContinue |
                Where-Object { $_.FileSystemLabel -eq $Label -and $_.DriveLetter })
            if ($v.Count -eq 1) { return "$($v[0].DriveLetter):\" }
        }
        Start-Sleep -Seconds 2
    }
    throw "The drive didn't come back within 2 minutes. DON'T SHIP it before this has run to the end."
}

$root = Wait-ForDrive

# ---- fill ----
Write-Host "Writing to $root (this takes a few minutes)..."
$testSha = Write-TestFile (Join-Path $root $TestName) $TestMB
foreach ($f in $toCopy) { Copy-Item -LiteralPath $f.Path -Destination (Join-Path $root $f.Name) }
$guidePath = Join-Path $root $GuideName
[IO.File]::WriteAllText($guidePath, (($Guide -replace "`r?`n", "`r`n") + "`r`n"), [Text.Encoding]::ASCII)
$guideSha = Get-Sha256 $guidePath
Write-VolumeCache -DriveLetter $root.Substring(0, 1)

# ---- read it all back, after a trip through the cable ----
Write-Host ''
Write-Host 'Click "Safely remove" near the clock, unplug the drive, wait 5 seconds and plug it back into the same port.' -ForegroundColor Cyan
Write-Host 'Waiting for it to go...'
while (@(Get-Disk | Where-Object { Test-SameDisk $disk $_ }).Count) { Start-Sleep -Seconds 1 }
Write-Host 'Gone. Now plug it back in.'
$root = Wait-ForDrive
Write-Host "Reading everything back from $root..."
$problems = @()
if ((Get-Sha256 (Join-Path $root $TestName)) -ne $testSha) { $problems += 'the test data came back different' }
foreach ($f in $toCopy) { if ((Get-Sha256 (Join-Path $root $f.Name)) -ne $f.Sha) { $problems += "$($f.Name) came back different" } }
if ((Get-Sha256 (Join-Path $root $GuideName)) -ne $guideSha) { $problems += "$GuideName came back different" }
Remove-Item -LiteralPath (Join-Path $root $TestName)
$extra = @(Get-Extra $root (@($toCopy | ForEach-Object { $_.Name }) + $GuideName))
if ($extra.Count) { $problems += "something else is on it: $($extra -join ', ')" }
$health = "$((Get-Disk | Where-Object { Test-SameDisk $disk $_ }).HealthStatus)"
if ($health -and $health -ne 'Healthy') { $problems += "Windows calls the drive $health" }

# ---- the log ----
$serial = "$($disk.SerialNumber)".Trim()
$result = 'OK'
if ($problems.Count) { $result = 'FAILED: ' + ($problems -join '; ') }
$log = @(
    "Result:   $result",
    "Order:    $Order",
    "Date:     $(Get-Date -Format 'yyyy-MM-dd HH:mm')",
    "Drive:    $($disk.FriendlyName), $([math]::Round($disk.Size / 1e9)) GB",
    "Serial:   $serial",
    "Label:    $Label (exFAT)",
    "App:      $version, SHA-256 $($toCopy[0].Sha), signature $signed",
    "Files:    $((@($toCopy | ForEach-Object { $_.Name }) + $GuideName) -join ', ')",
    "Test:     $TestMB MB written, read back after plugging in again"
)
$name = "$(Get-Date -Format 'yyyy-MM-dd HHmmss') $($serial -replace '[^A-Za-z0-9_-]', '').txt"
Set-Content -LiteralPath (Join-Path $LogFolder $name) -Value $log -Encoding ASCII
Write-VolumeCache -DriveLetter $root.Substring(0, 1)
Write-Host ''
$log | Out-Host
Write-Host "Saved in $LogFolder"
if ($problems.Count) { Write-Host "DON'T SHIP THIS DRIVE." -ForegroundColor Red; exit 1 }
Write-Host 'Ready. Click "Safely remove", unplug it and pack it (website/PRODUCTION.md, Packing).' -ForegroundColor Green
Write-Host "Later: python website/orders.py shipped $Order <carrier> <tracking> --serial $serial"
