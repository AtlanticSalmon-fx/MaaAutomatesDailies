#requires -Version 5.1
[CmdletBinding()]
param(
    [ValidatePattern('^v[0-9]+\.[0-9]+\.[0-9]+$')]
    [string] $Version = 'v0.22.4'
)

$ErrorActionPreference = 'Stop'
$project = (Get-Item -LiteralPath (Join-Path $PSScriptRoot '..')).FullName
$dist = [IO.Directory]::CreateDirectory((Join-Path $project 'dist')).FullName
$downloads = [IO.Directory]::CreateDirectory((Join-Path $dist 'downloads')).FullName
$stage = [IO.Directory]::CreateDirectory((Join-Path $dist ('stage-' + [guid]::NewGuid().ToString('N')))).FullName
$product = 'MaaAutomatesDailies'
$package = Join-Path $stage $product
$app = Join-Path $package 'app'
$runtime = Join-Path $package 'runtime'
$releaseName = "$product-$Version-windows-x64.zip"
$installerName = "$product-windows-x64.exe"
$csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'

# https://www.python.org/downloads/release/python-31317/
# The Windows builder's detached OpenPGP signature was independently verified
# against PSF-listed fingerprint 7ED10B6531D7C8E1BC296021FC624643487034E5.
$pythonArchive = 'python-3.13.17-embed-amd64.zip'
$pythonUrl = "https://www.python.org/ftp/python/3.13.17/$pythonArchive"
$pythonSha256 = '9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38'
# The digest is published with the signed x64 installer in the official release.
$innoArchive = 'innosetup-7.1.1-x64.exe'
$innoUrl = "https://github.com/jrsoftware/issrc/releases/download/is-7_1_1/$innoArchive"
$innoSha256 = '8a5a6711c3766a6e5fb74f280ba0e3551e719ce94538d901fdbd1f8f9920b3f0'
$publicFiles = @(
    'run_daily.py', 'maa_run.py', 'maa_update.py', 'maa_config.py', 'game_update.py',
    'setup_tools.py', 'launcher_update.py', 'launcher-update.ps1', 'register-task.ps1',
    'daily_notifications.py', 'notify-daily.ps1', 'login_ticket.py', 'home_screen.py', 'run_history.py',
    'mad_progress.py', 'diagnostics.py', 'mirror_manifest.py', 'messages.json',
    'daily_tasks.json', 'config.example.json'
)
$agentFiles = @(
    '__init__.py', 'cli.py', 'faq.py', 'guard.py', 'intents.py', 'knowledge.py', 'llm.py', 'plan.py', 'session.py', 'stages.py', 'status.py', 'tools.py', 'trace.py'
)

