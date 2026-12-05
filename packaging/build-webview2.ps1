param([string]$SdkDirectory)
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot
$output = Join-Path $root 'build/webview2'
New-Item -ItemType Directory -Force -Path $output | Out-Null
if (!$SdkDirectory) {
    $packages = Join-Path $root 'build/webview2-sdk'
    $version = '1.0.3537.50'
    nuget install Microsoft.Web.WebView2 -Version $version -Source https://api.nuget.org/v3/index.json -OutputDirectory $packages -NonInteractive
    if ($LASTEXITCODE -ne 0) { throw 'Téléchargement du SDK WebView2 impossible.' }
    $SdkDirectory = Join-Path $packages "Microsoft.Web.WebView2.$version"
}
foreach ($dll in 'Microsoft.Web.WebView2.Core.dll', 'Microsoft.Web.WebView2.WinForms.dll') {
    Copy-Item -LiteralPath (Join-Path $SdkDirectory "lib/net462/$dll") -Destination $output
}
Copy-Item -LiteralPath (Join-Path $SdkDirectory 'runtimes/win-x64/native/WebView2Loader.dll') -Destination $output
foreach ($notice in 'LICENSE.txt', 'NOTICE.txt') {
    Copy-Item -LiteralPath (Join-Path $SdkDirectory $notice) -Destination $output
}
Push-Location $output
try {
    & "$env:WINDIR/Microsoft.NET/Framework64/v4.0.30319/csc.exe" /nologo /target:exe /platform:x64 /out:UploadHost.exe ("/win32icon:" + (Join-Path $root "veldra_ui/icone.ico")) /r:Microsoft.Web.WebView2.Core.dll /r:Microsoft.Web.WebView2.WinForms.dll (Join-Path $PSScriptRoot 'UploadHost.cs')
    if ($LASTEXITCODE -ne 0) { throw 'Compilation de WebView2 impossible.' }
} finally {
    Pop-Location
}