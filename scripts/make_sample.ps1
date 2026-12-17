# Builds a synthetic ~1 minute "interview" (3 speakers) for the M0 spike.
# Voices: David = Experimenter 1, Zira = Experimenter 2, Zira pitched up = "child" participant.
# Output: samples/sample_interview.mp4 (H.264 + AAC, grey video) and .wav
param([string]$OutDir = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot "..\samples")))

$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Speech
New-Item -ItemType Directory -Force $OutDir | Out-Null
$tmp = Join-Path $OutDir "_parts"
New-Item -ItemType Directory -Force $tmp | Out-Null

$lines = @(
    @("E1", "Hi there. Thanks for coming in today. Can you tell me your name?"),
    @("P",  "My name is Lily."),
    @("E1", "And how old are you, Lily?"),
    @("P",  "I am six. Six and a half."),
    @("E2", "Great. Now, what is your favourite animal?"),
    @("P",  "A dog. Because dogs are fluffy and they play with you."),
    @("E1", "What do you do when you feel sad?"),
    @("P",  "I go to my mum and she gives me a hug."),
    @("E2", "Who is your best friend at school?"),
    @("P",  "Um, Noah. And sometimes Emma."),
    @("E1", "Thank you, that is all the questions for today.")
)

$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
$list = Join-Path $tmp "list.txt"
Remove-Item $list -ErrorAction SilentlyContinue
$i = 0
foreach ($l in $lines) {
    $role, $text = $l
    $raw = Join-Path $tmp ("{0:D2}_raw.wav" -f $i)
    $part = Join-Path $tmp ("{0:D2}.wav" -f $i)
    $synth.SelectVoice($(if ($role -eq "E1") { "Microsoft David Desktop" } else { "Microsoft Zira Desktop" }))
    $synth.Rate = $(if ($role -eq "P") { 1 } else { 0 })
    $synth.SetOutputToWaveFile($raw)
    $synth.Speak($text)
    $synth.SetOutputToNull()
    # Child voice: raise pitch ~30%; everything resampled to 16 kHz mono, 0.7 s pause after each turn.
    $af = if ($role -eq "P") { "asetrate=22050*1.3,aresample=16000,atempo=0.9,apad=pad_dur=0.7" } else { "aresample=16000,apad=pad_dur=0.7" }
    ffmpeg -y -loglevel error -i $raw -af $af -ac 1 -ar 16000 $part
    # Relative name: ffmpeg resolves it next to list.txt, avoiding non-ASCII path issues.
    "file '{0:D2}.wav'" -f $i | Out-File -Append -Encoding ascii $list
    $i++
}
$synth.Dispose()

$wav = Join-Path $OutDir "sample_interview.wav"
$mp4 = Join-Path $OutDir "sample_interview.mp4"
ffmpeg -y -loglevel error -f concat -safe 0 -i $list -c:a pcm_s16le $wav
ffmpeg -y -loglevel error -f lavfi -i "color=c=gray:s=640x360:r=25" -i $wav -shortest -c:v libx264 -pix_fmt yuv420p -c:a aac -b:a 128k $mp4
Remove-Item -Recurse -Force $tmp
ffprobe -v error -show_entries format=duration -of default=nw=1 $mp4
Write-Host "Wrote $mp4"
