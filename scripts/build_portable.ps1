<#
.SYNOPSIS
  Build a standalone Windows portable zip package (no Python/Node required for end users).
#>
param(
  [string]$Version = "0.1.3-local",
  [string]$PythonExe = "",
  [string]$NodeLicense = "",
  [string]$SigningKey = "",
  [switch]$PreparedPython
)

$ErrorActionPreference = "Stop"
if ($Version -notmatch '^\d+\.\d+\.\d+(-local)?$') { throw "Expected a stable release version." }
if (!$NodeLicense) {
  $NodeLicense = Join-Path (Split-Path (Get-Command node.exe -CommandType Application).Source) 'LICENSE'
}
if (!(Test-Path -LiteralPath $NodeLicense -PathType Leaf)) {
  throw "Supply -NodeLicense for the installed Node.js version."
}
$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

if (-not $PythonExe) {
  $venvPy = Join-Path $RepoRoot ".venv\Scripts\python.exe"
  if (Test-Path $venvPy) { $PythonExe = $venvPy } else { $PythonExe = "python" }
}

Write-Host "==> 1. Building React + TypeScript + Vite frontend..."
Push-Location (Join-Path $RepoRoot "web")
npm.cmd ci
if ($LASTEXITCODE -ne 0) { Pop-Location; exit $LASTEXITCODE }
npm.cmd run build
if ($LASTEXITCODE -ne 0) { Pop-Location; exit $LASTEXITCODE }
Pop-Location

Write-Host "==> 2. Installing PyInstaller and base OCR runtime..."
if ($PreparedPython) {
  & $PythonExe -c "import PyInstaller, numpy, onnxruntime, cryptography"
} else {
  & $PythonExe -m pip install pyinstaller "numpy>=1.26,<3" "onnxruntime>=1.20,<2" "cryptography>=45,<50"
}
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "==> 3. Packaging standalone Windows bundle..."
$DistDir = Join-Path $RepoRoot "dist"
$BuildDir = Join-Path $RepoRoot ("build\" + [guid]::NewGuid().ToString("N"))
$StageDir = Join-Path $BuildDir "output"
[void](New-Item -ItemType Directory -Path $DistDir -Force)
[void](New-Item -ItemType Directory -Path $BuildDir)

& $PythonExe -m PyInstaller `
  --noconfirm `
  --clean `
  --specpath $BuildDir `
  --workpath (Join-Path $BuildDir "cache") `
  --distpath $StageDir `
  --exclude-module cv2 `
  --onedir `
  --noconsole `
  --name "arknights-console" `
  --add-data "$RepoRoot/server/static;server/static" `
  --add-data "$RepoRoot/server/bridge/skland.mjs;bridge" `
  --add-data "$RepoRoot/server/bridge/THIRD_PARTY.txt;bridge" `
  --add-data "$RepoRoot/demo-data;demo-data" `
  --add-data "$RepoRoot/core/services/module_catalog.json;core/services" `
  --add-data "$RepoRoot/core/services/module_missions.json;core/services" `
  --add-data "$RepoRoot/core/services/combat_stats.json;core/services" `
  --add-data "$RepoRoot/core/services/combat_waves.json;core/services" `
  --add-data "$RepoRoot/core/services/combat_views.json;core/services" `
  --add-data "$RepoRoot/core/services/training_catalog.json;core/services" `
  --collect-submodules "uvicorn" `
  server/cli.py
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$BundleRoot = Join-Path $StageDir "arknights-console"
if ($NodeLicense) {
  $NodeRuntime = (Get-Command node.exe -CommandType Application | Select-Object -First 1).Source
  if ((Get-AuthenticodeSignature -LiteralPath $NodeRuntime).Status -ne 'Valid') {
    throw "Node runtime signature verification failed."
  }
  Copy-Item -LiteralPath $NodeRuntime -Destination (Join-Path $BundleRoot "_internal\bridge\node.exe")
  Copy-Item -LiteralPath $NodeLicense -Destination (Join-Path $BundleRoot "NODE_LICENSE.txt")
}
Copy-Item "config/config.example.json" (Join-Path $BundleRoot "config.example.json")
Copy-Item "config/config.schema.json" (Join-Path $BundleRoot "config.schema.json")
Copy-Item "LICENSE" (Join-Path $BundleRoot "LICENSE")
Copy-Item "docs/PORTABLE.md" (Join-Path $BundleRoot "README.md")
Copy-Item "docs/PORTABLE_NOTICE.md" (Join-Path $BundleRoot "DISCLAIMER.md")

@"
@echo off
setlocal
cd /d "%~dp0"
echo [Arknights Console] Starting local server. The port may change if busy.
arknights-console.exe %*
pause
"@ | Set-Content -Encoding ASCII (Join-Path $BundleRoot "start.bat")

@"
@echo off
setlocal
cd /d "%~dp0"
echo [Arknights Console] Starting isolated demo. Default port 8766, or an available local port.
arknights-console.exe --demo %*
pause
"@ | Set-Content -Encoding ASCII (Join-Path $BundleRoot "start-demo.bat")

$ZipPath = Join-Path $DistDir "arknights-console-v$Version-windows-x64.zip"
Compress-Archive -Path "$BundleRoot\*" -DestinationPath $ZipPath -Force
$Hash = (Get-FileHash -LiteralPath $ZipPath -Algorithm SHA256).Hash.ToLowerInvariant()
"$Hash  $(Split-Path $ZipPath -Leaf)" | Set-Content -LiteralPath "$ZipPath.sha256" -Encoding ascii
if (!$SigningKey -and (Test-Path -LiteralPath "$RepoRoot\.release-signing\windows.signing.dpapi")) {
  $SigningKey = "$RepoRoot\.release-signing\windows.signing.dpapi"
}
if ($SigningKey) {
  & $PythonExe -B (Join-Path $RepoRoot "scripts\sign_release.py") --key $SigningKey $ZipPath
  if ($LASTEXITCODE) { throw "Signing failed" }
} else {
  Write-Warning "Unsigned candidate for local verification only. Not eligible for automatic updates."
}
& $PythonExe -B (Join-Path $RepoRoot "scripts\promote_portable.py") $ZipPath --sha256 $Hash
if ($LASTEXITCODE -ne 0) { throw "Verification failed. Previous launcher preserved." }
Write-Host "==> Done! Portable package created at: $ZipPath"
