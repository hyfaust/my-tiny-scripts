# -*- coding: utf-8 -*-
"""
Mermaid SVG -> PNG 转换器（Edge / Chrome headless，CDP 精确裁剪，支持并行）

为什么用浏览器内核：
    Mermaid 导出的 SVG 把节点文字放在 <foreignObject>（内嵌 XHTML）里，
    并大量使用 CSS、feDropShadow、marker 箭头。ImageMagick(librsvg)、
    Inkscape、cairosvg 对它们支持不完整，必然丢中文 / 丢箭头。
    Chromium 内核（Edge / Chrome）正是这些 SVG 的原始渲染目标，保真度最高。

设计原则（v3）：
    1. SVG 原文一字不改，不做 XML 重新序列化，不改 viewBox、不去 width/height。
       浏览器按文件原样渲染，脚本只负责测量和裁剪。
    2. 视口宽度设为 viewBox 宽度，令 1 用户单位 = 1 CSS 像素，
       再用 CDP 的 getBoundingClientRect 测量内容真实包围盒。
    3. 用 Page.captureScreenshot 的 clip 参数按包围盒裁剪输出，
       避免旧方案里"改 viewBox / 改 CSS 尺寸"引起的 reflow 半成品、
       嵌套 <svg> 图标被拉伸、文字丢失等问题。
    4. deviceScaleFactor 控制输出倍率，clip.scale 固定 1，倍率语义唯一。

用法：
    python svg2png.py                     # 转换当前目录全部 .svg
    python svg2png.py -s 3                # 3 倍分辨率
    python svg2png.py -d <目录>            # 指定目录
    python svg2png.py -j 6                # 6 个并行
    python svg2png.py a.svg b.svg         # 只转指定文件
    python svg2png.py -m 10               # 内容四周留白 10 用户单位
"""
import argparse
import glob
import io
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

try:
    import websocket
except ImportError:
    sys.exit("缺少依赖，请先执行：pip install websocket-client")

EDGE_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]
DEFAULT_SCALE = 2.0
DEFAULT_JOBS = 4
MARGIN = 6           # 内容外扩（用户单位），兼容 marker 箭头尖、阴影、粗描边
EXTRA_VIEWPORT_H = 400  # 视口额外高度，避免内容在视口外无法绘制

MEASURE_JS = r"""
(function(){
  var svg = document.querySelector('svg');
  if (!svg) return JSON.stringify({err:'no-svg'});
  var sr = svg.getBoundingClientRect();
  if (!sr.width || !sr.height) return JSON.stringify({err:'zero-size'});
  var minX=1e9, minY=1e9, maxX=-1e9, maxY=-1e9, cnt=0;
  var skip = {style:1,defs:1,marker:1,clippath:1,lineargradient:1,
              radialgradient:1,pattern:1,filter:1,title:1,desc:1,metadata:1,
              mask:1,symbol:1,script:1};
  var all = svg.querySelectorAll('*');
  for (var i=0;i<all.length;i++){
    var el = all[i];
    if (skip[el.tagName.toLowerCase()]) continue;
    var r;
    try { r = el.getBoundingClientRect(); } catch(e){ continue; }
    if (!r) continue;
    if (r.width === 0 && r.height === 0) continue;
    var st = window.getComputedStyle(el);
    if (st && (st.display === 'none' || st.visibility === 'hidden')) continue;
    if (r.left < minX) minX = r.left;
    if (r.top < minY) minY = r.top;
    if (r.right > maxX) maxX = r.right;
    if (r.bottom > maxY) maxY = r.bottom;
    cnt++;
  }
  if (cnt === 0) return JSON.stringify({err:'empty-children'});
  return JSON.stringify({x:minX, y:minY, w:maxX-minX, h:maxY-minY,
                         elements:cnt,
                         svg:{w:sr.width, h:sr.height,
                              vb:svg.getAttribute('viewBox')}});
})()
"""

READY_JS = "document.readyState + '|' + (document.querySelector('svg') ? 'svg' : 'nosvg')"


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def find_browser():
    for p in EDGE_CANDIDATES:
        if os.path.isfile(p):
            return p
    sys.exit("未找到 Edge / Chrome，无法渲染。")


