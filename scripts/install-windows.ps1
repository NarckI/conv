# Sets up conv on Windows 10/11: converters via winget, Python bits in a venv.
# Run from the conv folder in PowerShell:
#   powershell -ExecutionPolicy Bypass -File scripts\install-windows.ps1            core + recommended tools
#   powershell -ExecutionPolicy Bypass -File scripts\install-windows.ps1 -Minimal   only PDF/office
# Later updates: conv --update
param([switch]$Minimal)
$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)

if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
    Write-Error "winget is missing. Install 'App Installer' from the Microsoft Store, then run this again."
}

function Install-Pkg($id) {
    Write-Host "== $id"
    winget install -e --id $id --silent --accept-package-agreements --accept-source-agreements
    # exit code -1978335189 = already installed, no newer version
    if ($LASTEXITCODE -ne 0 -and $LASTEXITCODE -ne -1978335189) {
        Write-Warning "winget could not install $id (code $LASTEXITCODE); conv will work without it."
    }
}

$pkgs = @("Python.Python.3.12", "Git.Git", "TheDocumentFoundation.LibreOffice")
if (-not $Minimal) {
    $pkgs += @("Gyan.FFmpeg", "ImageMagick.ImageMagick", "7zip.7zip", "JohnMacFarlane.Pandoc",
               "UB-Mannheim.TesseractOCR", "calibre.calibre")
}
foreach ($p in $pkgs) { Install-Pkg $p }

# winget changes PATH for new shells only: reload it here
$env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" +
            [Environment]::GetEnvironmentVariable("Path", "User")

$py = $null
foreach ($c in @("py -3.12", "py -3", "python")) {
    $exe, $arg = $c.Split(" ", 2)
    if (Get-Command $exe -ErrorAction SilentlyContinue) {
        $args2 = @(); if ($arg) { $args2 += $arg }
        & $exe @args2 -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" 2>$null
        if ($LASTEXITCODE -eq 0) { $py = $c; break }
    }
}
if (-not $py) { Write-Error "Python 3.11+ not found. Open a new PowerShell window and run this script again." }

$exe, $arg = $py.Split(" ", 2)
$args2 = @(); if ($arg) { $args2 += $arg }
& $exe @args2 -m venv .venv
if ($LASTEXITCODE -ne 0) { Write-Error "could not create .venv" }
& .venv\Scripts\python.exe -m pip install -q --upgrade pip
& .venv\Scripts\python.exe -m pip install -q -e ".[test]"
if ($LASTEXITCODE -ne 0) { Write-Error "pip install failed" }

# Small .cmd shims in a folder on the user's PATH (keeps the venv's python/pip off PATH)
$bin = Join-Path $env:LOCALAPPDATA "conv\bin"
New-Item -ItemType Directory -Force -Path $bin | Out-Null
$root = (Get-Location).Path
foreach ($n in @("conv", "pdf2doc")) {
    Set-Content -Path (Join-Path $bin "$n.cmd") -Encoding ASCII -Value "@`"$root\.venv\Scripts\$n.exe`" %*"
}
$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
if (-not ($userPath -split ";" | Where-Object { $_ -eq $bin })) {
    [Environment]::SetEnvironmentVariable("Path", (($userPath.TrimEnd(";")) + ";" + $bin).TrimStart(";"), "User")
    Write-Host "Added $bin to your PATH (open a new terminal to use it)."
}
$env:Path += ";$bin"

Write-Host ""
& .venv\Scripts\conv.exe --doctor
Write-Host ""
Write-Host "Done. Open a new terminal and run: conv FILE -t EXT   (conv --help, conv --update to update)"
