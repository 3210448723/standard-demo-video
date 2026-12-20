param(
    [Parameter(Mandatory=$true)]
    [ValidateSet("list", "synthesize")]
    [string]$Mode,
    [string]$InputTextFile = "",
    [string]$OutputFile = "",
    [string]$VoiceName = "",
    [int]$Rate = 0,
    [int]$Volume = 100
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Speech

$Synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
try {
    if ($Mode -eq "list") {
        $Rows = @()
        foreach ($Item in $Synth.GetInstalledVoices()) {
            if ($Item.Enabled) {
                $Info = $Item.VoiceInfo
                $Rows += [pscustomobject]@{
                    name = $Info.Name
                    culture = $Info.Culture.Name
                    gender = $Info.Gender.ToString()
                    age = $Info.Age.ToString()
                }
            }
        }
        $Rows | ConvertTo-Json -Depth 4
        exit 0
    }

    if (-not (Test-Path -LiteralPath $InputTextFile)) {
        throw "Input text file not found: $InputTextFile"
    }
    if (-not $OutputFile) {
        throw "OutputFile is required"
    }
    $Text = [System.IO.File]::ReadAllText($InputTextFile, [System.Text.Encoding]::UTF8).Trim()
    if (-not $Text) {
        throw "Input text is empty"
    }
    if ($VoiceName) {
        $Synth.SelectVoice($VoiceName)
    }
    if ($Rate -lt -10 -or $Rate -gt 10) {
        throw "Rate must be between -10 and 10"
    }
    if ($Volume -lt 0 -or $Volume -gt 100) {
        throw "Volume must be between 0 and 100"
    }
    $Synth.Rate = $Rate
    $Synth.Volume = $Volume
    $OutDir = Split-Path -Parent $OutputFile
    if ($OutDir -and -not (Test-Path -LiteralPath $OutDir)) {
        New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
    }
    $Synth.SetOutputToWaveFile($OutputFile)
    $Synth.Speak($Text)
    $Synth.SetOutputToNull()
    Write-Output "OK"
}
finally {
    $Synth.Dispose()
}
