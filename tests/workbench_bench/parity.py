"""Only fixed commands on synthetic data. No real model, task or account."""
import base64
import hashlib

from tests.workbench_bench.host_delivery import command
from tests.workbench_native_fixture import answer, question


def parity(req):
    items = req["input"]
    last = items[-1]
    output = str(last.get("output", ""))
    data = [part for msg in items if msg.get("role") == "user" for part in msg["content"]]
    prompts = [p.get("text") for p in data if p.get("text", "").startswith("CHECK-")]
    text = str(items)
    if not prompts or text.count("网页交付说明") != 1 or any("网页交付说明" in p.get("text", "") for p in data):
        return answer("unexpected context")
    current = prompts[-1]
    if current == "CHECK-ORIG01":
        if "VALUE37" not in text:
            return question(req)
        if "ADD91" not in text:
            return command("Start-Sleep -Seconds 2; Write-Output WAIT")
        return answer("first complete")
    if current == "CHECK-TWO02":
        return command("Start-Sleep -Seconds 30; Write-Output LATE")
    if current == "CHECK-RESUME01":
        expected = ["ORIG01", "VALUE37", "ADD91", "TWO02"]
        if not output:
            if not all(word in text for word in expected):
                return answer("missing in rollout: " + ",".join(word for word in expected if word not in text))
            return command("Get-Content -Raw -Encoding UTF8 -LiteralPath in/000000.txt")
        positions = [output.find(word) for word in expected]
        if min(positions) < 0 or positions != sorted(positions) or any(output.count(w) != 1 for w in expected):
            return answer("index mismatch " + str(positions))
        return answer("rollout and index OK")
    if current == "CHECK-IMAGES":
        return answer(" ".join(hashlib.sha256(base64.b64decode(p["image_url"].split(",")[1])).hexdigest()
                               for p in data if p["type"] == "input_image") or "no images")
    if current == "CHECK-FILES":
        if not output:
            return command("""New-Item -Type Directory -Path out -Force | Out-Null
Set-Content -Encoding ascii -LiteralPath out/report.txt -Value PASS -NoNewline
Set-Content -Encoding ascii -LiteralPath out/broken.pptx -Value corrupt
Set-Content -Encoding ascii -LiteralPath out/chart.svg -Value '<svg xmlns="http://www.w3.org/2000/svg" width="70" height="50"><circle cx="20" cy="20" r="10"/></svg>'
Set-Content -Encoding ascii -LiteralPath out/final.txt -Value FINAL -NoNewline
Set-Content -Encoding ascii -LiteralPath out/draft.txt -Value DRAFT
Write-Output CREATED""")
        return answer('    保留缩进\n[说明](out/report.txt) [矢量图](out/chart.svg) [缺失](lost.txt) '
                      '[损坏](out/broken.pptx)\n成品为 final.txt。\n:codex-file-citation{path="in/000001.txt" purpose="source"}')
    if current == "CHECK-LONG":
        return answer("文" * 60001)
    if current == "CHECK-EMOJI":
        return answer("文" * 59999 + "🙂")
    return answer("unexpected prompt")
