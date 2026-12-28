param([switch]$Release)

$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$runtime = & $python -c "import sys; print(sys.base_prefix)"
$condaBin = Join-Path $runtime 'Library\bin'
if (Test-Path -LiteralPath $condaBin) {
    # Conda keeps Tk, ffi and several Python runtime libraries outside DLLs.
    $env:Path = "$condaBin;$env:Path"
}
New-Item -ItemType Directory -Force -Path build | Out-Null
& $python -c "from airdows.windows.tray import render_tray_icon; render_tray_icon(size=256).save('build/Airdows.ico',sizes=[(n,n) for n in (16,24,32,48,64,128,256)])"
if ($LASTEXITCODE) { throw 'Unable to build icon. Install the project with its build dependencies.' }
$options = @()
if ($Release) {
    $options = @(
        '--additional-hooks-dir', "$PSScriptRoot\packaging\hooks",
        '--add-data', "$PSScriptRoot\dist\THIRD-PARTY-NOTICES.txt:.",
        '--add-binary', "$PSScriptRoot\build\media\sdk\bin\*.dll:.",
        '--version-file', "$PSScriptRoot\build\version.txt"
    )
}
& $python -m PyInstaller --clean --noconfirm --onefile --windowed --noupx --name Airdows --paths "$PSScriptRoot\src" `
    --specpath build --icon "$PSScriptRoot\build\Airdows.ico" --hidden-import pystray._win32 `
    --hidden-import PIL.IcoImagePlugin --collect-submodules zeroconf --exclude-module pytest `
    --exclude-module PIL.ImageMath --exclude-module PIL._imagingmath `
    --add-data "$PSScriptRoot\src\airdows\windows\speaker.png:airdows/windows" `
    --hidden-import winrt.windows.foundation --hidden-import winrt.windows.foundation.collections `
    --exclude-module pyatv --exclude-module numpy.testing @options "$PSScriptRoot\launcher.py"
if ($LASTEXITCODE) { throw 'PyInstaller failed.' }
$inventory = & .\.venv\Scripts\pyi-archive_viewer.exe -r -b dist\Airdows.exe
if ($LASTEXITCODE -or !$inventory -or ($inventory -match 'PIL[.\\/](_imagingmath|ImageMath)\b')) {
    throw 'Expected a readable archive without Pillow ImageMath.'
}
if (!($inventory -match 'airdows[\\/]windows[\\/]speaker\.png')) {
    throw 'Missing receiver illustration in the standalone build.'
}
Write-Output "Built $PSScriptRoot\dist\Airdows.exe"