class CDP:
    """browser-level websocket + flatten session，避免 page websocket 断连。"""

    def __init__(self):
        self.n = 0
        self.ws = None
        self.session = None
        self.proc = None

    def connect(self, work_dir):
        exe = find_browser()
        port = free_port()
        self.proc = subprocess.Popen(
            [exe, "--headless=new", "--disable-gpu", "--no-sandbox",
             "--no-first-run", "--disable-extensions", "--hide-scrollbars",
             "--allow-file-access-from-files", "--remote-allow-origins=*",
             "--font-render-hinting=none",
             "--force-color-profile=srgb",
             "--remote-debugging-port=%d" % port,
             "--user-data-dir=%s" % os.path.join(work_dir, "prof"),
             "--window-size=1200,800"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL)
        ver = None
        for _ in range(200):
            try:
                with urllib.request.urlopen(
                        "http://127.0.0.1:%d/json/version" % port, timeout=1) as r:
                    ver = json.load(r)
                break
            except Exception:
                time.sleep(0.2)
        if not ver:
            raise RuntimeError("浏览器调试端口未就绪")
        self.ws = websocket.create_connection(
            ver["webSocketDebuggerUrl"], timeout=60, suppress_origin=True,
            max_size=300 * 1024 * 1024)
        tid = self.send("Target.createTarget", {"url": "about:blank"})["targetId"]
        self.session = self.send("Target.attachToTarget",
                                 {"targetId": tid, "flatten": True})["sessionId"]
        self.send("Page.enable", session=True)
        self.send("Runtime.enable", session=True)

    def send(self, method, params=None, session=False):
        self.n += 1
        msg = {"id": self.n, "method": method, "params": params or {}}
        if session:
            msg["sessionId"] = self.session
        self.ws.send(json.dumps(msg))
        while True:
            try:
                d = json.loads(self.ws.recv())
            except Exception:
                continue
            if d.get("id") == self.n:
                if "error" in d:
                    raise RuntimeError("%s: %s" % (method, d["error"]))
                return d.get("result", {})

    def evaluate(self, expr):
        r = self.send("Runtime.evaluate",
                      {"expression": expr, "returnByValue": True,
                       "awaitPromise": True}, session=True)
        if r.get("exceptionDetails"):
            det = r["exceptionDetails"]
            desc = (det.get("exception", {}) or {}).get("description") \
                or det.get("text")
            raise RuntimeError("JS: " + str(desc).splitlines()[0])
        return r.get("result", {}).get("value")

    def close(self):
        try:
            self.ws.close()
        except Exception:
            pass
        try:
            self.proc.kill()
        except Exception:
            pass


def parse_viewbox(svg_text):
    m = re.search(r'<svg\b[^>]*?\bviewBox\s*=\s*["\']([^"\']+)["\']', svg_text)
    if not m:
        return None
    parts = re.split(r'[\s,]+', m.group(1).strip())
    try:
        v = [float(x) for x in parts[:4]]
    except ValueError:
        return None
    if len(v) < 4 or v[2] <= 0 or v[3] <= 0:
        return None
    return v


def parse_numeric_size(svg_text):
    w = re.search(r'<svg\b[^>]*?\bwidth\s*=\s*["\']([\d.]+)', svg_text)
    h = re.search(r'<svg\b[^>]*?\bheight\s*=\s*["\']([\d.]+)', svg_text)
    if w and h:
        return float(w.group(1)), float(h.group(1))
    return None


def build_html(svg_text, overflow_visible=False):
    """只加外层白色背景，SVG 原文一字不改。

    个别 Mermaid 图（info 等）既无 viewBox 也无 height，内容会溢出根 svg
    的默认 150px 高度被裁掉；此时只对根 svg（body>svg）放开 overflow，
    不触碰任何嵌套 svg。
    """
    extra = "body>svg{overflow:visible!important;}" if overflow_visible else ""
    return ("<!DOCTYPE html><html><head><meta charset='utf-8'>"
            "<style>html,body{margin:0;padding:0;background:#fff;"
            "overflow:hidden}" + extra + "</style></head><body>"
            + svg_text + "</body></html>")


def convert(cdp, svg_path, png_path, scale=DEFAULT_SCALE, margin=MARGIN):
    svg = io.open(svg_path, encoding="utf-8", errors="replace").read()
    vb = parse_viewbox(svg)
    fallback = False
    if vb:
        vx, vy, vw, vh = vb
    else:
        # 无 viewBox：用 width/height 属性，缺失则给足视口再按内容 bbox 裁剪
        fallback = True
        size = parse_numeric_size(svg)
        vx, vy = 0.0, 0.0
        vw, vh = (size if size else (1200.0, 800.0))

    work = tempfile.mkdtemp(prefix="s2p_")
    html_path = os.path.join(work, "page.html")
    with io.open(html_path, "w", encoding="utf-8") as f:
        f.write(build_html(svg, overflow_visible=fallback))

    # 视口宽 == viewBox 宽 -> svg(width:100%) 令 1 用户单位 == 1 CSS 像素
    vp_w = max(1, int(round(vw)))
    vp_h = max(1, int(round(vh)) + EXTRA_VIEWPORT_H)
    if fallback:
        vp_w = max(vp_w, 1200)
        vp_h = max(vp_h, 1200)
    cdp.send("Emulation.setDeviceMetricsOverride",
             {"width": vp_w, "height": vp_h,
              "deviceScaleFactor": scale, "mobile": False}, session=True)
    cdp.send("Page.navigate",
             {"url": "file:///" + html_path.replace("\\", "/")}, session=True)

    for _ in range(300):
        st = cdp.evaluate(READY_JS) or ""
        if st.startswith("complete") and st.endswith("svg"):
            break
        time.sleep(0.02)
    # 等两帧，确保首屏绘制完成再测量/截图
    cdp.evaluate("new Promise(function(r){requestAnimationFrame(function(){"
                 "requestAnimationFrame(function(){r(1)})})})")

    info = json.loads(cdp.evaluate(MEASURE_JS))
    if "err" in info:
        raise RuntimeError(info["err"])

    # clip 只能落在页面坐标系内，负坐标会被裁掉；内容贴边时收缩留白
    cx = max(0.0, info["x"] - margin)
    cy = max(0.0, info["y"] - margin)
    cw = info["x"] + info["w"] + margin - cx
    ch = info["y"] + info["h"] + margin - cy
    if cw <= 0 or ch <= 0:
        raise RuntimeError("内容包围盒为空")

    shot = cdp.send("Page.captureScreenshot",
                    {"format": "png", "fromSurface": True,
                     "captureBeyondViewport": True,
                     "clip": {"x": cx, "y": cy, "width": cw, "height": ch,
                              "scale": 1}}, session=True)
    import base64
    with open(png_path, "wb") as f:
        f.write(base64.b64decode(shot["data"]))

    return {"content": (round(info["x"], 1), round(info["y"], 1),
                        round(info["w"], 1), round(info["h"], 1)),
            "elements": info["elements"],
            "out": "%dx%d" % (int(cw * scale), int(ch * scale))}


def collect(args):
    if args.files:
        out = []
        for f in args.files:
            if os.path.isabs(f) or os.path.isfile(f):
                out.append(os.path.abspath(f))
            else:
                out.append(os.path.abspath(os.path.join(args.dir, f)))
        return [p for p in out if os.path.isfile(p)]
    return sorted(glob.glob(os.path.join(args.dir, "*.svg")))


def worker(files, args, results, lock):
    if not files:
        return
    work = tempfile.mkdtemp(prefix="s2p_w_")
    cdp = CDP()
    try:
        cdp.connect(work)
        for src in files:
            dst = os.path.splitext(src)[0] + ".png"
            name = os.path.basename(src)
            try:
                info = convert(cdp, src, dst, args.scale, args.margin)
                msg = ("OK   %s content=(%.1f,%.1f %.1fx%.1f) elems=%d out=%s"
                       % (name, info["content"][0], info["content"][1],
                          info["content"][2], info["content"][3],
                          info["elements"], info["out"]))
            except Exception as e:
                msg = "FAIL %s %s" % (name, e)
            with lock:
                results.append(msg)
                print(msg, flush=True)
    finally:
        cdp.close()


def main():
    ap = argparse.ArgumentParser(description="Mermaid SVG -> PNG（Edge/Chrome headless）")
    ap.add_argument("files", nargs="*", help="指定 SVG 文件（不填则整目录）")
    ap.add_argument("-d", "--dir", default=os.path.dirname(os.path.abspath(__file__)),
                    help="SVG 所在目录")
    ap.add_argument("-s", "--scale", type=float, default=DEFAULT_SCALE,
                    help="输出倍率，默认 2")
    ap.add_argument("-j", "--jobs", type=int, default=DEFAULT_JOBS,
                    help="并行数，默认 4")
    ap.add_argument("-m", "--margin", type=float, default=MARGIN,
                    help="内容四周留白（用户单位），默认 6")
    args = ap.parse_args()

    args.dir = os.path.abspath(args.dir)
    files = collect(args)
    if not files:
        sys.exit("没有找到要转换的 SVG 文件。")

    import threading
    jobs = max(1, min(args.jobs, len(files)))
    buckets = [[] for _ in range(jobs)]
    for i, f in enumerate(files):
        buckets[i % jobs].append(f)

    results = []
    lock = threading.Lock()
    threads = [threading.Thread(target=worker,
                               args=(buckets[i], args, results, lock))
               for i in range(jobs)]
    t0 = time.time()
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    ok = sum(1 for r in results if r.startswith("OK"))
    fail = len(results) - ok
    print("\n完成：成功 %d，失败 %d，耗时 %.1fs" % (ok, fail, time.time() - t0))
    if fail:
        for r in results:
            if r.startswith("FAIL"):
                print("  " + r)


if __name__ == "__main__":
    main()
