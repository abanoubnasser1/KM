# KM installer: installs Python (if needed) and KM for this Windows user. No admin needed.
# Started by "Install KM.cmd" (double-click that one). -Check only reports what would happen.
param([switch]$Check)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
try { Get-ChildItem -LiteralPath $here | Unblock-File } catch {}

function Find-Python {
    $list = @()
    foreach ($root in @("$env:LOCALAPPDATA\Programs\Python", "$env:ProgramFiles")) {
        if (Test-Path $root) {
            $list += Get-ChildItem -Path $root -Filter 'Python3*' -Directory -ErrorAction SilentlyContinue |
                Sort-Object Name -Descending | ForEach-Object { Join-Path $_.FullName 'python.exe' }
        }
    }
    try { $list += (& py -3 -c "import sys;print(sys.executable)" 2>$null) } catch {}
    foreach ($p in $list) {
        if ($p -and (Test-Path $p) -and ($p -notmatch 'WindowsApps')) {
            $ok = & $p -c "import sys;print(sys.version_info>=(3,10))" 2>$null
            if ($ok -eq 'True') { return $p }
        }
    }
    return $null
}

Write-Host ''
Write-Host '  KM setup' -ForegroundColor Cyan
Write-Host ''
try {
$python = Find-Python
if ($Check) { Write-Host "  Check OK. Python found: [$python]"; exit 0 }
if (-not $python) {
    $arch = if ($env:PROCESSOR_ARCHITECTURE -eq 'ARM64') { 'arm64' } else { 'amd64' }
    $ver = '3.12.8'
    $url = "https://www.python.org/ftp/python/$ver/python-$ver-$arch.exe"
    $exe = Join-Path $env:TEMP "python-$ver-$arch.exe"
    Write-Host "  Downloading Python $ver from python.org (about 25 MB)..."
    Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $exe
    $sig = Get-AuthenticodeSignature -FilePath $exe
    if ($sig.Status -ne 'Valid' -or $sig.SignerCertificate.Subject -notmatch 'Python Software Foundation') {
        throw 'The downloaded Python installer is not signed by the Python Software Foundation. Setup stopped.'
    }
    Write-Host '  Installing Python (a minute or two)...'
    $p = Start-Process -FilePath $exe -Wait -PassThru -ArgumentList @(
        '/quiet', 'InstallAllUsers=0', 'PrependPath=1', 'Include_launcher=1', 'InstallLauncherAllUsers=0',
        'Include_test=0', 'Include_doc=0', 'Shortcuts=0')
    Remove-Item $exe -ErrorAction SilentlyContinue
    if ($p.ExitCode -ne 0) { throw "Python setup failed (code $($p.ExitCode))" }
    $python = Find-Python
    if (-not $python) { throw 'Python was installed but could not be found.' }
}
Write-Host "  Python: $python"
Write-Host '  Installing KM...'
& $python -X utf8 (Join-Path $here 'setup_km.pyw')
if ($LASTEXITCODE -ne 0) { throw 'KM setup failed (see above).' }
} catch {
    Write-Host ''
    Write-Host ('  ERROR: ' + $_.Exception.Message) -ForegroundColor Red
    Read-Host '  Press Enter to close'
}
