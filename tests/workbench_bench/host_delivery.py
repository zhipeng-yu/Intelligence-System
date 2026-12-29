"""Fixed tool requests for the optional end-to-end Windows host acceptance."""
import json
from threading import Barrier, BrokenBarrierError

from tests.workbench_native_fixture import answer, code


def command(script):
    return code('// @exec: {"yield_time_ms": 60000}\ntext(await tools.exec_command(' +
                json.dumps(dict(cmd=script, yield_time_ms=30000)) + '))')


def batch():
    # All eight signed servers must reach Responses in parallel. No content
    # from the preview site is ever inserted into an executable string.
    started = Barrier(8, timeout=60)

    def reply(req):
        last = req["input"][-1]
        if last["type"] == "custom_tool_call_output":
            ok = all(s in str(last["output"]) for s in ("PS-OK", "CMD-OK", "NODE-OK", "PY-OK"))
            return answer("八路执行通过" if ok else "命令失败")
        try:
            started.wait()
        except BrokenBarrierError:
            return answer("并发不足")
        return command("""Write-Output 'PS-OK'
cmd.exe /c echo CMD-OK
node -e "console.log('NODE-OK')"
python -c "print('PY-OK')" """)
    return reply


OFFICE = """from pathlib import Path
import docx, openpyxl, pptx, pymupdf, zipfile
from PIL import Image
import cv2, numpy as np
from scipy.io import wavfile
source, = Path('in').glob('*.txt')
assert source.read_bytes().strip() == b'18,24'
a, b = map(int, source.read_text().split(','))
p = Path('out')
p.mkdir(exist_ok=True)
word = docx.Document()
word.add_heading('Class totals', 1)
word.add_paragraph(str(a+b))
word.save(p/'report.docx')
book = openpyxl.Workbook()
book.active.append([a,b,'=SUM(A1:B1)'])
book.save(p/'totals.xlsx')
slides = pptx.Presentation()
slides.slides.add_slide(slides.slide_layouts[0]).shapes.title.text = 'Total: ' + str(a+b)
slides.save(p/'class.pptx')
pdf = pymupdf.open()
pdf.new_page().insert_text((70,90), 'Total: ' + str(a+b))
pdf.save(p/'handout.pdf')
pdf[0].get_pixmap().save(p/'page.png')
assert Image.open(p/'page.png').width > 500
checks = Path('checks')
checks.mkdir(exist_ok=True)
for i in range(5):
    Image.new('RGB', (240+i*10, 150), (40+i*36, 115, 190-i*28)).save(checks/f'{i}.png')
audio, = Path('in').glob('*.wav')
rate, samples = wavfile.read(audio)
assert rate == 44100 and samples.size
(p/'sample.wav').write_bytes(audio.read_bytes())
video = cv2.VideoWriter('chart.mp4',cv2.VideoWriter_fourcc(*'mp4v'),10,(320,180))
for n in range(10):
    frame = np.full((180,320,3),245,dtype=np.uint8)
    cv2.rectangle(frame,(10,80),(10+(n+1)*20,110),(170,105,45),-1)
    video.write(frame)
video.release()
reader = cv2.VideoCapture('chart.mp4')
assert reader.read()[0] and reader.get(cv2.CAP_PROP_FRAME_COUNT)==10
reader.release()
import imageio_ffmpeg, subprocess
subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), '-loglevel','error','-y','-i','chart.mp4','-an',
    '-c:v','libx264','-pix_fmt','yuv420p','-movflags','+faststart',str(p/'chart.mp4')], check=True)
with zipfile.ZipFile(p/'media.zip','w') as archive:
    archive.write(p/'chart.mp4', 'chart.mp4')
    archive.writestr('audio.txt',f'{rate} Hz, {samples.size} samples')
print('DOCS-OK')
"""

BROWSER = r"""npm.cmd install --prefix . --no-audit --no-fund --fetch-retries=0 --fetch-timeout=12000 playwright-core@1.56.1
if ($LASTEXITCODE) {exit 1}
@'
const {chromium} = require('playwright-core');
(async () => {
  const browser = await chromium.launch({channel:'chrome',headless:true});
  try {
    const page = await browser.newPage();
    await page.setContent('<button onclick="this.innerText=6*7">Compute</button>');
    await page.getByRole('button').click();
    if (await page.locator('button').innerText() !== '42') throw Error();
    console.log('CHROME-OK');
  } finally {await browser.close()}
})();
'@ | node -"""


def delivery(req):
    last = req["input"][-1]
    if last["type"] != "custom_tool_call_output":
        return command("@'\n" + OFFICE + "\n'@ | python -X utf8 -")
    output = str(last["output"])
    if "DOCS-OK" in output:
        return code('// @exec: {"yield_time_ms": 60000}\n'
                    'for (let i=0;i<5;i++) image((await tools.view_image({path:"checks/"+i+".png"})).image_url);\n'
                    'text(await tools.exec_command(' + json.dumps(dict(cmd=BROWSER, yield_time_ms=30000)) + '))')
    if "CHROME-OK" not in output:
        return answer("固定回包未取得预期工具结果。")
    return answer("两班共 42 人。已核对文档、图片、音视频和浏览器操作。\n\n"
                  "[Word](out/report.docx) [Excel](out/totals.xlsx) [PPT](out/class.pptx) "
                  "[PDF](out/handout.pdf#page=1) [视频](out/chart.mp4) [音频原件](out/sample.wav) "
                  "[媒体](out/media.zip)\n\n![预览](out/page.png)")


def live(req):
    # The synthetic teacher can only choose a canned scenario.
    text = str(req["input"])
    if "QUEUED-FILE" in text:
        if req["input"][-1].get("type") == "custom_tool_call_output":
            return answer("下一轮附件已读取，成品已生成。" if "QUEUE-OK" in str(req["input"][-1]) else "附件未读取")
        return command("if (Get-ChildItem in/*.txt | Select-String -SimpleMatch 'NEXT-BYTES') { "
                       "Set-Content -Encoding ascii queued.html '<p>Next result</p>'; Write-Output QUEUE-OK }")
    if "RECOVER-DEMO" in text:
        if req["input"][-1].get("type") == "custom_tool_call_output":
            return answer("停止后工作目录已恢复" if "RECOVERED" in str(req["input"][-1]) else "未恢复")
        return command("if ((Test-Path node_modules/playwright-core) -and (Test-Path in/000000.txt)) { Write-Output RECOVERED }")
    if "STOP-DEMO" in text:
        return command("Start-Sleep -Seconds 30; Write-Output LATE")
    if "ACTUAL-CHROME" in text or "ADD-18" in text:
        if "CHANGE-42" in text and "ADD-18" in text:
            return answer("两次调整均已送达，改为 42。")
        return command("Start-Sleep -Seconds 2; Write-Output waiting")
    return command(BROWSER.replace("console.log('CHROME-OK');", """
    await page.evaluate(() => {
      document.body.style.cssText='display:grid;place-items:center;background:#eef6f4';
      document.querySelector('button').style.cssText='background:#145e55;border:none;border-radius:24px;font:72px sans-serif;color:white;padding:38px 88px';
    });
    await page.screenshot({path:'browser-preview.png'});
    console.log('ACTUAL-' + 'CHROME');
    await page.waitForTimeout(8000);"""))
