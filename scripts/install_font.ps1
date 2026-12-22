param()

$ErrorActionPreference = "Stop"

Write-Error @"
Noto Sans CJK is a reference-only asset and is NOT the locked master font.
Master T1/H1/T2/H3/T3 styles use Jianying's bundled system font
(Resources\Font\SystemFont\zh-hans.ttf) or the Windows Microsoft YaHei
(msyh.ttc) fallback. Do not install Noto to replace or modify the master font.
No changes were made.
"@
exit 1
