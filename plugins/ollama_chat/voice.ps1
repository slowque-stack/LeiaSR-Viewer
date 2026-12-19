# The voice side of AI search, with what Windows has built in (System.Speech): nothing to install, nothing sent away.
# voice.py starts it with Windows PowerShell:
#
#   -Mode speak    reads text (UTF-8) from stdin to its end, and says it. End the process to stop it.
#   -Mode listen   writes what it hears as lines of JSON (UTF-8), until a line comes on stdin or it was quiet for
#                  -Quiet seconds:
#                    {"ready": "en-US"}   {"part": "words so far"}   {"text": "a finished phrase"}   {"end": "quiet"}
#
# Both write {"error": "..."} when it can't be done. -Wav reads or writes a sound file instead of the microphone
# or the loudspeakers, for tests.
param(
    [ValidateSet("speak", "listen")][string]$Mode = "speak",
    [string]$Voice = "",      # part of a voice's name; empty: Windows' own choice
    [int]$Rate = 0,           # -10 (slow) to 10 (fast)
    [string]$Language = "",   # of the prompts, such as en-US or de; empty: Windows' own
    [double]$Quiet = 6,
    [string]$Wav = ""
)
$ErrorActionPreference = "Stop"
$utf8 = New-Object System.Text.UTF8Encoding $false
$out = New-Object System.IO.StreamWriter ([Console]::OpenStandardOutput()), $utf8
$in = New-Object System.IO.StreamReader ([Console]::OpenStandardInput()), $utf8
function Write-Message($m) { $out.WriteLine((ConvertTo-Json $m -Compress)); $out.Flush() }

try {
    Add-Type -AssemblyName System.Speech
    if ($Mode -eq "speak") {
        $text = $in.ReadToEnd()
        $s = New-Object System.Speech.Synthesis.SpeechSynthesizer
        if ($Voice) {
            $all = @($s.GetInstalledVoices() | Where-Object { $_.Enabled } | ForEach-Object { $_.VoiceInfo.Name })
            $hit = $all | Where-Object { $_.IndexOf($Voice, [StringComparison]::OrdinalIgnoreCase) -ge 0 } | Select-Object -First 1
            if (-not $hit) { throw "There is no voice named '$Voice'. Windows has: $($all -join ', ')." }
            $s.SelectVoice($hit)
        }
        $s.Rate = [Math]::Max(-10, [Math]::Min(10, $Rate))
        if ($Wav) { $s.SetOutputToWaveFile($Wav) } else { $s.SetOutputToDefaultAudioDevice() }
        $s.Speak($text)
        $s.Dispose()
        exit 0
    }

    $have = @([System.Speech.Recognition.SpeechRecognitionEngine]::InstalledRecognizers())
    if (-not $have) { throw "Windows has no speech recognition installed. Add it in Windows' Settings, under Time & language, Speech." }
    $want = if ($Language) { $Language } else { (Get-UICulture).Name }
    $pick = $have | Where-Object { $_.Culture.Name -eq $want } | Select-Object -First 1
    if (-not $pick) { $pick = $have | Where-Object { $_.Culture.Name.Split("-")[0] -eq $want.Split("-")[0] } | Select-Object -First 1 }
    if (-not $pick) {
        if ($Language) { throw "Windows can't recognize speech in '$Language'. It has: $(($have | ForEach-Object { $_.Culture.Name }) -join ', ')." }
        $pick = $have[0]
    }
    $e = New-Object System.Speech.Recognition.SpeechRecognitionEngine $pick
    $e.LoadGrammar((New-Object System.Speech.Recognition.DictationGrammar))
    $e.EndSilenceTimeout = [TimeSpan]::FromSeconds(0.7)
    if ($Wav) { $e.SetInputToWaveFile($Wav) }
    else {
        try { $e.SetInputToDefaultAudioDevice() }
        catch { throw "No microphone can be used. Connect one, and allow desktop apps to use it in Windows' Settings, under Privacy & security, Microphone." }
    }
    Register-ObjectEvent $e SpeechHypothesized -SourceIdentifier part
    Register-ObjectEvent $e SpeechRecognized -SourceIdentifier text
    Register-ObjectEvent $e RecognizeCompleted -SourceIdentifier completed
    $e.RecognizeAsync([System.Speech.Recognition.RecognizeMode]::Multiple)
    Write-Message @{ ready = $pick.Culture.Name }
    $stop = $in.ReadLineAsync()
    $heard = [DateTime]::UtcNow
    $why = ""
    while ($true) {
        $ev = Wait-Event -Timeout 1
        if ($ev) {
            Remove-Event -EventIdentifier $ev.EventIdentifier
            $a = $ev.SourceEventArgs
            if ($ev.SourceIdentifier -eq "completed") {
                if ($a.Error) { throw $a.Error }
                if (-not $why) { $why = "input" }
                break
            }
            $heard = [DateTime]::UtcNow
            Write-Message @{ $ev.SourceIdentifier = $a.Result.Text }
        }
        if (-not $why) {
            if ($stop.IsCompleted) { $why = "asked" }
            elseif (([DateTime]::UtcNow - $heard).TotalSeconds -gt $Quiet) { $why = "quiet" }
            if ($why) { $e.RecognizeAsyncStop() }  # what is being said now is still heard to its end
        }
    }
    Write-Message @{ end = $why }
    exit 0
}
catch {
    Write-Message @{ error = "$($_.Exception.Message)" }
    exit 1
}
