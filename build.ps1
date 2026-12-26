# Builds dist\TFR-Wizard.exe from TFR.spec (which decides what goes into the .exe).
#
# The build runs in its own virtual environment, so only the packages TFR needs
# end up inside the .exe. The environment and PyInstaller's work files go to
# %USERPROFILE%\.tfr-build:
# - not inside the project, so OneDrive does not sync thousands of build files
# - not inside AppData, because the Microsoft Store Python secretly redirects
#   writes there to its own private folder

param([string]$SigningThumbprint)

$projectDir = $PSScriptRoot
$buildRoot  = Join-Path $env:USERPROFILE ".tfr-build"
$venvDir    = Join-Path $buildRoot "venv"
$python     = Join-Path $venvDir "Scripts\python.exe"
$stampFile  = Join-Path $venvDir "tfr-requirements.sha256"
$exePath    = Join-Path $projectDir "dist\TFR-Wizard.exe"
$requirementFiles = @(
    (Join-Path $projectDir "requirements.txt"),
    (Join-Path $projectDir "requirements-build.txt")
)
$timer = [Diagnostics.Stopwatch]::StartNew()

# pip and PyInstaller print progress to stderr, so success is judged by exit code
function Assert-LastExitCode($step) {
    if ($LASTEXITCODE -ne 0) { throw "$step failed (exit code $LASTEXITCODE)" }
}

# ----- 1. Build environment (created once) -----
if (-not (Test-Path $python)) {
    Write-Host "Creating build environment in $venvDir"
    python -m venv $venvDir
    Assert-LastExitCode "Creating the virtual environment"
}

# ----- 2. Packages: installed only when the requirements files changed -----
$requirementsHash = (Get-FileHash -Path $requirementFiles -Algorithm SHA256 | ForEach-Object Hash) -join ""
$installedHash = if (Test-Path $stampFile) { (Get-Content $stampFile -Raw).Trim() } else { "" }

if ($requirementsHash -ne $installedHash) {
    Write-Host "Installing packages"
    & $python -m pip install --disable-pip-version-check -q -r (Join-Path $projectDir "requirements-build.txt")
    Assert-LastExitCode "Installing packages"
    Set-Content $stampFile $requirementsHash
} else {
    Write-Host "Packages up to date"
}

# ----- 3. Close dist\TFR-Wizard.exe if it is open (Windows locks a running .exe) -----
# Only the build output is targeted, never the installed app.
$running = @(Get-CimInstance Win32_Process -Filter "Name='TFR-Wizard.exe'" |
    Where-Object { $_.ExecutablePath -eq $exePath })

if ($running) {
    Write-Host "Closing the setup window that runs from dist"
    $running | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    foreach ($process in $running) {
        Wait-Process -Id $process.ProcessId -Timeout 10 -ErrorAction SilentlyContinue
    }
}

# Windows may need a moment to release the file after TFR closes
# (longer if an antivirus scans it), so keep trying for up to 10 seconds
function Test-FileFree($path) {
    try { [IO.File]::Open($path, "Open", "ReadWrite", "None").Close(); return $true }
    catch { return $false }
}

if (Test-Path $exePath) {
    $deadline = (Get-Date).AddSeconds(10)
    while (-not (Test-FileFree $exePath)) {
        if ((Get-Date) -gt $deadline) {
            throw "$exePath is in use and cannot be replaced. Close TFR (or wait for an antivirus scan to finish) and build again."
        }
        Start-Sleep -Milliseconds 250
    }
}

# ----- 4. Build -----
& $python -m PyInstaller `
    --noconfirm `
    --log-level WARN `
    --distpath (Join-Path $projectDir "dist") `
    --workpath (Join-Path $buildRoot "work") `
    (Join-Path $projectDir "TFR.spec")
Assert-LastExitCode "PyInstaller"

if (-not (Test-Path $exePath)) { throw "Build finished but $exePath was not found" }

if ($SigningThumbprint) {
    $certificate = Get-ChildItem Cert:\CurrentUser\My -CodeSigningCert |
        Where-Object { $_.Thumbprint -eq $SigningThumbprint -and $_.HasPrivateKey }
    if (-not $certificate) { throw "Code signing certificate not found" }
    $signature = Set-AuthenticodeSignature -FilePath $exePath -Certificate $certificate `
        -HashAlgorithm SHA256 -TimestampServer "http://timestamp.digicert.com" -ErrorAction Stop
    if ($signature.Status -ne "Valid" -or -not $signature.TimeStamperCertificate) {
        throw "Could not verify timestamped signature: $($signature.StatusMessage)"
    }
} else {
    Write-Warning "Unsigned build. Supply -SigningThumbprint to sign a release."
}
$hash = (Get-FileHash -LiteralPath $exePath -Algorithm SHA256).Hash
Set-Content -LiteralPath "$exePath.sha256" -Value "$hash  TFR-Wizard.exe" -Encoding ascii

$sizeMB = [math]::Round((Get-Item $exePath).Length / 1MB, 1)
$seconds = [math]::Round($timer.Elapsed.TotalSeconds)

Write-Host ""
Write-Host "Build complete: $exePath ($sizeMB MB, $seconds s)"
Write-Host "Open it to install or update TFR."
