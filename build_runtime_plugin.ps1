param(
    [string]$Version = "1.5.8",
    [string]$ManagedDir = "D:\Steam\steamapps\common\The Bazaar\TheBazaar_Data\Managed"
)

$ErrorActionPreference = "Stop"
$root = [IO.Path]::GetFullPath((Split-Path -Parent $MyInvocation.MyCommand.Path))
$workspace = Split-Path -Parent $root
$srcDir = Join-Path $workspace "repos\bazaar_skin_manager\src\BazaarSkinManager.Runtime"
$csc = "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if (-not (Test-Path -LiteralPath $csc)) {
    throw "csc.exe not found: $csc"
}
if (-not (Test-Path -LiteralPath $srcDir)) {
    throw "Runtime source directory not found: $srcDir"
}

$refs = @(
    (Join-Path $ManagedDir "mscorlib.dll"),
    (Join-Path $ManagedDir "netstandard.dll"),
    (Join-Path $ManagedDir "System.dll"),
    (Join-Path $ManagedDir "System.Core.dll"),
    (Join-Path $ManagedDir "System.Runtime.Serialization.dll"),
    (Join-Path $ManagedDir "System.Xml.dll"),
    (Join-Path $ManagedDir "UnityEngine.dll"),
    (Join-Path $ManagedDir "UnityEngine.CoreModule.dll"),
    (Join-Path $ManagedDir "UnityEngine.AudioModule.dll"),
    (Join-Path $ManagedDir "UnityEngine.ImageConversionModule.dll"),
    (Join-Path $ManagedDir "UnityEngine.UIModule.dll"),
    (Join-Path $ManagedDir "UnityEngine.UI.dll"),
    (Join-Path $ManagedDir "FMODUnity.dll")
)
foreach ($f in $refs) {
    if (-not (Test-Path -LiteralPath $f)) {
        throw "Missing reference DLL: $f"
    }
}

$bepZip = Join-Path $root "resources\bepinex\BepInEx_win_x64_5.4.23.5.zip"
$tmp = Join-Path $root "build\bepinex-runtime-refs"
Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $tmp
New-Item -ItemType Directory -Force -Path $tmp | Out-Null
Add-Type -AssemblyName System.IO.Compression.FileSystem
[System.IO.Compression.ZipFile]::ExtractToDirectory($bepZip, $tmp)

$bepDll = Join-Path $tmp "BepInEx\core\BepInEx.dll"
$harmonyDll = Join-Path $tmp "BepInEx\core\0Harmony.dll"
$outDll = Join-Path $root "resources\runtime\BazaarSkinManager.Runtime.dll"
$metaPath = Join-Path $root "resources\runtime\runtime-build.json"

$csFiles = @(Get-ChildItem -LiteralPath $srcDir -Filter "*.cs" -File | Sort-Object Name | ForEach-Object { $_.FullName })
$cscArgs = @(
    "/nologo",
    "/noconfig",
    "/nostdlib",
    "/target:library",
    "/optimize+",
    "/nowarn:0649",
    "/out:$outDll"
)
foreach ($r in $refs) {
    $cscArgs += "/r:$r"
}
$cscArgs += "/r:$bepDll"
$cscArgs += "/r:$harmonyDll"
$cscArgs += $csFiles

& $csc @cscArgs
if ($LASTEXITCODE -ne 0) {
    throw "csc.exe compilation of BazaarSkinManager.Runtime failed with exit code $LASTEXITCODE"
}

Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $tmp
$info = Get-Item -LiteralPath $outDll
$hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $outDll).Hash.ToLowerInvariant()

$metadata = [ordered]@{
    schema_version = 1
    component = "runtime-adapter"
    version = $Version
    executable = "BazaarSkinManager.Runtime.dll"
    sha256 = $hash
    bytes = $info.Length
}
$metadata | ConvertTo-Json -Depth 3 | Set-Content -LiteralPath $metaPath -Encoding utf8

Write-Host "Compiled: $outDll ($($info.Length) bytes)"
Write-Host "SHA256: $hash"
