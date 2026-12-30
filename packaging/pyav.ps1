# Use a fresh native Windows x64 or ARM64 Python 3.13 installation with MSVC build tools.
$ErrorActionPreference = 'Stop'
Set-Location (Join-Path $PSScriptRoot '..\build\media')
$url = 'https://files.pythonhosted.org/packages/63/8f/2fde0455ca6da60fbb9a6f0e0d6b90f969ebd017207ffe83f4b5991513aa/av-19.1.0.tar.gz'
Invoke-WebRequest $url -OutFile av-19.1.0.tar.gz
if ((Get-FileHash av-19.1.0.tar.gz).Hash -ne 'ad3b5d28670c1fe1ea8d4754f723ed9a05748fc882ff1af41455c9c76e6262b8') {
    throw 'Unexpected PyAV archive'
}
$sdk = (Resolve-Path sdk).Path.Replace('\', '/')
if (!(Test-Path "$sdk/lib/avcodec.lib") -or !(Test-Path "$sdk/include/libavcodec/avcodec.h")) {
    throw 'Missing Windows FFmpeg headers or import libraries'
}
$env:INCLUDE = "$sdk\include;$env:INCLUDE"
$env:LIB = "$sdk\lib;$env:LIB"
# Pass the SDK path directly to setuptools, including during metadata generation.
python -m pip wheel --no-cache-dir --no-deps --wheel-dir . "--config-settings=--build-option=--ffmpeg-dir=$sdk" .\av-19.1.0.tar.gz
if ($LASTEXITCODE) { throw 'PyAV build failed' }
$wheel = Get-Item av-19.1.0-*.whl
python -m pip install --no-deps $wheel.FullName
if ($LASTEXITCODE) { throw 'PyAV installation failed' }
python -c "import os; dlls = os.add_dll_directory(r'$sdk\bin'); import av; from av._core import library_meta; print(av.ffmpeg_version_info, library_meta['libavcodec']); assert {'aac','alac','opus'} <= av.codecs_available"
if ($LASTEXITCODE) { throw 'Audio codec import failed' }
