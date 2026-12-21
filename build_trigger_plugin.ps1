$ErrorActionPreference = "Stop"
$root = [IO.Path]::GetFullPath((Split-Path -Parent $MyInvocation.MyCommand.Path))
$csc = "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if (-not (Test-Path -LiteralPath $csc)) {
    throw "csc.exe not found: $csc"
}

$managed = "D:\Steam\steamapps\common\The Bazaar\TheBazaar_Data\Managed"
$unityCore = Join-Path $managed "UnityEngine.CoreModule.dll"
$unityEngine = Join-Path $managed "UnityEngine.dll"
$unitySpriteMask = Join-Path $managed "UnityEngine.SpriteMaskModule.dll"
$spineCsharp = Join-Path $managed "spine-csharp.dll"
$spineUnity = Join-Path $managed "spine-unity.dll"
foreach ($f in @($unityCore, $unityEngine, $unitySpriteMask, $spineCsharp, $spineUnity)) {
    if (-not (Test-Path -LiteralPath $f)) {
        throw "Missing Unity/Spine reference DLL: $f"
    }
}

$bepZip = Join-Path $root "resources\bepinex\BepInEx_win_x64_5.4.23.5.zip"
$tmp = Join-Path $root "build\bepinex-refs"
Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $tmp
New-Item -ItemType Directory -Force -Path $tmp | Out-Null
Add-Type -AssemblyName System.IO.Compression.FileSystem
[System.IO.Compression.ZipFile]::ExtractToDirectory($bepZip, $tmp)

$bepDll = Join-Path $tmp "BepInEx\core\BepInEx.dll"
$harmonyDll = Join-Path $tmp "BepInEx\core\0Harmony.dll"
$srcDir = Join-Path $root "src\BazaarSpineTrigger"
$csFiles = @(Get-ChildItem -LiteralPath $srcDir -Filter "*.cs" -File | Sort-Object Name | ForEach-Object { $_.FullName })
if ($csFiles.Count -eq 0) {
    throw "No C# source files found under $srcDir"
}
$outDll = Join-Path $root "resources\runtime\BazaarSpineTrigger.dll"

$mscorlib = Join-Path $managed "mscorlib.dll"
$netstandard = Join-Path $managed "netstandard.dll"
$sysDll = Join-Path $managed "System.dll"
$sysCoreDll = Join-Path $managed "System.Core.dll"

$cscArgs = @(
    "/nologo",
    "/noconfig",
    "/nostdlib",
    "/target:library",
    "/optimize+",
    "/out:$outDll",
    "/r:$mscorlib",
    "/r:$netstandard",
    "/r:$sysDll",
    "/r:$sysCoreDll",
    "/r:$bepDll",
    "/r:$harmonyDll",
    "/r:$unityEngine",
    "/r:$unityCore",
    "/r:$unitySpriteMask",
    "/r:$spineCsharp",
    "/r:$spineUnity"
) + $csFiles

& $csc @cscArgs

if ($LASTEXITCODE -ne 0) {
    throw "csc.exe compilation failed with exit code $LASTEXITCODE"
}

Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $tmp
$info = Get-Item -LiteralPath $outDll
$hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $outDll).Hash.ToLowerInvariant()
Write-Host "Compiled: $outDll ($($info.Length) bytes)"
Write-Host "SHA256: $hash"
