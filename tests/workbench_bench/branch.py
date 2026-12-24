"""Fixed local Responses covering exact history, tool input and output."""
from tests.workbench_native_fixture import answer
from tests.workbench_bench.host_delivery import command


def branch(req):
    items = req["input"]
    questions = [part["text"].splitlines()[0] for msg in items if msg.get("role") == "user"
                 for part in msg["content"] if part.get("text", "").startswith("Q-")]
    marker = "/".join(questions) + " " + req["model"] + " " + req.get("reasoning", {}).get("effort", "")
    if not questions or questions[-1] not in ("Q-TWO", "Q-EDIT"):
        return answer(marker or "missing")
    if items[-1]["type"] != "custom_tool_call_output":
        return command("""
$files = Get-ChildItem -LiteralPath in -Filter '*.txt' | Sort-Object Name
$values = ($files | Where-Object Name -ne '000000.txt' | ForEach-Object { Get-Content -Raw -LiteralPath $_.FullName }) -join ','
if ($values -eq 'first-data,second-data') {
  Set-Content -LiteralPath result.txt -Value $values -NoNewline -Encoding ascii
  Write-Output 'FILES-CHECKED'
}
""")
    if "FILES-CHECKED" not in str(items[-1]["output"]):
        return answer("文件内容不匹配")
    return answer(marker + "\n\n[下载结果](result.txt)")
