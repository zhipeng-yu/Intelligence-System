# Optional Windows PowerShell 5.1 helper. Only sanitized PNG bytes enter via stdin.
# Never accept a path or run text from the picture. Coordinates refer to those pixels.
$ErrorActionPreference = 'Stop'
try {
    $source = [Console]::OpenStandardInput()
    $buffer = [byte[]]::new(65536)
    $png = [IO.MemoryStream]::new()
    while (($count = $source.Read($buffer, 0, $buffer.Length)) -gt 0) {
        if ($png.Length + $count -gt 20MB) { exit 2 }
        $png.Write($buffer, 0, $count)
    }
    # Reject other codecs and oversized dimensions before allocating a bitmap.
    $header = $png.GetBuffer()
    if ($png.Length -lt 33 -or
        [BitConverter]::ToString($header, 0, 16) -ne '89-50-4E-47-0D-0A-1A-0A-00-00-00-0D-49-48-44-52') { exit 2 }
    foreach ($offset in 16, 20) {
        $size = [Net.IPAddress]::NetworkToHostOrder([BitConverter]::ToInt32($header, $offset))
        if ($size -lt 1 -or $size -gt 2000) { exit 2 }
    }
    $png.Position = 0
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    $asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
            $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
    }
    function Wait-OcrOperation($operation, [Type]$resultType) {
        $task = $asTask.MakeGenericMethod($resultType).Invoke($null, @($operation))
        $task.GetAwaiter().GetResult()
    }
    $locale = [Windows.Globalization.Language,Windows.Foundation,ContentType=WindowsRuntime]::new('zh-Hans-CN')
    $engine = [Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]::TryCreateFromLanguage($locale)
    if (-not $engine) { exit 2 }
    $stream = [IO.WindowsRuntimeStreamExtensions]::AsRandomAccessStream($png)
    $decoderType = [Windows.Graphics.Imaging.BitmapDecoder,Windows.Foundation,ContentType=WindowsRuntime]
    $decoder = Wait-OcrOperation ($decoderType::CreateAsync($decoderType::PngDecoderId, $stream)) $decoderType
    $bitmap = Wait-OcrOperation ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap,Windows.Foundation,ContentType=WindowsRuntime])
    $result = Wait-OcrOperation ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult,Windows.Foundation,ContentType=WindowsRuntime])
    $lines = @(
        foreach ($line in $result.Lines) {
            if (-not $line.Words.Count -or -not $line.Text.Trim()) { continue }
            $left, $top, $right, $bottom = $bitmap.PixelWidth, $bitmap.PixelHeight, 0, 0
            foreach ($word in $line.Words) {
                $rect = $word.BoundingRect
                $left = [Math]::Min($left, [Math]::Floor($rect.X))
                $top = [Math]::Min($top, [Math]::Floor($rect.Y))
                $right = [Math]::Max($right, [Math]::Ceiling($rect.X + $rect.Width))
                $bottom = [Math]::Max($bottom, [Math]::Ceiling($rect.Y + $rect.Height))
            }
            # Chinese OCR may separate each character with spaces, even within a number.
            $text = $line.Text -replace '(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])', ''
            $text = $text -replace '(?<=[0-9:\uff1a])\s+(?=[0-9:\uff1a])', ''
            @{ text = $text.Substring(0, [Math]::Min(256, $text.Length))
               box = [int[]]@($left, $top, ($right - $left), ($bottom - $top)) }
        }
    )
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
    [Console]::Write((ConvertTo-Json -InputObject @($lines | Select-Object -First 200) -Depth 4 -Compress))
} catch {
    exit 2
}
