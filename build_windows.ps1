param(
    [string]$Python = (Join-Path $PSScriptRoot ".venv\Scripts\python.exe")
)

$ErrorActionPreference = "Stop"
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
    throw "Python was not found at '$Python'. Create .venv and install requirements.txt and requirements-build.txt first, or pass -Python with an interpreter path."
}

# Keep build caches within this project, including when launched from another folder.
$previousCache = $env:PYINSTALLER_CONFIG_DIR
$env:PYINSTALLER_CONFIG_DIR = Join-Path $PSScriptRoot "build\pyinstaller-cache"
try {
    & $Python -m PyInstaller --noconfirm --clean `
        --distpath $PSScriptRoot `
        --workpath (Join-Path $PSScriptRoot "build\pyinstaller") `
        (Join-Path $PSScriptRoot "ApplicationAssistant.spec")
    if ($LASTEXITCODE -ne 0) {
        throw "Executable build failed. Install requirements-build.txt in the selected Python environment and check the build output."
    }
    Write-Host "Ready: $(Join-Path $PSScriptRoot 'Application Assistant.exe')"
}
finally {
    $env:PYINSTALLER_CONFIG_DIR = $previousCache
}