function Get-VerifiedDownload($name, $url, $sha256) {
    $cached = Join-Path $downloads $name
    if ((Test-Path -LiteralPath $cached -PathType Leaf) -and
        (Get-FileHash -LiteralPath $cached -Algorithm SHA256).Hash -eq $sha256) {
        return $cached
    }
    $download = Join-Path $stage $name
    & curl.exe --fail --silent --show-error --location --proto '=https' --proto-redir '=https' `
        --retry 2 --connect-timeout 20 --max-time 180 --output $download $url
    if ($LASTEXITCODE -ne 0) { throw "Could not download $url" }
    if ((Get-FileHash -LiteralPath $download -Algorithm SHA256).Hash -ne $sha256) {
        throw "Official SHA-256 did not match $name"
    }
    Copy-Item -LiteralPath $download -Destination $cached -Force
    return $cached
}

try {
    [void][IO.Directory]::CreateDirectory($app)
    foreach ($file in $publicFiles) {
        Copy-Item -LiteralPath (Join-Path $project $file) -Destination $app
    }
    $agentDir = Join-Path $app 'agent'
    [void][IO.Directory]::CreateDirectory($agentDir)
    foreach ($file in $agentFiles) {
        Copy-Item -LiteralPath (Join-Path (Join-Path $project 'agent') $file) -Destination $agentDir
    }
    Copy-Item -LiteralPath (Join-Path $project 'knowledge') -Destination $app -Recurse
    Copy-Item -LiteralPath (Join-Path $project 'README.md') -Destination $package
    Copy-Item -LiteralPath (Join-Path $project 'LICENSE') -Destination $package
    $exe = Join-Path $package "$product.exe"
    $fx = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319'
    $wpf = Join-Path $fx 'WPF'
    $csFiles = @(Get-ChildItem -LiteralPath $PSScriptRoot -Filter '*.cs' | Sort-Object Name | ForEach-Object { $_.FullName })
    & $csc /nologo /target:winexe /platform:x64 /optimize+ /debug- /codepage:65001 "/out:$exe" `
        "/win32icon:$(Join-Path $PSScriptRoot 'mad.ico')" `
        "/win32manifest:$(Join-Path $PSScriptRoot 'app.manifest')" `
        /reference:System.dll /reference:System.Core.dll /reference:System.Xaml.dll `
        /reference:System.Web.Extensions.dll `
        "/reference:$(Join-Path $wpf 'PresentationFramework.dll')" `
        "/reference:$(Join-Path $wpf 'PresentationCore.dll')" `
        "/reference:$(Join-Path $wpf 'WindowsBase.dll')" `
        @csFiles
    if ($LASTEXITCODE -ne 0) { throw 'The Windows launcher did not compile.' }

    $appVersion = $Version.Substring(1)
    if ((Get-Item -LiteralPath $exe).VersionInfo.FileVersion -ne "$appVersion.0") {
        throw "Launcher.cs version must match $Version"
    }
    $cachedRuntime = Get-VerifiedDownload $pythonArchive $pythonUrl $pythonSha256
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [IO.Compression.ZipFile]::ExtractToDirectory($cachedRuntime, $runtime)
    [IO.File]::WriteAllText((Join-Path $runtime 'python313._pth'),
        "python313.zip`r`n.`r`n..\app`r`n", [Text.Encoding]::ASCII)
    $python = Join-Path $runtime 'python.exe'
    & $python -B -X utf8 -m unittest discover -s (Join-Path $project 'tests') -p 'test_*.py'
    if ($LASTEXITCODE -ne 0) { throw 'Python regression tests failed.' }

    $makeZip = @'
import pathlib, sys, sysconfig, zipfile

root, archive = map(pathlib.Path, sys.argv[1:3])
if sysconfig.get_platform() != "win-amd64" or sys.version_info[:3] != (3, 13, 17):
    raise SystemExit("Unexpected Python runtime version or architecture")
if not (root / "runtime/LICENSE.txt").is_file():
    raise SystemExit("Python runtime license is missing")

with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as output:
    for file in sorted(p for p in root.rglob("*") if p.is_file()):
        name = file.relative_to(root.parent).as_posix()
        header = zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
        header.create_system = 0
        header.external_attr = 0x20
        output.writestr(header, file.read_bytes(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
'@
    $builtZip = Join-Path $stage $releaseName
    $makeZip | & $python -I -B - $package $builtZip
    if ($LASTEXITCODE -ne 0) { throw 'Release archive creation failed.' }
    $innoSetup = Get-VerifiedDownload $innoArchive $innoUrl $innoSha256
    $signature = Get-AuthenticodeSignature -LiteralPath $innoSetup
    if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.GetNameInfo(
        [Security.Cryptography.X509Certificates.X509NameType]::SimpleName, $false) -ne 'Pyrsys B.V.') {
        throw 'Official Inno Setup compiler installer signature verification failed.'
    }
    $compilerDir = Join-Path $stage 'compiler'
    $portable = Start-Process -FilePath $innoSetup -Wait -PassThru -WindowStyle Hidden `
        -ArgumentList ('/PORTABLE=1 /CURRENTUSER /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /NOICONS /SP- /DIR="' + $compilerDir + '"')
    if ($portable.ExitCode -ne 0) { throw "Inno Setup portable extraction failed ($($portable.ExitCode))." }
    & (Join-Path $compilerDir 'ISCC.exe') --quiet "--define=AppVersion=$appVersion" `
        "--define=Payload=$package" "--output-dir=$stage" (Join-Path $PSScriptRoot 'installer.iss')
    if ($LASTEXITCODE -ne 0) { throw 'The installer did not compile.' }

    foreach ($file in @($releaseName, $installerName)) {
        $built = Join-Path $stage $file
        $digest = (Get-FileHash -LiteralPath $built -Algorithm SHA256).Hash.ToLowerInvariant()
        [IO.File]::WriteAllText("$built.sha256", "$digest  $file`n", [Text.Encoding]::ASCII)
        Copy-Item -LiteralPath $built, "$built.sha256" -Destination $dist -Force
        Write-Output "$(Join-Path $dist $file)  SHA-256 $digest"
    }
} finally {
    $work = Get-Item -LiteralPath $stage
    if ($work.Parent.FullName -eq $dist -and $work.Name -match '^stage-[0-9a-f]{32}$' -and
        !($work.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        Remove-Item -LiteralPath $work.FullName -Recurse -Force
    }
}
