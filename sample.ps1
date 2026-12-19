param([switch]$Scene, [switch]$Dialogue)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Media.SpeechSynthesis.SpeechSynthesizer,Windows.Media.SpeechSynthesis,ContentType=WindowsRuntime]
$null = [Windows.Media.SpeechSynthesis.SpeechSynthesisStream,Windows.Media.SpeechSynthesis,ContentType=WindowsRuntime]
$synth = [Windows.Media.SpeechSynthesis.SpeechSynthesizer]::new()
$synth.Voice = [Windows.Media.SpeechSynthesis.SpeechSynthesizer]::AllVoices | Where-Object Language -Like 'fr-*' | Select-Object -First 1
$synth.Voice.DisplayName
$text = "Bonjour, je voudrais deux billets pour Paris, s'il vous pla$([char]0xee)t."
$filename = "test_fr.wav"
if ($Scene) {
    $text = "La nuit, il va faire peur au fermier du coin. Pour $([char]0xe7)a, il a fait un trou dans le mur."
    $filename = "test_scene.wav"
}
if ($Dialogue) {
    $text = "Mais voil$([char]0xe0) notre nouvelle t$([char]0xea)te de Turc ! Alors ? T'as bien travaill$([char]0xe9) ? T'as bien cir$([char]0xe9) nos bottes ? Tu t'es bien appliqu$([char]0xe9) ? Eh ben maintenant, on y va !"
    $filename = "test_dialogue.wav"
}
$operation = $synth.SynthesizeTextToStreamAsync($text)
$method = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Length -eq 1 -and $_.GetGenericArguments().Count -eq 1 } | Select-Object -First 1
$task = $method.MakeGenericMethod([Windows.Media.SpeechSynthesis.SpeechSynthesisStream]).Invoke($null,@($operation))
$stream = [System.IO.WindowsRuntimeStreamExtensions]::AsStreamForRead($task.GetAwaiter().GetResult())
$file = [System.IO.File]::Create("$PSScriptRoot\$filename")
try { $stream.CopyTo($file) } finally { $file.Close(); $stream.Close(); $synth.Dispose() }
