# Prepares this computer to run TFR from source (python TFR.py).
# Building TFR.exe does not need this: build.ps1 sets up its own environment.

# DisplayConfig PowerShell module, used by "Display scale"
if (Get-Command Get-DisplayScale -ErrorAction SilentlyContinue) {
    Write-Host "DisplayConfig module: already installed"
} else {
    Install-Module DisplayConfig -Scope CurrentUser
}

# Python packages
python -m pip install --disable-pip-version-check -r (Join-Path $PSScriptRoot "requirements.txt")
if ($LASTEXITCODE -ne 0) { throw "Installing Python packages failed (exit code $LASTEXITCODE)" }

Write-Host ""
Write-Host "Ready. Run TFR with: python TFR.py"
