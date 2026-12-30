# Run only on a disposable Windows runner with a fresh profile.
$ErrorActionPreference = 'Stop'
if ($env:GITHUB_ACTIONS -ne 'true' -or $env:RUNNER_ENVIRONMENT -ne 'github-hosted') {
    throw 'This install test requires a GitHub-hosted runner.'
}
$reg = 'HKCU:\Software\Microsoft\Windows\CurrentVersion'
$key = "$reg\Uninstall\Airdows.Windows_is1"
$runKey = "$reg\Run"
$dir = "$env:LOCALAPPDATA\Programs\Airdows"
$app = "$dir\Airdows.exe"
$menu = Join-Path ([Environment]::GetFolderPath('Programs')) 'Airdows.lnk'
$desktop = Join-Path ([Environment]::GetFolderPath('DesktopDirectory')) 'Airdows.lnk'
$setup = @(Get-ChildItem dist\AirdowsSetup*.exe)
if ($setup.Count -ne 1) { throw 'Expected exactly one installer for this runner' }
$version = (Get-Item dist\Airdows.exe).VersionInfo.ProductVersion
function Invoke-SetupTest([string]$Exe, [string]$Arguments) {
    $p = Start-Process -FilePath $Exe -ArgumentList $Arguments -WindowStyle Hidden -Wait -PassThru
    if ($p.ExitCode -ne 0) { throw "$Exe failed with exit code $($p.ExitCode)" }
}
function Get-AirdowsStartup {
    (Get-ItemProperty $runKey -ErrorAction SilentlyContinue).Airdows
}
if ((Test-Path $key) -or (Test-Path $dir) -or (Get-AirdowsStartup)) { throw 'Expected a clean profile' }
$quiet = '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP-'
foreach ($task in @('', '/TASKS=desktopicon')) {
    Invoke-SetupTest $setup[0].FullName "$quiet $task"
    $entry = Get-ItemProperty $key
    if ($entry.DisplayName -ne 'Airdows' -or $entry.DisplayVersion -ne $version) { throw 'Bad uninstall entry' }
    if ((Get-FileHash $app).Hash -ne (Get-FileHash dist\Airdows.exe).Hash) { throw 'Installed file mismatch' }
    if (!(Test-Path $menu) -or (Test-Path $desktop) -ne [bool]$task) { throw 'Incorrect shortcut(s)' }
    if (Get-AirdowsStartup) { throw 'Setup enabled startup' }
    $uninstaller = $entry.UninstallString.Trim('"')
    if ($uninstaller -ne "$dir\unins000.exe") { throw 'Unexpected uninstaller path' }
    if ($env:AIRDOWS_SIGN_THUMBPRINT -and (Get-AuthenticodeSignature $uninstaller).Status -ne 'Valid') {
        throw 'Uninstaller signature missing or invalid'
    }
    Write-Output "Verified Airdows $version, shortcuts, install directory and uninstall registration"
}
& .\.venv\Scripts\python.exe packaging\check_relaunch.py $app
if ($LASTEXITCODE) { throw 'Installed app relaunch failed' }
$env:Path = "$env:SystemRoot\System32;$env:SystemRoot"
Invoke-SetupTest $app '--list-devices'
if (!(Test-Path $runKey)) { New-Item -Path $runKey | Out-Null }
Set-ItemProperty $runKey -Name Airdows -Value ('"' + $app + '" --background')
Invoke-SetupTest $uninstaller $quiet
foreach ($path in $key, $app, $menu, $desktop, $uninstaller) {
    if (Test-Path $path) { throw "Uninstall left $path" }
}
if (Get-AirdowsStartup) { throw 'Uninstall left an obsolete startup entry' }
Write-Output 'Verified installed app launch, removal and startup cleanup'
