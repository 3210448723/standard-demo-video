param()

$ErrorActionPreference = "Stop"
$SkillRoot = Split-Path -Parent $PSScriptRoot
$FontDir = Join-Path $SkillRoot "assets\fonts"
$TargetDir = Join-Path $env:LOCALAPPDATA "Microsoft\Windows\Fonts"
$RegPath = "HKCU:\Software\Microsoft\Windows NT\CurrentVersion\Fonts"
New-Item -ItemType Directory -Force -Path $TargetDir | Out-Null
New-Item -Path $RegPath -Force | Out-Null

$Fonts = @(
    @{ File = "NotoSansCJKsc-Regular.otf"; Name = "Noto Sans CJK SC Regular (OpenType)" },
    @{ File = "NotoSansCJKsc-Bold.otf"; Name = "Noto Sans CJK SC Bold (OpenType)" }
)

foreach ($Font in $Fonts) {
    $Source = Join-Path $FontDir $Font.File
    if (-not (Test-Path -LiteralPath $Source)) {
        throw "Font file missing: $Source"
    }
    $Target = Join-Path $TargetDir $Font.File
    Copy-Item -LiteralPath $Source -Destination $Target -Force
    New-ItemProperty -Path $RegPath -Name $Font.Name -Value $Target -PropertyType String -Force | Out-Null
    Add-Type -Namespace DemoVideo -Name NativeFonts -MemberDefinition @"
[System.Runtime.InteropServices.DllImport("gdi32.dll", CharSet=System.Runtime.InteropServices.CharSet.Unicode)]
public static extern int AddFontResourceEx(string lpszFilename, uint fl, System.IntPtr pdv);
"@ -ErrorAction SilentlyContinue
    [DemoVideo.NativeFonts]::AddFontResourceEx($Target, 0, [IntPtr]::Zero) | Out-Null
}

Write-Host "Noto Sans CJK SC installed for the current Windows user. Restart JianyingPro if it is already running."
