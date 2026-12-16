param(
    [Parameter(Mandatory = $true)][string]$Cnn,
    [string]$Baseline,
    [string]$Output = "dist"
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$destination = Join-Path (Join-Path $root $Output) "GameFrameDemo"
$workPath = Join-Path $Output "build-work"
if ((Test-Path -LiteralPath $destination) -or (Test-Path -LiteralPath $workPath)) {
    throw "Choose a fresh output folder for the demo build."
}
$visionDir = python -c "import pathlib, torchvision; print(pathlib.Path(torchvision.__file__).parent)"
if ($LASTEXITCODE -ne 0) { throw "Cannot locate torchvision." }
$visionBinary = Join-Path $visionDir "_C_stable.pyd"
if (-not (Test-Path -LiteralPath $visionBinary)) { throw "Missing torchvision native extension: $visionBinary" }
python -m PyInstaller --onedir --windowed --name GameFrameDemo --paths src --distpath $Output --workpath $workPath --add-binary "${visionBinary};torchvision" packaging/demo/launcher.py
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed." }
if ($Baseline) {
    python scripts/stage_demo_models.py --destination $destination --cnn $Cnn --baseline $Baseline
} else {
    python scripts/stage_demo_models.py --destination $destination --cnn $Cnn
}
if ($LASTEXITCODE -ne 0) { throw "Model staging failed." }
