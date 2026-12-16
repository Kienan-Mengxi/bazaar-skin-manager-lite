param(
    [string]$Version = ""
)

$ErrorActionPreference = "Stop"
$root = [IO.Path]::GetFullPath((Split-Path -Parent $MyInvocation.MyCommand.Path))
$python = Join-Path $root ".venv\Scripts\python.exe"
$entry = Join-Path $root "app.py"
$distDir = Join-Path $root "dist"
$workDir = Join-Path $root "build\pyinstaller"
$specDir = Join-Path $root "build\spec"

if (-not (Test-Path -LiteralPath $python)) {
    throw "Missing virtual environment: $python"
}

if ([string]::IsNullOrWhiteSpace($Version)) {
    $Version = (& $python -c "import sys; sys.path.insert(0, r'$root\core'); import updater; print(updater.APP_VERSION)").Trim()
}
$cleanVersion = $Version.Trim().TrimStart("v", "V")
if ([string]::IsNullOrWhiteSpace($cleanVersion)) {
    throw "Could not determine valid version string."
}
$exeBaseName = "BazaarSkinManagerLite-v$cleanVersion"

$sitePackages = (& $python -c "import sysconfig; print(sysconfig.get_paths()['purelib'])").Trim()
$fmodDll = Join-Path $sitePackages "fmod_toolkit\libfmod\Windows\x64\fmod.dll"
if (-not (Test-Path -LiteralPath $fmodDll)) {
    throw "Missing fmod.dll required by UnityPy: $fmodDll"
}
$iconFile = Join-Path $root "resources\app.ico"
if (-not (Test-Path -LiteralPath $iconFile)) {
    throw "Missing icon file: $iconFile"
}

New-Item -ItemType Directory -Force -Path $distDir, $workDir, $specDir | Out-Null

& $python -m PyInstaller `
    --noconfirm `
    --clean `
    --onefile `
    --windowed `
    --icon "$iconFile" `
    --name "$exeBaseName" `
    --distpath $distDir `
    --workpath $workDir `
    --specpath $specDir `
    --paths "$root" `
    --paths "$root\core" `
    --collect-all customtkinter `
    --collect-all tkinterdnd2 `
    --collect-all UnityPy `
    --collect-all archspec `
    --hidden-import paths `
    --hidden-import app_logging `
    --hidden-import core.app_logging `
    --hidden-import adapter_registry `
    --hidden-import native_skins `
    --hidden-import core.native_skins `
    --hidden-import unity_bundle_texture_patch `
    --hidden-import bazaar_skin_manager `
    --hidden-import bepinex_bootstrap `
    --hidden-import core.bepinex_bootstrap `
    --hidden-import catalog_patcher `
    --hidden-import core.catalog_patcher `
    --hidden-import spine_manager_core `
    --hidden-import spine_runtime `
    --hidden-import spine_gl_renderer `
    --hidden-import core.spine_runtime `
    --hidden-import core.spine_gl_renderer `
    --hidden-import spine_static_preview `
    --hidden-import mod_studio_core `
    --hidden-import portrait_frame `
    --hidden-import portrait_3d_generator `
    --hidden-import core.portrait_3d_generator `
    --hidden-import voice_catalog `
    --hidden-import core.voice_catalog `
    --hidden-import lite_service `
    --hidden-import single_instance `
    --hidden-import core.single_instance `
    --hidden-import skin_store `
    --hidden-import core.skin_store `
    --hidden-import updater `
    --hidden-import core.updater `
    --hidden-import ui `
    --hidden-import ui.theme `
    --hidden-import ui.card_render `
    --hidden-import ui.animations `
    --hidden-import ui.confirm_dialog `
    --hidden-import ui.drag_controller `
    --hidden-import ui.hero_roster_panel `
    --hidden-import ui.settings_dialog `
    --hidden-import ui.skin_store_dialog `
    --hidden-import ui.native_skin_picker `
    --hidden-import ui.update_dialog `
    --add-binary "$fmodDll;fmod_toolkit\libfmod\Windows\x64" `
    --add-data "$root\resources;resources" `
    $entry

if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller build failed with exit code $LASTEXITCODE"
}

$exe = Join-Path $distDir "$exeBaseName.exe"
# Remove superseded local manager EXEs so dist/ stays canonical
Get-ChildItem -LiteralPath $distDir -File -Filter "*.exe" -ErrorAction SilentlyContinue | Where-Object {
    $_.FullName -ne $exe -and (
        $_.Name -eq "大巴扎Mod皮肤管理器.exe" -or
        $_.Name -match "^BazaarSkinManagerLite-v?\d+(\.\d+)+\.exe$"
    )
} | Remove-Item -Force -ErrorAction SilentlyContinue
$info = Get-Item -LiteralPath $exe
$hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $exe).Hash.ToLowerInvariant()
Write-Host "Built: $exe ($([math]::Round($info.Length / 1MB, 2)) MB)"
Write-Host "SHA256: $hash"
