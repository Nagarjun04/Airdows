# Run from a clean source checkout after the media build. Use a fresh venv.
$ErrorActionPreference = 'Stop'
Set-Location (Join-Path $PSScriptRoot '..')
if (Test-Path .venv) { throw 'Use a new checkout without a .venv for distribution builds.' }
python -m venv .venv
if ($LASTEXITCODE) { throw 'Failed to create build environment' }
$python = (Resolve-Path .venv\Scripts\python.exe).Path
$wheel = Get-Item build\media\av-19.1.0-*.whl
& $python -m pip install -c packaging\constraints.txt $wheel.FullName -e '.[build]'
if ($LASTEXITCODE) { throw 'Dependency installation failed' }

# The PyAV extension and the seven unmodified FFmpeg shared libraries load together.
$libs = Get-ChildItem build\media\sdk\bin\*.dll
if ($libs.Count -ne 7) { throw 'Expected the seven FFmpeg shared libraries' }
$libs | Copy-Item -Destination .venv\Lib\site-packages\av
& $python -c "import av; from av._core import library_meta; print(library_meta['libavcodec']); assert av.ffmpeg_version_info == '9.1'; assert 'LGPL' in library_meta['libavcodec']['license']; assert 'libx264' not in av.codecs_available"
if ($LASTEXITCODE) { throw 'Unexpected media runtime' }
& $python packaging\distribution.py prepare
if ($LASTEXITCODE) { throw 'License or version resource generation failed' }
.\build.ps1 -Release
& $python packaging\distribution.py finish
if ($LASTEXITCODE) { throw 'Source packaging failed' }
Get-Content dist\SHA256SUMS-Windows.txt
