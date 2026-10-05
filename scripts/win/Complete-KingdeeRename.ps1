# Run from a separate PowerShell after closing terminals and editors that use
# the old project directory. The source-code rename is already in this checkout.
$ErrorActionPreference = 'Stop'

$currentRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '../..'))
$parent = [IO.Path]::GetDirectoryName($currentRoot)
$source = Join-Path $parent 'ReceiptUploader'
$target = Join-Path $parent 'KingdeeReceiptUploader'
if ([IO.Path]::GetFileName($currentRoot) -notin @('ReceiptUploader', 'KingdeeReceiptUploader')) {
    throw "Unexpected project location: $currentRoot"
}
if ((Test-Path -LiteralPath $source) -and (Test-Path -LiteralPath $target)) {
    throw "Both old and new directories exist. Resolve this before continuing: $source ; $target"
}

Set-Location -LiteralPath $parent
if (Test-Path -LiteralPath $source -PathType Container) {
    Move-Item -LiteralPath $source -Destination $target -ErrorAction Stop
}
if (-not (Test-Path -LiteralPath (Join-Path $target 'pyproject.toml') -PathType Leaf)) {
    throw "Renamed project not found: $target"
}

# Existing receipt attachments and generated state may hold absolute paths.
# Replace only the old project-root prefix in machine-readable local files.
$oldBack = $source
$newBack = $target
$oldForward = $source.Replace('\', '/')
$newForward = $target.Replace('\', '/')
$oldEscaped = $source.Replace('\', '\\')
$newEscaped = $target.Replace('\', '\\')
$changed = 0
foreach ($folder in @('config', 'runtime')) {
    $directory = Join-Path $target $folder
    if (-not (Test-Path -LiteralPath $directory -PathType Container)) { continue }
    foreach ($file in Get-ChildItem -LiteralPath $directory -Recurse -File | Where-Object { $_.Extension -in @('.json', '.jsonl') }) {
        $before = [IO.File]::ReadAllText($file.FullName)
        $after = $before.Replace($oldEscaped, $newEscaped).Replace($oldBack, $newBack).Replace($oldForward, $newForward)
        if ($after -ne $before) {
            [IO.File]::WriteAllText($file.FullName, $after, [Text.UTF8Encoding]::new($false))
            $changed++
        }
    }
}
$venvConfig = Join-Path $target '.auto/pyvenv.cfg'
if (Test-Path -LiteralPath $venvConfig -PathType Leaf) {
    $before = [IO.File]::ReadAllText($venvConfig)
    $after = $before.Replace($oldBack, $newBack)
    if ($after -ne $before) {
        [IO.File]::WriteAllText($venvConfig, $after, [Text.UTF8Encoding]::new($false))
    }
}
$python = Join-Path $target '.auto/Scripts/python.exe'
if (Test-Path -LiteralPath $python -PathType Leaf) {
    & $python -m pip install --no-deps --no-build-isolation --editable $target
    if ($LASTEXITCODE -ne 0) {
        Write-Warning 'The project moved, but the local Python editable install needs repair.'
    }
}
Write-Host "Project: $target"
Write-Host "Local JSON files with migrated paths: $changed"
Write-Host "Start with: $target\scripts\win\start.bat"
