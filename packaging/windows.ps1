# Run from a clean source checkout after the media build. Use a fresh venv.
$ErrorActionPreference = 'Stop'
Set-Location (Join-Path $PSScriptRoot '..')
if (Test-Path .venv) { throw 'Use a new checkout without a .venv for distribution builds.' }
python -m venv .venv
if ($LASTEXITCODE) { throw 'Failed to create build environment' }
$python = (Resolve-Path .venv\Scripts\python.exe).Path
$platform = & $python -c "import sysconfig; print(sysconfig.get_platform())"
$arch = switch ($platform) {
    'win-amd64' { 'x64' }
    'win-arm64' { 'arm64' }
    default { throw "Unsupported Windows platform $platform" }
}
if ($env:RUNNER_ARCH -and $env:RUNNER_ARCH -ne $arch) { throw "Expected native Python for $env:RUNNER_ARCH" }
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
& $python packaging\check_architecture.py $arch
if ($LASTEXITCODE) { throw 'Application architecture validation failed' }
$compiler = $env:ISCC
if (!$compiler) { $compiler = (Get-Command ISCC.exe -ErrorAction Stop).Source }
$version = (Get-Item dist\Airdows.exe).VersionInfo.ProductVersion
if ($version -notmatch '^\d+\.\d+\.\d+$') { throw 'Invalid Airdows version resource' }
$compilerArgs = @("/DAppVersion=$version")
$setup = 'dist\AirdowsSetup.exe'
if ($arch -eq 'arm64') {
    $compilerArgs += '/DArm64Build'
    $setup = 'dist\AirdowsSetup-arm64.exe'
}
$thumbprint = $env:AIRDOWS_SIGN_THUMBPRINT
if ($thumbprint) {
    if ($thumbprint -notmatch '^[a-f0-9]{40}$') { throw 'Invalid signing certificate thumbprint' }
    $signArgs = @('sign', '/sha1', $thumbprint, '/fd', 'SHA256', '/tr', 'http://timestamp.digicert.com', '/td', 'SHA256')
    & signtool.exe @signArgs dist\Airdows.exe
    if ($LASTEXITCODE) { throw 'App signing failed' }
    $compilerArgs += @('/DSignedBuild', ('/Sairdows=signtool.exe ' + ($signArgs -join ' ') + ' $f'))
}
& $compiler @compilerArgs packaging\Airdows.iss
if ($LASTEXITCODE) { throw 'Installer compilation failed' }
foreach ($file in 'dist\Airdows.exe', $setup) {
    $signature = Get-AuthenticodeSignature $file
    if ($thumbprint -and ($signature.Status -ne 'Valid' -or
        $signature.SignerCertificate.Thumbprint -ne $thumbprint -or !$signature.TimeStamperCertificate)) {
        throw "Invalid or missing signature for $file"
    }
    Write-Output "$file signature status is $($signature.Status)"
}
& $python packaging\distribution.py finish
if ($LASTEXITCODE) { throw 'Source packaging failed' }
Get-Content dist\SHA256SUMS-Windows.txt
