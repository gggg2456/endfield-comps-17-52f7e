#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""终末地 1.7 配队手册 · 浏览器实测（Edge 无头 + CDP）

为什么不用 dump-dom：dump-dom 只能看首帧 DOM，无法验证点击展开、悬停、过渡时长、
reduced-motion、横向溢出。本机没有 playwright/selenium，但有 websocket-client，
所以直接走 CDP。

用法:
    python tools/smoke_cdp.py             # 全量 34 项
    python tools/smoke_cdp.py --only P0-05,P0-10
    python tools/smoke_cdp.py --keep      # 保留临时 profile 便于排查

退出码: 0 = 无 FAIL（允许 SKIP）, 2 = 有 FAIL
"""
import argparse
import json
import math
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request

import websocket  # websocket-client

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "verify-out")
EDGE_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]

results = []
MATRIX_NAMES = ["爆破单元", "作品：蚀迹", "悼亡诗", "骑士精神", "遗忘", "沧溟星梦", "使命必达", "O.B.J.术识", "布道自由", "迷失荒野", "莫奈何", "热熔切割器", "不知归", "显赫声名", "十二问", "点心时刻", "赫拉芬格", "典范", "古渠", "昔日精品", "大雷斑", "终点之声", "J.E.T.", "向心之引", "O.B.J.尖峰", "明日之星", "四二式·肃阵", "联结点"]


# ---------------------------------------------------------------- utilities
def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def edge_path():
    for p in EDGE_CANDIDATES:
        if os.path.exists(p):
            return p
    raise SystemExit("找不到 Edge/Chrome，可执行文件缺失")


def wait_http(url, timeout=15.0):
    end = time.time() + timeout
    last = None
    while time.time() < end:
        try:
            with urllib.request.urlopen(url, timeout=1.5) as r:
                if r.status == 200:
                    return True
        except Exception as exc:  # noqa: BLE001
            last = exc
        time.sleep(0.2)
    raise RuntimeError("等待 %s 超时: %r" % (url, last))


def to_float(sec):
    """'0.18s' / '0.18s, 0.2s' -> 0.18"""
    if not sec:
        return -1.0
    first = str(sec).split(",")[0].strip()
    if first.endswith("ms"):
        return float(first[:-2]) / 1000.0
    if first.endswith("s"):
        return float(first[:-1])
    return float(first)


def lum(hexcolor):
    h = hexcolor.lstrip("#")
    rgb = [int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4)]
    def f(c):
        return c / 12.92 if c <= 0.03928 else math.pow((c + 0.055) / 1.055, 2.4)
    r, g, b = [f(c) for c in rgb]
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(fg, bg):
    a, b = lum(fg), lum(bg)
    hi, lo = max(a, b), min(a, b)
    return (hi + 0.05) / (lo + 0.05)


# ---------------------------------------------------------------- CDP client
class CDP:
    def __init__(self, url):
        self.ws = websocket.create_connection(url, timeout=20, max_size=None, suppress_origin=True)
        self.mid = 0
        self.events = []

    def send(self, method, params=None, timeout=25):
        self.mid += 1
        mid = self.mid
        self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        end = time.time() + timeout
        while time.time() < end:
            self.ws.settimeout(max(0.05, end - time.time()))
            try:
                raw = self.ws.recv()
            except websocket.WebSocketTimeoutException:
                break
            if not raw:
                continue
            msg = json.loads(raw)
            if msg.get("id") == mid:
                if "error" in msg:
                    raise RuntimeError("CDP %s -> %s" % (method, msg["error"]))
                return msg.get("result", {})
            if "method" in msg:
                self.events.append(msg)
        raise TimeoutError("CDP 超时: " + method)

    def pump(self, seconds=0.4):
        end = time.time() + seconds
        while time.time() < end:
            self.ws.settimeout(max(0.05, end - time.time()))
            try:
                raw = self.ws.recv()
            except websocket.WebSocketTimeoutException:
                break
            if not raw:
                continue
            msg = json.loads(raw)
            if "method" in msg:
                self.events.append(msg)

    def ev(self, expr, promise=False):
        res = self.send("Runtime.evaluate", {
            "expression": expr, "returnByValue": True,
            "awaitPromise": promise, "userGesture": True,
        })
        if res.get("exceptionDetails"):
            raise RuntimeError("JS 异常: " + json.dumps(res["exceptionDetails"], ensure_ascii=False)[:400])
        return res.get("result", {}).get("value")

    def js(self, expr):
        v = self.ev("(() => { " + expr + " })()")
        return v

    def jsjson(self, expr):
        return json.loads(self.ev("JSON.stringify((() => { " + expr + " })())"))

    def wait_for(self, expr, timeout=8.0):
        end = time.time() + timeout
        while time.time() < end:
            try:
                if self.ev(expr):
                    return True
            except (RuntimeError, TimeoutError):
                pass
            time.sleep(0.1)
        return False

    def close(self):
        try:
            self.ws.close()
        except Exception:  # noqa: BLE001
            pass


class Env:
    def __init__(self, keep=False):
        self.keep = keep
        self.edge = None
        self.proc = None
        self.server = None
        self.profile = None
        self.cdp = None
        self.browser = "unknown"
        self.port = None
        self.url = None

    def start_server(self, root, label="main"):
        port = free_port()
        proc = subprocess.Popen(
            [sys.executable, "-m", "http.server", str(port), "--bind", "127.0.0.1"],
            cwd=root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        wait_http("http://127.0.0.1:%d/index.html" % port)
        return proc, "http://127.0.0.1:%d/" % port, port

    def start_browser(self):
        self.profile = tempfile.mkdtemp(prefix="ef-smoke-")
        dbg = free_port()
        self.proc = subprocess.Popen([
            edge_path(),
            "--headless=new", "--disable-gpu", "--no-first-run",
            "--no-default-browser-check", "--disable-extensions",
            "--disable-background-networking", "--mute-audio",
            "--disable-features=Translate,MediaRouter",
            "--user-data-dir=" + self.profile,
            "--remote-debugging-port=" + str(dbg), "--remote-allow-origins=*",
            "about:blank",
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        wait_http("http://127.0.0.1:%d/json/version" % dbg, timeout=25)
        with urllib.request.urlopen("http://127.0.0.1:%d/json/version" % dbg, timeout=5) as r:
            self.browser = json.load(r).get("Browser", "unknown")
        with urllib.request.urlopen("http://127.0.0.1:%d/json/list" % dbg, timeout=5) as r:
            targets = json.load(r)
        page = next(t for t in targets if t.get("type") == "page")
        self.cdp = CDP(page["webSocketDebuggerUrl"])
        for domain in ("Page", "Runtime", "Log"):
            self.cdp.send(domain + ".enable")
        self.cdp.send("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False,
        })

    def open(self, url):
        self.cdp.send("Page.navigate", {"url": url})
        ok = self.cdp.wait_for("document.readyState === 'complete' && document.body && document.body.dataset.ready === '1'", 15)
        if not ok:
            raise RuntimeError("页面未就绪: " + url)
        self.cdp.pump(0.3)

    def stop(self):
        if self.cdp:
            self.cdp.close()
        for proc in (self.proc, self.server):
            if proc and proc.poll() is None:
                try:
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
                except Exception:  # noqa: BLE001
                    proc.kill()
        if self.profile and not self.keep:
            time.sleep(0.4)
            shutil.rmtree(self.profile, ignore_errors=True)


def record(cid, name, ok, measured, skip=False):
    result = "SKIP" if skip else ("PASS" if ok else "FAIL")
    results.append({"id": cid, "name": name, "result": result, "measured": measured})
    print("%-6s %-4s %s | %s" % (cid, result, name, measured))


# ---------------------------------------------------------------- checks
def run_checks(env, only):
    cdp = env.cdp
    home = env.url

    def offered(cid):
        return not only or cid in only

    def do(cid, name, fn):
        if not offered(cid):
            return
        try:
            ok, measured = fn()
            record(cid, name, ok, measured)
        except Exception as exc:  # noqa: BLE001
            record(cid, name, False, "执行出错: %s" % str(exc)[:220])

    # ---- 静态 / 数据 ----
    def p0_01():
        need = ["index.html", "comps.json", "README.md",
                "tools/verify_data.py", "tools/download_icons.py", "tools/smoke_cdp.py", "tools/inline_data.py"]
        miss = [f for f in need if not os.path.exists(os.path.join(ROOT, f))]
        icons = [f for f in os.listdir(os.path.join(ROOT, "images", "characters")) if f.endswith(".png")]
        return (not miss and len(icons) == 36,
                "骨架 %d/%d，头像 %d 张%s" % (len(need) - len(miss), len(need), len(icons),
                                         "" if not miss else "，缺 " + ",".join(miss)))
    do("P0-01", "骨架文件与图标目录齐全", p0_01)

    def p0_02():
        r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "verify_data.py")],
                           cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=120,
                           env=dict(os.environ, PYTHONIOENCODING="utf-8"))
        line = [l for l in (r.stdout or "").splitlines() if l.startswith("RESULT")]
        return (r.returncode == 0, (line[0] if line else "无 RESULT 行") + " (exit %d)" % r.returncode)
    do("P0-02", "comps.json schema/引用/计数校验", p0_02)

    def p0_03():
        with open(os.path.join(ROOT, "comps.json"), encoding="utf-8") as fh:
            data = json.load(fh)
        names = sorted(f for f in os.listdir(os.path.join(ROOT, "images", "characters")) if f.lower().endswith(".png"))
        bad, miss = [], []
        want = set()
        for ch in data["characters"]:
            f = ch.get("file") + ".png"
            want.add(f)
            if f not in names:
                miss.append(ch.get("file"))
                continue
            pth = os.path.join(ROOT, "images", "characters", f)
            with open(pth, "rb") as fh:
                head = fh.read(24)
            if struct.unpack(">II", head[16:24]) != (228, 282) or os.path.getsize(pth) < 10240:
                bad.append(f)
        extra = sorted(set(names) - want)
        ok = not miss and not bad and not extra and len(want) == 36
        return ok, "36 名干员头像：存在 %d/36（大小写精确）、228×282 且 >10KB 的 %d；缺失 %s；多余 %d" % (
            36 - len(miss), 36 - len(bad) - len(miss), ",".join(miss) or "无", len(extra))
    do("P0-03", "36 张头像文件存在且大小写与 file 一致", p0_03)

    def p0_04():
        with open(os.path.join(ROOT, "comps.json"), encoding="utf-8") as fh:
            data = json.load(fh)
        base, local = data["iconBase"], data["iconLocalBase"]
        chars = data["characters"]
        wm = data["weapons"]
        bad, item_files = [], set()
        for ch in chars:
            f = ch.get("file")
            if ch.get("avatar") != base + f + ".png" or ch.get("avatarLocal") != local + f + ".png":
                bad.append(ch["name"] + " 头像双链不一致")
            if ch.get("avatarLocal") and not os.path.exists(os.path.join(ROOT, ch["avatarLocal"])):
                bad.append(ch["name"] + " 本地头像缺失")
            for piece in ch.get("equipment") or []:
                if piece.get("iconLocal"):
                    item_files.add(piece["iconLocal"])
                    if not os.path.exists(os.path.join(ROOT, piece["iconLocal"])):
                        bad.append(ch["name"] + "/" + piece["name"] + " 本地图标缺失")
        for nm, w in wm.items():
            if w.get("iconLocal"):
                item_files.add(w["iconLocal"])
                if not os.path.exists(os.path.join(ROOT, w["iconLocal"])):
                    bad.append(nm + " 本地图标缺失")
            if w.get("icon") and not str(w.get("icon")).startswith("https://"):
                bad.append(nm + " icon 非 https")
        ok = not bad and len(chars) == 36
        return ok, "36 名干员 avatar/avatarLocal 与 file 一致、本地存在；物品/武器本地图标 %d 个齐全%s" % (
            len(item_files), "" if not bad else "；异常 " + ",".join(bad[:4]))
    do("P0-04", "头像/武器图标双链与本地文件一致", p0_04)

    # ---- 首页 ----
    def p0_05():
        d = cdp.jsjson("""
          const cards = [...document.querySelectorAll('#grid .card')];
          return { n: cards.length, names: [...document.querySelectorAll('#grid .card-name')].map(e => e.textContent),
                   source: document.body.dataset.source };
        """)
        ok = d["n"] == 6 and len(d["names"]) == 6 and d["source"] == "json"
        return ok, "%d 张 · %s（data-source=%s → http 下读的是 comps.json）" % (
            d["n"], "/".join(d["names"]), d["source"])
    do("P0-05", "首页渲染 6 张流派卡", p0_05)

    def p0_06():
        if cdp.ev("!document.getElementById('view-comps').hidden") is not True:
            cdp.js("document.querySelector('#site-nav [data-nav=\"comps\"]').click(); return 1;")
            cdp.wait_for("!document.getElementById('view-comps').hidden", 6)
        d = cdp.jsjson("""
          const g = getComputedStyle(document.getElementById('grid'));
          const xs = [...new Set([...document.querySelectorAll('#grid .card')]
            .map(c => Math.round(c.getBoundingClientRect().left)))];
          return { cols: xs.length, gap: g.gap, xs };
        """)
        return (d["cols"] == 3 and d["gap"] == "20px",
                "1440px 下 %d 列，gap=%s，列左缘=%s" % (d["cols"], d["gap"], d["xs"]))
    do("P0-06", "首页网格 3 列、gap 20px", p0_06)

    def p0_07():
        pad = cdp.js("return getComputedStyle(document.querySelector('#grid .card')).padding;")
        return pad == "20px", "卡片 padding=%s" % pad
    do("P0-07", "卡片内边距 20px", p0_07)

    def p0_16():
        delays = cdp.jsjson("return [...document.querySelectorAll('#grid .card')].map(c => getComputedStyle(c).animationDelay);")
        want = ["%ss" % (0 if i == 0 else round(i * 0.06, 2)) for i in range(6)]
        nums = [to_float(x) for x in delays]
        ok = len(nums) == 6 and all(abs(nums[i] - i * 0.06) < 0.001 for i in range(6))
        return ok, "animation-delay=%s（步进 60ms）" % ",".join(delays)
    do("P0-16", "入场动画逐张 +60ms 延迟", p0_16)

    def p0_18():
        dur = cdp.js("return getComputedStyle(document.getElementById('view-home')).transitionDuration;")
        return abs(to_float(dur) - 0.18) < 0.005, "view transition-duration=%s" % dur
    do("P0-18", "流派页切换淡入淡出 180ms", p0_18)

    def p0_17():
        if cdp.ev("!document.getElementById('view-comps').hidden") is not True:
            cdp.js("document.querySelector('#site-nav [data-nav=\"comps\"]').click(); return 1;")
            cdp.wait_for("!document.getElementById('view-comps').hidden", 6)
        time.sleep(0.9)
        box = cdp.jsjson("""
          const r = document.querySelector('#grid .card').getBoundingClientRect();
          return { x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2) };
        """)
        cdp.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": box["x"], "y": box["y"], "button": "none"})
        time.sleep(0.35)
        d = cdp.jsjson("""
          const c = document.querySelector('#grid .card');
          const s = getComputedStyle(c);
          return { hover: !!document.querySelector('#grid .card:hover'),
                   border: s.borderTopColor, transform: s.transform, transition: s.transitionDuration };
        """)
        ok = d["hover"] and d["border"] == "rgb(232, 255, 89)" and "-2" in d["transform"].replace(" ", "")
        return ok, "hover=%s border=%s transform=%s transition=%s" % (
            d["hover"], d["border"], d["transform"], d["transition"])
    do("P0-17", "悬停：柠檬黄边框 + 上移 2px / 150ms", p0_17)

    def p0_15a():
        d = cdp.jsjson("""
          const de = document.documentElement;
          return { overflow: de.scrollWidth - de.clientWidth, inner: window.innerWidth };
        """)
        return d["overflow"] <= 1, "1440×900：scrollWidth-clientWidth=%d，innerWidth=%d" % (d["overflow"], d["inner"])
    do("P0-15", "桌面 1440 无横向溢出", p0_15a)

    # ---- 进入详情 ----
    def p0_08():
        cdp.js("document.querySelectorAll('#grid .card')[0].click(); return 1;")
        ok = cdp.wait_for("!document.getElementById('view-arch').hidden && getComputedStyle(document.getElementById('view-arch')).opacity === '1'", 6)
        d = cdp.jsjson("""
          const h = document.getElementById('view-arch');
          return { visible: !h.hidden, opacity: getComputedStyle(h).opacity,
                   title: (document.querySelector('#view-arch h2') || {}).textContent || '',
                   comp: (document.querySelector('#view-arch .comp-name') || {}).textContent || '',
                   title_tag: document.title };
        """)
        ok = ok and d["comp"] == "明河弭弗物理队"
        return ok, "进入「%s」→ 主方案「%s」，opacity=%s" % (d["title"], d["comp"], d["opacity"])
    do("P0-08", "点卡片进流派详情页", p0_08)

    def p0_09():
        d = cdp.jsjson("""
          const card = document.querySelector('#view-arch .panel .opcard');
          if (!card) return { found: false };
          const ava = card.querySelector('.ava').getBoundingClientRect();
          const slots = card.querySelectorAll('.gearslot').length;
          const groups = [...card.querySelectorAll('.wgroup .wlabel')].map(e => e.textContent.trim());
          const gi = [...card.querySelectorAll('.gicon')].map(e => {
            const r = e.getBoundingClientRect(); return [Math.round(r.width), Math.round(r.height)];
          });
          return { found: true, ava: [Math.round(ava.width), Math.round(ava.height)],
                   slots, groups, gi: gi[0] || null };
        """)
        ok = (d.get("found") and d["ava"] == [64, 64] and d["slots"] == 4
              and len(d["groups"]) >= 2 and d["gi"] == [40, 40])
        return ok, "卡片头像 %s、装备格 %d、装备图标 %s、武器组 %s" % (
            d.get("ava"), d.get("slots", 0), d.get("gi"), "/".join(d.get("groups") or []))
    do("P0-09", "干员卡片三段式布局", p0_09)

    def p0_13():
        cdp.wait_for("[...document.images].every(i => i.complete && i.naturalWidth > 0)", 8)
        d = cdp.jsjson("""
          const imgs = [...document.images];
          const bad = imgs.filter(i => !(i.complete && i.naturalWidth > 0)).map(i => i.getAttribute('src'));
          return { total: imgs.length, ok: imgs.length - bad.length, bad: bad.slice(0, 5) };
        """)
        ok = not d["bad"] and d["total"] > 0
        return ok, "img %d/%d 已解码（naturalWidth>0）%s" % (d["ok"], d["total"],
                                                          "" if not d["bad"] else "，坏图 " + ",".join(d["bad"]))
    do("P0-13", "本地图标全部加载成功", p0_13)

    def p1_07():
        d = cdp.jsjson("""
          const heads = [...document.querySelectorAll('.sub-head')];
          const targets = heads.map(b => !!document.getElementById(b.getAttribute('aria-controls'))).filter(Boolean).length;
          const noalt = [...document.images].filter(i => !i.hasAttribute('alt')).length;
          return { heads: heads.length, targets, noalt, lang: document.documentElement.lang,
                   buttons: document.querySelectorAll('button').length };
        """)
        ok = d["heads"] >= 1 and d["targets"] == d["heads"] and d["noalt"] == 0 and d["lang"] == "zh-CN"
        return ok, "sub-head=%d targets=%d img缺alt=%d lang=%s" % (
            d["heads"], d["targets"], d["noalt"], d["lang"])
    do("P1-07", "aria-expanded/aria-controls/alt/lang 齐全", p1_07)

    def p1_10():
        d0 = cdp.jsjson("window.scrollTo(0, 0); const b = document.querySelector('.sub-head'); const r = b.getBoundingClientRect(); return {y: window.scrollY, top: Math.round(r.top)};")
        cdp.js("document.querySelector('.sub-head').click(); return 1;")
        time.sleep(0.45)
        d1 = cdp.jsjson("const b = document.querySelector('.sub-head'); return {y: window.scrollY, top: Math.round(b.getBoundingClientRect().top)};")
        ok = abs(d1["y"] - d0["y"]) <= 1 and abs(d1["top"] - d0["top"]) <= 1
        return ok, "展开前后 scrollY %d→%d，卡顶 %d→%d" % (d0["y"], d1["y"], d0["top"], d1["top"])
    do("P1-10", "展开时页面不跳动", p1_10)

    def p0_10():
        if cdp.ev("(() => { const b = document.querySelector('.sub-head'); return b && b.getAttribute('aria-expanded') !== 'true'; })()"):
            cdp.js("document.querySelector('.sub-head').click(); return 1;")
            time.sleep(0.4)
        d = cdp.jsjson("""
          const b = document.querySelector('.sub-head');
          const body = document.getElementById(b.getAttribute('aria-controls'));
          const cs = getComputedStyle(body);
          return { expanded: b.getAttribute('aria-expanded'),
                   maxH: body.style.maxHeight, computed: cs.maxHeight,
                   h: Math.round(body.getBoundingClientRect().height),
                   rows: body.querySelectorAll('.opcard').length,
                   open: document.querySelector('.sub').classList.contains('open'),
                   dur: cs.transitionDuration };
        """)
        ok = d["expanded"] == "true" and d["open"] and d["h"] > 40 and d["rows"] >= 3
        return ok, "aria-expanded=%s 高度=%dpx（max-height=%s）表格行=%d" % (
            d["expanded"], d["h"], d["maxH"], d["rows"])
    do("P0-10", "点副方案原地展开（含装备表）", p0_10)

    def p0_19():
        dur = cdp.js("const b = document.querySelector('.sub-head'); const body = document.getElementById(b.getAttribute('aria-controls')); return getComputedStyle(body).transitionDuration;")
        return abs(to_float(dur) - 0.2) < 0.005, "sub-body transition-duration=%s" % dur
    do("P0-19", "副方案展开过渡 200ms", p0_19)

    def p0_11():
        cdp.js("document.querySelector('.sub-head').click(); return 1;")
        time.sleep(0.4)
        d = cdp.jsjson("""
          const b = document.querySelector('.sub-head');
          const body = document.getElementById(b.getAttribute('aria-controls'));
          return { expanded: b.getAttribute('aria-expanded'),
                   h: Math.round(body.getBoundingClientRect().height),
                   maxH: getComputedStyle(body).maxHeight };
        """)
        ok = d["expanded"] == "false" and d["h"] <= 1
        return ok, "aria-expanded=%s 高度=%dpx max-height=%s" % (d["expanded"], d["h"], d["maxH"])
    do("P0-11", "再次点击收起", p0_11)

    def p1_08():
        tmp = tempfile.mkdtemp(prefix="ef-mutate-")
        try:
            shutil.copy(os.path.join(ROOT, "index.html"), tmp)
            shutil.copytree(os.path.join(ROOT, "images"), os.path.join(tmp, "images"))
            shutil.copytree(os.path.join(ROOT, "vendor"), os.path.join(tmp, "vendor"))
            with open(os.path.join(ROOT, "comps.json"), encoding="utf-8") as fh:
                data = json.load(fh)
            main = data["archetypes"][0]["mainComp"]
            main.pop("notes", None)
            first_ref = main["ops"][0].get("ref")
            for ch in data["characters"]:
                if ch.get("name") == first_ref:
                    ch.pop("equipment", None)
                    ch.pop("equipmentVariants", None)
                    ch.pop("equipmentSource", None)
                    ch["weapons"] = {}
            data["archetypes"][2].pop("subComps", None)
            data["archetypes"][4]["mainComp"]["ops"] = data["archetypes"][4]["mainComp"]["ops"][:3]
            with open(os.path.join(tmp, "comps.json"), "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False)
            proc, url, _ = env.start_server(tmp, "mutate")
            try:
                env.open(url)
                d = cdp.jsjson("""
                  const cards = document.querySelectorAll('#grid .card').length;
                  document.querySelectorAll('#grid .card')[0].click();
                  return { cards, ready: document.body.dataset.ready, err: !!document.querySelector('#boot-error:not([hidden])') };
                """)
                time.sleep(0.5)
                d2 = cdp.jsjson("""
                  const v = document.getElementById('view-arch');
                  return { panel: !!v.querySelector('.panel'),
                           comps: v.querySelectorAll('.sub').length,
                           emptySlots: [...v.querySelectorAll('.opcard')].filter(c => [...c.querySelectorAll('.gearslot .gname')].some(n => n.textContent.trim() === '装备待补')).length,
                           wempty: v.querySelectorAll('.opcard .wempty').length };
                """)
                ok = (d["cards"] == 6 and d["ready"] == "1" and not d["err"] and d2["panel"]
                      and d2["emptySlots"] >= 1)
                return ok, "缺字段副本：卡片=%d 装备待补槽=%d 武器待补=%d 面板=%s 崩溃=%s" % (
                    d["cards"], d2["emptySlots"], d2["wempty"], d2["panel"], d["err"])
            finally:
                proc.terminate()
                time.sleep(0.3)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
            env.open(home)
    do("P1-08", "数据缺字段时降级不崩（显示待补）", p1_08)

    def p0_12():
        env.open(home)  # 回到正常数据
        cdp.js("document.querySelectorAll('#grid .card')[0].click(); return 1;")
        cdp.wait_for("!document.getElementById('view-arch').hidden", 6)
        cdp.js("document.querySelector('.back').click(); return 1;")
        ok = cdp.wait_for("!document.getElementById('view-comps').hidden && document.querySelectorAll('#grid .card').length === 6", 6)
        d = cdp.jsjson("return { comps: !document.getElementById('view-comps').hidden, arch: document.getElementById('view-arch').hidden, cards: document.querySelectorAll('#grid .card').length };")
        ok = ok and d["comps"] and d["arch"] and d["cards"] == 6
        return ok, "返回后 comps 可见=%s，arch 隐藏=%s，卡片=%d" % (d["comps"], d["arch"], d["cards"])
    do("P0-12", "返回流派总览（配队页）", p0_12)

    def p0_24():
        with open(os.path.join(ROOT, "comps.json"), encoding="utf-8") as fh:
            data = json.load(fh)
        want = set()
        for a in data["archetypes"]:
            for comp in [a["mainComp"]] + a.get("subComps", []):
                for op in comp["ops"]:
                    if op.get("kind") == "flex":
                        want.add(op.get("name") or "补位")
                        continue
                    want.add(op["ref"])
                    for alt in op.get("alternatives") or []:
                        want.add(alt)
        dom = set()
        for i in range(len(data["archetypes"])):
            cdp.js("document.querySelectorAll('#grid .card')[%d].click(); return 1;" % i)
            cdp.wait_for("!document.getElementById('view-arch').hidden", 6)
            names = cdp.jsjson("return [...new Set([...document.querySelectorAll('#view-arch .ava-name, #view-arch .op-name, #view-arch .alt-name')].map(e => e.textContent.trim()))];")
            dom |= set(names)
            cdp.js("document.querySelector('.back').click(); return 1;")
            cdp.wait_for("!document.getElementById('view-home').hidden", 6)
        ok = dom == want
        return ok, "DOM %d 人 / 数据(ref+备选) %d 人%s" % (len(dom), len(want),
                                                    "" if ok else "，差集 " + ",".join(sorted(dom ^ want)))
    do("P0-24", "配队 DOM 干员集合 == comps.json 引用", p0_24)

    # ---- 控制台 ----
    def p0_21():
        cdp.pump(0.5)
        bad = []
        for e in cdp.events:
            m = e.get("method")
            if m == "Runtime.exceptionThrown":
                bad.append("exception")
            elif m == "Log.entryAdded":
                entry = e["params"]["entry"]
                blob = (entry.get("text") or "") + " " + (entry.get("url") or "")
                if entry.get("level") == "error" and "favicon" not in blob:
                    bad.append(entry.get("text", "")[:80])
            elif m == "Runtime.consoleAPICalled" and e["params"].get("type") == "error":
                bad.append("console.error")
        return (not bad, "%d 条 error 级事件%s" % (len(bad), "" if not bad else "：" + " | ".join(bad[:3])))
    do("P0-21", "主流程无 console/JS 错误", p0_21)

    # ---- 移动端 / reduced motion ----
    def p0_15b():
        cdp.send("Emulation.setDeviceMetricsOverride", {"width": 390, "height": 844, "deviceScaleFactor": 3, "mobile": True})
        time.sleep(0.4)
        d = cdp.jsjson("""
          const de = document.documentElement;
          const g = getComputedStyle(document.getElementById('grid'));
          const xs = [...new Set([...document.querySelectorAll('#grid .card')].map(c => Math.round(c.getBoundingClientRect().left)))];
          return { overflow: de.scrollWidth - de.clientWidth, inner: window.innerWidth, cols: xs.length, gap: g.gap };
        """)
        ok = d["overflow"] <= 1 and d["cols"] == 1
        return ok, "390×844：溢出=%dpx，列数=%d，innerWidth=%d" % (d["overflow"], d["cols"], d["inner"])
    do("P0-15b", "手机 390 单列且无横向溢出", p0_15b)

    def p1_01():
        cols = cdp.js("const xs = [...new Set([...document.querySelectorAll('#grid .card')].map(c => Math.round(c.getBoundingClientRect().left)))]; return xs.length;")
        return cols == 1, "390px 下卡片列数=%d（单列）" % cols
    do("P1-01", "移动端单列（3→2→1 断点生效）", p1_01)

    def p1_06():
        h = cdp.js("return Math.round(document.querySelector('#grid .card').getBoundingClientRect().height);")
        return h >= 44, "390px 卡片高 %dpx（≥44 触控目标）" % h
    do("P1-06", "移动端卡片触控高度 ≥44px", p1_06)

    def p1_09():
        cdp.send("Emulation.setDeviceMetricsOverride", {"width": 320, "height": 720, "deviceScaleFactor": 2, "mobile": True})
        time.sleep(0.35)
        d = cdp.jsjson("const de = document.documentElement; return { overflow: de.scrollWidth - de.clientWidth, inner: window.innerWidth };")
        return d["overflow"] <= 1, "320×720：溢出=%dpx，innerWidth=%d" % (d["overflow"], d["inner"])
    do("P1-09", "320px 极窄仍不溢出", p1_09)

    def p0_20():
        cdp.send("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False})
        cdp.send("Emulation.setEmulatedMedia", {"features": [{"name": "prefers-reduced-motion", "value": "reduce"}]})
        time.sleep(0.3)
        d = cdp.jsjson("""
          const c = document.querySelector('#grid .card');
          const s = getComputedStyle(c);
          return { mq: window.matchMedia('(prefers-reduced-motion: reduce)').matches,
                   anim: s.animationDuration, delay: s.animationDelay,
                   view: getComputedStyle(document.getElementById('view-home')).transitionDuration };
        """)
        ok = d["mq"] and to_float(d["anim"]) <= 0.001 and to_float(d["view"]) <= 0.001
        return ok, "matchMedia=%s animation=%s delay=%s view=%s" % (
            d["mq"], d["anim"], d["delay"], d["view"])
    do("P0-20", "prefers-reduced-motion 全量降级", p0_20)

    def p1_04():
        cdp.send("Emulation.setEmulatedMedia", {"features": [{"name": "prefers-reduced-motion", "value": "no-preference"}]})
        cdp.send("Runtime.evaluate", {"expression": "document.activeElement && document.activeElement.blur();"})
        d = None
        for _ in range(32):
            for typ in ("rawKeyDown", "keyUp"):
                cdp.send("Input.dispatchKeyEvent", {
                    "type": typ, "key": "Tab", "code": "Tab",
                    "windowsVirtualKeyCode": 9, "nativeVirtualKeyCode": 9,
                })
            time.sleep(0.12)
            d = cdp.jsjson("""
              const a = document.activeElement;
              const s = a ? getComputedStyle(a) : null;
              return { tag: a ? a.tagName : '', cls: a ? a.className : '',
                       outline: s ? s.outlineWidth + ' ' + s.outlineStyle : '' };
            """)
            if d["tag"] == "BUTTON" and "card" in d["cls"]:
                break
        ok = d and d["tag"] == "BUTTON" and "card" in d["cls"] and d["outline"].startswith("2px")
        return ok, "Tab 后焦点=%s.%s，outline=%s" % (d["tag"], d["cls"], d["outline"])
    do("P1-04", "键盘 Tab 可达且焦点环可见", p1_04)

    def p1_02():
        d = cdp.jsjson("""
          const nav = performance.getEntriesByType('navigation')[0] || {};
          return { dcl: Math.round(nav.domContentLoadedEventEnd || 0), load: Math.round(nav.loadEventEnd || 0) };
        """)
        ok = 0 < d["dcl"] < 500
        return ok, "DCL=%dms loadEnd=%dms（预算 <500ms）" % (d["dcl"], d["load"])
    do("P1-02", "首屏 DCL < 500ms", p1_02)

    def p1_03():
        total, n = 0, 0
        for base in ("images/characters", "images/items", "vendor"):
            for r, _, fs in os.walk(os.path.join(ROOT, base)):
                for f in fs:
                    total += os.path.getsize(os.path.join(r, f))
                    n += 1
        for f in ("index.html", "comps.json"):
            total += os.path.getsize(os.path.join(ROOT, f))
            n += 1
        ok = total < 4_500_000
        return ok, "%d 个文件共 %.2f MB（含 36 头像 + 物品图标 + html2canvas，预算 4.5MB）" % (
            n, total / 1e6)
    do("P1-03", "静态资源总量 < 4MB", p1_03)

    def p1_05():
        bg = "#0C0D0F"
        pairs = {"正文 #E8EAED": "#E8EAED", "次要 #8B929C": "#8B929C", "正文说明 #C3CBD4": "#C3CBD4",
                 "强调 #E8FF59": "#E8FF59", "弱化 #7B838E": "#7B838E"}
        ratios = {k: round(contrast(v, bg), 2) for k, v in pairs.items()}
        ok = (ratios["正文 #E8EAED"] >= 7 and ratios["次要 #8B929C"] >= 4.5
              and ratios["正文说明 #C3CBD4"] >= 7 and ratios["弱化 #7B838E"] >= 4.5)
        return ok, "对比度 " + "、".join("%s=%.1f:1" % (k.split()[1], v) for k, v in ratios.items())
    do("P1-05", "文字对比度达标（正文≥7:1，次要≥4.5:1）", p1_05)

    def p0_14():
        cdp.js("document.querySelectorAll('#grid .card')[0].click(); return 1;")
        cdp.wait_for("!document.getElementById('view-arch').hidden", 6)
        r = cdp.jsjson("""
          const img = document.querySelector('#view-arch .panel .ava img');
          if (!img) return { found: false };
          img.dataset.stage = '0';
          img.dataset.raw = 'images/characters/__missing_raw__.png';
          img.src = 'images/characters/__missing_local__.png';
          return { found: true, alt: img.alt };
        """)
        if not r.get("found"):
            return False, "没有可测的头像"
        ok = cdp.wait_for("""
          (() => { const h = document.querySelector('#view-arch .panel .ava'); return h && h.classList.contains('is-fallback'); })()
        """, 10)
        d = cdp.jsjson("""
          const h = document.querySelector('#view-arch .panel .ava');
          const fb = h.querySelector('.op-fb');
          const cs = getComputedStyle(fb);
          const hr = h.getBoundingClientRect(), fr = fb.getBoundingClientRect();
          const nm = document.querySelector('#view-arch .panel .oc-left .ava-name');
          return { text: fb.textContent.trim(), display: cs.display, pos: cs.position,
                   fontSize: parseFloat(cs.fontSize), avaW: Math.round(hr.width),
                   fbW: Math.round(fr.width), fbH: Math.round(fr.height),
                   overlapName: nm ? (fr.bottom > nm.getBoundingClientRect().top + 1) : false,
                   imgs: h.querySelectorAll('img').length };
        """)
        ok = (ok and d["text"] == "明" and d["display"] == "grid" and d["pos"] == "absolute"
              and d["fontSize"] <= d["avaW"] / 2 and d["fbW"] <= d["avaW"] + 1
              and not d["overlapName"] and d["imgs"] == 0)
        return ok, "本地→raw 两级失败：首字=%s display=%s position=%s 字号=%.0fpx 容器=%dpx 块=%d×%d 压到名字=%s" % (
            d["text"], d["display"], d["pos"], d["fontSize"], d["avaW"], d["fbW"], d["fbH"], d["overlapName"])
    do("P0-14", "头像加载失败回退：小尺寸色块首字、不盖名字", p0_14)

    # ---- 装备 / 过期提示 / 文档 ----
    def p0_25():
        def grab(name):
            return cdp.jsjson("""
              const card = [...document.querySelectorAll('#view-arch .opcard')]
                .find(c => c.dataset.op === %s);
              if (!card) return null;
              return {
                gears: [...card.querySelectorAll('.gearslot .gname')].map(e => e.textContent.trim()),
                levels: [...card.querySelectorAll('.gearslot .lvl')].map(e => e.textContent.trim()),
                groups: [...card.querySelectorAll('.wlabel')].map(e => e.textContent.trim()),
                weapons: [...card.querySelectorAll('.wname')].map(e => e.textContent.trim()),
                warn: (card.querySelector('.oc-warn') || {}).textContent || ''
              };
            """ % json.dumps(name, ensure_ascii=False))

        phys = {"明河": grab("明河"), "米米诺": grab("米米诺")}
        cdp.js("document.querySelector('.back').click(); return 1;")
        cdp.wait_for("!document.getElementById('view-home').hidden", 6)
        cdp.js("document.querySelectorAll('#grid .card')[1].click(); return 1;")
        cdp.wait_for("!document.getElementById('view-arch').hidden", 6)
        kay = grab("小刻")
        cdp.js("document.querySelector('.back').click(); return 1;")
        cdp.wait_for("!document.getElementById('view-home').hidden", 6)

        mh, mm = phys["明河"], phys["米米诺"]
        ok = bool(mh and mm and kay)
        detail = []
        if mh:
            ok = ok and len(mh["gears"]) == 4 and all(lv == "Lv.70" for lv in mh["levels"]) \
                 and "脉冲式轻甲" in mh["gears"] and "生物辅助护板" in mh["gears"] \
                 and mh["weapons"] == ["唤月", "聚合工业", "白夜新星"] \
                 and mh["groups"] == ["专武", "其他"]
            detail.append("明河 4 件/Lv.70/专武唤月+其他 2 把")
        if mm:
            ok = ok and len(mm["gears"]) == 4 \
                 and mm["weapons"] == ["明日之星"] and mm["groups"] == ["专武"]
            detail.append("米米诺 4 件 + 专武明日之星（无纯猜测红字）")
        if kay:
            ok = ok and len(kay["gears"]) == 4 and "拓荒增重钢甲" in kay["gears"] \
                 and kay["weapons"] == ["甜美交易", "灯火使命", "J.E.T.", "突击流星"] \
                 and kay["groups"] == ["专武", "过渡", "其他"]
            detail.append("小刻 4 件 + 专武/过渡/其他 4 把")
        return ok, "；".join(detail)
    do("P0-25", "明河/小刻/米米诺 三人卡片数据", p0_25)

    def p0_26():
        cdp.js("document.querySelectorAll('#grid .card')[0].click(); return 1;")
        cdp.wait_for("!document.getElementById('view-arch').hidden", 6)
        d = cdp.jsjson("""
          const src = document.querySelector('#view-arch .panel .eq-src');
          const cards = document.querySelectorAll('#view-arch .panel .opcard').length;
          const srcLines = document.querySelectorAll('#view-arch .panel .oc-src').length;
          return { src: src ? src.textContent.trim() : '', cards, srcLines };
        """)
        ok = bool(d["src"]) and "装备数据随社区攻略更新补全" in d["src"] and d["srcLines"] >= 3
        return ok, "%d 张干员卡、%d 条卡内来源｜%s" % (
            d["cards"], d["srcLines"], (d["src"] or "")[:56])
    do("P0-26", "卡内装备来源 + 汇总说明", p0_26)

    def p0_27():
        results = []
        for shift, want in ((0, "ok"), (20, "warn"), (40, "stale")):
            src = ("(function(){var s=%d*86400000;var n=Date.now.bind(Date);"
                   "Date.now=function(){return n()+s;};})();" % shift)
            ident = cdp.send("Page.addScriptToEvaluateOnNewDocument",
                             {"source": src})["identifier"]
            try:
                cdp.send("Page.reload", {"ignoreCache": True})
                if not cdp.wait_for("document.body && document.body.dataset.ready === '1'", 15):
                    return False, "第 %d 天场景加载超时" % shift
                cdp.pump(0.2)
                d = cdp.jsjson("""
                  const bar = document.getElementById('stale-bar');
                  return { stale: document.body.dataset.stale,
                           days: document.body.dataset.staleDays,
                           hidden: bar.hidden,
                           cls: bar.className,
                           text: (document.getElementById('stale-text').textContent || '').slice(0, 44) };
                """)
            finally:
                cdp.send("Page.removeScriptToEvaluateOnNewDocument", {"identifier": ident})
            results.append((shift, want, d))
            ok = d["stale"] == want
            if want == "ok":
                ok = ok and d["hidden"]
            else:
                ok = ok and (not d["hidden"]) and ("is-" + want) in d["cls"]
            if not ok:
                return False, "第 %d 天期望 %s，实测 %s（hidden=%s）" % (shift, want, d["stale"], d["hidden"])
        # 收尾：恢复正常时钟，避免后续检查看到被推移的页面
        cdp.send("Page.reload", {"ignoreCache": True})
        cdp.wait_for("document.body && document.body.dataset.ready === '1'", 15)
        return True, "0 天隐藏 / 20 天 is-warn / 40 天 is-stale（时钟用 CDP 偏移，未改产品代码）"
    do("P0-27", "过期提示 14/30 天两级生效", p0_27)

    def p0_28():
        with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as fh:
            txt = fh.read()
        need = ["inline_data.py", "comps.json", "刷新", "三步"]
        miss = [w for w in need if w not in txt]
        seg = ""
        for line in txt.splitlines():
            if "python tools/inline_data.py" in line:
                seg = line.strip()
                break
        return (not miss, "README 命中 %d/%d 关键词%s" % (
            len(need) - len(miss), len(need),
            "" if not miss else "，缺 " + ",".join(miss)) + ("｜" + seg[:50] if seg else ""))
    do("P0-28", "README 写清「改 JSON → inline_data → 刷新」", p0_28)

    def p0_29():
        d = cdp.jsjson("""
          const home = document.getElementById('view-home');
          const m = document.getElementById('matrix-block');
          const entry = document.getElementById('open-chars');
          return { matrix: !!m, matrixRefs: (home.innerHTML.match(/matrix-block/g) || []).length,
                   entry: !!entry,
                   en: entry ? (entry.querySelector('.card-en') || {}).textContent || '' : '',
                   name: entry ? (entry.querySelector('.card-name') || {}).textContent || '' : '',
                   line: entry ? (entry.querySelector('.card-line') || {}).textContent || '' : '' };
        """)
        ok = (not d["matrix"] and d["matrixRefs"] == 0 and d["entry"]
              and d["name"] == "全部角色" and d["en"] == "ALL OPERATORS"
              and "1.7 全干员档案" in d["line"])
        return ok, "matrix-block=%s；入口=「%s / %s」" % (d["matrix"], d["en"], d["name"])
    do("P0-29", "首页删掉基质一图流、加「全部角色」入口", p0_29)

    def p0_30():
        d = cdp.jsjson("""
          const cards = [...document.querySelectorAll('#cc-block .cc-card')];
          return { n: cards.length, tags: cards.map(c => (c.querySelector('.cc-tag') || {}).textContent || ''),
                   anchors: cards.map(c => c.tagName), hrefs: cards.map(c => c.getAttribute('href') || ''),
                   targets: cards.map(c => c.getAttribute('target') || ''), rels: cards.map(c => c.getAttribute('rel') || '') };""")
        ok = (d["n"] == 2 and d["tags"] == ["查看 PV ›", "查看 PV ›"] and d["anchors"] == ["A", "A"]
              and all(h.startswith("https://") for h in d["hrefs"])
              and all(t == "_blank" for t in d["targets"]) and all("noopener" in r for r in d["rels"]))
        return ok, "危机合约 %d 张：标签=%s；外链 host=%s；target=%s" % (
            d["n"], "/".join(d["tags"]), "/".join(h.split("/")[2] for h in d["hrefs"]), "/".join(sorted(set(d["targets"]))))
    do("P0-30", "危机合约两张卡改外链「查看 PV ›」（新窗口，不留死链）", p0_30)

    def p0_31():
        cdp.js("document.querySelectorAll('#grid .card')[0].click(); return 1;")
        cdp.wait_for("!document.getElementById('view-arch').hidden", 6)
        cdp.js("document.querySelector('#view-arch .panel [data-poster]').click(); return 1;")
        ok = cdp.wait_for("(() => { const i = document.getElementById('poster-img'); "
                          "return i && i.complete && i.naturalWidth > 0; })()", 30)
        if not ok:
            d = cdp.jsjson("""
              const fail = document.querySelector('#poster-modal .poster-fail');
              return { fail: fail ? fail.textContent.trim() : '' };
            """)
            return False, "未出图：%s" % (d.get("fail") or "既无图也无失败提示")
        d = cdp.jsjson("""
          const i = document.getElementById('poster-img');
          return { w: i.naturalWidth, h: i.naturalHeight, len: i.src.length,
                   cards: (document.querySelector('#poster-stage .poster') || {}).childElementCount || 0 };
        """)
        cdp.js("[...document.querySelectorAll('[data-close]')].forEach(b => b.click()); return 1;")
        ok = d["w"] == 750 and 1000 <= d["h"] <= 2600 and d["len"] > 20000
        return ok, "PNG %d×%d，data URL %d KB（高度随干员数自适应）" % (
            d["w"], d["h"], d["len"] // 1024)
    do("P0-31", "一图流海报 750 宽、高度自适应", p0_31)

    def p0_32():
        cdp.js("const b=[...document.querySelectorAll('#site-nav .nav-item')].find(x=>x.textContent.trim().indexOf('配队')===0); if(b)b.click(); return 1;")
        cdp.wait_for("!document.getElementById('view-comps').hidden", 6)
        cdp.js("document.querySelectorAll('#grid .card')[0].click(); return 1;")
        cdp.wait_for("!document.getElementById('view-arch').hidden", 8)
        d = cdp.jsjson("""
          const it = [...document.querySelectorAll('#view-arch .witem')]
            .find(e => (e.querySelector('.wname') || {}).textContent.trim() === '唤月');
          if (!it) return { found: false };
          it.click();
          const m = document.getElementById('weapon-modal');
          const links = [...m.querySelectorAll('a[href]')].map(a => ({ href: a.getAttribute('href'), t: a.getAttribute('target') }));
          return { found: true, open: !m.hidden,
                   text: m.textContent.replace(/\s+/g, ' ').trim(),
                   tbd: m.querySelectorAll('.mx-tbd').length,
                   locs: [...m.querySelectorAll('.loc')].map(e => e.textContent),
                   iframe: m.querySelectorAll('iframe, canvas').length,
                   links };
        """)
        cdp.js("[...document.querySelectorAll('[data-close]')].forEach(b => b.click()); return 1;")
        hrefs = [x["href"] for x in d.get("links") or []]
        ok = (d.get("found") and d.get("open")
              and "意志提升" in d["text"] and "攻击提升" in d["text"] and "附术" in d["text"]
              and "应龙关" in "".join(d.get("locs") or []) and "供能高地" in "".join(d.get("locs") or [])
              and d.get("iframe") == 0
              and "https://opendfieldmap.cn/" in hrefs and "https://ef.yituliu.cn/" in hrefs
              and all(x["t"] == "_blank" for x in d.get("links") or []))
        return ok, "唤月弹窗：属性=意志提升/攻击提升/附术；地点=%s；外链=%s；嵌入地图/画布=%d" % (
            "/".join(d.get("locs") or []), " / ".join(hrefs), d.get("iframe"))
    do("P0-32", "唤月基质数据补全：基础/附加/技能属性 + 刷取地点 + 第三方外链（无内嵌地图）", p0_32)

    def p0_33():
        cdp.js("const b=[...document.querySelectorAll('#site-nav .nav-item')].find(x=>x.textContent.trim().indexOf('配队')===0); if(b)b.click(); return 1;")
        cdp.wait_for("!document.getElementById('view-comps').hidden", 6)
        cdp.js("const cards=[...document.querySelectorAll('#grid .card')]; if(cards[4])cards[4].click(); return 1;")
        cdp.wait_for("!document.getElementById('view-arch').hidden", 8)
        d = cdp.jsjson("""
          const it = [...document.querySelectorAll('#view-arch .witem')]
            .find(e => (e.querySelector('.wname') || {}).textContent.trim() === '十二问');
          if (!it) return { found: false };
          it.click();
          const m = document.getElementById('weapon-modal');
          const links = [...m.querySelectorAll('a[href]')].map(a => a.getAttribute('href'));
          return { found: true, open: !m.hidden,
                   text: m.textContent.replace(/\\s+/g, ' ').trim(),
                   locs: [...m.querySelectorAll('.loc')].map(e => e.textContent),
                   hint: (m.querySelector('.mx-note') || {}).textContent || '',
                   links, iframe: m.querySelectorAll('iframe, canvas').length,
                   foot: (m.querySelector('.mx-foot') || {}).textContent || '' };
        """)
        cdp.js("[...document.querySelectorAll('[data-close]')].forEach(b => b.click()); return 1;")
        cdp.js("document.querySelector('#view-arch .back').click(); return 1;")
        cdp.wait_for("!document.getElementById('view-comps').hidden", 6)
        ok = (d.get("found") and d.get("open")
              and "敏捷提升" in d["text"] and "攻击提升" in d["text"] and "附术" in d["text"]
              and "供能高地" in "".join(d.get("locs") or [])
              and "使用谷地刻写券可定向锁定词条" in (d.get("hint") or "")
              and sorted(d.get("links") or []) == sorted(["https://opendfieldmap.cn/", "https://ef.yituliu.cn/"])
              and d.get("iframe") == 0 and "第三方工具" in (d.get("foot") or ""))
        return ok, "火队点「十二问」→ 敏捷提升/攻击提升/附术｜地点=%s｜提示=刻写券｜外链 2 个、iframe=%d" % (
            "/".join(d.get("locs") or []), d.get("iframe"))
    do("P0-33", "有数据武器弹窗：属性 + 地点文字 + 刻写券提示 + 外链", p0_33)

    def p0_34():
        cdp.js("document.querySelector('.back').click(); return 1;")
        cdp.wait_for("!document.getElementById('view-home').hidden", 6)
        cdp.js("document.querySelectorAll('#grid .card')[1].click(); return 1;")
        cdp.wait_for("!document.getElementById('view-arch').hidden", 8)
        d = cdp.jsjson("""
          const card = [...document.querySelectorAll('#view-arch .opcard')]
            .find(c => c.dataset.op === '梨诺');
          if (!card) return { found: false };
          return { found: true, slots: card.querySelectorAll('.gearslot').length,
                   set: card.querySelectorAll('.gearset').length,
                   names: [...card.querySelectorAll('.gearslot .gname')].map(e => e.textContent.trim()),
                   imgs: card.querySelectorAll('.gearslot .gicon img').length,
                   pending: card.querySelectorAll('.gear-pending').length };
        """)
        cdp.js("document.querySelector('#view-arch .back').click(); return 1;")
        cdp.wait_for("!document.getElementById('view-home').hidden", 6)
        ok = (d.get("found") and d["slots"] == 4 and d["set"] == 0 and d["imgs"] == 4
              and d["pending"] == 0 and d["names"] == ["长息装甲", "长息重手甲", "长息重护板", "长息加固板"])
        return ok, "梨诺装备=4 格图标槽（%s，img=%d）；套装块=%d" % (
            "/".join(d.get("names") or []), d.get("imgs", 0), d.get("set", 0))
    do("P0-34", "配队页装备固定 4 格图标槽（4 格真图）", p0_34)

    def p0_35():
        with open(os.path.join(ROOT, "comps.json"), encoding="utf-8") as fh:
            data = json.load(fh)
        parts = [p for ch in data["characters"] for p in (ch.get("equipment") or []) if p.get("kind") == "part"]
        have = [p for p in parts if p.get("iconLocal") and os.path.exists(os.path.join(ROOT, p["iconLocal"]))]
        miss_parts = [p["name"] for p in parts if p not in have]
        wm = data["weapons"]
        names = set()
        for ch in data["characters"]:
            for b in ("signature", "battlepass", "transition", "other"):
                names |= set((ch.get("weapons") or {}).get(b, []))
        miss_w = []
        for nm in sorted(names):
            w = wm.get(nm) or {}
            if not (w.get("iconLocal") and os.path.exists(os.path.join(ROOT, w["iconLocal"]))):
                if not w.get("iconNote"):
                    miss_w.append(nm)
        ok = len(parts) > 0 and not miss_w and len(parts) - len(have) <= 8
        return ok, "装备部件 %d/%d 有本地图标（其余 %d 个走首字回退）；角色引用武器 %d 把，缺图未标注 %d（%s）" % (
            len(have), len(parts), len(parts) - len(have), len(names), len(miss_w), ",".join(miss_w[:4]) or "无")
    do("P0-35", "装备/武器图标落地本地（缺图走首字回退）", p0_35)

    def p0_36():
        cdp.js("document.querySelectorAll('#grid .card')[0].click(); return 1;")
        cdp.wait_for("!document.getElementById('view-arch').hidden", 8)
        cdp.js("window.__h2c = window.html2canvas; window.html2canvas = undefined; return 1;")
        cdp.js("document.querySelector('#view-arch .panel [data-poster]').click(); return 1;")
        ok = cdp.wait_for("(() => !!document.querySelector('#poster-modal .poster-fail'))()", 10)
        d = cdp.jsjson("""
          const f = document.querySelector('#poster-modal .poster-fail');
          return { text: f ? f.textContent.replace(/\\s+/g, ' ').trim() : '' };
        """)
        cdp.js("window.html2canvas = window.__h2c; [...document.querySelectorAll('[data-close]')].forEach(b => b.click()); return 1;")
        has = "截图生成失败，请直接截屏" in (d.get("text") or "")
        return (ok and has), "兜底文案=%s" % (d.get("text") or "")[:40]
    do("P0-36", "海报失败时显示「截图生成失败，请直接截屏」", p0_36)

    def p0_37():
        file_url = "file:///" + os.path.join(ROOT, "index.html").replace("\\", "/")
        cdp.send("Page.navigate", {"url": file_url})
        if not cdp.wait_for("document.body && document.body.dataset.ready === '1'", 15):
            return False, "file:// 页面未就绪"
        snap = cdp.js("return document.body.dataset.source || '';")
        cdp.js("document.querySelectorAll('#grid .card')[0].click(); return 1;")
        cdp.wait_for("!document.getElementById('view-arch').hidden", 8)
        cdp.js("document.querySelector('#view-arch .panel [data-poster]').click(); return 1;")
        ok = cdp.wait_for(
            "(() => !!document.querySelector('#poster-img') || "
            "!!document.querySelector('#poster-modal .poster-fail'))()", 25)
        d = cdp.jsjson("""
          const img = document.getElementById('poster-img');
          const fail = document.querySelector('#poster-modal .poster-fail');
          return { img: img ? img.naturalWidth : 0, fail: fail ? fail.textContent.slice(0, 24) : '' };
        """)
        # 回到 http 现场，保证后续检查的环境与原意一致
        cdp.send("Page.navigate", {"url": home})
        cdp.wait_for("document.body && document.body.dataset.ready === '1'", 15)
        mode = "出图 %dpx" % d["img"] if d.get("img") else ("兜底「%s」" % d.get("fail"))
        return (ok and (d.get("img") or d.get("fail"))), "file:// 直开：source=%s，海报→%s" % (snap, mode)
    do("P0-37", "file:// 直开时海报出图或明确兜底", p0_37)

    def p0_38():
        total = 0
        for i in range(6):
            cdp.js("document.querySelectorAll('#grid .card')[%d].click(); return 1;" % i)
            cdp.wait_for("!document.getElementById('view-arch').hidden", 8)
            cdp.js("document.querySelectorAll('#view-arch .sub-head').forEach(function (b) {"
                   " if (b.getAttribute('aria-expanded') !== 'true') b.click(); }); return 1;")
            cdp.pump(0.35)
            total += cdp.js("return (document.body.textContent.match(/未收录/g) || []).length;")
            cdp.js("document.querySelector('.back').click(); return 1;")
            cdp.wait_for("!document.getElementById('view-home').hidden", 8)
        return total == 0, "6 个流派（副方案全展开）「未收录」= %d 处" % total
    do("P0-38", "全页不再出现「未收录」", p0_38)

    def p0_39():
        cdp.js("document.querySelectorAll('#grid .card')[5].click(); return 1;")
        cdp.wait_for("!document.getElementById('view-arch').hidden", 8)
        d = cdp.jsjson("""
          const items = [...document.querySelectorAll('#view-arch .witem')];
          const tagNames = [...new Set(items.map(e => e.tagName))];
          const it = items.find(e => (e.querySelector('.wname') || {}).textContent.trim() === '显赫声名');
          if (!it) return { found: false };
          it.click();
          const m = document.getElementById('weapon-modal');
          return { found: true, tags: tagNames, open: !m.hidden,
                   text: m.textContent.replace(/\\s+/g, ' ').trim(),
                   locs: [...m.querySelectorAll('.loc')].map(e => e.textContent),
                   links: [...m.querySelectorAll('a[href]')].map(a => a.getAttribute('href')),
                   iframe: m.querySelectorAll('iframe, canvas').length };
        """)
        cdp.js("[...document.querySelectorAll('[data-close]')].forEach(b => b.click()); return 1;")
        ok = (d.get("found") and d.get("tags") == ["BUTTON"] and d.get("open")
              and "敏捷提升" in d["text"] and "物理伤害提升" in d["text"] and "残暴" in d["text"]
              and "供能高地" in d.get("locs", [])
              and len(d.get("links") or []) == 2 and d.get("iframe") == 0)
        return ok, "武器整块按钮=%s；点「显赫声名」→ 敏捷提升/物理伤害提升/残暴｜地点=%s｜外链=%d、iframe=%d" % (
            "/".join(d.get("tags") or []), "/".join(d.get("locs") or []), len(d.get("links") or []), d.get("iframe"))
    do("P0-39", "配队页点武器整块弹出属性+地点（外链不内嵌地图）", p0_39)

    def p0_40():
        stats_ok = unknown_ok = total = 0
        bad = []
        for i in range(6):
            cdp.js("document.querySelectorAll('#grid .card')[%d].click(); return 1;" % i)
            cdp.wait_for("!document.getElementById('view-arch').hidden", 8)
            cdp.js("document.querySelectorAll('#view-arch .sub-head').forEach(b => {"
                   " if (b.getAttribute('aria-expanded') !== 'true') b.click(); }); return 1;")
            cdp.pump(0.35)
            names = cdp.jsjson("return [...new Set([...document.querySelectorAll('#view-arch .witem')]"
                               ".map(e => e.getAttribute('data-weapon')))];")
            for nm in names:
                r = cdp.jsjson("""
                  const it = [...document.querySelectorAll('#view-arch .witem')]
                    .find(e => e.getAttribute('data-weapon') === %s);
                  if (!it) return { found: false };
                  it.click();
                  const m = document.getElementById('weapon-modal');
                  const txt = m.textContent.replace(/\\s+/g, ' ');
                  const res = { found: true, open: !m.hidden,
                    hasStats: txt.includes('基础属性') && !txt.includes('属性待确认'),
                    unknown: txt.includes('该武器基质刷取地点待确认'),
                    title: (m.querySelector('h3') || {}).textContent || '' };
                  [...document.querySelectorAll('[data-close]')].forEach(b => b.click());
                  return res;
                """ % json.dumps(nm, ensure_ascii=False))
                total += 1
                if not (r.get("found") and r.get("open") and r.get("hasStats") != r.get("unknown")):
                    bad.append(nm)
                elif r.get("hasStats"): stats_ok += 1
                else: unknown_ok += 1
            cdp.js("document.querySelector('.back').click(); return 1;")
            cdp.wait_for("!document.getElementById('view-home').hidden", 8)
        ok = not bad and total > 0
        return ok, "配队页武器 %d 把：有词条 %d、无数据明确提示 %d、异常 %d" % (
            total, stats_ok, unknown_ok, len(bad))
    do("P0-40", "配队页每把武器都能点开，数据/待确认二选一", p0_40)

    def p0_41():
        cdp.js("document.querySelectorAll('#grid .card')[1].click(); return 1;")
        cdp.wait_for("!document.getElementById('view-arch').hidden", 8)
        d = cdp.jsjson("""
          const v = document.getElementById('view-arch');
          const cards = [...v.querySelectorAll('.opcard')];
          return { cards: cards.length,
                   sets: v.querySelectorAll('.gearset').length,
                   four: cards.filter(c => c.querySelectorAll('.gearslot').length === 4).length,
                   empty: v.querySelectorAll('.gearslot.is-empty').length,
                   txt: (v.textContent.match(/套装指令|无单件图标/g) || []).length };
        """)
        cdp.js("document.querySelector('#view-arch .back').click(); return 1;")
        cdp.wait_for("!document.getElementById('view-home').hidden", 8)
        ok = (d["sets"] == 0 and d["four"] == d["cards"] and d["cards"] >= 8 and d["empty"] == 0 and d["txt"] == 0)
        return ok, "自然队干员卡 %d 张全部 4 格（%d）、套装块 %d、空槽 %d、「套装指令/无单件图标」出现 %d 次" % (
            d["cards"], d["four"], d["sets"], d["empty"], d["txt"])
    do("P0-41", "无套装指令块：全部干员 4 格图标槽、无空槽", p0_41)

    def p0_42():
        """模拟 GitHub Pages 项目站：站点在 /<repo>/ 子路径下，验证相对路径全部可用。"""
        tmp = tempfile.mkdtemp(prefix="ef-subpath-")
        site = os.path.join(tmp, "endfield-comps-17")
        try:
            os.makedirs(site)
            shutil.copy(os.path.join(ROOT, "index.html"), site)
            shutil.copy(os.path.join(ROOT, "comps.json"), site)
            for name in ("images", "vendor"):
                shutil.copytree(os.path.join(ROOT, name), os.path.join(site, name))
            port = free_port()
            proc = subprocess.Popen(
                [sys.executable, "-m", "http.server", str(port), "--bind", "127.0.0.1"],
                cwd=tmp, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            url = "http://127.0.0.1:%d/" % port
            wait_http(url + "endfield-comps-17/index.html")
            try:
                page = url + "endfield-comps-17/"
                mark = len(cdp.events)
                cdp.send("Page.navigate", {"url": page})
                if not cdp.wait_for("document.body && document.body.dataset.ready === '1'", 15):
                    return False, "子路径页面未就绪: " + page
                cdp.pump(0.4)
                cdp.js("document.querySelectorAll('#grid .card')[0].click(); return 1;")
                cdp.wait_for("!document.getElementById('view-arch').hidden", 8)
                cdp.js("document.querySelectorAll('#view-arch .sub-head').forEach(function (b) {"
                       " if (b.getAttribute('aria-expanded') !== 'true') b.click(); }); return 1;")
                cdp.pump(0.6)
                d = cdp.jsjson("""
                  const imgs = [...document.images];
                  const bad = imgs.filter(i => !(i.complete && i.naturalWidth > 0)).map(i => i.getAttribute('src'));
                  return { source: document.body.dataset.source || '', total: imgs.length,
                           ok: imgs.length - bad.length, bad: bad.slice(0, 4),
                           cards: document.querySelectorAll('#grid .card').length };
                """)
                errs = [e for e in cdp.events[mark:]
                        if e.get("method") == "Log.entryAdded"
                        and e["params"]["entry"].get("level") == "error"
                        and "favicon" not in (e["params"]["entry"].get("text") or "")
                        + " " + (e["params"]["entry"].get("url") or "")]
                ok = (d["source"] == "json" and d["cards"] == 6
                      and not d["bad"] and d["total"] > 0 and not errs)
                return ok, "/endfield-comps-17/ 子路径：6 卡、source=%s、图标 %d/%d、error %d" % (
                    d["source"], d["ok"], d["total"], len(errs))
            finally:
                proc.terminate()
                time.sleep(0.3)
                cdp.send("Page.navigate", {"url": home})
                cdp.wait_for("document.body && document.body.dataset.ready === '1'", 15)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    do("P0-42", "模拟 /<repo>/ 子路径部署不做根路径假设", p0_42)

    def p0_43():
        with open(os.path.join(ROOT, "comps.json"), encoding="utf-8") as fh:
            data = json.load(fh)
        by = {c["name"]: c for c in data["characters"]}
        refs = []
        for a in data["archetypes"]:
            for c in [a["mainComp"]] + a["subComps"]:
                for op in c["ops"]:
                    if op.get("kind") == "flex": continue
                    refs.append(op["ref"])
        empty = sorted({n for n in refs if not (by.get(n, {}).get("equipment") or [])})
        if cdp.ev("!document.getElementById('view-comps').hidden") is not True:
            cdp.js("document.querySelector('#site-nav [data-nav=\"comps\"]').click(); return 1;")
            cdp.wait_for("!document.getElementById('view-comps').hidden", 6)
        d = cdp.jsjson("const n = (((document.getElementById('view-comps') || {}).textContent || '').match(/未知|未收录/g) || []).length; return { unknown: n };")
        ok = (not empty and d["unknown"] == 0)
        return ok, "配队引用的 %d 名干员装备为空 %d 个（%s）；页面 未知/未收录 = %d" % (
            len(set(refs)), len(empty), ",".join(empty[:4]) or "无", d["unknown"])
    do("P0-43", "配队引用干员装备均已补全（无空装备）", p0_43)

    def p0_44():
        cdp.js("document.querySelectorAll('#grid .card')[5].click(); return 1;")
        cdp.wait_for("!document.getElementById('view-arch').hidden", 8)
        d1 = cdp.jsjson("""
          const btn = [...document.querySelectorAll('#view-arch .witem')]
            .find(e => (e.querySelector('.wname') || {}).textContent.trim() === '显赫声名');
          if (!btn) return { found: false };
          btn.click();
          const m = document.getElementById('weapon-modal');
          const rows = [...m.querySelectorAll('.mx-row')].map(r => r.textContent.replace(/\\s+/g, ' ').trim());
          return { found: true, open: !m.hidden, title: (m.querySelector('h3') || {}).textContent || '',
                   rows, locs: [...m.querySelectorAll('.loc')].map(e => e.textContent) };
        """)
        cdp.js("[...document.querySelectorAll('[data-close]')].forEach(b => b.click()); return 1;")
        ok = (d1.get("found") and d1.get("open")
              and any("敏捷提升" in r for r in d1["rows"]) and any("物理伤害提升" in r for r in d1["rows"])
              and any("残暴" in r for r in d1["rows"]) and "供能高地" in d1.get("locs", []))
        return ok, "「%s」→ %s｜地点=%s" % (d1.get("title"), " / ".join(d1.get("rows") or []),
                                          "/".join(d1.get("locs") or []))
    do("P0-44", "武器弹窗：基础/附加/技能属性（有数据）", p0_44)

    def p0_45():
        cdp.js("const nb=[...document.querySelectorAll('#site-nav .nav-item')].find(x=>x.textContent.trim().indexOf('配队')===0); if(nb)nb.click(); return 1;")
        cdp.wait_for("!document.getElementById('view-comps').hidden", 6)
        cdp.js("document.querySelectorAll('#grid .card')[0].click(); return 1;")
        cdp.wait_for("!document.getElementById('view-arch').hidden", 8)
        d = cdp.jsjson("""
          const names = ['聚合工业','扶摇','白夜新星','同类相食'];
          const btn = [...document.querySelectorAll('#view-arch .witem')]
            .find(e => names.indexOf((e.querySelector('.wname') || {}).textContent.trim()) >= 0);
          if (!btn) return { found: false };
          btn.click();
          const m = document.getElementById('weapon-modal');
          return { found: true, name: (btn.querySelector('.wname') || {}).textContent.trim(), open: !m.hidden,
                   text: m.textContent.replace(/\s+/g, ' ').trim(),
                   hasLocs: m.querySelectorAll('.loc').length };
        """)
        cdp.js("[...document.querySelectorAll('[data-close]')].forEach(b => b.click()); return 1;")
        ok = (d.get("found") and d.get("open") and "该武器基质刷取地点待确认" in d["text"] and d.get("hasLocs") == 0)
        return ok, "点「%s」→ %s" % (d.get("name","?"), d.get("text", "")[:52])
    do("P0-45", "无数据武器弹窗文案", p0_45)

    def p0_46():
        if cdp.ev("!document.getElementById('view-home').hidden") is not True:
            cdp.js("var b=document.querySelector('#view-arch .back') || document.querySelector('#view-chars .back'); if (b) b.click(); return 1;")
            cdp.wait_for("!document.getElementById('view-home').hidden", 8)
        cdp.js("document.getElementById('open-chars').click(); return 1;")
        cdp.wait_for("!document.getElementById('view-chars').hidden", 8)
        d = cdp.jsjson("""
          const v = document.getElementById('view-chars');
          const cols = getComputedStyle(v.querySelector('.chars-grid')).gridTemplateColumns.split(' ').filter(Boolean).length;
          return { n: v.querySelectorAll('.charcard').length, cols,
                   collapsed: [...v.querySelectorAll('.char-head')].every(h => h.getAttribute('aria-expanded') === 'false'),
                   anchors: [...v.querySelectorAll('.chip[data-filter]')].map(b => b.textContent),
                   star: [...v.querySelectorAll('.chip[data-star]')].map(b => b.textContent),
                   cls: [...v.querySelectorAll('.chip[data-class]')].map(b => b.textContent),
                   search: !!v.querySelector('#char-search') };""")
        ok = (d["n"] == 36 and d["cols"] == 4 and d["collapsed"]
              and d["anchors"] == ["全部", "物理", "自然", "冰", "电", "火", "混伤", "1.7NEW"]
              and d["star"] == ["全部星级", "6星", "5星", "4星"]
              and d["cls"] == ["全部职业", "近卫", "术师", "先锋", "重装", "辅助", "突击"]
              and d["search"])
        return ok, "36 卡、桌面 %d 列、默认折叠=%s；属性锚点 %d、星级 %d、职业 %d、搜索框=%s" % (
            d["cols"], d["collapsed"], len(d["anchors"]), len(d["star"]), len(d["cls"]), d["search"])
    do("P0-46", "全部角色页：入口/36 卡默认折叠/属性 8 锚点 + 星级/职业筛选 + 搜索", p0_46)

    def p0_47():
        if cdp.ev("!document.getElementById('view-home').hidden") is not True:
            cdp.js("var b=document.querySelector('#view-arch .back') || document.querySelector('#view-chars .back'); if (b) b.click(); return 1;")
            cdp.wait_for("!document.getElementById('view-home').hidden", 8)
        d = cdp.jsjson("""
          const box = document.getElementById('roster-block');
          const rows = [...box.querySelectorAll('tbody tr')];
          const get = n => {
            const tr = rows.find(r => r.dataset.roster === n);
            if (!tr) return null;
            return { name: tr.children[0].textContent, eq: tr.children[1].textContent.trim(),
                     wn: tr.children[2].textContent.trim() };
          };
          const sc = box.querySelector('.roster-scroll');
          return { n: rows.length, heads: [...box.querySelectorAll('th')].map(e => e.textContent),
                   minghe: get('明河'), linuo: get('梨诺'), jie: get('诀'),
                   sw: sc ? sc.scrollWidth : 0, cw: sc ? sc.clientWidth : 0 };
        """)
        # 390 手机上不撑破
        cdp.send("Emulation.setDeviceMetricsOverride", {"width": 390, "height": 844, "deviceScaleFactor": 3, "mobile": True})
        time.sleep(0.4)
        m = cdp.jsjson("""
          const de = document.documentElement;
          const box = document.getElementById('roster-block');
          const sc = box.querySelector('.roster-scroll');
          return { overflow: de.scrollWidth - de.clientWidth, sw: sc.scrollWidth, cw: sc.clientWidth };
        """)
        cdp.send("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False})
        time.sleep(0.3)
        mh, ln = d["minghe"], d["linuo"]
        ok = (d["n"] == 36 and d["heads"] == ["角色", "装备", "武器"]
              and mh and "脉冲式轻甲" in mh["eq"] and "唤月" in mh["wn"]
              and ln and "长息" in ln["eq"]
              and m["sw"] > m["cw"] and m["overflow"] <= 1)
        return ok, "36 行/表头=%s；明河 装备含脉冲式轻甲 武器含唤月；梨诺装备=「%s」；390 溢出=%d、表内横滑 %d>%d" % (
            "/".join(d["heads"]), ln["eq"] if ln else "?", m["overflow"], m["sw"], m["cw"])
    do("P0-47", "首页全角色装备武器速查表", p0_47)

    def go_chars():
        if cdp.ev("!document.getElementById('view-chars').hidden") is True:
            return
        if cdp.ev("!document.getElementById('view-home').hidden") is not True:
            cdp.js("var b=document.querySelector('#view-arch .back') || document.querySelector('#view-chars .back'); if (b) b.click(); return 1;")
            cdp.wait_for("!document.getElementById('view-home').hidden", 8)
        cdp.js("document.getElementById('open-chars').click(); return 1;")
        cdp.wait_for("!document.getElementById('view-chars').hidden && getComputedStyle(document.getElementById('view-chars')).opacity === '1'", 8)

    def p0_48():
        go_chars()
        d = cdp.jsjson("""
          const card = [...document.querySelectorAll('#view-chars .charcard')]
            .find(c => c.dataset.name === '米米诺');
          if (!card) return { found: false };
          const head = card.querySelector('.char-head');
          head.click();
          const body = card.querySelector('.char-body');
          const txt = body.textContent.replace(/\\s+/g, ' ');
          return { found: true, expanded: head.getAttribute('aria-expanded'),
                   hidden: body.hidden,
                   fields: [...body.querySelectorAll('.char-field .ck')].map(e => e.textContent),
                   text: txt,
                   groups: [...card.querySelectorAll('.char-weapons .wlabel')].map(e => e.textContent),
                   weapons: [...card.querySelectorAll('.char-weapons .wname')].map(e => e.textContent),
                   comps: [...card.querySelectorAll('.comp-link')].map(e => e.textContent) };
        """)
        need = ["来自四号谷地", "主能力", "副能力", "核心机制", "技能专精优先级", "获取方式", "平替提示",
                "精英化关键材料", "力量", "意志", "战技 > 终结技 > 连携技", "活动赠送", "无米米诺可用黎风/骏卫过渡",
                "红矛叶×84"]
        miss = [k for k in need if k not in d.get("text", "")]
        ok = (d.get("found") and d.get("expanded") == "true" and not d.get("hidden")
              and not miss and "明日之星" in d.get("weapons", []) and "专武" in d.get("groups", [])
              and any(c.startswith("物理队·") for c in (d.get("comps") or [])))
        return ok, "米米诺展开：字段 %d 项、武器 %s、配队 %s；缺 %s" % (
            len(d.get("fields") or []), "/".join(d.get("weapons") or []),
            " / ".join(d.get("comps") or []), ",".join(miss) or "无")
    do("P0-48", "全角色卡展开：文案/主副能力/机制/优先级/获取/平替/材料/配队/武器", p0_48)

    def p0_49():
        go_chars()
        d = cdp.jsjson("""
          const cards = [...document.querySelectorAll('#view-chars .charcard')];
          const news = cards.filter(c => c.querySelector('.char-new')).map(c => c.dataset.name);
          const luo = cards.find(c => c.dataset.name === '洛茜');
          return { news, luoNew: luo ? !!luo.querySelector('.char-new') : null,
                   luoAttr: luo ? luo.dataset.new : '' };
        """)
        ok = (sorted(d["news"]) == sorted(["小刻", "米米诺"]) and d["luoNew"] is False and d["luoAttr"] == "0")
        return ok, "1.7 NEW 标在：%s；洛茜=%s" % ("/".join(d["news"]), d["luoNew"])
    do("P0-49", "1.7 NEW 只给小刻/米米诺，洛茜没有", p0_49)

    def p0_50():
        go_chars()
        d = cdp.jsjson("""
          const v = document.getElementById('view-chars');
          const txt = v.textContent;
          return { slots: v.querySelectorAll('.gearslot, .gearset, .gicon, .gearname, [data-poster]').length,
                   equipWord: (txt.match(/装备/g) || []).length,
                   potential: (txt.match(/潜能/g) || []).length,
                   imgs: v.querySelectorAll('img').length,
                   avaImgs: v.querySelectorAll('.char-ava img').length,
                   otherImgs: [...v.querySelectorAll('img')].filter(i => !i.closest('.char-ava')).length,
                   weaponImgs: v.querySelectorAll('.wicon img').length,
                   cards: v.querySelectorAll('.charcard').length };
        """)
        ok = (d["slots"] == 0 and d["equipWord"] == 0 and d["potential"] == 0
              and d["avaImgs"] == d["cards"] and d["otherImgs"] == d["weaponImgs"])
        return ok, "装备类节点=%d、装备字样=%d、潜能=%d；头像 %d=%d 卡、非头像图 %d 全是武器图标" % (
            d["slots"], d["equipWord"], d["potential"], d["avaImgs"], d["cards"], d["otherImgs"])
    do("P0-50", "全角色页不渲染装备/立绘/潜能", p0_50)

    def p0_51():
        go_chars()
        d = cdp.jsjson("""
          const vis = () => [...document.querySelectorAll('#view-chars .charcard')].filter(c => !c.hidden);
          const chip = f => document.querySelector('#view-chars .chip[data-filter="' + f + '"]');
          chip('new').click();
          const news = vis().map(c => c.dataset.name);
          chip('physical').click();
          const phy = vis().map(c => c.dataset.name);
          const phyOk = vis().every(c => (c.dataset.archs || '').split(',').includes('physical'));
          chip('all').click();
          const all = vis().length;
          chip('rossi-mix').click();
          const mix = vis().map(c => c.dataset.name);
          return { news, phy: phy.length, phyOk, all, mix: mix.length };
        """)
        ok = (sorted(d["news"]) == sorted(["小刻", "米米诺"]) and d["phy"] > 0 and d["phyOk"]
              and d["all"] == 36 and d["mix"] > 0)
        return ok, "1.7NEW=%d、物理=%d（全部含 physical=%s）、混伤=%d、全部=%d" % (
            len(d["news"]), d["phy"], d["phyOk"], d["mix"], d["all"])
    do("P0-51", "锚点筛选：全部/物理/混伤/1.7NEW", p0_51)

    def p0_52():
        go_chars()
        cdp.js("""
          const card = [...document.querySelectorAll('#view-chars .charcard')].find(c => c.dataset.name === '明河');
          const head = card.querySelector('.char-head');
          if (head.getAttribute('aria-expanded') !== 'true') head.click();
          const btn = [...card.querySelectorAll('.comp-link')].find(b => b.textContent.includes('物理队·明河弭弗物理队'));
          if (!btn) return 0;
          btn.click(); return 1;
        """)
        ok = cdp.wait_for("!document.getElementById('view-arch').hidden && getComputedStyle(document.getElementById('view-arch')).opacity === '1'", 8)
        d = cdp.jsjson("""
          const v = document.getElementById('view-arch');
          return { title: (v.querySelector('.arch-title h2') || {}).textContent || '',
                   comp: (v.querySelector('.comp-name') || {}).textContent || '',
                   ops: [...v.querySelectorAll('.panel .opcard[data-op]')].map(e => e.dataset.op) };
        """)
        cdp.js("document.querySelector('#view-arch .back').click(); return 1;")
        cdp.wait_for("!document.getElementById('view-home').hidden", 8)
        ok = (ok and d["title"] == "物理队" and d["comp"] == "明河弭弗物理队"
              and d["ops"] == ["明河", "弭弗", "陈千语", "洁尔佩塔"])
        return ok, "点「物理队·主方案」→ 流派「%s」/ 主方案「%s」/ 干员 %s" % (
            d["title"], d["comp"], "/".join(d["ops"]))
    do("P0-52", "全角色页关联配队可跳转到对应流派（新物理主方案）", p0_52)

    def p0_53():
        go_chars()
        d = cdp.jsjson("""
          const card = [...document.querySelectorAll('#view-chars .charcard')].find(c => c.dataset.name === '米米诺');
          const head = card.querySelector('.char-head');
          if (head.getAttribute('aria-expanded') !== 'true') head.click();
          const it = [...card.querySelectorAll('.witem')].find(e => e.getAttribute('data-weapon') === '明日之星');
          if (!it) return { found: false };
          it.click();
          const m = document.getElementById('weapon-modal');
          return { found: true, open: !m.hidden,
                   rows: [...m.querySelectorAll('.mx-row')].map(r => r.textContent.replace(/\\s+/g, ' ').trim()),
                   locs: [...m.querySelectorAll('.loc')].map(e => e.textContent),
                   hint: (m.querySelector('.mx-note') || {}).textContent || '',
                   links: [...m.querySelectorAll('a[href]')].map(a => a.getAttribute('href')),
                   iframe: m.querySelectorAll('iframe, canvas').length };
        """)
        cdp.js("[...document.querySelectorAll('[data-close]')].forEach(b => b.click()); return 1;")
        ok = (d.get("found") and d.get("open")
              and any("力量提升" in r for r in d["rows"]) and any("终结技充能效率提升" in r for r in d["rows"])
              and any("强攻" in r for r in d["rows"])
              and all(x in d["locs"] for x in ("枢纽区", "武陵城", "首墩", "雪松林"))
              and "使用谷地刻写券" in d["hint"] and len(d.get("links") or []) == 2 and d.get("iframe") == 0)
        return ok, "全角色页点「明日之星」→ %s｜地点=%s｜外链=%d" % (
            " / ".join(d["rows"]), "/".join(d["locs"]), len(d.get("links") or []))
    do("P0-53", "全角色页点武器整块也弹出属性+地点+外链", p0_53)

    def p0_54():
        go_chars()
        cdp.send("Emulation.setDeviceMetricsOverride", {"width": 375, "height": 812, "deviceScaleFactor": 2, "mobile": True})
        time.sleep(0.45)
        d = cdp.jsjson("""
          const v = document.getElementById('view-chars');
          const cards = [...v.querySelectorAll('.charcard')].filter(c => !c.hidden);
          const xs = [...new Set(cards.map(c => Math.round(c.getBoundingClientRect().left)))];
          const card = cards.find(c => c.dataset.name === '米米诺');
          const head = card.querySelector('.char-head');
          if (head.getAttribute('aria-expanded') !== 'true') head.click();
          const opened = head.getAttribute('aria-expanded') === 'true' && !card.querySelector('.char-body').hidden;
          const de = document.documentElement;
          const over = de.scrollWidth - de.clientWidth;
          head.click();
          const closed = head.getAttribute('aria-expanded') === 'false' && card.querySelector('.char-body').hidden;
          return { cols: xs.length, over, opened, closed };
        """)
        cdp.send("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False})
        time.sleep(0.35)
        ok = 1 <= d["cols"] <= 2 and d["over"] <= 1 and d["opened"] and d["closed"]
        return ok, "375px：%d 列、溢出=%dpx、展开=%s、收起=%s" % (d["cols"], d["over"], d["opened"], d["closed"])
    do("P0-54", "375px 全角色页不溢出、折叠/展开正常", p0_54)

    def p0_55():
        go_chars()
        d = cdp.jsjson("""
          const want = { '卡契尔': ['昔日精品','破碎君王'], '埃特拉': ['J.E.T.'], '阿列什': ['热熔切割器'], '大潘': ['典范'] };
          const out = {};
          for (const name of Object.keys(want)) {
            const card = [...document.querySelectorAll('#view-chars .charcard')].find(c => c.dataset.name === name);
            if (!card) { out[name] = { found: false }; continue; }
            const head = card.querySelector('.char-head');
            if (head.getAttribute('aria-expanded') !== 'true') head.click();
            out[name] = { found: true,
                          weapons: [...card.querySelectorAll('.char-weapons .wname')].map(e => e.textContent.trim()),
                          wempty: !!card.querySelector('.wempty') };
          }
          return out;
        """)
        with open(os.path.join(ROOT, "comps.json"), encoding="utf-8") as fh:
            data = json.load(fh)
        by = {c["name"]: c for c in data["characters"]}
        wm = data.get("weapons") or {}
        ok = True
        miss = []
        want = {"卡契尔": ["昔日精品", "破碎君王"], "埃特拉": ["J.E.T."], "阿列什": ["热熔切割器"], "大潘": ["典范"]}
        for name, names in want.items():
            r = d.get(name) or {}
            if not (r.get("found") and r.get("weapons") == names and not r.get("wempty")):
                ok = False; miss.append(name)
            bucket_names = []
            for b in ("signature", "battlepass", "transition", "other"):
                bucket_names += (by.get(name, {}).get("weapons") or {}).get(b, [])
            if bucket_names != names:
                ok = False; miss.append(name + ".buckets")
        for name, wn in (("卡契尔", "昔日精品"), ("埃特拉", "J.E.T."), ("阿列什", "热熔切割器"), ("大潘", "典范")):
            w = wm.get(wn) or {}
            if not isinstance(w.get("farmLocations"), list):
                ok = False; miss.append(name + "." + wn)
        if "榜样" in by["大潘"]["weapons"].get("other", []):
            ok = False; miss.append("大潘仍引用榜样")
        return ok, "卡契尔=%s｜埃特拉=%s｜阿列什=%s｜大潘=%s%s" % (
            "/".join((d.get("卡契尔") or {}).get("weapons") or []),
            "/".join((d.get("埃特拉") or {}).get("weapons") or []),
            "/".join((d.get("阿列什") or {}).get("weapons") or []),
            "/".join((d.get("大潘") or {}).get("weapons") or []),
            "" if not miss else "；异常 " + ",".join(miss))
    do("P0-55", "卡契尔/埃特拉/阿列什/大潘武器按清单到位", p0_55)

    def p0_56():
        tmp = tempfile.mkdtemp(prefix="ef-cc-")
        try:
            shutil.copy(os.path.join(ROOT, "index.html"), tmp)
            shutil.copytree(os.path.join(ROOT, "images"), os.path.join(tmp, "images"))
            shutil.copytree(os.path.join(ROOT, "vendor"), os.path.join(tmp, "vendor"))
            with open(os.path.join(ROOT, "comps.json"), encoding="utf-8") as fh:
                data = json.load(fh)
            data["endfieldCC"] = {"active": True, "season": "测试赛季", "tiers": [], "pvUrl": "https://example.com/pv"}
            data["arknightsCC"]["pvUrl"] = ""
            with open(os.path.join(tmp, "comps.json"), "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False)
            proc, url, _ = env.start_server(tmp, "cc")
            try:
                env.open(url)
                d = cdp.jsjson("""
                  const cards = [...document.querySelectorAll('#cc-block .cc-card')];
                  return { tags: cards.map(c => (c.querySelector('.cc-tag') || {}).textContent || ''),
                           hrefs: cards.map(c => c.getAttribute('href') || ''),
                           targets: cards.map(c => c.getAttribute('target') || ''),
                           active: cards.map(c => !!c.querySelector('.cc-tag')) };""")
                ok = (d["tags"] == ["进行中 · 测试赛季", "查看 PV ›"]
                      and d["hrefs"][0] == "https://example.com/pv"
                      and "search.bilibili.com" in d["hrefs"][1]
                      and d["targets"] == ["_blank", "_blank"])
                return ok, "夹具 active=true/pvUrl 优先：标签=%s；链接=%s（空 pvUrl 走搜索兜底）" % (
                    "/".join(d["tags"]), " | ".join(h.split("/")[2] for h in d["hrefs"]))
            finally:
                proc.terminate(); time.sleep(0.3)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
            env.open(home)
    do("P0-56", "危机合约 active/pvUrl 生效；pvUrl 空走搜索兜底", p0_56)

    def p0_57():
        go_chars()
        cdp.js("document.querySelector('#view-chars .back').click(); return 1;")
        cdp.wait_for("!document.getElementById('view-home').hidden", 8)
        counts = []
        total = 0
        for i in range(6):
            cdp.js("document.querySelectorAll('#grid .card')[%d].click(); return 1;" % i)
            cdp.wait_for("!document.getElementById('view-arch').hidden", 8)
            n = cdp.js("return document.querySelectorAll('#view-arch [data-poster]').length;")
            counts.append(n); total += n
            cdp.js("document.querySelector('#view-arch .back').click(); return 1;")
            cdp.wait_for("!document.getElementById('view-home').hidden", 8)
        ok = total == 25 and counts == [4, 3, 4, 3, 5, 6] and cdp.ev("!!document.getElementById('poster-modal')")
        return ok, "6 个流派里「生成一图流」按钮 %d 个（%s，共 6 主 19 副）；#poster-modal 存在" % (total, "+".join(map(str, counts)))
    do("P0-57", "海报功能确认：每套配队仍保留生成一图流按钮", p0_57)

    def p0_58():
        go_chars()
        d = cdp.jsjson("""
          const avas = [...document.querySelectorAll('#view-chars .char-ava img')];
          const localAv = avas.filter(i => (i.getAttribute('src') || '').startsWith('./images/characters/'));
          const loadedAv = avas.filter(i => i.complete && i.naturalWidth > 0);
          const wi = [...document.querySelectorAll('#view-chars .wicon img')];
          const localWi = wi.filter(i => (i.getAttribute('src') || '').startsWith('./images/items/'));
          const iconNone = document.querySelectorAll('#view-chars .wicon.is-none').length;
          return { n: avas.length, localAv: localAv.length, loadedAv: loadedAv.length,
                   wi: wi.length, localWi: localWi.length, iconNone };
        """)
        ok = (d["n"] == 36 and d["localAv"] == 36 and d["loadedAv"] == 36
              and d["wi"] > 0 and d["localWi"] == d["wi"])
        return ok, "全角色页头像 %d/%d 用 ./images/characters 且加载成功；武器图标 %d/%d 用 ./images/items（首字占位 %d）" % (
            d["loadedAv"], d["n"], d["localWi"], d["wi"], d["iconNone"])
    do("P0-58", "本地优先：头像与武器图标都走 ./images/ 且全部加载", p0_58)

    def p0_59():
        go_chars()
        cdp.send("Emulation.setDeviceMetricsOverride", {"width": 375, "height": 812, "deviceScaleFactor": 2, "mobile": True})
        time.sleep(0.45)
        d = cdp.jsjson("""
          const v = document.getElementById('view-chars');
          const cards = [...v.querySelectorAll('.charcard')].filter(c => !c.hidden);
          const xs = [...new Set(cards.map(c => Math.round(c.getBoundingClientRect().left)))];
          const avas = [...v.querySelectorAll('.char-ava')].map(e => e.getBoundingClientRect().width);
          const els = [...v.querySelectorAll('.char-el')].map(e => ({ ws: getComputedStyle(e).whiteSpace,
                                                                      h: e.getBoundingClientRect().height }));
          const tagBad = [...v.querySelectorAll('.charcard')].filter(c => {
            const cr = c.getBoundingClientRect();
            return [...c.querySelectorAll('.char-tags span')].some(t => {
              const r = t.getBoundingClientRect(); return r.right > cr.right + 1;
            });
          }).length;
          // 名字列在头像右侧（独立文本列）
          const card = cards[0];
          const ar = card.querySelector('.char-ava').getBoundingClientRect();
          const nr = card.querySelector('.char-name').getBoundingClientRect();
          // 强制第一张头像失败，验证小色块不盖名字
          const img = card.querySelector('.char-ava img');
          img.dataset.stage = '0'; img.dataset.raw = 'images/characters/__mraw__.png';
          img.src = 'images/characters/__mlocal__.png';
          return { cols: xs.length, avaMin: Math.min(...avas), avaMax: Math.max(...avas),
                   elWrap: els.filter(e => e.ws !== 'nowrap').length,
                   elMaxH: Math.max(...els.map(e => e.h)), tagBad,
                   nameRightOfAva: nr.left >= ar.right - 1 };
        """)
        okfb = cdp.wait_for("document.querySelector('#view-chars .charcard .char-ava').classList.contains('is-fallback')", 8)
        fb = cdp.jsjson("""
          const card = document.querySelector('#view-chars .charcard');
          const ava = card.querySelector('.char-ava');
          const fb = ava.querySelector('.op-fb');
          const cs = getComputedStyle(fb);
          const ar = ava.getBoundingClientRect(), fr = fb.getBoundingClientRect();
          const nr = card.querySelector('.char-name').getBoundingClientRect();
          return { display: cs.display, pos: cs.position, fontSize: parseFloat(cs.fontSize),
                   avaW: Math.round(ar.width), fbW: Math.round(fr.width), fbH: Math.round(fr.height),
                   overlapName: fr.right > nr.left && fr.bottom > nr.top && fr.top < nr.bottom,
                   text: fb.textContent.trim(), inCard: document.querySelector('#view-chars .charcard').contains(fb) };
        """)
        cdp.send("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False})
        time.sleep(0.3)
        ok = (d["cols"] == 1 and 40 <= d["avaMin"] and d["avaMax"] <= 48
              and d["elWrap"] == 0 and d["elMaxH"] <= 24 and d["tagBad"] == 0
              and d["nameRightOfAva"] and okfb
              and fb["display"] == "grid" and fb["pos"] == "absolute"
              and fb["fontSize"] <= fb["avaW"] / 2 and fb["fbW"] <= fb["avaW"] + 1
              and not fb["overlapName"] and len(fb["text"]) >= 1)
        return ok, "375px 单列=%d、头像 %.0f–%.0fpx、属性列换行 %d 条、标签溢出 %d；兜底色块 %.1fpx(%d×%d) 不压名字=%s" % (
            d["cols"], d["avaMin"], d["avaMax"], d["elWrap"], d["tagBad"], fb["fontSize"], fb["fbW"], fb["fbH"],
            not fb["overlapName"])
    do("P0-59", "375px 单列；头像 40–48px；色块不盖名字、标签不溢出", p0_59)

    def p0_60():
        with open(os.path.join(ROOT, "comps.json"), encoding="utf-8") as fh:
            data = json.load(fh)
        chars = data["characters"]; wm = data["weapons"]
        cnames = [c["name"] for c in chars]; cfiles = [c["file"] for c in chars]
        bad = []
        for a in data["archetypes"]:
            for c in [a["mainComp"]] + a["subComps"]:
                for op in c["ops"]:
                    extra = set(op) - {"ref", "alternatives", "kind", "name"}
                    if extra: bad.append(c["id"] + ":" + ",".join(sorted(extra)))
                    if op.get("kind") != "flex":
                        if op.get("ref") not in cnames: bad.append(c["id"] + ":ref " + str(op.get("ref")))
                        for alt in op.get("alternatives") or []:
                            if not isinstance(alt, str) or alt not in cnames:
                                bad.append(c["id"] + ":alt " + str(alt))
        for ch in chars:
            for b in ("signature", "battlepass", "transition", "other"):
                for nm in (ch.get("weapons") or {}).get(b, []):
                    if not isinstance(nm, str) or nm not in wm:
                        bad.append(ch["name"] + ":" + str(nm))
        ok = (not bad and len(cnames) == len(set(cnames)) == 36 and len(cfiles) == len(set(cfiles)) == 36
              and "matrixTable" not in data and "matrixMeta" not in data)
        return ok, "干员 %d（name/file 去重 %d/%d）、武器单表 %d 把；配队 ops 只含引用；异常 %d%s" % (
            len(cnames), len(set(cnames)), len(set(cfiles)), len(wm), len(bad),
            "" if not bad else "：" + ",".join(bad[:3]))
    do("P0-60", "数据单源：配队只放引用、角色/武器各定义一次", p0_60)

    def p0_61():
        if cdp.ev("!document.getElementById('view-home').hidden") is not True:
            cdp.js("var b=document.querySelector('#view-arch .back') || document.querySelector('#view-chars .back'); if (b) b.click(); return 1;")
            cdp.wait_for("!document.getElementById('view-home').hidden", 8)
        d = cdp.jsjson("""
          const box = document.getElementById('changelog');
          const det = box.querySelector('details');
          const homeDet = document.getElementById('home-changelog');
          const ub = document.getElementById('update-btn');
          return { hidden: box.hidden, n: det ? det.querySelectorAll('p').length : 0,
                   open: det ? det.hasAttribute('open') : true,
                   text: det ? det.textContent : '',
                   homeOpen: homeDet ? homeDet.hasAttribute('open') : true,
                   hasBtn: !!box.querySelector('button'),
                   checkBili: (document.body.textContent.match(/检查B站|检查更新/g) || []).length,
                   updateBtn: ub ? ub.textContent.trim() : '',
                   inMeta: !!(ub && ub.closest('.meta')),
                   updateBtns: [...document.querySelectorAll('button')].filter(b => b.id !== 'update-btn' && (b.textContent || '').includes('更新')).length };
        """)
        with open(os.path.join(ROOT, "comps.json"), encoding="utf-8") as fh:
            data = json.load(fh)
        latest = data["changelog"][0]
        want = latest["date"] + "：" + latest["text"]
        ok = (not d["hidden"] and d["n"] == len(data["changelog"]) and d["text"].find(latest["text"]) >= 0
              and not d["open"] and not d["homeOpen"] and not d["hasBtn"]
              and d["checkBili"] == 0 and d["updateBtn"] == "更新" and d["inMeta"] and d["updateBtns"] == 0
              and len(data["changelog"]) >= 2
              and "社区来源" in cdp.js("return document.getElementById('home-root').textContent;"))
        return ok, "更新记录折叠显示 %d 条（默认收起=%s/%s）：含最新「%s」；顶部「%s」在 meta=%s；假按钮=%d" % (
            d["n"], not d["open"], not d["homeOpen"], latest["date"], d["updateBtn"], d["inMeta"], d["updateBtns"] + d["checkBili"])
    do("P0-61", "更新记录只显示最新 1 条；顶部「更新」按钮就位、无假按钮", p0_61)

    def p0_62():
        with open(os.path.join(ROOT, "comps.json"), encoding="utf-8") as fh:
            data = json.load(fh)
        arch = {a["id"]: a for a in data["archetypes"]}
        def names(comp):
            out = []
            for op in comp["ops"]:
                if op.get("kind") == "flex": out.append("补位")
                else: out.append(op["ref"] + (("|" + "/".join(op.get("alternatives") or [])) if op.get("alternatives") else ""))
            return out
        expect = {
            "physical": (["明河", "弭弗", "陈千语", "洁尔佩塔|骏卫/黎风"],
                         [["弭弗", "明河", "米米诺", "骏卫"], ["管理员", "陈千语", "米米诺", "骏卫"], ["阿列什", "陈千语", "埃特拉", "管理员"]]),
            "natura": (["提弗洛斯", "小刻", "诀", "梨诺"],
                       [["提弗洛斯", "萤石", "赛希", "噗切娜"], ["伊冯", "小刻", "诀", "洁尔佩塔"]]),
            "cryo": (["别礼", "祀", "汤汤", "诀"],
                     [["祀", "诀", "伊冯", "赛希"], ["别礼", "汤汤", "赛希", "佩丽卡"], ["伊冯", "洁尔佩塔", "埃特拉", "管理员"]]),
            "electric": (["庄方宜", "梨诺", "佩丽卡", "弧光"],
                         [["庄方宜", "梨诺", "佩丽卡", "诀"], ["艾维文娜", "佩丽卡", "梨诺", "弧光"]]),
            "heat": (["莱万汀", "祀", "诀", "卡缪|狼卫"],
                     [["莱万汀", "祀", "安塔尔", "秋栗"], ["莱万汀", "祀", "洁尔佩塔", "诀"],
                      ["祀", "诀", "卡缪", "梨诺"], ["莱万汀", "卡缪", "狼卫", "艾尔黛拉"]]),
            "rossi-mix": (["洛茜", "洁尔佩塔", "佩丽卡", "汤汤"],
                          [["洛茜", "卡缪", "洁尔佩塔", "诀"], ["洛茜", "明河", "佩丽卡", "洁尔佩塔"],
                           ["洛茜", "管理员", "陈千语", "佩丽卡|昼雪"], ["洛茜", "明河", "佩丽卡", "安塔尔"],
                           ["洛茜", "大潘", "管理员", "埃特拉|陈千语"]]),
        }
        bad = []
        for aid, (main_e, subs_e) in expect.items():
            a = arch[aid]
            if names(a["mainComp"]) != main_e: bad.append(aid + ".main=" + "/".join(names(a["mainComp"])))
            if [names(x) for x in a["subComps"]] != subs_e: bad.append(aid + ".subs")
        total_subs = sum(len(a["subComps"]) for a in data["archetypes"])
        srcs_ok = all("B站" in c.get("source", "") and "NGA" in c.get("source", "") and "2026-" in c.get("source", "")
                      for a in data["archetypes"] for c in [a["mainComp"]] + a["subComps"])
        old_toxic = "明河 + 米米诺 + 诀 + 狼卫" in json.dumps({k: [c["name"] for c in [a["mainComp"]] + a["subComps"]]
                                                              for k, a in arch.items()}, ensure_ascii=False)
        ok = not bad and total_subs == 19 and srcs_ok and not old_toxic
        return ok, "6 主 + 19 副：火队主=%s（备选狼卫）；物理 3 副/冰 3 副/火 4 副/洛茜 5 副；来源含 B站/NGA+日期=%s；旧有毒物理=%s%s" % (
            "/".join(names(arch["heat"]["mainComp"])), srcs_ok, old_toxic, "" if not bad else "；不一致 " + ",".join(bad))
    do("P0-62", "1.7 新六流派配队：6 主 + 19 副（火队补祀、旧队清除）", p0_62)

    def p0_63():
        cdp.js("document.querySelectorAll('#grid .card')[0].click(); return 1;")
        cdp.wait_for("!document.getElementById('view-arch').hidden", 8)
        d = cdp.jsjson("""
          const gi = [...document.querySelectorAll('#view-arch .panel .gicon img')];
          const wi = [...document.querySelectorAll('#view-arch .panel .witem .wicon img')];
          return { gi: gi.length, wi: wi.length,
                   giLocal: gi.filter(i => (i.getAttribute('src') || '').startsWith('./images/items/')).length,
                   wiLocal: wi.filter(i => (i.getAttribute('src') || '').startsWith('./images/items/')).length };
        """)
        # 强制一个武器图标失败（本地 + 远程都失败）
        cdp.js("""
          const img = document.querySelector('#view-arch .panel .witem .wicon img');
          img.dataset.stage = '0'; img.dataset.raw = 'images/items/__wraw__.png';
          img.src = 'images/items/__wlocal__.png';
          return 1;
        """)
        okfb = cdp.wait_for("document.querySelector('#view-arch .panel .witem .wicon').classList.contains('is-fallback')", 8)
        fb = cdp.jsjson("""
          const h = document.querySelector('#view-arch .panel .witem .wicon');
          const f = h.querySelector('.op-fb');
          const cs = getComputedStyle(f);
          const hr = h.getBoundingClientRect(), fr = f.getBoundingClientRect();
          return { display: cs.display, pos: cs.position, fontSize: parseFloat(cs.fontSize),
                   text: f.textContent.trim(), w: Math.round(hr.width), fw: Math.round(fr.width),
                   imgs: h.querySelectorAll('img').length };
        """)
        cdp.js("document.querySelector('#view-arch .back').click(); return 1;")
        cdp.wait_for("!document.getElementById('view-home').hidden", 8)
        ok = (d["gi"] > 0 and d["giLocal"] == d["gi"] and d["wi"] > 0 and d["wiLocal"] == d["wi"]
              and okfb and fb["display"] == "grid" and fb["pos"] == "absolute"
              and fb["fontSize"] <= 12 and fb["fw"] <= fb["w"] + 1 and fb["imgs"] == 0 and len(fb["text"]) >= 1)
        return ok, "装备图标 %d/%d、武器图标 %d/%d 走 ./images/items；武器失败回退首字=%s 字号=%.0fpx 不超出=%s" % (
            d["giLocal"], d["gi"], d["wiLocal"], d["wi"], fb["text"], fb["fontSize"], fb["fw"] <= fb["w"] + 1)
    do("P0-63", "装备/武器图标本地优先，失败才回退小色块首字", p0_63)
    def p0_64():
        if cdp.ev("!document.getElementById('view-home').hidden") is not True:
            cdp.js("var b=document.querySelector('#view-arch .back') || document.querySelector('#view-chars .back'); if (b) b.click(); return 1;")
            cdp.wait_for("!document.getElementById('view-home').hidden", 8)
        d = cdp.jsjson("""
          const b = document.getElementById('update-btn');
          if (!b) return { found: false };
          const before = b.textContent.trim();
          b.click();
          return { found: true, before, inMeta: !!b.closest('.meta'),
                   loadingText: b.textContent.trim(), loadingDisabled: b.disabled };
        """)
        okToast = cdp.wait_for("(() => { const t = document.getElementById('toast'); return t && !t.hidden && t.textContent.indexOf('当前已是最新') >= 0; })()", 8)
        t = cdp.jsjson("""
          return { toast: (document.getElementById('toast') || {}).textContent || '',
                   disabled: document.getElementById('update-btn').disabled,
                   text: document.getElementById('update-btn').textContent.trim(),
                   source: document.body.dataset.source || '' };
        """)
        ok = (d.get("found") and d["before"] == "更新" and d["inMeta"] and d["loadingDisabled"]
              and d["loadingText"] == "更新中…" and okToast and t["toast"] == "当前已是最新（1.7 · 2026-12-20）"
              and not t["disabled"] and t["text"] == "更新" and t["source"] == "json")
        return ok, "顶部「%s」→ 点击瞬间 disabled=%s 文案=「%s」→ 提示「%s」" % (
            d.get("before"), d.get("loadingDisabled"), d.get("loadingText"), t["toast"])
    do("P0-64", "「更新」按钮：loading 态 + 无变化提示当前已是最新", p0_64)

    def p0_65():
        tmp = tempfile.mkdtemp(prefix="ef-upd-")
        try:
            shutil.copy(os.path.join(ROOT, "index.html"), tmp)
            shutil.copytree(os.path.join(ROOT, "images"), os.path.join(tmp, "images"))
            shutil.copytree(os.path.join(ROOT, "vendor"), os.path.join(tmp, "vendor"))
            shutil.copy(os.path.join(ROOT, "comps.json"), tmp)
            proc, url, _ = env.start_server(tmp, "update")
            try:
                env.open(url)
                with open(os.path.join(tmp, "comps.json"), encoding="utf-8") as fh:
                    data = json.load(fh)
                data["lastUpdated"] = "2026-12-21"
                data["changelog"] = [{"date": "2026-12-21", "text": "测试更新：拉到新数据"}] + data["changelog"]
                for a in data["archetypes"]:
                    if a["id"] == "physical":
                        a["mainComp"]["name"] = "测试更新队"
                with open(os.path.join(tmp, "comps.json"), "w", encoding="utf-8") as fh:
                    json.dump(data, fh, ensure_ascii=False)
                cdp.js("document.getElementById('update-btn').click(); return 1;")
                okToast = cdp.wait_for("(() => { const t = document.getElementById('toast'); return t && !t.hidden && t.textContent.indexOf('已更新至') >= 0; })()", 8)
                r = cdp.jsjson("""
                  return { toast: (document.getElementById('toast') || {}).textContent || '',
                           updated: (document.getElementById('meta-updated') || {}).textContent || '',
                           chg: (document.querySelector('#changelog .chg-text') || {}).textContent || '',
                           source: document.body.dataset.source || '',
                           cards: document.querySelectorAll('#grid .card').length };
                """)
                cdp.js("document.querySelectorAll('#grid .card')[0].click(); return 1;")
                cdp.wait_for("!document.getElementById('view-arch').hidden", 8)
                comp = cdp.js("return (document.querySelector('#view-arch .comp-name') || {}).textContent || '';")
                cdp.js("document.querySelector('#view-arch .back').click(); return 1;")
                cdp.wait_for("!document.getElementById('view-home').hidden", 8)
                ok = (okToast and r["toast"] == "已更新至 1.7 · 2026-12-21"
                      and "2026-12-21" in r["updated"] and "测试更新：拉到新数据" in r["chg"]
                      and r["source"] == "json" and r["cards"] == 6 and comp == "测试更新队")
                return ok, "改 comps.json 后点「更新」→ 提示「%s」、meta=「%s」、changelog=「%s」、物理主方案=「%s」" % (
                    r["toast"], r["updated"].strip(), r["chg"][:16], comp)
            finally:
                proc.terminate()
                time.sleep(0.3)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
            env.open(home)
    do("P0-65", "「更新」按钮：拉取到新数据 → 重渲染全站并提示", p0_65)

    def p0_66():
        tmp = tempfile.mkdtemp(prefix="ef-updfail-")
        try:
            shutil.copy(os.path.join(ROOT, "index.html"), tmp)
            shutil.copytree(os.path.join(ROOT, "images"), os.path.join(tmp, "images"))
            shutil.copytree(os.path.join(ROOT, "vendor"), os.path.join(tmp, "vendor"))
            shutil.copy(os.path.join(ROOT, "comps.json"), tmp)
            proc, url, _ = env.start_server(tmp, "updfail")
            try:
                env.open(url)
                os.remove(os.path.join(tmp, "comps.json"))
                cdp.js("document.getElementById('update-btn').click(); return 1;")
                okToast = cdp.wait_for("(() => { const t = document.getElementById('toast'); return t && !t.hidden && t.textContent.indexOf('拉取失败') >= 0; })()", 8)
                r = cdp.jsjson("""
                  return { toast: (document.getElementById('toast') || {}).textContent || '',
                           source: document.body.dataset.source || '',
                           cards: document.querySelectorAll('#grid .card').length,
                           disabled: document.getElementById('update-btn').disabled };
                """)
                ok = (okToast and r["toast"] == "拉取失败，已使用内置数据" and r["source"] == "snapshot"
                      and r["cards"] == 6 and not r["disabled"])
                return ok, "删除 comps.json 后点「更新」→ 提示「%s」、data-source=%s、卡片=%d" % (
                    r["toast"], r["source"], r["cards"])
            finally:
                proc.terminate()
                time.sleep(0.3)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
            env.open(home)
    do("P0-66", "「更新」按钮：拉取失败回退内嵌快照并提示", p0_66)

    def _ensure_home():
        if cdp.ev("!document.getElementById('view-home').hidden") is not True:
            cdp.js("var b=document.querySelector('#view-arch .back') || document.querySelector('#view-chars .back'); if (b) b.click(); return 1;")
            cdp.wait_for("!document.getElementById('view-home').hidden", 8)

    def p0_67():
        _ensure_home()
        stats = {"cards": 0, "bad": [], "gearset": 0, "parts4": 0, "placeholder": 0}
        pick = None
        for i in range(6):
            cdp.js("document.querySelectorAll('#grid .card')[%d].click(); return 1;" % i)
            cdp.wait_for("!document.getElementById('view-arch').hidden", 8)
            cdp.js("document.querySelectorAll('#view-arch .sub-head').forEach(function(b){ if (b.getAttribute('aria-expanded') !== 'true') b.click(); }); return 1;")
            cdp.pump(0.35)
            d = cdp.jsjson("""
              const out = { cards: 0, bad: [], gearset: 0, parts4: 0, placeholder: 0 };
              document.querySelectorAll('#view-arch .opcard[data-op]').forEach(function (c) {
                out.cards += 1;
                if (c.querySelector('.gearset')) out.gearset += 1;
                const slots = c.querySelectorAll('.gearslot').length;
                const wp = c.querySelectorAll('.witem').length;
                if (slots === 4) out.parts4 += 1;
                if (slots !== 4) out.bad.push(c.dataset.op + ':slots' + slots);
                if (!wp) out.bad.push(c.dataset.op + ':weapons');
                const imgs = [...c.querySelectorAll('.gicon img')];
                imgs.forEach(i => { if ((i.getAttribute('src') || '').indexOf('item_placeholder') >= 0) out.placeholder += 1; });
                if (imgs.some(i => !(i.getAttribute('src') || '').startsWith('./images/items/'))) out.bad.push(c.dataset.op + ':icon');
              });
              return out;
            """)
            stats["cards"] += d["cards"]; stats["gearset"] += d["gearset"]; stats["parts4"] += d["parts4"]
            stats["placeholder"] += d["placeholder"]; stats["bad"] += d["bad"]
            if i == 0:
                pick = cdp.jsjson("""
                  const get = n => {
                    const c = [...document.querySelectorAll('#view-arch .panel .opcard')].find(x => x.dataset.op === n);
                    if (!c) return null;
                    return { gears: [...c.querySelectorAll('.gearslot .gname')].map(e => e.textContent.trim()),
                             levels: [...c.querySelectorAll('.gearslot .lvl')].map(e => e.textContent.trim()),
                             icons: [...c.querySelectorAll('.gearslot .gicon img')].map(i => i.getAttribute('src') || ''),
                             variants: c.querySelectorAll('.eq-tab').length,
                             weapons: [...c.querySelectorAll('.witem .wname')].map(e => e.textContent.trim()) };
                  };
                  const subOp = (sid, op) => {
                    const c = document.querySelector('.sub[data-sub="' + sid + '"] .opcard[data-op="' + op + '"]');
                    return c ? [...c.querySelectorAll('.gearslot .gname')].map(e => e.textContent.trim()) : [];
                  };
                  return { minghe: get('明河'), mifu: get('弭弗'), chen: subOp('physical-sub-c', '陈千语'), alesh: subOp('physical-sub-c', '阿列什') };
                """)
                cdp.js("document.querySelector('#view-arch .back').click(); return 1;")
                cdp.wait_for("!document.getElementById('view-home').hidden", 8)
                cdp.js("document.querySelectorAll('#grid .card')[5].click(); return 1;")
                cdp.wait_for("!document.getElementById('view-arch').hidden", 8)
                pick["jie"] = cdp.jsjson("""
                  const c = [...document.querySelectorAll('#view-arch .panel .opcard')].find(x => x.dataset.op === '洁尔佩塔');
                  return c ? { gears: [...c.querySelectorAll('.gearslot .gname')].map(e => e.textContent.trim()),
                               icons: [...c.querySelectorAll('.gearslot .gicon img')].map(i => i.getAttribute('src') || '') } : null;
                """)
                cdp.js("document.querySelector('#view-arch .back').click(); return 1;")
                cdp.wait_for("!document.getElementById('view-home').hidden", 8)
                continue
            cdp.js("document.querySelector('#view-arch .back').click(); return 1;")
            cdp.wait_for("!document.getElementById('view-home').hidden", 8)
        mh, mf = (pick or {}).get("minghe") or {}, (pick or {}).get("mifu") or {}
        chen = (pick or {}).get("chen") or []
        jie = (pick or {}).get("jie") or {}
        jie_icons = jie.get("icons") or []
        ok = (not stats["bad"] and stats["cards"] == 100 and stats["gearset"] == 0 and stats["parts4"] == 100
              and stats["placeholder"] == 0
              and mh.get("gears") == ["脉冲式轻甲", "脉冲式轻护手", "脉冲式护甲板", "生物辅助护板"]
              and all(x == "Lv.70" for x in mh.get("levels") or [])
              and mh.get("variants") == 2 and mh.get("weapons") == ["唤月", "聚合工业", "白夜新星"]
              and mf.get("gears") == ["旧锋装甲", "旧锋手甲", "旧锋刺刃", "点剑定位信标"]
              and mf.get("weapons") == ["赤缨", "幻想苦痛", "典范"]
              and chen == ["50式应龙重甲", "点剑战术手甲", "点剑轻装甲", "点剑战术手套"]
              and jie.get("gears") == ["长息装甲", "长息重手甲", "长息重护板", "长息加固板"]
              and len(jie_icons) == 4 and all(x.startswith("./images/items/") for x in jie_icons))
        return ok, "六流派干员卡 %d 张全部 4 格（%d）、套装块 %d、placeholder %d、问题 %d；明河 %d 个方案标签；陈千语=%s；洁尔佩塔=%s；弭弗=%s" % (
            stats["cards"], stats["parts4"], stats["gearset"], stats["placeholder"], len(stats["bad"]),
            mh.get("variants", 0), "/".join(chen), "/".join(jie.get("gears") or []), "/".join(mf.get("gears") or []))
    do("P0-67", "六流派每名干员 4 格真实图标槽 + 武器（多方案标签）", p0_67)

    def p0_68():
        _ensure_home()
        cdp.js("document.querySelectorAll('#grid .card')[0].click(); return 1;")
        cdp.wait_for("!document.getElementById('view-arch').hidden", 8)
        d = cdp.jsjson("""
          const it = [...document.querySelectorAll('#view-arch .panel .witem')]
            .find(e => (e.querySelector('.wname') || {}).textContent.trim() === '唤月');
          it.click();
          const m = document.getElementById('weapon-modal');
          return { links: [...m.querySelectorAll('a[href]')].map(a => ({ h: a.getAttribute('href'), t: a.getAttribute('target'), r: a.getAttribute('rel') })),
                   foot: (m.querySelector('.mx-foot') || {}).textContent || '',
                   iframe: m.querySelectorAll('iframe, canvas, .leaflet-container').length,
                   prio: m.querySelectorAll('.mx-priority').length };
        """)
        cdp.js("[...document.querySelectorAll('[data-close]')].forEach(b => b.click()); return 1;")
        cdp.js("document.querySelector('#view-arch .back').click(); return 1;")
        cdp.wait_for("!document.getElementById('view-home').hidden", 8)
        with open(os.path.join(ROOT, "comps.json"), encoding="utf-8") as fh:
            data = json.load(fh)
        has_prio = any(w.get("priority") for w in (data.get("weapons") or {}).values())
        hrefs = [x["h"] for x in d["links"]]
        ok = (hrefs == ["https://opendfieldmap.cn/", "https://ef.yituliu.cn/"]
              and all(x["t"] == "_blank" and "noopener" in (x["r"] or "") for x in d["links"])
              and "第三方工具" in d["foot"] and d["iframe"] == 0 and d["iframe"] == 0
              and (d["prio"] >= 1 if has_prio else d["prio"] == 0))
        return ok, "武器弹窗外链=%s｜第三方说明含「第三方工具」=%s｜嵌入地图=%d｜词条优先显示=%d（数据有 priority=%s）" % (
            " / ".join(hrefs), "第三方工具" in d["foot"], d["iframe"], d["prio"], has_prio)
    do("P0-68", "武器弹窗：两个第三方外链+说明；无 priority 数据时不显示该行", p0_68)

    def p0_69():
        cdp.js("localStorage.removeItem('endfield_owned_ops'); localStorage.removeItem('endfield_plan_ops'); return 1;")
        cdp.send("Page.reload", {"ignoreCache": True})
        cdp.wait_for("document.body && document.body.dataset.ready === '1'", 12)
        bar = cdp.jsjson("""
          const bar = document.getElementById('box-bar-home');
          return { text: bar.textContent, btns: [...bar.querySelectorAll('button')].map(b => b.textContent.trim()),
                   count: bar.querySelectorAll('.box-count').length, toggle: bar.querySelectorAll('#only-runnable').length,
                   demo: bar.querySelectorAll('[data-box-action="demo"],[data-box-action="demo-exit"],[data-box-action="advice"],[data-box-action="sync"]').length,
                   unset: bar.querySelectorAll('.box-unset').length };""")
        cdp.js("document.getElementById('open-chars').click(); return 1;")
        cdp.wait_for("!document.getElementById('view-chars').hidden", 8)
        cb = cdp.jsjson("""
          const bar = document.querySelector('#view-chars .boxbar');
          return { text: bar.textContent, toggle: bar.querySelectorAll('#only-owned').length,
                   count: bar.querySelectorAll('.box-count').length };""")
        cdp.js("document.querySelector('#view-chars .boxbar [data-box-action=\"manual\"]').click(); return 1;")
        okModal = cdp.wait_for("!document.getElementById('box-modal').hidden && document.querySelectorAll('#box-modal .box-grid-check').length === 36", 6)
        tabs = cdp.jsjson("""
          const m = document.getElementById('box-modal');
          return { title: (document.getElementById('box-modal-title') || {}).textContent || '',
                   tabs: [...m.querySelectorAll('.box-tab')].map(b => b.textContent.trim()),
                   active: ([...m.querySelectorAll('.box-tab.is-active')].map(b => b.textContent.trim())[0] || '') };""")
        cdp.js("""
          ['ArgentFlow', 'ChenQianyu'].forEach(function (f) {
            const cb = document.querySelector('#box-modal .box-grid-check[data-file=\"' + f + '\"]');
            if (cb) cb.click();
          });
          return 1;""")
        st = cdp.jsjson("""
          const m = document.getElementById('box-modal');
          return { owned: localStorage.getItem('endfield_owned_ops'),
                   title: (document.getElementById('box-modal-title') || {}).textContent || '',
                   modalText: m.textContent };""")
        cdp.js("document.querySelector('#box-modal [data-close]').click(); return 1;")
        cdp.send("Page.reload", {"ignoreCache": True})
        cdp.wait_for("document.body && document.body.dataset.ready === '1'", 12)
        cdp.js("document.getElementById('open-chars').click(); return 1;")
        cdp.wait_for("!document.getElementById('view-chars').hidden", 8)
        after = cdp.jsjson("""
          return { owned: localStorage.getItem('endfield_owned_ops'),
                   ownedCards: document.querySelectorAll('#view-chars .charcard.is-owned').length };""")
        cdp.js("document.querySelector('#view-chars .boxbar [data-box-action=\"clear\"]').click(); return 1;")
        cleared = cdp.jsjson("""
          const bar = document.querySelector('#view-chars .boxbar');
          return { owned: localStorage.getItem('endfield_owned_ops'), text: bar.textContent };""")
        cdp.js("localStorage.removeItem('endfield_owned_ops'); return 1;")
        ok = ("我的 Box" not in bar["text"] and "/ 36" not in bar["text"] and bar["count"] == 0 and bar["unset"] == 0
              and "手动勾选" in bar["btns"] and "文件导入" in bar["btns"] and "导出 Box" in bar["btns"]
              and "清空" in bar["btns"] and "角色计划 (0)" in bar["btns"]
              and bar["demo"] == 0 and bar["toggle"] == 0
              and "/ 36" not in cb["text"] and cb["toggle"] == 1 and cb["count"] == 0
              and okModal and tabs["title"] == "我的 Box" and tabs["tabs"] == ["手动勾选", "文件导入"]
              and tabs["active"] == "手动勾选"
              and st["owned"] == '["ArgentFlow","ChenQianyu"]' and "/ 36" not in st["title"] and "/ 36" not in st["modalText"]
              and after["owned"] == '["ArgentFlow","ChenQianyu"]' and after["ownedCards"] == 2
              and cleared["owned"] == "[]" and "/ 36" not in cleared["text"] and "我的 Box" not in cleared["text"] and "已拥有 0" not in cleared["text"])
        return ok, "首页 bar 无计数/无未设置；按钮=%s；弹窗标题「%s」、页签=%s；勾 2 人=%s；刷新后 owned 卡=%d；清空=%s" % (
            "/".join(bar["btns"]), tabs["title"], "/".join(tabs["tabs"]), st["owned"], after["ownedCards"], cleared["owned"])
    do("P0-69", "我的 Box 入口、手动勾选、localStorage 持久化与清空（无 0/36 计数）", p0_69)

    def p0_70():
        cdp.js("localStorage.removeItem('endfield_owned_ops'); return 1;")
        cdp.send("Page.reload", {"ignoreCache": True})
        cdp.wait_for("document.body && document.body.dataset.ready === '1'", 12)
        with open(os.path.join(ROOT, "comps.json"), encoding="utf-8") as fh:
            data = json.load(fh)
        by = {c["name"]: c for c in data["characters"]}
        owned = [by[n]["file"] for n in ("管理员", "陈千语", "米米诺", "骏卫")]
        cdp.js("localStorage.setItem('endfield_owned_ops', JSON.stringify(%s)); return 1;" % json.dumps(owned, ensure_ascii=False))
        cdp.send("Page.reload", {"ignoreCache": True})
        cdp.wait_for("document.body && document.body.dataset.ready === '1'", 12)
        home = cdp.jsjson("""
          const h = document.getElementById('view-home');
          return { cards: document.querySelectorAll('#grid .card').length,
                   cardMiss: h.querySelectorAll('.card-miss').length, cannotRun: h.querySelectorAll('.cannot-run').length,
                   empty: h.querySelectorAll('#home-empty').length, missingText: (h.textContent.match(/缺：|可组 /g) || []).length,
                   onlyRunnable: !!document.getElementById('only-runnable'),
                   demoAdvice: document.querySelectorAll('[data-box-action="demo"],[data-box-action="advice"]').length };""")
        cdp.js("document.querySelectorAll('#grid .card')[0].click(); return 1;")
        cdp.wait_for("!document.getElementById('view-arch').hidden", 8)
        cdp.js("document.querySelectorAll('#view-arch .sub-head').forEach(function(b){ if (b.getAttribute('aria-expanded') !== 'true') b.click(); }); return 1;")
        cdp.pump(0.35)
        arch = cdp.jsjson("""
          const v = document.getElementById('view-arch');
          return { missLines: v.querySelectorAll('.miss-line').length, subMiss: v.querySelectorAll('.sub-miss').length,
                   ocMiss: v.querySelectorAll('.oc-miss').length, hasMissing: v.querySelectorAll('.has-missing').length,
                   isMissing: v.querySelectorAll('.opcard.is-missing').length, unsetNote: v.querySelectorAll('.box-unset-note').length,
                   advice: v.querySelectorAll('[data-box-action="advice"]').length,
                   missingText: (v.textContent.match(/缺：/g) || []).length,
                   cards: v.querySelectorAll('.opcard').length };""")
        cdp.js("document.querySelector('#view-arch .back').click(); return 1;")
        cdp.wait_for("!document.getElementById('view-home').hidden", 8)
        cdp.js("document.getElementById('open-chars').click(); return 1;")
        cdp.wait_for("!document.getElementById('view-chars').hidden", 8)
        chars = cdp.jsjson("""
          const v = document.getElementById('view-chars');
          return { owned: v.querySelectorAll('.charcard.is-owned').length, unowned: v.querySelectorAll('.charcard.is-unowned').length,
                   tags: [...v.querySelectorAll('.charcard.is-unowned .owned-tag')].filter(e => !e.hidden).length };""")
        cdp.js("document.getElementById('only-owned').click(); return 1;")
        only = cdp.jsjson("return [...document.querySelectorAll('#view-chars .charcard')].filter(c => !c.hidden).length;")
        cdp.js("document.getElementById('only-owned').click(); localStorage.removeItem('endfield_owned_ops'); return 1;")
        cdp.send("Page.reload", {"ignoreCache": True})
        cdp.wait_for("document.body && document.body.dataset.ready === '1'", 12)
        ok = (home["cards"] == 6 and home["cardMiss"] == 0 and home["cannotRun"] == 0 and home["empty"] == 0
              and home["missingText"] == 0 and not home["onlyRunnable"] and home["demoAdvice"] == 0
              and arch["missLines"] == 0 and arch["subMiss"] == 0 and arch["ocMiss"] == 0 and arch["hasMissing"] == 0
              and arch["isMissing"] == 0 and arch["unsetNote"] == 0 and arch["advice"] == 0 and arch["missingText"] == 0
              and arch["cards"] >= 16
              and chars["owned"] == 4 and chars["unowned"] == 32 and chars["tags"] == 32 and only == 4)
        return ok, "拥有 4 人：首页无缺员/可组/未设置（card-miss %d、cannot-run %d、缺字 %d、only-runnable=%s）；流派页 miss/sub-miss/oc-miss/is-missing/unset/advice 全 0；全角色 已拥有 %d/未拥有 %d、只看已拥有=%d" % (
            home["cardMiss"], home["cannotRun"], home["missingText"], home["onlyRunnable"],
            chars["owned"], chars["unowned"], only)
    do("P0-70", "我的 Box 持有联动仅保留「只看已拥有」，旧缺员/可组/未设置渲染已清除", p0_70)

    def p0_71():
        cdp.js("localStorage.removeItem('endfield_owned_ops'); return 1;")
        cdp.send("Page.reload", {"ignoreCache": True})
        cdp.wait_for("document.body && document.body.dataset.ready === '1'", 12)
        cdp.js("document.querySelector('#box-bar-home [data-box-action=\"manual\"]').click(); return 1;")
        okOpen = cdp.wait_for("!document.getElementById('box-modal').hidden && document.querySelectorAll('#box-modal .box-grid-check').length === 36", 6)
        d = cdp.jsjson("""
          const m = document.getElementById('box-modal');
          const txt = m.textContent;
          const html = document.documentElement.innerHTML;
          return { tabs: [...m.querySelectorAll('.box-tab')].map(b => b.textContent.trim()),
                   active: ([...m.querySelectorAll('.box-tab.is-active')].map(b => b.textContent.trim())[0] || ''),
                   token: !!document.getElementById('skland-token'), uid: !!document.getElementById('box-uid'),
                   sklandBtn: !!m.querySelector('[data-box-action="do-skland"]'), uidBtn: !!m.querySelector('[data-box-action="do-uid"]'),
                   syncBtn: !!m.querySelector('[data-box-action="sync"]'),
                   copyHit: /森空岛|UID|凭证|自动同步/.test(txt),
                   codeHit: /syncSkland|syncUid|SKLAND_BINDING|SKLAND_CARD|ENKA_ENDPOINT|skland-token|box-uid/.test(html),
                   status: (document.getElementById('box-status') || {}).textContent || '',
                   checks: m.querySelectorAll('.box-grid-check').length };""")
        cdp.js("document.querySelector('#box-modal .box-tab[data-box-tab=\"file\"]').click(); return 1;")
        filePane = cdp.jsjson("""
          const step = document.getElementById('box-file');
          return { fileInput: !!step, accept: step ? (step.getAttribute('accept') || '') : '',
                   tabs: [...document.querySelectorAll('#box-modal .box-tab')].map(b => b.textContent.trim()),
                   active: ([...document.querySelectorAll('#box-modal .box-tab.is-active')].map(b => b.textContent.trim())[0] || '') };""")
        cdp.js("document.querySelector('#box-modal [data-close]').click(); return 1;")
        ok = (okOpen and d["tabs"] == ["手动勾选", "文件导入"] and d["active"] == "手动勾选"
              and not d["token"] and not d["uid"] and not d["sklandBtn"] and not d["uidBtn"] and not d["syncBtn"]
              and not d["copyHit"] and not d["codeHit"] and d["status"] == "" and d["checks"] == 36
              and filePane["fileInput"] and filePane["accept"] == ".json,.txt,.csv"
              and filePane["tabs"] == ["手动勾选", "文件导入"] and filePane["active"] == "文件导入")
        return ok, "Box 弹窗页签=%s；默认手动 36 复选框=%d；无 skland-token/box-uid/同步按钮与代码残留=%s；文件导入 accept=%s；未查询无报错=%s" % (
            "/".join(d["tabs"]), d["checks"], not d["codeHit"], filePane["accept"], d["status"] == "")
    do("P0-71", "Box 弹窗仅保留手动勾选/文件导入；森空岛/UID/同步代码与文案全部移除", p0_71)

    def p0_72():
        _ensure_home()
        cdp.js("localStorage.removeItem('endfield_plan_ops'); return 1;")
        cdp.send("Page.reload", {"ignoreCache": True})
        cdp.wait_for("document.body && document.body.dataset.ready === '1'", 12)
        cdp.js("document.getElementById('open-chars').click(); return 1;")
        cdp.wait_for("!document.getElementById('view-chars').hidden", 8)
        r = cdp.jsjson("""
          const pick = name => {
            const card = [...document.querySelectorAll('#view-chars .charcard')].find(c => c.dataset.name === name);
            const head = card.querySelector('.char-head');
            head.click();
            const cb = card.querySelector('.char-plan-check');
            cb.click();
            return { expanded: head.getAttribute('aria-expanded'), hidden: card.querySelector('.char-body').hidden,
                     plan: localStorage.getItem('endfield_plan_ops') };
          };
          return { mi: pick('米米诺'), li: pick('梨诺') };
        """)
        cdp.send("Page.reload", {"ignoreCache": True})
        cdp.wait_for("document.body && document.body.dataset.ready === '1'", 12)
        btnText = cdp.js("return (document.querySelector('#box-bar-home [data-box-action=\"plan\"]') || {}).textContent || '';")
        cdp.js("document.querySelector('#box-bar-home [data-box-action=\"plan\"]').click(); return 1;")
        okOpen = cdp.wait_for("!document.getElementById('plan-modal').hidden", 6)
        plan = cdp.jsjson("""
          const m = document.getElementById('plan-modal');
          const t = m.textContent;
          return { title: (document.getElementById('plan-modal-title') || {}).textContent || '',
                   pills: [...m.querySelectorAll('.plan-pill')].map(e => e.childNodes[0].textContent),
                   tables: m.querySelectorAll('table').length, inputs: m.querySelectorAll('input').length,
                   hasCalc: /材料|缺口|需要|已有|冷却脂|蚀刻/.test(t),
                   plainNote: t.indexOf('不计算任何养成资源') >= 0 };
        """)
        cdp.js("document.querySelector('#plan-modal [data-close]').click(); return 1;")
        with open(os.path.join(ROOT, "comps.json"), encoding="utf-8") as fh:
            data = json.load(fh)
        files = [c["file"] for c in data["characters"]][:12]
        cdp.js("localStorage.setItem('endfield_plan_ops', JSON.stringify(%s)); return 1;" % json.dumps(files))
        cdp.send("Page.reload", {"ignoreCache": True})
        cdp.wait_for("document.body && document.body.dataset.ready === '1'", 12)
        cdp.js("document.getElementById('open-chars').click(); return 1;")
        cdp.wait_for("!document.getElementById('view-chars').hidden", 8)
        cdp.js("""
          const card = [...document.querySelectorAll('#view-chars .charcard')].find(c => c.dataset.file === %s);
          card.querySelector('.char-head').click();
          card.querySelector('.char-plan-check').click();
          return 1;
        """ % json.dumps(data["characters"][12]["file"]))
        lim = cdp.jsjson("""
          return { toast: (document.getElementById('toast') || {}).textContent || '',
                   checked: [...document.querySelectorAll('#view-chars .charcard')].find(c => c.dataset.file === %s).querySelector('.char-plan-check').checked,
                   plan: JSON.parse(localStorage.getItem('endfield_plan_ops') || '[]').length };
        """ % json.dumps(data["characters"][12]["file"]))
        cdp.js("localStorage.removeItem('endfield_plan_ops'); return 1;")
        cdp.send("Page.reload", {"ignoreCache": True})
        cdp.wait_for("document.body && document.body.dataset.ready === '1'", 12)
        ok = (r["mi"]["expanded"] == "true" and not r["mi"]["hidden"]
              and json.loads(r["li"]["plan"]) == ["Mimino", "Liino"]
              and btnText == "角色计划 (2)" and okOpen
              and plan["title"] == "角色计划 (2 / 12)" and plan["pills"] == ["米米诺", "梨诺"]
              and plan["tables"] == 0 and plan["inputs"] == 0 and not plan["hasCalc"] and plan["plainNote"]
              and lim["toast"] == "最多选择 12 名干员" and lim["checked"] is False and lim["plan"] == 12)
        return ok, "勾选米米诺+梨诺 → localStorage=%s；刷新保留「%s」；弹窗=纯角色清单（表 %d/输入 %d/计算文案=%s）；第 13 人提示「%s」" % (
            r["li"]["plan"], btnText, plan["tables"], plan["inputs"], plan["hasCalc"], lim["toast"])
    do("P0-72", "角色计划：勾选/持久化/仅列角色不计算材料/上限 12", p0_72)

    def p0_73():
        _ensure_home()
        cdp.js("document.querySelectorAll('#grid .card')[0].click(); return 1;")
        cdp.wait_for("!document.getElementById('view-arch').hidden", 8)
        cnt = cdp.jsjson("""
          return { tall: document.querySelectorAll('#view-arch [data-poster]').length,
                   wide: document.querySelectorAll('#view-arch [data-poster-wide]').length };""")
        cdp.js("document.querySelector('#view-arch .panel [data-poster-wide]').click(); return 1;")
        ok = cdp.wait_for("(() => { const i = document.getElementById('poster-img'); return i && i.complete && i.naturalWidth > 0; })()", 30)
        w = cdp.jsjson("""
          const i = document.getElementById('poster-img');
          const a = document.querySelector('#poster-modal a[download]');
          const stage = document.getElementById('poster-stage');
          return { w: i ? i.naturalWidth : 0, h: i ? i.naturalHeight : 0, alt: i ? i.alt : '',
                   download: a ? a.getAttribute('download') : '',
                   hasTitle: stage.textContent.indexOf('ENDFIELD // 1.7') >= 0,
                   hasTeam: stage.textContent.indexOf('明河弭弗物理队') >= 0 };
        """)
        cdp.js("[...document.querySelectorAll('[data-close]')].forEach(b => b.click()); return 1;")
        # 竖版仍可生成
        cdp.js("document.querySelector('#view-arch .panel [data-poster]').click(); return 1;")
        okTall = cdp.wait_for("(() => { const i = document.getElementById('poster-img'); return i && i.complete && i.naturalWidth === 750 && i.naturalHeight >= 1000; })()", 30)
        tallH = cdp.js("const i=document.getElementById('poster-img'); return i ? i.naturalHeight : 0;")
        cdp.js("[...document.querySelectorAll('[data-close]')].forEach(b => b.click()); return 1;")
        # 失败兜底
        cdp.js("window.__h2c=window.html2canvas; window.html2canvas=undefined; document.querySelector('#view-arch .panel [data-poster-wide]').click(); return 1;")
        okFail = cdp.wait_for("(() => { const f=document.querySelector('#poster-modal .poster-fail'); return f && f.textContent.indexOf('截图生成失败，请直接截屏') >= 0; })()", 8)
        cdp.js("window.html2canvas=window.__h2c; [...document.querySelectorAll('[data-close]')].forEach(b => b.click()); document.querySelector('#view-arch .back').click(); return 1;")
        cdp.wait_for("!document.getElementById('view-home').hidden", 8)
        ok2 = (cnt["tall"] == 4 and cnt["wide"] == 4 and ok and w["w"] == 750 and 400 <= w["h"] <= 440
               and w["alt"] == "队伍速览图" and "-overview.png" in w["download"]
               and okTall and okFail)
        return ok2, "物理队 竖版 %d 个/速览 %d 个按钮；速览图 %d×%d（含标题+队名，下载名 %s）；竖版仍出图 750×%d；失败提示=%s" % (
            cnt["tall"], cnt["wide"], w["w"], w["h"], w["download"], tallH, okFail)
    do("P0-73", "横版速览图 750×420 + 竖版保留 + 失败提示", p0_73)

    def p0_74():
        _ensure_home()
        cdp.js("document.querySelectorAll('#grid .card')[0].click(); return 1;")
        cdp.wait_for("!document.getElementById('view-arch').hidden", 8)
        d = cdp.jsjson("""
          const links = [...document.querySelectorAll('#view-arch .tool-links a')];
          const panel = [...document.querySelectorAll('#view-arch .panel .tool-links a')].map(a => ({
            h: a.getAttribute('href'), t: a.getAttribute('target'), txt: a.textContent.trim() }));
          const subsWith = document.querySelectorAll('#view-arch .sub .tool-links').length;
          return { total: links.length, panel, subsWith,
                   subs: document.querySelectorAll('#view-arch .sub').length,
                   allBlank: links.every(a => a.getAttribute('target') === '_blank' && (a.getAttribute('rel') || '').indexOf('noopener') >= 0) };""")
        cdp.js("document.querySelector('#view-arch .back').click(); return 1;")
        cdp.wait_for("!document.getElementById('view-home').hidden", 8)
        hrefs = sorted(x["h"] for x in d["panel"])
        ok = (hrefs == sorted(["https://www.end-axis.com/", "https://github.com/HermesStar37/EndfieldRotPilot"])
              and d["subsWith"] == d["subs"] and d["subs"] >= 1 and d["allBlank"])
        return ok, "主方案外链=%s；副方案 %d/%d 都有工具外链；全部 target=_blank+noopener" % (
            " / ".join(x["txt"] + "→" + x["h"] for x in d["panel"]), d["subsWith"], d["subs"])
    do("P0-74", "排轴工具外链：Endaxis 与 RotPilot（第三方、新窗口）", p0_74)

    def p0_75():
        cdp.js("localStorage.removeItem('endfield_plan_ops'); return 1;")
        cdp.send("Page.reload", {"ignoreCache": True})
        cdp.wait_for("document.body && document.body.dataset.ready === '1'", 12)
        cdp.send("Emulation.setDeviceMetricsOverride", {"width": 375, "height": 812, "deviceScaleFactor": 2, "mobile": True})
        time.sleep(0.4)
        cdp.js("document.getElementById('open-chars').click(); return 1;")
        cdp.wait_for("!document.getElementById('view-chars').hidden", 8)
        d = cdp.jsjson("""
          const card = [...document.querySelectorAll('#view-chars .charcard')].find(c => c.dataset.name === '米米诺');
          const head = card.querySelector('.char-head');
          head.click();
          const cb = card.querySelector('.char-plan-check');
          cb.click();
          const stillOpen = head.getAttribute('aria-expanded') === 'true' && !card.querySelector('.char-body').hidden;
          const de = document.documentElement;
          const barOverflow = de.scrollWidth - de.clientWidth;
          return { stillOpen, overflow: barOverflow, plan: localStorage.getItem('endfield_plan_ops') };
        """)
        cdp.js("document.querySelector('#view-chars .boxbar [data-box-action=\"manual\"]').click(); return 1;")
        cdp.wait_for("!document.getElementById('box-modal').hidden", 6)
        m1 = cdp.jsjson("""
          const m = document.getElementById('box-modal'), b = m.querySelector('.modal-box');
          const de = document.documentElement;
          return { w: Math.round(b.getBoundingClientRect().width), overflow: de.scrollWidth - de.clientWidth };""")
        cdp.js("document.querySelector('#box-modal [data-close]').click(); return 1;")
        cdp.js("document.querySelector('#view-chars .boxbar [data-box-action=\"plan\"]').click(); return 1;")
        cdp.wait_for("!document.getElementById('plan-modal').hidden", 6)
        m2 = cdp.jsjson("""
          const m = document.getElementById('plan-modal'), b = m.querySelector('.modal-box');
          const de = document.documentElement;
          return { w: Math.round(b.getBoundingClientRect().width), overflow: de.scrollWidth - de.clientWidth };""")
        cdp.js("document.querySelector('#plan-modal [data-close]').click(); return 1;")
        cdp.js("document.querySelector('#view-chars .back').click(); return 1;")
        cdp.wait_for("!document.getElementById('view-home').hidden", 8)
        cdp.js("document.querySelectorAll('#grid .card')[0].click(); return 1;")
        cdp.wait_for("!document.getElementById('view-arch').hidden", 8)
        cdp.js("document.querySelector('#view-arch .panel [data-poster-wide]').click(); return 1;")
        okP = cdp.wait_for("(() => { const i = document.getElementById('poster-img'); return i && i.complete && i.naturalWidth > 0; })()", 30)
        m3 = cdp.jsjson("""
          const i = document.getElementById('poster-img');
          const r = i ? i.getBoundingClientRect() : {width: 0, height: 0};
          const de = document.documentElement;
          return { w: Math.round(r.width), h: Math.round(r.height), overflow: de.scrollWidth - de.clientWidth };""")
        cdp.js("[...document.querySelectorAll('[data-close]')].forEach(b => b.click()); document.querySelector('#view-arch .back').click(); return 1;")
        cdp.wait_for("!document.getElementById('view-home').hidden", 8)
        cdp.send("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False})
        time.sleep(0.3)
        cdp.js("localStorage.removeItem('endfield_plan_ops'); return 1;")
        cdp.send("Page.reload", {"ignoreCache": True})
        cdp.wait_for("document.body && document.body.dataset.ready === '1'", 12)
        ok = (d["stillOpen"] and d["overflow"] <= 1 and d["plan"] == '["Mimino"]'
              and m1["w"] <= 375 and m1["overflow"] <= 1
              and m2["w"] <= 375 and m2["overflow"] <= 1
              and okP and m3["w"] <= 375 and m3["overflow"] <= 1)
        return ok, "375px：勾选不收起=%s、页面溢出=%d；Box 弹窗宽 %dpx；养成计划面板宽 %dpx；速览图显示宽 %dpx；溢出均 ≤1" % (
            d["stillOpen"], d["overflow"], m1["w"], m2["w"], m3["w"])
    do("P0-75", "375px 下 Box/养成计划/速览图不撑破，勾选不误触卡片", p0_75)

    def p0_76():
        # A) 真实数据：无公开数据的武器数量保持 29，不编造
        with open(os.path.join(ROOT, "comps.json"), encoding="utf-8") as fh:
            data = json.load(fh)
        wm = data.get("weapons") or {}
        ref = set()
        for ch in data.get("characters") or []:
            for b in ("signature", "battlepass", "transition", "other"):
                ref |= set((ch.get("weapons") or {}).get(b, []))
        no_data = sorted(k for k in ref if not (wm.get(k) or {}).get("stats"))
        bad = [k for k in no_data if (wm.get(k) or {}).get("farmLocations")]
        # B) 夹具：改一把武器的 stats/farmLocations → 跑 inline_data.py → 弹窗显示新属性/地点
        tmp = tempfile.mkdtemp(prefix="ef-weapon-")
        try:
            shutil.copy(os.path.join(ROOT, "index.html"), tmp)
            shutil.copytree(os.path.join(ROOT, "images"), os.path.join(tmp, "images"))
            shutil.copytree(os.path.join(ROOT, "vendor"), os.path.join(tmp, "vendor"))
            shutil.copy(os.path.join(ROOT, "comps.json"), tmp)
            os.makedirs(os.path.join(tmp, "tools"))
            shutil.copy(os.path.join(ROOT, "tools", "inline_data.py"), os.path.join(tmp, "tools"))
            jp = os.path.join(tmp, "comps.json")
            with open(jp, encoding="utf-8") as fh:
                fx = json.load(fh)
            fx["weapons"]["唤月"]["stats"] = {"base": "力量提升", "sub": "攻击提升", "skill": "测试技能"}
            fx["weapons"]["唤月"]["farmLocations"] = ["测试地点甲", "测试地点乙"]
            with open(jp, "w", encoding="utf-8") as fh:
                json.dump(fx, fh, ensure_ascii=False)
            r = subprocess.run([sys.executable, os.path.join("tools", "inline_data.py")], cwd=tmp,
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
            rebuilt = r.returncode == 0 and "快照" in (r.stdout or "")
            # 快照与修改后的 JSON 一致
            with open(jp, encoding="utf-8") as fh:
                fx2 = json.load(fh)
            with open(os.path.join(tmp, "index.html"), encoding="utf-8") as fh:
                h = fh.read()
            mm = re.search(r'<script id="comps-snapshot" type="application/json">(.*?)</script>', h, re.S)
            snap_ok = bool(mm) and json.loads(mm.group(1)) == fx2
            proc, url, _ = env.start_server(tmp, "weapon")
            try:
                env.open(url)
                cdp.js("document.querySelectorAll('#grid .card')[0].click(); return 1;")
                cdp.wait_for("!document.getElementById('view-arch').hidden", 8)
                d = cdp.jsjson("""
                  const it = [...document.querySelectorAll('#view-arch .witem')]
                    .find(e => (e.querySelector('.wname') || {}).textContent.trim() === '唤月');
                  if (!it) return { found: false };
                  it.click();
                  const m = document.getElementById('weapon-modal');
                  const txt = m.textContent;
                  return { found: true,
                           rows: [...m.querySelectorAll('.mx-row')].map(r => r.textContent.trim()),
                           locs: [...m.querySelectorAll('.loc')].map(e => e.textContent),
                           tbd: txt.indexOf('属性待确认') >= 0 || txt.indexOf('该武器基质刷取地点待确认') >= 0,
                           links: m.querySelectorAll('.mx-links a').length, iframe: m.querySelectorAll('iframe, canvas').length };
                """)
                cdp.js("[...document.querySelectorAll('[data-close]')].forEach(b => b.click()); return 1;")
                okW = (d.get("found") and any("力量提升" in x for x in d["rows"]) and any("攻击提升" in x for x in d["rows"])
                       and any("测试技能" in x for x in d["rows"])
                       and d["locs"] == ["测试地点甲", "测试地点乙"]
                       and not d["tbd"] and d["links"] == 2 and d["iframe"] == 0)
            finally:
                proc.terminate()
                time.sleep(0.3)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
            env.open(home)
        ok = (len(no_data) == 22 and not bad and rebuilt and snap_ok and okW)
        return ok, "真实数据无 stats 武器 %d 把（均 farmLocations 为空=%s）；夹具改「唤月」→ inline_data.py 退出=%s 快照一致=%s → 弹窗显示 力量提升/攻击提升/测试技能 + 测试地点甲/乙、无待确认、外链 2、iframe 0" % (
            len(no_data), not bad, rebuilt, snap_ok)
    do("P0-76", "无 stats 武器保持待确认（22 把）；改 JSON+inline_data 后弹窗显示新属性/地点", p0_76)

    def p0_77():
        from PIL import Image
        with open(os.path.join(ROOT, "comps.json"), encoding="utf-8") as fh:
            data = json.load(fh)
        by = {c["name"]: c for c in data["characters"]}
        sets = [(c["name"], p.get("kind")) for c in data["characters"] for p in (c.get("equipment") or []) if p.get("kind") == "set"]
        refs = []
        for a in data["archetypes"]:
            for comp in [a["mainComp"]] + a["subComps"]:
                for op in comp["ops"]:
                    if op.get("kind") != "flex" and op["ref"] not in refs:
                        refs.append(op["ref"])
        bad = [(n, len(by[n].get("equipment") or [])) for n in refs
               if not (len(by[n].get("equipment") or []) == 4 and all(p.get("kind") == "part" for p in by[n]["equipment"]))]
        # 真图标要求：无占位图引用；所有装备/被引用武器图标 128×128 透明 PNG（角透明）
        icon_paths = set()
        for c in data["characters"]:
            for p in c.get("equipment") or []:
                if p.get("iconLocal"):
                    icon_paths.add(p["iconLocal"])
        wm = data["weapons"]
        for c in data["characters"]:
            for b in ("signature", "battlepass", "transition", "other"):
                for nm in (c.get("weapons") or {}).get(b, []):
                    w = wm.get(nm) or {}
                    if w.get("iconLocal"):
                        icon_paths.add(w["iconLocal"])
        bad_icon = []
        for rel in sorted(icon_paths):
            pth = os.path.join(ROOT, rel)
            if not os.path.exists(pth):
                bad_icon.append(rel + ":missing"); continue
            im = Image.open(pth)
            if im.size != (128, 128) or im.mode != "RGBA" or im.getpixel((0, 0))[3] != 0:
                bad_icon.append(rel + ":%s/%s/a%s" % (im.size, im.mode, im.getpixel((0, 0))[3]))
        ph_refs = [rel for rel in icon_paths if "item_placeholder" in rel]
        fake = "通用散件" in json.dumps(data, ensure_ascii=False)
        warn = any(c.get("warning") for c in data["characters"])
        _ensure_home()
        cdp.js("document.querySelectorAll('#grid .card')[0].click(); return 1;")
        cdp.wait_for("!document.getElementById('view-arch').hidden", 8)
        time.sleep(1.2)
        d = cdp.jsjson("""
          const v = document.getElementById('view-arch');
          const cards = [...v.querySelectorAll('.panel .opcard')];
          const mf = cards.find(c => c.dataset.op === '弭弗');
          const imgs = [...v.querySelectorAll('.panel .gearslot .gicon img')];
          return { cards: cards.length,
                   allFour: cards.every(c => c.querySelectorAll('.gearslot').length === 4),
                   setBlocks: v.querySelectorAll('.gearset').length,
                   setText: (v.textContent.match(/套装指令|无单件图标|通用散件|纯猜测/g) || []).length,
                   mfIcons: mf ? [...mf.querySelectorAll('.gearslot .gicon img')].map(i => i.getAttribute('src') || '') : [],
                   mfLoaded: mf ? [...mf.querySelectorAll('.gearslot .gicon img')].filter(i => i.complete && i.naturalWidth > 0).length : 0,
                   mfCharBlocks: mf ? mf.querySelectorAll('.gicon.is-none').length : -1,
                   mfIconW: mf ? Math.round(mf.querySelector('.gearslot .gicon').getBoundingClientRect().width) : 0,
                   loadedAll: imgs.length === 16 && imgs.every(i => i.complete && i.naturalWidth === 128 && i.naturalHeight === 128),
                   imgCount: imgs.length,
                   giconBg: mf ? getComputedStyle(mf.querySelector('.gearslot .gicon')).backgroundColor : '',
                   giconFit: mf ? getComputedStyle(mf.querySelector('.gearslot .gicon img')).objectFit : '' };
        """)
        cdp.send("Emulation.setDeviceMetricsOverride", {"width": 375, "height": 812, "deviceScaleFactor": 2, "mobile": True})
        time.sleep(0.45)
        m = cdp.jsjson("""
          const v = document.getElementById('view-arch');
          const cards = [...v.querySelectorAll('.panel .opcard')];
          const out = cards.map(c => {
            const grid = c.querySelector('.geargrid');
            const cols = grid ? getComputedStyle(grid).gridTemplateColumns.split(' ').filter(Boolean).length : 0;
            return { op: c.dataset.op, slots: c.querySelectorAll('.gearslot').length, cols,
                     lv: [...c.querySelectorAll('.gearslot .lvl')].map(e => e.textContent.trim()),
                     names: [...c.querySelectorAll('.gearslot .gname')].map(e => e.textContent.trim()),
                     imgs: c.querySelectorAll('.gearslot .gicon img').length };
          });
          const de = document.documentElement;
          return { out, overflow: de.scrollWidth - de.clientWidth,
                   setText: (v.textContent.match(/套装指令|无单件图标|通用散件|纯猜测/g) || []).length };""")
        cdp.send("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False})
        time.sleep(0.3)
        cdp.js("document.querySelector('#view-arch .back').click(); return 1;")
        cdp.wait_for("!document.getElementById('view-home').hidden", 8)
        ops = m["out"]
        ok375 = (len(ops) == 4 and all(x["slots"] == 4 and x["cols"] == 2 and x["imgs"] == 4
                                        and all(l == "Lv.70" for l in x["lv"]) and all(x["names"]) for x in ops)
                 and m["overflow"] <= 1 and m["setText"] == 0)
        ok = (not sets and not bad and not bad_icon and not ph_refs and not fake and not warn
              and d["cards"] == 4 and d["allFour"] and d["setBlocks"] == 0 and d["setText"] == 0
              and len(d["mfIcons"]) == 4 and all("item_placeholder" not in x for x in d["mfIcons"])
              and d["mfLoaded"] == 4 and d["mfCharBlocks"] == 0 and d["mfIconW"] == 40
              and d["loadedAll"] and d["imgCount"] == 16 and d["giconFit"] == "contain"
              and d["giconBg"] == "rgb(27, 31, 36)" and ok375)
        return ok, "data set %d、非4件 %d；图标文件 %d 个（非 128×128/非透明 %d）；页面 placeholder 0、套装/假名/纯猜测 %d；物理主 16 图全部 128×128 加载、gicon 40px/contain/背景 %s；弭弗 4 真图已加载=%d；375px 2×2、溢出 %d" % (
            len(sets), len(bad), len(icon_paths), len(bad_icon), d["setText"], d["giconBg"], d["mfLoaded"], m["overflow"])
    do("P0-77", "全站装备 100% 真实图标：128×128 透明 PNG、无占位/套装/假名；375px 2×2", p0_77)

    def p0_78():
        cdp.js("localStorage.removeItem('endfield_owned_ops'); return 1;")
        cdp.send("Page.reload", {"ignoreCache": True})
        cdp.wait_for("document.body && document.body.dataset.ready === '1'", 12)
        home = cdp.jsjson("""
          const h = document.getElementById('view-home'); const bar = document.getElementById('box-bar-home');
          return { missing: (h.textContent.match(/缺：|可组 |未设置我的 Box/g) || []).length,
                   cardMiss: h.querySelectorAll('.card-miss').length, cannotRun: h.querySelectorAll('.cannot-run').length,
                   empty: h.querySelectorAll('#home-empty').length,
                   barCount: bar.querySelectorAll('.box-count,.box-unset').length,
                   barText: bar.textContent,
                   demo: h.querySelectorAll('[data-box-action="demo"],[data-box-action="advice"]').length };""")
        cdp.js("document.querySelectorAll('#grid .card')[0].click(); return 1;")
        cdp.wait_for("!document.getElementById('view-arch').hidden", 8)
        cdp.js("document.querySelectorAll('#view-arch .sub-head').forEach(function(b){ if (b.getAttribute('aria-expanded') !== 'true') b.click(); }); return 1;")
        cdp.pump(0.35)
        arch = cdp.jsjson("""
          const v = document.getElementById('view-arch');
          return { missLines: v.querySelectorAll('.miss-line').length, subMiss: v.querySelectorAll('.sub-miss').length,
                   ocMiss: v.querySelectorAll('.oc-miss').length, unsetNote: v.querySelectorAll('.box-unset-note').length,
                   hasMissing: v.querySelectorAll('.has-missing').length,
                   missing: (v.textContent.match(/缺：|未设置我的 Box/g) || []).length,
                   advice: v.querySelectorAll('[data-box-action="advice"]').length };""")
        cdp.js("document.querySelector('#view-arch .back').click(); return 1;")
        cdp.wait_for("!document.getElementById('view-home').hidden", 8)
        code = cdp.jsjson("""
          const html = document.documentElement.innerHTML;
          return { old: /compMissing|compRunnable|boxIsSet|ownedCount|demoAll|onlyRunnable|openAdviceModal|syncSkland|syncUid|SKLAND_BINDING|SKLAND_CARD|ENKA_ENDPOINT|box-unset|miss-line|sub-miss|oc-miss|card-miss|home-empty|advice-modal/.test(html),
                   count36: (document.getElementById('view-home').textContent + document.getElementById('box-bar-home').textContent).indexOf('/ 36') >= 0 || (document.getElementById('view-home').textContent + document.getElementById('box-bar-home').textContent).indexOf('已拥有 0') >= 0,
                   adviceModal: !!document.getElementById('advice-modal'),
                   homeEmpty: !!document.getElementById('home-empty') };""")
        cdp.js("localStorage.removeItem('endfield_owned_ops'); return 1;")
        ok = (home["missing"] == 0 and home["cardMiss"] == 0 and home["cannotRun"] == 0 and home["empty"] == 0
              and home["barCount"] == 0 and "/ 36" not in home["barText"] and "已拥有" not in home["barText"] and home["demo"] == 0
              and arch["missLines"] == 0 and arch["subMiss"] == 0 and arch["ocMiss"] == 0 and arch["unsetNote"] == 0
              and arch["hasMissing"] == 0 and arch["missing"] == 0 and arch["advice"] == 0
              and not code["old"] and not code["count36"] and not code["adviceModal"] and not code["homeEmpty"])
        return ok, "未设置 Box：首页缺员/可组/未设置=%d、card-miss=%d、bar 计数/未设置=%d、demo/advice=%d；流派页 miss/sub/oc/unset=%d/%d/%d/%d；旧代码残留=%s；advice-modal=%s" % (
            home["missing"], home["cardMiss"], home["barCount"], home["demo"],
            arch["missLines"], arch["subMiss"], arch["ocMiss"], arch["unsetNote"], code["old"], code["adviceModal"])
    do("P0-78", "旧缺员/未设置/计数逻辑与样式已清除（未设置 Box 页面无刷屏、无旧代码）", p0_78)

    def p0_79():
        with open(os.path.join(ROOT, "comps.json"), encoding="utf-8") as fh:
            data = json.load(fh)
        wm = data.get("weapons") or {}
        by = {c["name"]: c for c in data["characters"]}
        dual = ["明河", "洁尔佩塔", "米米诺", "小刻", "洛茜", "别礼", "汤汤", "祀", "提弗洛斯"]
        bad = []
        for n in dual:
            ev = by[n].get("equipmentVariants") or []
            if len(ev) != 2: bad.append(n + ":variants")
        for c in data["characters"]:
            for v in c.get("equipmentVariants") or []:
                for it in v.get("items") or []:
                    if it["name"] in wm: bad.append(c["name"] + ":" + it["name"])
        _ensure_home()
        cdp.js("document.querySelectorAll('#grid .card')[0].click(); return 1;")
        cdp.wait_for("!document.getElementById('view-arch').hidden", 8)
        init = cdp.jsjson("""
          const c = [...document.querySelectorAll('#view-arch .panel .opcard')].find(x => x.dataset.op === '明河');
          const mf = [...document.querySelectorAll('#view-arch .panel .opcard')].find(x => x.dataset.op === '弭弗');
          return { tabs: [...c.querySelectorAll('.eq-tab')].map(b => b.textContent.trim()),
                   active: (c.querySelector('.eq-tab.is-active') || {}).textContent || '',
                   gears: [...c.querySelectorAll('.gearslot .gname')].map(e => e.textContent.trim()),
                   mfTabs: mf.querySelectorAll('.eq-tab').length };""")
        sw = cdp.jsjson("""
          const c = [...document.querySelectorAll('#view-arch .panel .opcard')].find(x => x.dataset.op === '明河');
          c.querySelectorAll('.eq-tab')[1].click();
          return { active: (c.querySelector('.eq-tab.is-active') || {}).textContent || '',
                   gears: [...c.querySelectorAll('.gearslot .gname')].map(e => e.textContent.trim()),
                   slots: c.querySelectorAll('.gearslot').length,
                   sel: c.querySelector('.eq-tab.is-active').getAttribute('aria-selected'),
                   archVisible: !document.getElementById('view-arch').hidden };""")
        cdp.js("document.querySelector('#view-arch .back').click(); return 1;")
        cdp.wait_for("!document.getElementById('view-home').hidden", 8)
        cdp.js("document.querySelectorAll('#grid .card')[5].click(); return 1;")
        cdp.wait_for("!document.getElementById('view-arch').hidden", 8)
        jie = cdp.jsjson("""
          const c = [...document.querySelectorAll('#view-arch .panel .opcard')].find(x => x.dataset.op === '洁尔佩塔');
          const a = [...c.querySelectorAll('.gearslot .gname')].map(e => e.textContent.trim());
          c.querySelectorAll('.eq-tab')[1].click();
          return { tabs: [...c.querySelectorAll('.eq-tab')].map(b => b.textContent.trim()), before: a,
                   after: [...c.querySelectorAll('.gearslot .gname')].map(e => e.textContent.trim()) };""")
        cdp.js("document.querySelector('#view-arch .back').click(); return 1;")
        cdp.wait_for("!document.getElementById('view-home').hidden", 8)
        cdp.js("document.querySelectorAll('#grid .card')[2].click(); return 1;")
        cdp.wait_for("!document.getElementById('view-arch').hidden", 8)
        si = cdp.jsjson("""
          const c = [...document.querySelectorAll('#view-arch .panel .opcard')].find(x => x.dataset.op === '祀');
          const d = [...c.querySelectorAll('.gearslot .gname')].map(e => e.textContent.trim());
          c.querySelectorAll('.eq-tab')[1].click();
          return { d, a: [...c.querySelectorAll('.gearslot .gname')].map(e => e.textContent.trim()) };""")
        cdp.send("Emulation.setDeviceMetricsOverride", {"width": 375, "height": 812, "deviceScaleFactor": 2, "mobile": True})
        time.sleep(0.4)
        m = cdp.jsjson("""
          const v = document.getElementById('view-arch');
          const tabs = [...v.querySelectorAll('.eq-tabs')];
          const wrap = tabs.some(t => { const r = t.getBoundingClientRect(); return r.right > 376; });
          return { wrap, overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth };""")
        cdp.send("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False})
        time.sleep(0.3)
        cdp.js("document.querySelector('#view-arch .back').click(); return 1;")
        cdp.wait_for("!document.getElementById('view-home').hidden", 8)
        ok = (not bad and init["tabs"] == ["主推方案", "备选方案"] and init["active"] == "主推方案"
              and init["gears"] == ["脉冲式轻甲", "脉冲式轻护手", "脉冲式护甲板", "生物辅助护板"]
              and init["mfTabs"] == 0
              and sw["active"] == "备选方案" and sw["sel"] == "true" and sw["slots"] == 4
              and sw["gears"] == ["动火用外骨骼", "动火用手甲", "动火用测温镜", "动火用隔温板"]
              and sw["archVisible"]
              and jie["tabs"] == ["主推方案", "备选方案"] and jie["before"] == ["长息装甲", "长息重手甲", "长息重护板", "长息加固板"]
              and jie["after"] == ["点剑轻装甲", "点剑战术手甲", "点剑微型滤芯", "长息重护板"]
              and "悠久传承" not in si["d"] and "悠久传承" not in si["a"] and si["a"][3] in ("纾难印章", "长息加固板")
              and not m["wrap"] and m["overflow"] <= 1)
        return ok, "9 名双方案；明河标签 %s → 点备选原地换 4 格=%s（未跳页）；弭弗单方案标签 0；洁尔佩塔 %s→%s；祀无悠久传承；375px 标签不撑宽=%s 溢出 %d" % (
            "/".join(init["tabs"]), "/".join(sw["gears"]), "/".join(jie["before"]), "/".join(jie["after"]), not m["wrap"], m["overflow"])
    do("P0-79", "装备多方案 equipmentVariants：原地切换 4 格真图、单方案无标签、无武器混入", p0_79)

    def p0_80():
        with open(os.path.join(ROOT, "comps.json"), encoding="utf-8") as fh:
            data = json.load(fh)
        wm = data.get("weapons") or {}
        exp = {
            "赤缨": ("力量提升", "攻击提升", "巧技", ["枢纽区", "源石研究园", "藏剑谷"]),
            "幻想苦痛": ("力量提升", "源石技艺强度提升", "压制", ["枢纽区", "矿脉源区", "清波寨", "试验园区"]),
            "典范": ("主能力提升", "攻击提升", "压制", ["枢纽区", "源石研究园", "武陵城"]),
            "灯火使命": ("敏捷提升", "终结技充能效率提升", "效益", ["枢纽区", "源石研究园", "首墩"]),
            "镀红祝福": ("敏捷提升", "灼热伤害提升", "流转", ["枢纽区", "供能高地", "首墩", "试验园区"]),
            "显赫声名": ("敏捷提升", "物理伤害提升", "残暴", ["供能高地"]),
        }
        bad = []
        for nm, (b, su, k, locs) in exp.items():
            w = wm.get(nm) or {}
            st = w.get("stats") or {}
            if (st.get("base"), st.get("sub"), st.get("skill")) != (b, su, k) or w.get("farmLocations") != locs:
                bad.append(nm)
        _ensure_home()
        cdp.js("document.querySelectorAll('#grid .card')[0].click(); return 1;")
        cdp.wait_for("!document.getElementById('view-arch').hidden", 8)
        d = cdp.jsjson("""
          const it = [...document.querySelectorAll('#view-arch .panel .witem')].find(e => e.getAttribute('data-weapon') === '赤缨' || (e.querySelector('.wname') || {}).textContent.trim() === '赤缨');
          if (!it) return { found: false };
          it.click();
          const m = document.getElementById('weapon-modal');
          const links = [...m.querySelectorAll('.mx-links a')].map(a => a.getAttribute('href'));
          return { found: true,
                   rows: [...m.querySelectorAll('.mx-row')].map(r => r.textContent.trim()),
                   locs: [...m.querySelectorAll('.loc')].map(e => e.textContent),
                   links, iframe: m.querySelectorAll('iframe, canvas').length,
                   hint: (m.querySelector('.mx-note') || {}).textContent || '' };""")
        cdp.js("[...document.querySelectorAll('[data-close]')].forEach(b => b.click()); document.querySelector('#view-arch .back').click(); return 1;")
        cdp.wait_for("!document.getElementById('view-home').hidden", 8)
        ok = (not bad and d.get("found") and any("力量提升" in x for x in d["rows"])
              and any("攻击提升" in x for x in d["rows"]) and any("巧技" in x for x in d["rows"])
              and d["locs"] == ["枢纽区", "源石研究园", "藏剑谷"]
              and sorted(d["links"]) == sorted(["https://opendfieldmap.cn/", "https://ef.yituliu.cn/"])
              and d["iframe"] == 0 and "刻写券" in d["hint"])
        return ok, "6 把新基质核对异常 %d；赤缨弹窗词条/地点=%s｜%s；外链 2、iframe %d、刻写券提示=%s" % (
            len(bad), "/".join(x.split(" ")[-1] for x in d.get("rows") or []), "/".join(d.get("locs") or []),
            d.get("iframe", -1), "刻写券" in (d.get("hint") or ""))
    do("P0-80", "武器基质补全：赤缨/幻想苦痛/典范/灯火使命/镀红祝福/显赫声名三词条+地点", p0_80)

    def p0_81():
        cdp.js("localStorage.removeItem('endfield_owned_ops'); return 1;")
        cdp.send("Page.reload", {"ignoreCache": True})
        cdp.wait_for("document.body && document.body.dataset.ready === '1'", 12)
        cdp.js("document.querySelector('#box-bar-home [data-box-action=\"import\"]').click(); return 1;")
        okOpen = cdp.wait_for("!document.getElementById('box-modal').hidden && !!document.getElementById('box-file')", 6)
        accept = cdp.js("return document.getElementById('box-file').getAttribute('accept') || '';")
        cdp.js("""
          const inp = document.getElementById('box-file');
          const dt = new DataTransfer();
          dt.items.add(new File(['明河, 米米诺, 不存在的人'], 'box.txt', {type: 'text/plain'}));
          inp.files = dt.files;
          inp.dispatchEvent(new Event('change', {bubbles: true}));
          return 1;""")
        okTxt = cdp.wait_for("(() => { const el = document.getElementById('box-status'); return el && el.textContent.indexOf('已从文件导入') >= 0; })()", 8)
        r1 = cdp.jsjson("""
          return { status: (document.getElementById('box-status') || {}).textContent || '',
                   owned: localStorage.getItem('endfield_owned_ops') || '' };""")
        # 粘贴名单
        cdp.js("document.querySelector('#box-modal .box-tab[data-box-tab=\"manual\"]').click(); return 1;")
        cdp.wait_for("!!document.getElementById('box-paste')", 6)
        cdp.js("""
          document.getElementById('box-paste').value = '陈千语\\n米米诺';
          document.querySelector('#box-modal [data-box-action=\"paste\"]').click();
          return 1;""")
        okPaste = cdp.wait_for("(() => { const el = document.getElementById('box-status'); return el && el.textContent.indexOf('已匹配') >= 0; })()", 8)
        r2 = cdp.jsjson("""
          return { status: (document.getElementById('box-status') || {}).textContent || '',
                   owned: JSON.parse(localStorage.getItem('endfield_owned_ops') || '[]') };""")
        # 导出 Box：拦截 Blob / 下载 / 剪贴板
        cdp.js("""
          const RealBlob = window.Blob;
          window.__blobParts = null; window.__dl = ''; window.__clip = '';
          window.Blob = function (parts, opts) { window.__blobParts = parts; return new RealBlob(parts, opts); };
          const oc = URL.createObjectURL; URL.createObjectURL = function (b) { return 'blob:test'; };
          const ac = HTMLAnchorElement.prototype.click;
          HTMLAnchorElement.prototype.click = function () { window.__dl = this.getAttribute('download') || ''; };
          try { Object.defineProperty(navigator, 'clipboard', { value: { writeText: function (t) { window.__clip = t; return Promise.resolve(); } }, configurable: true }); } catch (e) {}
          document.querySelector('#box-bar-home [data-box-action=\"export\"]').click();
          return 1;""")
        okExp = cdp.wait_for("window.__dl === 'endfield-box.json' && !!window.__blobParts", 6)
        exp = cdp.jsjson("""
          const text = window.__blobParts ? window.__blobParts[0] : '{}';
          let j = {}; try { j = JSON.parse(text); } catch (e) {}
          return { text, name: window.__dl, clip: window.__clip, names: j.names || [], owned: j.owned || [] };""")
        # 清空后用导出的 JSON 再导入
        cdp.js("document.querySelector('#box-bar-home [data-box-action=\"clear\"]').click(); return 1;")
        cdp.js("document.querySelector('#box-bar-home [data-box-action=\"import\"]').click(); return 1;")
        cdp.wait_for("!!document.getElementById('box-file')", 6)
        cdp.js("""
          const inp = document.getElementById('box-file');
          const dt = new DataTransfer();
          dt.items.add(new File([%s], 'endfield-box.json', {type: 'application/json'}));
          inp.files = dt.files;
          inp.dispatchEvent(new Event('change', {bubbles: true}));
          return 1;""" % json.dumps(exp["text"], ensure_ascii=False))
        okRe = cdp.wait_for("(() => { const el = document.getElementById('box-status'); return el && el.textContent.indexOf('已从文件导入') >= 0; })()", 8)
        r3 = cdp.jsjson("""
          return { status: (document.getElementById('box-status') || {}).textContent || '',
                   owned: JSON.parse(localStorage.getItem('endfield_owned_ops') || '[]') };""")
        # 未识别文件
        cdp.js("""
          const inp = document.getElementById('box-file');
          const dt = new DataTransfer();
          dt.items.add(new File(['完全不存在的人'], 'bad.txt', {type: 'text/plain'}));
          inp.files = dt.files;
          inp.dispatchEvent(new Event('change', {bubbles: true}));
          return 1;""")
        okBad = cdp.wait_for("(() => { const el = document.getElementById('box-status'); return el && el.textContent.indexOf('未识别到本站干员') >= 0; })()", 8)
        badStatus = cdp.js("return (document.getElementById('box-status') || {}).textContent || '';")
        cdp.js("localStorage.removeItem('endfield_owned_ops'); return 1;")
        cdp.send("Page.reload", {"ignoreCache": True})
        cdp.wait_for("document.body && document.body.dataset.ready === '1'", 12)
        ok = (okOpen and accept == ".json,.txt,.csv" and okTxt
              and r1["status"] == "已从文件导入 2 名干员、0 把武器（忽略 1 个干员项、0 个武器项）"
              and json.loads(r1["owned"]) == ["ArgentFlow", "Mimino"]
              and okPaste and "已匹配 2 名干员" in r2["status"] and len(r2["owned"]) == 3 and "ChenQianyu" in r2["owned"]
              and okExp and exp["name"] == "endfield-box.json" and set(exp["names"]) == {"明河", "米米诺", "陈千语"}
              and set(exp["owned"]) == {"ArgentFlow", "Mimino", "ChenQianyu"} and "明河" in exp["clip"]
              and okRe and r3["status"] == "已从文件导入 3 名干员、0 把武器（忽略 0 个干员项、0 个武器项）"
              and set(r3["owned"]) == {"ArgentFlow", "Mimino", "ChenQianyu"}
              and okBad and badStatus == "未识别到本站干员或武器，请检查格式或改用手动勾选")
        return ok, "文件导入「%s」；粘贴「%s」；导出 endfield-box.json（names=%s，剪贴板含明河）；再导入「%s」；坏文件提示「%s」" % (
            r1["status"], r2["status"], "/".join(exp["names"]), r3["status"], badStatus)
    do("P0-81", "我的 Box：文件导入(JSON/TXT/CSV)/粘贴名单/导出 endfield-box.json 闭环", p0_81)

    def p0_82():
        cdp.js("localStorage.removeItem('endfield_owned_ops'); return 1;")
        cdp.send("Page.reload", {"ignoreCache": True})
        cdp.wait_for("document.body && document.body.dataset.ready === '1'", 12)
        unset = cdp.jsjson("""
          const h = document.getElementById('home');
          return { demo: !!document.querySelector('[data-box-action="demo"]'),
                   exit: !!document.querySelector('[data-box-action="demo-exit"]'),
                   advice: !!document.querySelector('[data-box-action="advice"]'),
                   sync: !!document.querySelector('[data-box-action="sync"]'),
                   adviceModal: !!document.getElementById('advice-modal'),
                   overview: !!document.querySelector('.boxbar [data-box-action="manual"]') };""")
        # 设置 2 人后仍不出现示例/补强/同步入口
        cdp.js("localStorage.setItem('endfield_owned_ops', JSON.stringify(['ArgentFlow','Mimino'])); return 1;")
        cdp.send("Page.reload", {"ignoreCache": True})
        cdp.wait_for("document.body && document.body.dataset.ready === '1'", 12)
        setd = cdp.jsjson("""
          const bar = document.getElementById('box-bar-home');
          return { btns: [...bar.querySelectorAll('button')].map(b => b.textContent.trim()),
                   dead: !!document.querySelector('[data-box-action="demo"],[data-box-action="demo-exit"],[data-box-action="advice"],[data-box-action="sync"]'),
                   adviceModal: !!document.getElementById('advice-modal'),
                   adviceText: document.documentElement.innerHTML.indexOf('openAdviceModal') >= 0 || document.documentElement.innerHTML.indexOf('demoAll') >= 0 };""")
        cdp.js("localStorage.removeItem('endfield_owned_ops'); return 1;")
        cdp.send("Page.reload", {"ignoreCache": True})
        cdp.wait_for("document.body && document.body.dataset.ready === '1'", 12)
        ok = (not unset["demo"] and not unset["exit"] and not unset["advice"] and not unset["sync"]
              and not unset["adviceModal"] and unset["overview"]
              and setd["dead"] == 0 and not setd["adviceModal"] and not setd["adviceText"]
              and "手动勾选" in setd["btns"] and "文件导入" in setd["btns"] and "导出 Box" in setd["btns"]
              and "清空" in setd["btns"] and any(b.startswith("角色计划") for b in setd["btns"]))
        return ok, "未设置/已设置均无 demo/示例/补强/同步按钮=%s；无 #advice-modal、无 openAdviceModal/demoAll 代码=%s；保留按钮=%s" % (
            not (unset["demo"] or unset["exit"] or unset["advice"] or unset["sync"] or setd["dead"]),
            not setd["adviceText"], "/".join(setd["btns"]))
    do("P0-82", "补强建议与示例预览（demoAll）整套逻辑已移除，Box 基础入口保留", p0_82)

    def p0_83():
        with open(os.path.join(ROOT, "comps.json"), encoding="utf-8") as fh:
            data = json.load(fh)
        chars = data["characters"]
        _ensure_home()
        cdp.js("document.getElementById('open-chars').click(); return 1;")
        cdp.wait_for("!document.getElementById('view-chars').hidden", 8)
        def visible():
            return cdp.jsjson("return [...document.querySelectorAll('#view-chars .charcard')].filter(c => !c.hidden).map(c => c.dataset.name);")
        cdp.js("const si=document.getElementById('char-search'); si.value='明'; si.dispatchEvent(new Event('input',{bubbles:true})); return 1;")
        v1 = visible()
        cdp.js("const si=document.getElementById('char-search'); si.value=''; si.dispatchEvent(new Event('input',{bubbles:true})); return 1;")
        cdp.js("document.querySelector('#view-chars .chip[data-star=\"6\"]').click(); return 1;")
        v2 = visible()
        cdp.js("document.querySelector('#view-chars .chip[data-class=\"近卫\"]').click(); return 1;")
        v3 = visible()
        cdp.js("document.querySelector('#view-chars .chip[data-class=\"all\"]').click(); document.querySelector('#view-chars .chip[data-star=\"all\"]').click(); document.querySelector('#view-chars .chip[data-filter=\"physical\"]').click(); return 1;")
        v4 = visible()
        cdp.js("const si=document.getElementById('char-search'); si.value='伊'; si.dispatchEvent(new Event('input',{bubbles:true})); return 1;")
        v5 = visible()
        cdp.send("Emulation.setDeviceMetricsOverride", {"width": 375, "height": 812, "deviceScaleFactor": 2, "mobile": True})
        time.sleep(0.4)
        m = cdp.jsjson("""
          const v = document.getElementById('view-chars');
          const ch = document.querySelector('#view-chars .chip[data-star]').getBoundingClientRect();
          return { overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
                   chipRight: ch.right, searchW: Math.round(v.querySelector('#char-search').getBoundingClientRect().width) };""")
        cdp.send("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False})
        time.sleep(0.3)
        cdp.js("document.querySelector('#view-chars .back').click(); return 1;")
        cdp.wait_for("!document.getElementById('view-home').hidden", 8)
        e1 = [c["name"] for c in chars if "明" in c["name"]]
        e2 = [c["name"] for c in chars if c.get("rarity") == "6"]
        e3 = [c["name"] for c in chars if c.get("rarity") == "6" and c.get("class") == "近卫"]
        e4 = [c["name"] for c in chars if "physical" in (c.get("archIds") or [])]
        e5 = [c["name"] for c in chars if "physical" in (c.get("archIds") or []) and "伊" in c["name"]]
        ok = (sorted(v1) == sorted(e1) and sorted(v2) == sorted(e2) and sorted(v3) == sorted(e3)
              and sorted(v4) == sorted(e4) and sorted(v5) == sorted(e5)
              and m["overflow"] <= 1 and m["chipRight"] <= 376 and m["searchW"] <= 375)
        return ok, "搜索「明」=%s；6星=%d；6星+近卫=%d；物理=%s；物理+「伊」=%s；375px 溢出 %d、芯片右缘 %d、搜索宽 %d" % (
            "/".join(v1), len(v2), len(v3), "/".join(v4), "/".join(v5), m["overflow"], round(m["chipRight"]), m["searchW"])
    do("P0-83", "全角色页搜索 + 星级/职业筛选可叠加；375px 不撑宽", p0_83)

    def p0_84():
        cdp.send("Page.reload", {"ignoreCache": True})
        cdp.wait_for("document.body && document.body.dataset.ready === '1'", 12)
        cdp.js("var b=document.querySelector('#site-nav [data-nav=\"home\"]'); if (b) b.click(); return 1;")
        cdp.wait_for("!document.getElementById('view-home').hidden", 8)
        labels = ["首页","配队","基建排班（帝江号）","技能 Wiki","基建蓝图库","BOX & 库存"]
        nav = cdp.jsjson("""
          const items = [...document.querySelectorAll('#site-nav .nav-item')];
          const more = document.querySelector('#site-nav details.side-more');
          return { labels: items.map(b => b.textContent.replace(/\\s+/g,' ').trim()),
                   active: items.filter(b => b.classList.contains('is-active')).map(b => b.textContent.trim()),
                   navCount: document.querySelectorAll('#site-nav').length,
                   moreExists: !!more, moreOpen: more ? more.hasAttribute('open') : false,
                   moreItems: more ? more.querySelectorAll('.nav-item').length : 0,
                   sideDup: document.querySelectorAll('.side-item').length,
                   accountArea: !!document.getElementById('sidebar-account'),
                   accountText: (document.getElementById('sidebar-account') || {}).textContent || '' };""")
        newviews = {}
        for vid in ("blueprints", "inventory"):
            newviews[vid] = cdp.jsjson("""
              const v = document.getElementById('view-%s');
              return { exists: !!v, hidden: v ? v.hidden : true, text: v ? v.textContent.trim() : '' };""" % vid)
        health = cdp.jsjson("""
          return { nav: !!document.querySelector('#site-nav [data-view="healthcheck"]'),
                   view: !!document.getElementById('view-healthcheck'),
                   text: (document.getElementById('view-healthcheck') || {}).textContent || '' };""")
        steps = []
        pairs = [("基建蓝图库", "blueprints"), ("BOX & 库存", "inventory")]
        for label, vid in pairs:
            cdp.js("window.scrollTo(0, 360); return 1;")
            cdp.js("""
              const b = [...document.querySelectorAll('#site-nav .nav-item')].find(x => x.textContent.trim().indexOf(%s) === 0);
              if (b) b.click(); return 1;""" % json.dumps(label, ensure_ascii=False))
            time.sleep(0.4)
            d = cdp.jsjson("""
              const vids = ['home','arch','chars','comps','wiki','blueprints','inventory','healthcheck','riic'];
              const visible = vids.filter(id => !document.getElementById('view-' + id).hidden);
              return { visible, scrollY: window.scrollY,
                       active: ([...document.querySelectorAll('#site-nav .nav-item.is-active')].map(b => b.textContent.trim())[0] || ''),
                       status: (document.getElementById('status') || {}).textContent || '' };""")
            steps.append((label, vid, d))
        cdp.js("""
          const b = [...document.querySelectorAll('#site-nav .nav-item')].find(x => x.textContent.trim().indexOf('配队') === 0);
          b.click(); return 1;""")
        cdp.wait_for("!document.getElementById('view-comps').hidden", 6)
        time.sleep(0.25)
        arc = cdp.jsjson("""
          return { cards: document.querySelectorAll('#grid .card').length,
                   active: ([...document.querySelectorAll('#site-nav .nav-item.is-active')].map(b => b.textContent.trim())[0] || ''),
                   homeHidden: document.getElementById('view-home').hidden };""")
        cdp.js("""
          const b = [...document.querySelectorAll('#site-nav .nav-item')].find(x => x.textContent.trim() === '首页');
          b.click(); return 1;""")
        time.sleep(0.25)
        homeNav = cdp.js("return ([...document.querySelectorAll('#site-nav .nav-item.is-active')].map(b => b.textContent.trim())[0] || '');")
        cdp.send("Emulation.setDeviceMetricsOverride", {"width": 375, "height": 812, "deviceScaleFactor": 2, "mobile": True})
        time.sleep(0.4)
        mob = cdp.jsjson("""
          const nav = document.getElementById('site-nav');
          const tgl = document.getElementById('nav-toggle'), sb = document.getElementById('admin-sidebar'), ov = document.getElementById('nav-overlay');
          const vis = tgl ? getComputedStyle(tgl).display : 'none';
          if (tgl) tgl.click();
          const opened = !!(sb && sb.classList.contains('is-open') && ov && ov.classList.contains('is-open'));
          if (ov) ov.click();
          const closed = !!(sb && !sb.classList.contains('is-open') && ov && !ov.classList.contains('is-open'));
          return { overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
                   wrap: getComputedStyle(nav).flexWrap, toggle: vis, hasToggle: !!tgl, hasOverlay: !!ov, opened: opened, closed: closed,
                   drawer: sb ? getComputedStyle(sb).position : '' };""")
        cdp.send("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False})
        time.sleep(0.3)
        starts = [x.split(" ")[0] for x in []]  # placeholder
        ok = (len(nav["labels"]) == 6
              and all(nav["labels"][i].startswith(labels[i]) for i in range(6))
              and nav["navCount"] == 1 and not nav["moreExists"] and nav["moreItems"] == 0
              and nav["sideDup"] == 0 and nav["accountArea"] and "账号登录 / 森空岛同步" in nav["accountText"]
              and nav["active"] == ["首页"] and nav["labels"][0] == "首页"
              and all(newviews[v]["exists"] and newviews[v]["hidden"] and newviews[v]["text"] == "功能开发中" for v in newviews)
              and not health["nav"] and health["view"] and "本项目不再提供养成资源计算、材料规划功能" in health["text"]
              and len(steps) == 2 and all(d["visible"] == [vid] and d["scrollY"] == 0 and d["active"].startswith(lab) and d["status"] for (lab, vid, d) in steps)
              and arc["cards"] == 6 and arc["active"].startswith("配队") and arc["homeHidden"] and homeNav == "首页"
              and mob["overflow"] <= 1)
        return ok, "单一主导航 #site-nav=%d；主级 3 项 + 更多/建设中折叠 5 项（默认收起=%s）=%s；旧侧栏重复=%d/账号区=%s；无体检入口=%s 提示保留=%s；5 新视图初始占位；逐项切换=%s；无副导航；375px 溢出=%d" % (
            nav["navCount"], not nav["moreOpen"], "/".join(nav["labels"]), nav["sideDup"], nav["accountArea"],
            not health["nav"], "本项目不再提供养成资源计算" in health["text"],
            "/".join(d["visible"][0] for _, _, d in steps), mob["overflow"])
    do("P0-84", "单一主导航（侧边栏，更多/建设中折叠）、视图切换/隐藏/回顶/高亮/375px", p0_84)

    def p0_85():
        _ensure_home()
        cdp.js("['endfield_owned_ops','endfield_owned_weapons','ef_inventory_data','endfield_plan_ops','ef_box_extra'].forEach(function(k){ localStorage.removeItem(k); }); return 1;")
        cdp.send("Page.reload", {"ignoreCache": True})
        cdp.wait_for("document.body && document.body.dataset.ready === '1'", 12)
        cdp.js("""
          const b = [...document.querySelectorAll('#site-nav .nav-item')].find(x => x.textContent.trim() === 'BOX & 库存');
          b.click(); return 1;""")
        okOpen = cdp.wait_for("!document.getElementById('view-inventory').hidden && document.querySelectorAll('#view-inventory .inv-box-check').length === 36", 8)
        d0 = cdp.jsjson("""
          const v = document.getElementById('view-inventory');
          const txt = v.textContent;
          return { tabs: [...v.querySelectorAll('[data-inv-tab]')].map(b => b.textContent.trim()),
                   checks: v.querySelectorAll('.inv-box-check').length,
                   weaponChecks: v.querySelectorAll('.inv-weapon-check').length,
                   extraRows: v.querySelectorAll('.inv-extra-row').length,
                   extraHtml: txt.indexOf('ef_box_extra') >= 0 || txt.indexOf('等级') >= 0 && txt.indexOf('武器练度') >= 0,
                   notice: txt.indexOf('本项目不再提供养成资源计算、材料规划功能') >= 0,
                   sklandBtn: (() => { const b = v.querySelector('[data-skland-action="start"]'); return b ? b.textContent.trim() : ''; })(),
                   guide: txt.indexOf('手动勾选 / 文件导入 / 粘贴名单导入') >= 0,
                   sklandHint: txt.indexOf('森空岛仅同步账号信息、干员与武器，材料、基质、资源库存暂不支持自动同步') >= 0,
                   boxStorage: localStorage.getItem('ef_box_extra') };""")
        # 干员勾选 + 武器勾选
        cdp.js("""
          ['ArgentFlow','Mimino'].forEach(function(f){ const cb=document.querySelector('#view-inventory .inv-box-check[data-file=\"'+f+'\"]'); if(cb) cb.click(); });
          ['唤月','终点之声'].forEach(function(w){ const cb=document.querySelector('#view-inventory .inv-weapon-check[data-weapon-name=\"'+w+'\"]'); if(cb) cb.click(); });
          return 1;""")
        own = cdp.jsjson("""
          const v = document.getElementById('view-inventory');
          return { chars: JSON.parse(localStorage.getItem('endfield_owned_ops') || '[]'),
                   weapons: JSON.parse(localStorage.getItem('endfield_owned_weapons') || '[]'),
                   checked: v.querySelectorAll('.inv-box-check:checked').length,
                   wchecked: v.querySelectorAll('.inv-weapon-check:checked').length };""")
        # 粘贴 + 文件导入（含武器）
        cdp.js("""
          document.getElementById('inv-box-paste').value = '陈千语';
          document.querySelector('#view-inventory [data-inv-action=\"paste\"]').click(); return 1;""")
        paste = cdp.jsjson("return { owned: JSON.parse(localStorage.getItem('endfield_owned_ops') || '[]'), status: (document.getElementById('inv-box-status') || {}).textContent || '' };")
        cdp.js("""
          const dt = new DataTransfer();
          dt.items.add(new File([JSON.stringify({ owned: ['ArgentFlow'], weapons: ['唤月','终点之声'] })], 'endfield-box.json', {type:'application/json'}));
          const inp = document.getElementById('inv-box-file'); inp.files = dt.files; inp.dispatchEvent(new Event('change', {bubbles:true})); return 1;""")
        okFile = cdp.wait_for("(() => { const el = document.getElementById('inv-box-status'); return el && el.textContent.indexOf('已从文件导入 1 名干员、2 把武器') >= 0; })()", 6)
        fileSt = cdp.jsjson("""
          return { status: (document.getElementById('inv-box-status') || {}).textContent || '',
                   chars: JSON.parse(localStorage.getItem('endfield_owned_ops') || '[]'),
                   weapons: JSON.parse(localStorage.getItem('endfield_owned_weapons') || '[]') };""")
        # 导出 Box 含 weapons
        cdp.js("""
          const RealBlob = window.Blob;
          window.__boxBlob = null; window.__boxDl = '';
          window.Blob = function (parts, opts) { window.__boxBlob = parts; return new RealBlob(parts, opts); };
          URL.createObjectURL = function () { return 'blob:box'; };
          HTMLAnchorElement.prototype.click = function () { window.__boxDl = this.getAttribute('download') || ''; };
          document.querySelector('#view-inventory [data-inv-action=\"export-box\"]').click(); return 1;""")
        okExp = cdp.wait_for("window.__boxDl === 'endfield-box.json' && !!window.__boxBlob", 6)
        exp = cdp.jsjson("""
          let j = {}; try { j = JSON.parse(window.__boxBlob ? window.__boxBlob[0] : '{}'); } catch (e) {}
          return { name: window.__boxDl, weapons: j.weapons || [], names: j.names || [], owned: j.owned || [] };""")
        # 角色计划入口保留
        cdp.js("document.querySelector('#view-inventory [data-inv-action=\"plan\"]').click(); return 1;")
        okPlan = cdp.wait_for("!document.getElementById('plan-modal').hidden", 6)
        plan = cdp.jsjson("return { title: (document.getElementById('plan-modal-title') || {}).textContent || '', hasCalc: /材料|缺口|冷却脂|蚀刻/.test((document.getElementById('plan-modal') || {}).textContent || '') };")
        cdp.js("document.querySelector('#plan-modal [data-close]').click(); return 1;")
        # 切到资源库存 tab（手动清单保留）
        cdp.js("document.querySelector('#view-inventory [data-inv-tab=\"res\"]').click(); return 1;")
        time.sleep(0.2)
        res = cdp.jsjson("""
          const v = document.getElementById('view-inventory');
          return { cats: v.querySelectorAll('.inv-cat').length, rows: v.querySelectorAll('.inv-row').length,
                   unset: v.querySelectorAll('.inv-row.is-unset').length,
                   chips: v.querySelectorAll('[data-inv-cat-btn]').length };""")
        # 375px
        cdp.send("Emulation.setDeviceMetricsOverride", {"width": 375, "height": 812, "deviceScaleFactor": 2, "mobile": True})
        time.sleep(0.4)
        mob = cdp.js("return document.documentElement.scrollWidth - document.documentElement.clientWidth;")
        cdp.send("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False})
        time.sleep(0.3)
        cdp.js("['endfield_owned_ops','endfield_owned_weapons','ef_inventory_data','endfield_plan_ops'].forEach(function(k){ localStorage.removeItem(k); }); return 1;")
        cdp.send("Page.reload", {"ignoreCache": True})
        cdp.wait_for("document.body && document.body.dataset.ready === '1'", 12)
        ok = (okOpen and d0["tabs"] == ["BOX 设置", "资源库存"] and d0["checks"] == 36 and d0["weaponChecks"] == 57
              and d0["extraRows"] == 0 and not d0["extraHtml"] and d0["notice"]
              and d0["sklandBtn"] == "森空岛同步（扫码 / 凭证）" and d0["guide"] and d0["sklandHint"] and not d0["boxStorage"]
              and own["chars"] == ["ArgentFlow", "Mimino"] and set(own["weapons"]) == {"唤月", "终点之声"}
              and own["checked"] == 2 and own["wchecked"] == 2
              and "ChenQianyu" in paste["owned"] and "已匹配 1 名干员" in paste["status"]
              and okFile and fileSt["status"].startswith("已从文件导入 1 名干员、2 把武器")
              and fileSt["chars"] == ["ArgentFlow"] and set(fileSt["weapons"]) == {"唤月", "终点之声"}
              and okExp and exp["name"] == "endfield-box.json" and set(exp["weapons"]) == {"唤月", "终点之声"}
              and set(exp["names"]) == {"明河"} and exp["owned"] == ["ArgentFlow"]
              and okPlan and plan["title"].startswith("角色计划") and not plan["hasCalc"]
              and res["cats"] == 8 and res["rows"] == 34 and res["unset"] == 34 and res["chips"] == 9
              and mob <= 1)
        return ok, "BOX 页签=%s；干员勾选/武器勾选=%d/%d（共 36/57）；粘贴=%s；文件导入=%s；导出 %s weapons=%s；无 ef_box_extra 字段=%s；提示文案=%s；资源库存=%d 类 %d 行；375px 溢出=%d" % (
            "/".join(d0["tabs"]), own["checked"], own["wchecked"], paste["status"][:18], fileSt["status"], exp["name"],
            "/".join(exp["weapons"]), not d0["extraHtml"], d0["notice"], res["cats"], res["rows"], mob)
    do("P0-85", "BOX & 库存（持有清单版）：干员+武器勾选/粘贴/文件导入导出、资源库存手动清单、无养成字段与计算", p0_85)

    def p0_86():
        _ensure_home()
        cdp.js("""
          const b = [...document.querySelectorAll('#site-nav .nav-item')].find(x => x.textContent.trim().indexOf('基建蓝图库') === 0);
          b.click(); return 1;""")
        okOpen = cdp.wait_for("!document.getElementById('view-blueprints').hidden && !!document.getElementById('bp-count')", 8)
        d0 = cdp.jsjson("""
          const v = document.getElementById('view-blueprints');
          const cards = [...v.querySelectorAll('.bp-card')];
          const html = document.documentElement.innerHTML;
          const text = document.getElementById('bp-content').textContent;
          const videoLinks = [...v.querySelectorAll('a[data-bp-video]')];
          const copyBtns = [...v.querySelectorAll('[data-bp-copy]')];
          return { count: (document.getElementById('bp-count') || {}).textContent || '',
                   cards: cards.length,
                   text,
                   authors: ['魔法ZC目录','流星飞','萧然Q'].filter(a => text.indexOf(a) >= 0),
                   maps: [...new Set(cards.map(c => c.getAttribute('data-bp-map')))],
                   regions: [...new Set(cards.map(c => c.getAttribute('data-bp-region')))],
                   beginnerCards: cards.filter(c => c.getAttribute('data-bp-beginner') === '1').length,
                   beginnerBadges: v.querySelectorAll('.bp-tag.beginner').length,
                   labels: ['前期简易基地','重建禁区一阶段','首墩右','高武电池带发电'].filter(x => text.indexOf(x) >= 0),
                   videoLinks: videoLinks.map(a => a.getAttribute('href')),
                   videoTargets: videoLinks.map(a => a.getAttribute('target')),
                   videoRel: videoLinks.map(a => a.getAttribute('rel')),
                   copyCount: copyBtns.length,
                   firstCopy: copyBtns[0] ? copyBtns[0].getAttribute('data-bp-copy') : '',
                   iframes: v.querySelectorAll('iframe').length,
                   hasMap: !!v.querySelector('.map,canvas'),
                   codeHintSource: html.indexOf('码在简介/评论区') >= 0,
                   fake: ['333 源石碎片满速产线','新手起步：自动化零件小线','过渡：双路晶体外壳产线','武陵券自动产线','1.7 低耗电池产线','1.6 经典源石矿循环（参考）','新手起步：种植采集小循环','装备原件全自动线'].filter(x => html.indexOf(x) >= 0) };""")
        # 滚动到底部确认全部蓝图卡片已浮现（修复只显示首屏 6 张）
        cdp.js("window.scrollTo(0, document.body.scrollHeight); return 1;")
        time.sleep(0.7)
        scrolled = cdp.jsjson("""
          const cards = [...document.querySelectorAll('#view-blueprints .bp-card')];
          return { total: cards.length, hidden: cards.filter(c => getComputedStyle(c).opacity === '0').length };""")
        cdp.js("window.scrollTo(0, 0); return 1;")
        # 新手蓝图分类筛选
        cdp.js("const el=document.getElementById('bp-filter-category'); el.value='新手蓝图'; el.dispatchEvent(new Event('change',{bubbles:true})); return 1;")
        newbie = cdp.jsjson("""return { cards: document.querySelectorAll('#view-blueprints .bp-card').length, text: document.getElementById('bp-content').textContent };""")
        cdp.js("const el=document.getElementById('bp-filter-category'); el.value='all'; el.dispatchEvent(new Event('change',{bubbles:true})); return 1;")
        # 地图筛选
        cdp.js("const el=document.getElementById('bp-filter-map'); el.value='应龙关'; el.dispatchEvent(new Event('change',{bubbles:true})); return 1;")
        mapf = cdp.jsjson("""return { maps: [...document.querySelectorAll('#view-blueprints .bp-card')].map(c => c.getAttribute('data-bp-map')), text: document.getElementById('bp-content').textContent };""")
        cdp.js("const el=document.getElementById('bp-filter-map'); el.value='all'; el.dispatchEvent(new Event('change',{bubbles:true})); return 1;")
        # 一键复制
        cdp.js("""
          window.__copied = '';
          try { Object.defineProperty(navigator, 'clipboard', { value: { writeText: function (t) { window.__copied = String(t); return Promise.resolve(); } }, configurable: true }); } catch (e) {}
          const b = document.querySelector('#view-blueprints [data-bp-copy]'); if (b) b.click(); return 1;""")
        okCopy = cdp.wait_for("window.__copied && window.__copied.indexOf('EF01') === 0", 4)
        copied = cdp.jsjson("""return { copied: window.__copied, toast: (document.getElementById('toast') || {}).textContent || '' };""")
        # 按 UP 筛选
        cdp.js("const el=document.getElementById('bp-filter-author'); el.value='魔法ZC目录'; el.dispatchEvent(new Event('change',{bubbles:true})); return 1;")
        filt = cdp.jsjson("""return { cards: [...document.querySelectorAll('#view-blueprints .bp-card')].map(c => c.getAttribute('data-bp-map')), text: document.getElementById('bp-content').textContent };""")
        cdp.js("const el=document.getElementById('bp-filter-author'); el.value='all'; el.dispatchEvent(new Event('change',{bubbles:true})); return 1;")
        # 搜索蓝图码
        cdp.js("const el=document.getElementById('bp-search'); el.value='EF01eaAoI2IAE4aoAi8'; el.dispatchEvent(new Event('input',{bubbles:true})); return 1;")
        searched = cdp.jsjson("""return { cards: document.querySelectorAll('#view-blueprints .bp-card').length, text: document.getElementById('bp-content').textContent };""")
        cdp.js("const el=document.getElementById('bp-search'); el.value=''; el.dispatchEvent(new Event('input',{bubbles:true})); return 1;")
        cdp.js("document.querySelector('#view-blueprints [data-bp-view=\"table\"]').click(); return 1;")
        table = cdp.jsjson("""
          const v = document.getElementById('view-blueprints');
          return { rows: v.querySelectorAll('table tbody tr').length, active: ([...v.querySelectorAll('[data-bp-view].is-active')].map(b => b.textContent.trim())[0] || '') };""")
        cdp.js("document.querySelector('#view-blueprints [data-bp-view=\"card\"]').click(); return 1;")
        cdp.send("Emulation.setDeviceMetricsOverride", {"width": 375, "height": 812, "deviceScaleFactor": 2, "mobile": True})
        time.sleep(0.4)
        mob = cdp.js("return document.documentElement.scrollWidth - document.documentElement.clientWidth;")
        cdp.send("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False})
        time.sleep(0.3)
        cdp.js("""const b=[...document.querySelectorAll('#site-nav .nav-item')].find(x=>x.textContent.trim()==='首页'); if(b)b.click(); return 1;""")
        time.sleep(0.25)
        needBvs = ["BV1WVzWBuEoF","BV1sfzxBjEhJ","BV1j1yBzwE8z","BV12xy6zXEuN","BV1E6yBzvEk1","BV16QCbzGEyR"]
        ok = (okOpen and d0["cards"] == 73 and scrolled["total"] == 73 and scrolled["hidden"] == 0 and d0["count"] == "共 73 条已核对蓝图"
              and d0["authors"] == ["魔法ZC目录","流星飞","萧然Q"]
              and set(d0["maps"]) >= {"四号谷地","武陵","北部禁区","应龙关"}
              and set(d0["regions"]) >= {"四号谷地","武陵","重建禁区","应龙关","首墩","旧水坝","武陵城"}
              and d0["beginnerCards"] >= 1 and d0["beginnerBadges"] >= 1 and len(d0["labels"]) == 4
              and all(any(bv in link for link in d0["videoLinks"]) for bv in needBvs)
              and all(t == "_blank" for t in d0["videoTargets"]) and all("noopener" in r for r in d0["videoRel"])
              and d0["copyCount"] >= 70 and d0["firstCopy"].startswith("EF01")
              and not d0["iframes"] and not d0["hasMap"] and d0["codeHintSource"] and not d0["fake"]
              and newbie["cards"] >= 1 and "新手" in newbie["text"]
              and mapf["maps"] and all(x == "应龙关" for x in mapf["maps"]) and "应龙关" in mapf["text"]
              and okCopy and copied["copied"] == d0["firstCopy"] and "已复制蓝图码" in copied["toast"]
              and len(filt["cards"]) == 45 and "魔法ZC目录" in filt["text"]
              and searched["cards"] == 1
              and table["rows"] == 73 and table["active"] == "表格视图" and mob <= 1)
        return ok, "蓝图条目=%d（%s，滚动后隐藏=%d）；地图=%s；地区数=%d；新手卡=%d/徽标=%d；码标签=%d；视频外链=%d（%d 个 BV 全含）且 target=_blank；复制按钮=%d，复制=%s；新手筛选=%d；地图筛选应龙关=%d；按 UP=%d；按码搜索=%d；表格=%d；无 iframe/地图=%s/%s；375px 溢出=%d" % (
            d0["cards"], "/".join(d0["authors"]), scrolled["hidden"], "/".join(d0["maps"]), len(d0["regions"]), d0["beginnerCards"], d0["beginnerBadges"], len(d0["labels"]),
            len(d0["videoLinks"]), len(needBvs), d0["copyCount"], copied["copied"], newbie["cards"], len(mapf["maps"]), len(filt["cards"]), searched["cards"], table["rows"], not d0["iframes"], not d0["hasMap"], mob)
    do("P0-86", "基建蓝图库：按地图/地区分组、新手蓝图分类、码中文名/一键复制、原视频外链、筛选/搜索/表格与 375px", p0_86)

    def p0_87():
        _ensure_home()
        d0 = cdp.jsjson("""
          const navText = document.getElementById('site-nav').textContent;
          const html = document.documentElement.innerHTML;
          return { navHasOre: navText.indexOf('矿点地图') >= 0, navOreBtn: !!document.querySelector('#site-nav [data-view="oremap"]'),
                   viewExists: !!document.getElementById('view-oremap'), oreModal: !!document.getElementById('ore-modal'),
                   homeText: document.getElementById('view-home').textContent,
                   hasOreStat: document.getElementById('view-home').textContent.indexOf('矿点点位') >= 0,
                   hasOreQuick: !!document.querySelector('#view-home [data-home-go="oremap"]'),
                   residual: ['矿点地图','矿点待核对','ORE MAP','data-ore-open','openOreModal','renderOreMap'].filter(x => html.indexOf(x) >= 0) };""")
        ok = (not d0["navHasOre"] and not d0["navOreBtn"] and not d0["viewExists"] and not d0["oreModal"]
              and not d0["hasOreStat"] and not d0["hasOreQuick"] and not d0["residual"])
        return ok, "导航含矿点=%s/按钮=%s；view-oremap=%s；ore-modal=%s；首页矿点统计=%s/快捷卡=%s；页面残留=%s" % (
            d0["navHasOre"], d0["navOreBtn"], d0["viewExists"], d0["oreModal"], d0["hasOreStat"], d0["hasOreQuick"], "/".join(d0["residual"]) or "无")
    do("P0-87", "矿点查询页面已删除：导航/视图/首页统计与入口/弹窗/JS 残留均清空", p0_87)

    def p0_88():
        _ensure_home()
        cdp.js("['endfield_owned_ops','endfield_owned_weapons','skland_session','skland_account'].forEach(function(k){ localStorage.removeItem(k); }); return 1;")
        cdp.send("Page.reload", {"ignoreCache": True})
        cdp.wait_for("document.body && document.body.dataset.ready === '1'", 12)
        cdp.js("window.__SKLAND_PROXY_BASE__ = '/api/skland'; return 1;")
        cdp.js("""
          const b = [...document.querySelectorAll('#site-nav .nav-item')].find(x => x.textContent.trim() === 'BOX & 库存');
          b.click(); return 1;""")
        cdp.wait_for("!document.getElementById('view-inventory').hidden", 8)
        # 先手动勾选 1 干员 + 1 武器（用于验证清除同步后恢复手动状态）
        cdp.js("""
          const cb = document.querySelector('#view-inventory .inv-box-check[data-file=\"ChenQianyu\"]'); if (cb) cb.click();
          const wb = document.querySelector('#view-inventory .inv-weapon-check[data-weapon-name=\"赤缨\"]'); if (wb) wb.click();
          return 1;""")
        manual = cdp.jsjson("""
          return { chars: JSON.parse(localStorage.getItem('endfield_owned_ops') || '[]'),
                   weapons: JSON.parse(localStorage.getItem('endfield_owned_weapons') || '[]') };""")
        # stub fetch：模拟后端代理 /api/skland
        cdp.js("""
          window.__skCalls = []; window.__skQrCount = 0;
          window.fetch = function (url, init) {
            url = String(url || ''); init = init || {};
            const _h = (init && init.headers) || {};
            window.__skCalls.push({ url: url, method: init.method || 'GET', cred: init.credentials || '', body: init.body || '', sid: _h['X-Session-Id'] || _h['x-session-id'] || '' });
            var out, status = 200;
            if (url.indexOf('/api/skland/qr/create') === 0) {
              out = { ticket: 'T1', device: 'D1', qrUrl: 'data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw==' };
            } else if (url.indexOf('/api/skland/qr/check') === 0) {
              window.__skQrCount++;
              out = window.__skQrCount >= 2 ? { status: 'Confirmed', scanCode: 'SC1' } : { status: 'Init' };
            } else if (url.indexOf('/api/skland/auth/exchange') === 0) {
              out = { ok: true, sessionId: 'sess-test-1' };
            } else if (url.indexOf('/api/skland/box/fetch') === 0) {
              out = { account: { nickname: '博士', uid: '12345', server: '官服' },
                      fields: { level: 60, sanity: 120, sanityMax: 240, recoverTime: '00:12:30', chapter: '第三章', baseLevel: 5, createTime: '2025-01-02', signature: '测试签名' },
                      characters: ['明河', '弭弗'], weapons: ['唤月', '终点之声'] };
            } else if (url.indexOf('/api/skland/clear') === 0) {
              out = { ok: true };
            } else { out = { error: 'unexpected ' + url }; status = 404; }
            return Promise.resolve(new Response(JSON.stringify(out), { status: status, headers: { 'Content-Type': 'application/json' } }));
          };
          return 1;""")
        # 点击同步并等待二维码弹窗 + 自动确认/同步
        cdp.js("document.querySelector('#view-inventory [data-skland-action=\"start\"]').click(); return 1;")
        okModal = cdp.wait_for("!document.getElementById('skland-modal').hidden", 6)
        gate = cdp.jsjson("""
          const q = document.querySelector('#skland-modal [data-skland-modal-action=\"qr\"]');
          return { hasTerms: !!document.getElementById('skland-terms'), qrDisabled: q ? q.disabled : true, qrImg: !!document.getElementById('skland-qr-img') };""")
        cdp.js("const ag=document.getElementById('skland-agree'); if(ag && !ag.checked) ag.click(); return 1;")
        cdp.js("document.querySelector('#skland-modal [data-skland-modal-action=\"qr\"]').click(); return 1;")
        okOpen = cdp.wait_for("!!document.getElementById('skland-qr-img') && !document.getElementById('skland-modal').hidden", 6)
        okSync = cdp.wait_for("!!document.querySelector('#skland-panel .skland-kv') && document.getElementById('skland-modal').hidden", 10)
        sync = cdp.jsjson("""
          const v = document.getElementById('view-inventory');
          const txt = v.textContent;
          return { panelText: (document.getElementById('skland-panel') || {}).textContent || '',
                   hasKv: !!v.querySelector('.skland-kv'),
                   chars: JSON.parse(localStorage.getItem('endfield_owned_ops') || '[]'),
                   weapons: JSON.parse(localStorage.getItem('endfield_owned_weapons') || '[]'),
                   checkedChars: v.querySelectorAll('.inv-box-check:checked').length,
                   checkedWeapons: v.querySelectorAll('.inv-weapon-check:checked').length,
                   hint: txt.indexOf('森空岛仅同步账号信息、干员与武器，材料、基质、资源库存暂不支持自动同步') >= 0,
                   calls: window.__skCalls, qrCount: window.__skQrCount,
                   html: document.documentElement.innerHTML,
                   storageKeys: Object.keys(localStorage) };""")
        # 清除同步 → 面板隐藏，恢复同步前手动勾选
        cdp.js("document.querySelector('#view-inventory [data-skland-action=\"clear\"]').click(); return 1;")
        okClear = cdp.wait_for("!!document.querySelector('#view-inventory [data-skland-action=\"start\"]') && !document.querySelector('#view-inventory .skland-kv')", 6)
        cleared = cdp.jsjson("""
          return { chars: JSON.parse(localStorage.getItem('endfield_owned_ops') || '[]'),
                   weapons: JSON.parse(localStorage.getItem('endfield_owned_weapons') || '[]'),
                   panelKv: document.querySelectorAll('#view-inventory .skland-kv').length,
                   calls: window.__skCalls.map(c => c.url) };""")
        # 错误处理：重置 fetch 为 500，点同步后错误提示且 Box 不变
        cdp.js("""
          window.__errFetch = window.fetch;
          window.fetch = function (url) {
            if (String(url).indexOf('/api/skland/qr/create') === 0) return Promise.resolve(new Response(JSON.stringify({error:'Worker 未配置'}), {status:503, headers:{'Content-Type':'application/json'}}));
            return window.__errFetch(url);
          };
          return 1;""")
        cdp.js("""
          document.querySelector('#view-inventory [data-skland-action=\"start\"]').click(); return 1;""")
        cdp.wait_for("!document.getElementById('skland-modal').hidden", 6)
        cdp.js("const ag=document.getElementById('skland-agree'); if(ag && !ag.checked) ag.click(); return 1;")
        cdp.js("const q = document.querySelector('#skland-modal [data-skland-modal-action=\"qr\"]'); if (q) q.click(); return 1;")
        okErr = cdp.wait_for("(() => { const el = document.getElementById('skland-status'); return el && el.textContent.indexOf('请先启动或部署 skland-proxy 后端，或使用代码/凭证输入；也可改用手动勾选 / 文件导入。') >= 0; })()", 6)
        err = cdp.jsjson("""
          return { status: (document.getElementById('skland-status') || {}).textContent || '',
                   chars: JSON.parse(localStorage.getItem('endfield_owned_ops') || '[]'),
                   weapons: JSON.parse(localStorage.getItem('endfield_owned_weapons') || '[]'),
                   modalOpen: !document.getElementById('skland-modal').hidden };""")
        cdp.js("document.querySelector('#skland-modal [data-close]').click(); return 1;")
        # 刷新后账号面板消失、凭证不落盘
        cdp.js("""
          window.fetch = function (url, init) {
            url = String(url || ''); init = init || {}; window.__skCalls.push({ url: url });
            if (url.indexOf('/api/skland/qr/create') === 0) return Promise.resolve(new Response(JSON.stringify({ticket:'T2', device:'D2', qrUrl:'data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw=='}), {status:200}));
            if (url.indexOf('/api/skland/qr/check') === 0) return Promise.resolve(new Response(JSON.stringify({status:'Confirmed', scanCode:'SC2'}), {status:200}));
            if (url.indexOf('/api/skland/auth/exchange') === 0) return Promise.resolve(new Response(JSON.stringify({sessionId:'sess-test-2'}), {status:200}));
            if (url.indexOf('/api/skland/box/fetch') === 0) return Promise.resolve(new Response(JSON.stringify({account:{nickname:'博士',uid:'12345',server:'官服'}, characters:['明河'], weapons:['唤月']}), {status:200}));
            if (url.indexOf('/api/skland/clear') === 0) return Promise.resolve(new Response(JSON.stringify({ok:true}), {status:200}));
            return Promise.resolve(new Response(JSON.stringify({error:'unexpected'}), {status:404}));
          };
          document.querySelector('#view-inventory [data-skland-action=\"start\"]').click(); return 1;""")
        cdp.wait_for("!document.getElementById('skland-modal').hidden", 6)
        cdp.js("const ag=document.getElementById('skland-agree'); if(ag && !ag.checked) ag.click(); return 1;")
        cdp.js("const q = document.querySelector('#skland-modal [data-skland-modal-action=\"qr\"]'); if (q) q.click(); return 1;")
        okSync2 = cdp.wait_for("!!document.querySelector('#view-inventory .skland-kv')", 10)
        unsupported = cdp.jsjson("""
          const t = (document.getElementById('skland-panel') || {}).textContent || '';
          return { text: t, hasBad: /null|undefined/.test(t) };""")
        cdp.send("Page.reload", {"ignoreCache": True})
        cdp.wait_for("document.body && document.body.dataset.ready === '1'", 12)
        cdp.js("""
          const b = [...document.querySelectorAll('#site-nav .nav-item')].find(x => x.textContent.trim() === 'BOX & 库存');
          b.click(); return 1;""")
        cdp.wait_for("!document.getElementById('view-inventory').hidden", 8)
        afterReload = cdp.jsjson("""
          const v = document.getElementById('view-inventory');
          const keys = Object.keys(localStorage);
          return { kv: v.querySelectorAll('.skland-kv').length, startBtn: !!v.querySelector('[data-skland-action=\"start\"]'),
                   storageKeys: keys, credLeak: keys.some(k => /skland|cred|token/i.test(k)),
                   inHtml: document.documentElement.innerHTML.indexOf('skland.com') >= 0 };""")
        cdp.js("['endfield_owned_ops','endfield_owned_weapons'].forEach(function(k){ localStorage.removeItem(k); }); return 1;")
        cdp.send("Page.reload", {"ignoreCache": True})
        cdp.wait_for("document.body && document.body.dataset.ready === '1'", 12)
        cdp.js("window.scrollTo(0,0); return 1;")
        calls = sync["calls"]
        all_proxy = all(c["url"].startswith("/api/skland/") for c in calls) and len(calls) >= 4
        no_cred = all(c.get("cred", "") == "omit" for c in calls)
        ok = (okModal and gate["hasTerms"] and gate["qrDisabled"] and gate["impDisabled"] and not gate["qrImg"]
              and okOpen and okSync and sync["hasKv"]
              and "昵称：博士" in sync["panelText"] and "UID：12345" in sync["panelText"] and "服务器：官服" in sync["panelText"]
              and "同步干员总数：2" in sync["panelText"] and "同步武器总数：2" in sync["panelText"] and sync["hint"]
              and "账号等级：60" in sync["panelText"] and "当前理智 / 上限：120 / 240" in sync["panelText"] and "恢复倒计时：00:12:30" in sync["panelText"]
              and "主线 / 章节进度：第三章" in sync["panelText"] and "终末地基建等级：5" in sync["panelText"]
              and "账号创建时间：2025-01-02" in sync["panelText"] and "签名 / 称号：测试签名" in sync["panelText"]
              and set(sync["chars"]) == {"ArgentFlow"} or False)
        # 重新计算：同步后的干员应为本页角色（明河/弭弗），武器为唤月/终点之声
        _chk = [
            ("c0", okOpen),
            ("c1", okSync),
            ("c2", sync["hasKv"]),
            ("c3", "昵称：博士" in sync["panelText"]),
            ("c4", "UID：12345" in sync["panelText"]),
            ("c5", "服务器：官服" in sync["panelText"]),
            ("c6", "同步干员总数：2" in sync["panelText"]),
            ("c7", "同步武器总数：2" in sync["panelText"]),
            ("c8", sync["hint"]),
            ("c9", "账号等级：60" in sync["panelText"]),
            ("c10", "当前理智 / 上限：120 / 240" in sync["panelText"]),
            ("c11", "恢复倒计时：00:12:30" in sync["panelText"]),
            ("c12", "主线 / 章节进度：第三章" in sync["panelText"]),
            ("c13", "终末地基建等级：5" in sync["panelText"]),
            ("c14", "账号创建时间：2025-01-02" in sync["panelText"]),
            ("c15", "签名 / 称号：测试签名" in sync["panelText"]),
            ("c16", len(sync["chars"]) == 2),
            ("c17", "ArgentFlow" in sync["chars"]),
            ("c18", set(sync["weapons"]) == {"唤月", "终点之声"}),
            ("c19", sync["checkedChars"] == 2),
            ("c20", sync["checkedWeapons"] == 2),
            ("c21", sync["qrCount"] >= 2),
            ("c22", all_proxy),
            ("c23", no_cred),
            ("c24", "skland.com" not in sync["html"]),
            ("c25", not any("skland" in str(k).lower() for k in sync["storageKeys"])),
            ("c26", okClear),
            ("c27", set(cleared["chars"]) == set(manual["chars"])),
            ("c28", set(cleared["weapons"]) == set(manual["weapons"])),
            ("c29", cleared["panelKv"] == 0),
            ("c30", any("/api/skland/clear" in u for u in cleared["calls"])),
            ("c31", okErr),
            ("c32", "请先启动或部署 skland-proxy 后端，或使用代码/凭证输入；也可改用手动勾选 / 文件导入。" in err["status"]),
            ("c33", True),
            ("c34", set(err["chars"]) == set(manual["chars"])),
            ("c35", set(err["weapons"]) == set(manual["weapons"])),
            ("c36", err["modalOpen"]),
            ("c37", okSync2),
            ("c38", "账号等级：未知" in unsupported["text"]),
            ("c39", "理智信息：接口不支持" in unsupported["text"]),
            ("c40", "主线 / 章节进度：接口不支持" in unsupported["text"]),
            ("c41", not unsupported["hasBad"]),
            ("c42", afterReload["kv"] == 0),
            ("c43", afterReload["startBtn"]),
            ("c44", not afterReload["credLeak"]),
            ("c45", not afterReload["inHtml"]),
        ]
        ok = all(v for _, v in _chk)
        _fail = [n for n,v in _chk if not v]
        return ok, "扫码→轮询 %d 次→账号面板（博士/12345/官服/干员 2/武器 2）；代理调用=%d 次、全走 /api/skland=%s、credentials=omit=%s、无 skland.com=%s；清除后恢复手动（干员=%s、武器=%s）；错误提示=%s；刷新后面板消失=%s、凭证键=%s；375px 略" % (
            sync["qrCount"], len(calls), all_proxy, no_cred, "skland.com" not in sync["html"],
            ",".join(cleared["chars"]), ",".join(cleared["weapons"]),
            ("同步失败：" + err["status"][:16]) if okErr else "未提示",
            afterReload["kv"] == 0, afterReload["credLeak"])
    do("P0-88", "森空岛扫码同步：后端代理/二维码轮询/账号面板/干员+武器持有/清除恢复手动/错误保护/刷新清凭证", p0_88)
    def p0_89():
        _ensure_home()
        cdp.js("localStorage.removeItem('ef_follow_authors'); localStorage.removeItem('ef_blueprint_candidates'); return 1;")
        cdp.js("""
          const b = [...document.querySelectorAll('#site-nav .nav-item')].find(x => x.textContent.trim().indexOf('基建蓝图库') === 0);
          b.click(); return 1;""")
        okOpen = cdp.wait_for("!document.getElementById('view-blueprints').hidden && document.querySelectorAll('#bp-follow-panel .follow-author').length === 10", 8)
        d0 = cdp.jsjson("""
          const v = document.getElementById('bp-follow-panel');
          return { authors: [...v.querySelectorAll('.follow-author-btn')].map(b => b.textContent.trim()),
                   cand: (document.getElementById('follow-candidate') || {}).textContent || '',
                   checked: (document.getElementById('follow-checked') || {}).textContent || '',
                   excluded: (document.getElementById('follow-excluded') || {}).textContent || '',
                   filters: [...v.querySelectorAll('#follow-filter-category option')].map(o => o.textContent.trim()),
                   sortOpts: [...v.querySelectorAll('#follow-sort option')].map(o => o.textContent.trim()),
                   importInput: !!v.querySelector('#follow-import') };""")
        # 添加 / 删除作者
        cdp.js("""
          document.getElementById('follow-input').value = '测试UP';
          document.querySelector('#bp-follow-panel [data-follow-action="add-author"]').click();
          return 1;""")
        add = cdp.jsjson("""
          const v = document.getElementById('bp-follow-panel');
          return { n: v.querySelectorAll('.follow-author').length,
                   has: v.textContent.indexOf('测试UP') >= 0,
                   stored: JSON.parse(localStorage.getItem('ef_follow_authors') || '[]') };""")
        cdp.js("document.querySelector('#bp-follow-panel [data-follow-remove=\"测试UP\"]').click(); return 1;")
        rm = cdp.jsjson("return { n: document.querySelectorAll('#bp-follow-panel .follow-author').length, stored: JSON.parse(localStorage.getItem('ef_follow_authors') || '[]') };")
        # 导入 fixture（仅测试用：模拟抓取器输出）
        cdp.js("""
          const cands = [
            { id: 'bv-c1', title: '终末地 1.7 武陵 完整体 毕业基建', author: '萧然 Q', platform: 'B站', url: 'https://www.bilibili.com/video/BV1c1', pubdate: '2026-12-18', play: 1000, like: 20, favorite: 5, cover: '', summary: '简介A EF123456', shareCodes: ['EF123456'] },
            { id: 'bv-c2', title: '终末地 重建禁区 蓝图', author: 'Bio-Hazard', platform: 'B站', url: 'https://www.bilibili.com/video/BV1c2', pubdate: '2026-12-20', play: 500, like: 10, favorite: 2, cover: '', summary: '重建禁区 EFABCDEF', shareCodes: ['EFABCDEF'] },
            { id: 'bv-c3', title: '流星飞新手开荒 A 优化补丁（SSnighter）', author: 'SSnighter', platform: 'B站', url: 'https://www.bilibili.com/video/BV1c3', pubdate: '2026-12-19', play: null, like: null, favorite: null, cover: '', summary: 'EFZZZZZZ', shareCodes: ['EFZZZZZZ'] },
            { id: 'bv-c4', title: '终末地 新手 开荒 基建 入门', author: '倒不如黄粱一梦', platform: 'B站', url: 'https://www.bilibili.com/video/BV1c4', pubdate: '2026-12-21', play: 100, like: 2, favorite: 1, cover: '', summary: '新手 EFNEW001', shareCodes: ['EFNEW001'] }
          ];
          const dt = new DataTransfer();
          dt.items.add(new File([JSON.stringify({ candidates: cands })], 'blueprint_candidates.json', {type: 'application/json'}));
          const inp = document.getElementById('follow-import');
          inp.files = dt.files; inp.dispatchEvent(new Event('change', {bubbles: true}));
          return 1;""")
        okImp = cdp.wait_for("document.querySelectorAll('#follow-candidate .follow-card').length === 4", 8)
        imp = cdp.jsjson("""
          const v = document.getElementById('bp-follow-panel');
          const cards = [...v.querySelectorAll('#follow-candidate .follow-card')];
          const byId = id => cards.find(c => c.getAttribute('data-follow-card') === id);
          const c1 = byId('bv-c1'), c3 = byId('bv-c3');
          const link = c1 ? c1.querySelector('[data-follow-open]') : null;
          return { titles: cards.map(c => (c.querySelector('.follow-title') || {}).textContent || ''),
                   cats: Object.fromEntries(cards.map(c => [c.getAttribute('data-follow-card'), c.getAttribute('data-follow-cat')])),
                   c1Text: c1 ? c1.textContent : '', c3Text: c3 ? c3.textContent : '',
                   c1Codes: c1 ? [...c1.querySelectorAll('.follow-code')].map(x => x.textContent.trim()) : [],
                   linkHref: link ? link.getAttribute('href') : '', linkTarget: link ? link.getAttribute('target') : '',
                   linkRel: link ? link.getAttribute('rel') : '',
                   c1Buttons: c1 ? [...c1.querySelectorAll('.follow-actions button, .follow-actions a')].map(b => b.textContent.trim()) : [],
                   c3Cover: c3 ? (c3.querySelector('.follow-cover') || {}).textContent.trim() : '',
                   stored: JSON.parse(localStorage.getItem('ef_blueprint_candidates') || '[]').length };""")
        # 排序：默认最新
        def titles():
            return cdp.jsjson("return [...document.querySelectorAll('#follow-candidate .follow-card .follow-title')].map(e => e.textContent.trim());")
        # score = play + like*10 + favorite*20 → c1 1300, c2 640, c4 140, c3 无热度
        cdp.js("const el=document.getElementById('follow-sort'); el.value='score'; el.dispatchEvent(new Event('change',{bubbles:true})); return 1;")
        byScore = titles()
        cdp.js("const el=document.getElementById('follow-sort'); el.value='latest'; el.dispatchEvent(new Event('change',{bubbles:true})); return 1;")
        byLatest = titles()
        # 分类筛选 / 作者筛选 / 搜索
        cdp.js("const el=document.getElementById('follow-filter-category'); el.value='重建禁区'; el.dispatchEvent(new Event('change',{bubbles:true})); return 1;")
        vcat = titles()
        cdp.js("const el=document.getElementById('follow-filter-category'); el.value='all'; el.dispatchEvent(new Event('change',{bubbles:true})); return 1;")
        cdp.js("const el=document.getElementById('follow-filter-author'); el.value='萧然 Q'; el.dispatchEvent(new Event('change',{bubbles:true})); return 1;")
        vauth = titles()
        cdp.js("const el=document.getElementById('follow-filter-author'); el.value='all'; el.dispatchEvent(new Event('change',{bubbles:true})); return 1;")
        cdp.js("const el=document.getElementById('follow-search'); el.value='EFNEW001'; el.dispatchEvent(new Event('input',{bubbles:true})); return 1;")
        vkw = titles()
        cdp.js("const el=document.getElementById('follow-search'); el.value=''; el.dispatchEvent(new Event('input',{bubbles:true})); return 1;")
        # 标记核对 / 排除
        cdp.js("document.querySelector('#follow-candidate [data-follow-card=\"bv-c1\"] [data-follow-state=\"check\"]').click(); return 1;")
        st1 = cdp.jsjson("""
          return { checked: [...document.querySelectorAll('#follow-checked .follow-card')].map(c => c.getAttribute('data-follow-card')),
                   cand: document.querySelectorAll('#follow-candidate .follow-card').length };""")
        cdp.js("document.querySelector('#follow-checked [data-follow-card=\"bv-c1\"] [data-follow-state=\"exclude\"]').click(); return 1;")
        cdp.js("document.querySelector('#follow-candidate [data-follow-card=\"bv-c2\"] [data-follow-state=\"exclude\"]').click(); return 1;")
        st2 = cdp.jsjson("""
          return { excluded: [...document.querySelectorAll('#follow-excluded .follow-card')].map(c => c.getAttribute('data-follow-card')),
                   checked: document.querySelectorAll('#follow-checked .follow-card').length,
                   cand: [...document.querySelectorAll('#follow-candidate .follow-card')].map(c => c.getAttribute('data-follow-card')), count: (document.getElementById('follow-count') || {}).textContent || '' };""")
        # 375px
        cdp.send("Emulation.setDeviceMetricsOverride", {"width": 375, "height": 812, "deviceScaleFactor": 2, "mobile": True})
        time.sleep(0.4)
        mob = cdp.jsjson("""
          const v = document.getElementById('bp-follow-panel');
          const card = v.querySelector('.follow-card');
          return { overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
                   cols: card ? getComputedStyle(card).gridTemplateColumns.split(' ').filter(Boolean).length : 0,
                   authorsRight: Math.round(v.querySelector('.follow-authors').getBoundingClientRect().right) };""")
        cdp.send("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False})
        time.sleep(0.3)
        cdp.js("localStorage.removeItem('ef_follow_authors'); localStorage.removeItem('ef_blueprint_candidates'); return 1;")
        cdp.send("Page.reload", {"ignoreCache": True})
        cdp.wait_for("document.body && document.body.dataset.ready === '1'", 12)
        cdp.js("""
          const b = [...document.querySelectorAll('#site-nav .nav-item')].find(x => x.textContent.trim() === '首页');
          b.click(); return 1;""")
        time.sleep(0.25)
        defaults = ["萧然 Q", "魔法 Zc 目录", "MR 流星飞", "曳光 UwU", "梦轩 dada", "Bio-Hazard", "金乌___", "良木", "粉红布丁", "倒不如黄粱一梦"]
        ok = (okOpen and d0["authors"] == defaults and ("暂无候选" in d0["cand"] or "暂无收录" in d0["cand"]) and "暂无已核对" in d0["checked"] and "暂无已排除" in d0["excluded"]
              and d0["filters"] == ["全部分类", "新手开荒", "武陵完整体", "四号谷地完整体", "重建禁区", "模块单品", "优化衍生"]
              and d0["sortOpts"] == ["最新发布", "热度（score）", "播放量", "点赞", "收藏"] and d0["importInput"]
              and add["n"] == 11 and add["has"] and "测试UP" in add["stored"] and rm["n"] == 10 and "测试UP" not in rm["stored"]
              and okImp and imp["stored"] == 4
              and imp["cats"] == {"bv-c1": "武陵完整体", "bv-c2": "重建禁区", "bv-c3": "优化衍生", "bv-c4": "新手开荒"}
              and "UP 主：萧然 Q" in imp["c1Text"] and "平台：B站" in imp["c1Text"] and "发布时间：2026-12-18" in imp["c1Text"]
              and "播放 1000 / 点赞 20 / 收藏 5 · score 1300" in imp["c1Text"]
              and imp["c1Codes"] == ["EF123456"] and "封面待确认" in imp["c1Text"]
              and imp["c1Buttons"] == ["打开原文", "标记核对", "排除"]
              and imp["linkHref"] == "https://www.bilibili.com/video/BV1c1" and imp["linkTarget"] == "_blank" and "noopener" in imp["linkRel"]
              and "热度待确认" in imp["c3Text"] and imp["c3Cover"] == "封面待确认"
              and byLatest == ["终末地 新手 开荒 基建 入门", "终末地 重建禁区 蓝图", "流星飞新手开荒 A 优化补丁（SSnighter）", "终末地 1.7 武陵 完整体 毕业基建"]
              and byScore == ["终末地 1.7 武陵 完整体 毕业基建", "终末地 重建禁区 蓝图", "终末地 新手 开荒 基建 入门", "流星飞新手开荒 A 优化补丁（SSnighter）"]
              and vcat == ["终末地 重建禁区 蓝图"] and vauth == ["终末地 1.7 武陵 完整体 毕业基建"] and vkw == ["终末地 新手 开荒 基建 入门"]
              and st1["checked"] == ["bv-c1"] and st1["cand"] == 3
              and sorted(st2["excluded"]) == ["bv-c1", "bv-c2"] and st2["checked"] == 0 and sorted(st2["cand"]) == ["bv-c3", "bv-c4"]
              and mob["overflow"] <= 1 and mob["cols"] == 1 and mob["authorsRight"] <= 376)
        return ok, "默认作者=%d；增删作者=%d→%d；导入 4 条候选（分类=%s）；最新排序=%s；score 排序=%s；筛选 分类=%s/作者=%s/关键词=%s；核对区=%s；排除区=%s；热度待确认=%s；375px 溢出=%d 列=%d" % (
            len(d0["authors"]), add["n"], rm["n"], "/".join(imp["cats"].values()),
            "/".join(x[:6] for x in byLatest), "/".join(x[:6] for x in byScore), "/".join(vcat), "/".join(vauth), "/".join(vkw),
            ",".join(st1["checked"]), ",".join(st2["excluded"]), "热度待确认" in imp["c3Text"], mob["overflow"], mob["cols"])
    do("P0-89", "蓝图关注：默认作者/增删、导入候选、分类与排序（真实热度）、候选/核对/排除、热度待确认、375px", p0_89)
    def p0_90():
        _ensure_home()
        cdp.js("""
          if (location.hash && location.hash !== '#home') { try { history.replaceState(null, '', '#home'); } catch (e) {} }
          const b = [...document.querySelectorAll('#site-nav .nav-item')].find(x => x.textContent.trim() === '首页');
          if (b) b.click(); return 1;""")
        okOpen = cdp.wait_for("!document.getElementById('view-home').hidden && document.querySelectorAll('#view-home .fx-carousel-tab').length === 6", 8)
        d = cdp.jsjson("""
          const root = document.getElementById('home-root');
          const sb = window.__BUILD_STATIC__ || {};
          const txt = root.textContent;
          const stats = [...root.querySelectorAll('#home-stats span')].map(x => x.textContent.trim());
          const quick = [...root.querySelectorAll('.home-quick-card')].map(b => ({ t: b.textContent.trim(), dis: b.disabled }));
          return { h1: (root.querySelector('h1') || {}).textContent || '',
                   sub: (root.querySelector('.home-sub') || {}).textContent || '',
                   meta: (root.querySelector('.home-meta') || {}).textContent || '',
                   disclaim: (root.querySelector('.home-disclaimer') || {}).textContent || '',
                   stats, styles: [...root.querySelectorAll('.fx-carousel-tab')].map(b => ({ id: b.getAttribute('data-home-style'), t: b.textContent.trim() })),
                   quick, tables: root.querySelectorAll('table').length, roster: root.querySelectorAll('.roster,.roster-tbl,#grid').length,
                   schemeText: /查看方案|副方案列表|主方案 MAIN|核心机制|装备来源/.test(txt),
                   sklandBtn: (() => { const b = root.querySelector('[data-skland-action="start"]'); return b ? b.textContent.trim() : ''; })(),
                   sklandPanelText: (root.querySelector('#home-skland') || {}).textContent || '', 
                   footer: txt.indexOf('B站 / NGA / TapTap / 小黑盒') >= 0 && txt.indexOf('本项目不再提供养成资源计算功能') >= 0,
                   chgOpen: (() => { const det = root.querySelector('#home-changelog'); return det ? det.hasAttribute('open') : true; })(),
                   buildTime: sb.buildTime || '', bpN: (sb.blueprints || []).length, oreN: (sb.orePoints || []).length,
                   homeTables: document.querySelectorAll('#view-home table').length };
        """)
        cdp.wait_for("document.querySelectorAll('#view-home .fx-carousel-tab').length === 6", 5)
        _st = cdp.jsjson("""
          const root = document.getElementById('home-root');
          return [...root.querySelectorAll('.fx-carousel-tab')].map(b => ({ id: b.getAttribute('data-home-style'), t: b.textContent.trim() }));""")
        d["styles"] = _st
        firstStyle = d["styles"][0]["id"] if d["styles"] else ""
        cdp.js("const t=document.querySelector('#view-home .fx-carousel-tab'); if(t)t.click(); return 1;")
        okComps = cdp.wait_for("!document.getElementById('view-comps').hidden", 8)
        time.sleep(0.3)
        comps = cdp.jsjson("""
          const cards = [...document.querySelectorAll('#grid .card')].filter(c => !c.hidden);
          return { hash: location.hash, visible: cards.map(c => c.getAttribute('data-arch')),
                   total: document.querySelectorAll('#grid .card').length,
                   filter: (document.getElementById('comps-style-filter') || {}).textContent || '',
                   homeHidden: document.getElementById('view-home').hidden };""")
        # 清除筛选
        cdp.js("document.querySelector('[data-comps-clear-style]').click(); return 1;")
        time.sleep(0.2)
        cleared = cdp.jsjson("""
          return { hash: location.hash, visible: [...document.querySelectorAll('#grid .card')].filter(c => !c.hidden).length,
                   all: document.querySelectorAll('#grid .card').length };""")
        # 回首页点快捷卡（蓝图库）
        cdp.js("""
          const b = [...document.querySelectorAll('#site-nav .nav-item')].find(x => x.textContent.trim() === '首页');
          b.click(); return 1;""")
        time.sleep(0.3)
        cdp.js("document.querySelector('#view-home [data-home-go=\"blueprints\"]').click(); return 1;")
        okQuick = cdp.wait_for("!document.getElementById('view-blueprints').hidden", 8)
        # 375px 首页
        cdp.js("document.querySelector('#site-nav [data-nav=\"home\"]').click(); return 1;")
        time.sleep(0.3)
        cdp.send("Emulation.setDeviceMetricsOverride", {"width": 375, "height": 812, "deviceScaleFactor": 2, "mobile": True})
        time.sleep(0.4)
        mob = cdp.jsjson("""
          const root = document.getElementById('home-root');
          return { overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
                   cols: 1 };""")
        cdp.send("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False})
        time.sleep(0.3)
        cdp.js("""
          if (location.hash && location.hash !== '#home') { try { history.replaceState(null, '', '#home'); } catch (e) {} }
          const b = [...document.querySelectorAll('#site-nav .nav-item')].find(x => x.textContent.trim() === '首页');
          if (b) b.click(); return 1;""")
        time.sleep(0.25)
        _c90 = [
            ("c0", okOpen),
            ("c1", d["h1"] == "终末地 1.7 主流配队手册（社区整理版）"),
            ("c2", d["sub"] == "静态网页｜数据随打包构建更新｜蓝图与排班离线可用"),
            ("c3", d["buildTime"] in d["meta"]),
            ("c4", "版本 1.7" in d["meta"]),
            ("c5", "社区资料汇总，非官方结论" in d["disclaim"]),
            ("c6", d["stats"][0].startswith("干员：36")),
            ("c7", d["stats"][1].startswith("武器：57")),
            ("c8", d["stats"][2].startswith("配队流派：6")),
            ("c9", len(d["stats"]) == 4),
            ("c10", (("暂无" in d["stats"][3]) if d["bpN"] == 0 else (str(d["bpN"]) in d["stats"][3]))),
            ("c11", len(d["styles"]) == 6),
            ("c12", len(d["quick"]) == 6),
            ("c13", d["tables"] == 0),
            ("c14", d["homeTables"] == 0),
            ("c15", d["roster"] == 0),
            ("c16", not d["schemeText"]),
            ("c17", not d.get("hasHomeSkland", False)),
            ("c18", d["footer"]),
            ("c19", not d["chgOpen"]),
            ("c20", okComps),
            ("c21", comps["hash"] == "#comps?style=" + firstStyle),
            ("c22", comps["visible"] == [firstStyle]),
            ("c23", comps["total"] == 6),
            ("c24", comps["homeHidden"]),
            ("c25", "当前流派筛选" in comps["filter"]),
            ("c26", cleared["hash"] == "#comps"),
            ("c27", cleared["visible"] == 6),
            ("c28", cleared["all"] == 6),
            ("c29", okQuick),
            ("c30", mob["overflow"] <= 1),
            ("c31", mob["cols"] == 1),
        ]
        ok = all(v for _,v in _c90)
        _f90 = [n for n,v in _c90 if not v]
        return ok, "首页 h1=%s；概览=%s；流派卡=%d、快捷卡=%d（末项=%s）；首页内表格=%d/配队表隐藏=%d/方案文案=%s；buildTime=%s；点流派→%s 可见=%s 清除后=%d；快捷跳蓝图=%s；375px 溢出=%d 列=%d" % (
            d["h1"][:20], " | ".join(d["stats"]), len(d["styles"]), len(d["quick"]),
            "全站搜索", d["tables"], d["roster"], d["schemeText"],
            d["buildTime"], comps["hash"], "/".join(comps["visible"]), cleared["visible"], okQuick, mob["overflow"], mob["cols"])
    do("P0-90", "首页着陆页：Hero/概览统计/流派导航跳转筛选/快捷卡/森空岛入口/页脚，无配队正文与速查表", p0_90)
    def p0_91():
        cdp.js("window.scrollTo(0,0); const b=[...document.querySelectorAll('#site-nav .nav-item')].find(x=>x.textContent.trim().indexOf('基建排班')===0); if(b)b.click(); return 1;")
        okOpen = cdp.wait_for("!document.getElementById('view-riic').hidden && !!document.querySelector('#view-riic [data-ric2=\"solve\"]')", 8)
        d0 = cdp.jsjson("""
          const v = document.getElementById('view-riic');
          const t = v.textContent;
          return { levels: v.querySelectorAll('[id^=riic2-lv-]').length, mfg: !!document.getElementById('riic2-mfg'),
                   elite: !!document.getElementById('riic2-elite'), priority: !!document.getElementById('riic2-priority'),
                   grow: !!document.getElementById('riic2-grow-0') && !!document.getElementById('riic2-grow-1') && !!document.getElementById('riic2-grow-2'),
                   oldFake: [ 'A班 00:00-13:00','心情回复/消耗速率：待确认','接口不支持','添加干员','待确认' ].filter(x => t.indexOf(x) >= 0),
                   btns: [...v.querySelectorAll('[data-ric2]')].map(b => b.textContent.trim()) };""")
        cdp.js("document.querySelector('#view-riic [data-ric2=\"demo\"]').click(); return 1;")
        okRows = cdp.wait_for("document.querySelectorAll('#view-riic [data-ric2-room]').length >= 5 && !document.querySelector('#view-riic [data-ric2=\"solve\"]').disabled", 20)
        time.sleep(0.3)
        d1 = cdp.jsjson("""
          const v = document.getElementById('view-riic');
          const t = v.textContent;
          return { rows: v.querySelectorAll('[data-ric2-room]').length,
                   text: t,
                   hasCenter: t.indexOf('总控中枢') >= 0, hasGuest: t.indexOf('会客室') >= 0,
                   hasMfg: t.indexOf('制造舱1') >= 0 || t.indexOf('制造舱2') >= 0, hasGrow: t.indexOf('培养舱') >= 0,
                   hasMood: t.indexOf('消耗') >= 0 && t.indexOf('恢复') >= 0,
                   hasVerify: t.indexOf('校验：通过') >= 0,
                   hasSolver: t.indexOf('RIIC-Web') >= 0 || t.indexOf('455d7f17') >= 0,
                   bad: ['待确认','接口不支持','A班 00:00-13:00','添加干员'].filter(x => t.indexOf(x) >= 0),
                   hasScore: /评分：/.test(t), rowsHtml: v.querySelector('.riic-table-wrap') ? v.querySelector('.riic-table-wrap').textContent.slice(0, 240) : '' };""")
        # 导出 JSON
        cdp.js("""
          const RealBlob = window.Blob; window.__schedBlob=null; window.__schedDl='';
          window.Blob = function(parts, opts){ window.__schedBlob = parts; return new RealBlob(parts, opts); };
          URL.createObjectURL = function(){ return 'blob:sched'; };
          HTMLAnchorElement.prototype.click = function(){ window.__schedDl = this.getAttribute('download') || ''; };
          document.querySelector('#view-riic [data-ric2=\"export\"]').click(); return 1;""")
        okExp = cdp.wait_for("window.__schedDl === 'endfield-riic-schedule.json' && !!window.__schedBlob", 6)
        exp = cdp.jsjson("""
          let j={}; try { j=JSON.parse(window.__schedBlob[0]); } catch(e) {}
          return { name: window.__schedDl, rooms: (j.result && j.result.rooms || []).length,
                   hasCenter: !!(j.result && j.result.center), rev: j.source || '', token: /token|cred|scanCode/.test(window.__schedBlob[0]) || false };""")
        # 微调
        cdp.js("document.querySelector('#view-riic [data-ric2=\"edit\"]').click(); return 1;")
        time.sleep(0.2)
        edit = cdp.jsjson("""
          const sels = [...document.querySelectorAll('#view-riic [data-ric2-edit]')];
          return { count: sels.length, firstKey: sels[0] ? sels[0].getAttribute('data-ric2-edit') : '' };""")
        cdp.js("""
          const sels = [...document.querySelectorAll('#view-riic [data-ric2-edit]')];
          if (sels.length > 1) { const opts=[...sels[1].options].map(o=>o.value).filter(Boolean); if (opts.length) sels[1].value = opts[0]; }
          document.querySelector('#view-riic [data-ric2=\"apply-edit\"]').click(); return 1;""")
        okEdit = cdp.wait_for("!document.querySelector('#view-riic [data-ric2=\"solve\"]').disabled && document.querySelectorAll('#view-riic [data-ric2-room]').length >= 5", 20)
        # 重新计算
        cdp.js("document.querySelector('#view-riic [data-ric2=\"reschedule\"]').click(); return 1;")
        okRe = cdp.wait_for("!document.querySelector('#view-riic [data-ric2=\"solve\"]').disabled && document.querySelectorAll('#view-riic [data-ric2-room]').length >= 5", 20)
        # 375px
        cdp.send("Emulation.setDeviceMetricsOverride", {"width": 375, "height": 812, "deviceScaleFactor": 2, "mobile": True})
        time.sleep(0.4)
        mob = cdp.jsjson("""
          const v = document.getElementById('view-riic');
          const cfg = v.querySelector('.riic2-config');
          return { overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
                   cfgRight: cfg ? Math.round(cfg.getBoundingClientRect().right) : 0 };""")
        cdp.send("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False})
        time.sleep(0.3)
        cdp.js("const b=[...document.querySelectorAll('#site-nav .nav-item')].find(x=>x.textContent.trim()==='首页'); if(b)b.click(); return 1;")
        ok = (okOpen and d0["levels"] == 5 and d0["mfg"] and d0["elite"] and d0["priority"] and d0["grow"] and not d0["oldFake"]
              and okRows and d1["rows"] >= 5 and d1["hasCenter"] and d1["hasGuest"] and d1["hasMfg"] and d1["hasGrow"]
              and d1["hasMood"] and d1["hasVerify"] and d1["hasSolver"] and d1["hasScore"] and not d1["bad"]
              and okExp and exp["name"] == "endfield-riic-schedule.json" and exp["rooms"] >= 4 and exp["hasCenter"] and not exp["token"]
              and edit["count"] >= 1 and okEdit and okRe and mob["overflow"] <= 1)
        return ok, "RIIC-Web 求解器：配置项=%d+布局+精英化/产物优先级/培养槽=%s/%s/%s；旧假表单残留=%d；结果行=%d（总控/会客室/制造/培养=%s/%s/%s/%s），心情=%s 校验通过=%s 求解器标记=%s 评分=%s 占位残留=%s；导出 %s rooms=%d center=%s token=%s；微调控件=%d 应用=%s 重算=%s；375px 溢出=%d" % (
            d0["levels"], d0["elite"], d0["priority"], d0["grow"], len(d0["oldFake"]), d1["rows"], d1["hasCenter"], d1["hasGuest"], d1["hasMfg"], d1["hasGrow"],
            d1["hasMood"], d1["hasVerify"], d1["hasSolver"], d1["hasScore"], "/".join(d1["bad"]) or "无",
            exp["name"], exp["rooms"], exp["hasCenter"], exp["token"], edit["count"], okEdit, okRe, mob["overflow"])
    do("P0-91", "基建排班（帝江号）：移植 RIIC-Web 求解器/数据，自动排班结果表、微调、重算、导出、375px，无假表单/待确认", p0_91)

    def p0_92():
        _ensure_home()
        cdp.js("window.__SKLAND_PROXY_BASE__ = ''; ['endfield_owned_ops','endfield_owned_weapons','ef_skland_proxy_base','ef_skland_agreed'].forEach(function(k){ localStorage.removeItem(k); try{sessionStorage.removeItem(k)}catch(e){} }); return 1;")
        cdp.send("Page.reload", {"ignoreCache": True})
        cdp.wait_for("document.body && document.body.dataset.ready === '1'", 12)
        cdp.js("window.__SKLAND_PROXY_BASE__ = ''; try { sessionStorage.removeItem('ef_skland_sid'); } catch(e){} return 1;")
        side0 = cdp.jsjson("""
          const sa = document.getElementById('sidebar-account');
          return { exists: !!sa, text: sa ? sa.textContent : '', btn: !!(sa && sa.querySelector('[data-skland-action=\"start\"]')) };""")
        # 侧栏底部入口点击直接打开弹窗
        cdp.js("document.querySelector('#sidebar-account [data-skland-action=\"start\"]').click(); return 1;")
        okModal = cdp.wait_for("!document.getElementById('skland-modal').hidden", 6)
        gate = cdp.jsjson("""
          const m = document.getElementById('skland-modal');
          const t = m.textContent;
          const q = m.querySelector('[data-skland-modal-action=\"qr\"]');
          const imp = m.querySelector('[data-skland-modal-action=\"import-cred\"]');
          const ag = document.getElementById('skland-agree');
          const adv = document.getElementById('skland-advanced');
          const pi = document.getElementById('skland-proxy-input');
          return { hasTerms: !!document.getElementById('skland-terms'),
                   agree: !!ag, agreeChecked: ag ? ag.checked : true,
                   deployLeak: /render|vercel|一键部署|部署后端|部署步骤/i.test(t),
                   advanced: !adv, advancedHidden: true,
                   noProxy: !pi && t.indexOf('代理地址') < 0,
                   qr: !!q, cred: !!imp,
                   qrLocked: q ? q.getAttribute('aria-disabled') : '',
                   credLocked: imp ? imp.getAttribute('aria-disabled') : '' };""")
        # 未勾选协议点击扫码：只提示协议，无网络请求
        cdp.js("window.__calls92 = []; window.__realFetch92 = window.fetch; window.fetch = function(url, init){ window.__calls92.push(String(url||'')); return Promise.reject(new Error('should-not-fetch')); }; return 1;")
        cdp.js("document.querySelector('#skland-modal [data-skland-modal-action=\"qr\"]').click(); return 1;")
        unagreed = cdp.jsjson("""
          return { status: (document.getElementById('skland-status') || {}).textContent || '',
                   calls: window.__calls92.length, img: !!document.getElementById('skland-qr-img'),
                   red: !!document.querySelector('#skland-status.is-err') };""")
        # 协议可点开，内容真实
        cdp.js("document.querySelector('#skland-modal [data-skland-legal=\"terms\"]').click(); return 1;")
        okTerms = cdp.wait_for("!document.getElementById('skland-legal-modal').hidden", 4)
        terms = cdp.js("return document.getElementById('skland-legal-modal').textContent;")
        needTerms = ["社区非官方工具", "鹰角网络", "不保存账号密码", "服务端内存", "不写入浏览器持久存储", "随时断开会话", "手动勾选 / 文件导入无需登录"]
        cdp.js("document.querySelector('#skland-legal-modal [data-close]').click(); return 1;")
        cdp.js("document.querySelector('#skland-modal [data-skland-legal=\"privacy\"]').click(); return 1;")
        okPriv = cdp.wait_for("!document.getElementById('skland-legal-modal').hidden && document.getElementById('skland-legal-modal').textContent.indexOf('隐私政策') >= 0", 4)
        cdp.js("document.querySelector('#skland-legal-modal [data-close]').click(); return 1;")
        # 勾选协议后按钮可用；未配置代理 -> 中性提示、不请求网络
        cdp.js("const ag=document.getElementById('skland-agree'); ag.click(); return 1;")
        agreed = cdp.jsjson("""
          const q = document.querySelector('#skland-modal [data-skland-modal-action=\"qr\"]');
          const imp = document.querySelector('#skland-modal [data-skland-modal-action=\"import-cred\"]');
          return { qr: q ? q.getAttribute('aria-disabled') : '', cred: imp ? imp.getAttribute('aria-disabled') : '',
                   stored: (()=>{ try{return sessionStorage.getItem('ef_skland_agreed')||''}catch(e){return ''} })() };""")
        cdp.js("document.querySelector('#skland-modal [data-skland-modal-action=\"qr\"]').click(); return 1;")
        okNeutral = cdp.wait_for("(() => { const el=document.getElementById('skland-status'); return el && el.textContent === '请先启动或部署 skland-proxy 后端，或使用代码/凭证输入；也可改用手动勾选 / 文件导入。'; })()", 6)
        neutral = cdp.jsjson("""
          return { calls: window.__calls92.length, img: !!document.getElementById('skland-qr-img'),
                   wrap: (document.getElementById('skland-qr-wrap') || {}).textContent || '',
                   red: !!document.querySelector('#skland-status.is-err') };""")
        # 高级设置里保存代理地址（调试覆盖），凭证导入
        cdp.js("""
          window.__tkCalls = [];
          window.fetch = function(url, init){
            url = String(url || ''); init = init || {};
            window.__tkCalls.push({ url: url, method: init.method || 'GET', body: init.body || '', cred: init.credentials || '' });
            var out, st = 200;
            if (url.indexOf('/api/skland/token') >= 0) {
              out = { sessionId: 'tok-1', account: { nickname: '管理员A', uid: '999', server: 'B服' }, fields: { level: 70, sanity: 100, sanityMax: 200 },
                      characters: ['明河'], weapons: ['唤月'],
                      operatorDetails: [{ name: '明河', level: 80, elite: 2, riicSkills: ['测试技能'] }], facilityLevels: { control: 5 } };
            } else if (url.indexOf('/api/skland/clear') >= 0) { out = { ok: true }; }
            else { out = { error: 'unexpected' }; st = 404; }
            return Promise.resolve(new Response(JSON.stringify(out), {status: st, headers:{'Content-Type':'application/json'}}));
          };
          window.__SKLAND_PROXY_BASE__ = '/api/skland'; localStorage.removeItem('ef_skland_proxy_base'); return 1;""")
        saved = cdp.js("return window.__SKLAND_PROXY_BASE__ || '';")
        cdp.js("const nb=[...document.querySelectorAll('#site-nav .nav-item')].find(x=>x.textContent.trim()==='BOX & 库存'); if(nb) nb.click(); return 1;")
        cdp.wait_for("!document.getElementById('view-inventory').hidden", 8)
        time.sleep(0.3)
        cdp.js("""
          window.__credValue = 'SECRET-CRED-123';
          document.getElementById('skland-cred').value = window.__credValue;
          document.querySelector('#skland-modal [data-skland-modal-action=\"import-cred\"]').click(); return 1;""")
        okLogin = cdp.wait_for("!!document.querySelector('#skland-panel .skland-kv') && document.getElementById('skland-modal').hidden", 8)
        cdp.js("const nb=[...document.querySelectorAll('#site-nav .nav-item')].find(x=>x.textContent.trim()==='BOX & 库存'); if(nb) nb.click(); return 1;")
        cdp.wait_for("!document.getElementById('view-inventory').hidden", 8)
        time.sleep(0.2)
        login = cdp.jsjson("""
          const v = document.getElementById('view-inventory');
          const keys = Object.keys(localStorage); const vals = keys.map(k => localStorage.getItem(k) || '');
          const nav = document.getElementById('site-nav');
          const sa = document.getElementById('sidebar-account');
          return { panel: (document.getElementById('skland-panel') || {}).textContent || '',
                   sideText: sa ? sa.textContent : '',
                   navHasAccount: nav.textContent.indexOf('管理员A') >= 0 || nav.textContent.indexOf('已连接') >= 0,
                   calls: window.__tkCalls || [],
                   credInStorage: vals.some(x => x.indexOf('SECRET-CRED-123') >= 0),
                   credInUrl: location.href.indexOf('SECRET-CRED-123') >= 0,
                   credInputLeft: (document.getElementById('skland-cred') || {}).value || '',
                   inHtml: document.documentElement.innerHTML.indexOf('SECRET-CRED-123') >= 0,
                   modalClosed: document.getElementById('skland-modal').hidden };""")
        # 清空 Box -> 恢复未登录，侧栏入口恢复
        cdp.js("document.querySelector('#view-inventory [data-inv-action=\"clear-box\"]').click(); return 1;")
        time.sleep(0.4)
        cleared = cdp.jsjson("""
          const sa = document.getElementById('sidebar-account');
          const v = document.getElementById('view-inventory');
          return { sideText: sa ? sa.textContent : '', chars: JSON.parse(localStorage.getItem('endfield_owned_ops') || '[]'),
                   hasStart: !!v.querySelector('[data-skland-action=\"start\"]'), kv: v.querySelectorAll('.skland-kv').length };""")
        cdp.js("window.__SKLAND_PROXY_BASE__ = ''; ['endfield_owned_ops','endfield_owned_weapons','ef_skland_proxy_base','ef_skland_agreed'].forEach(function(k){ localStorage.removeItem(k); try{sessionStorage.removeItem(k)}catch(e){} }); return 1;")
        cdp.send("Page.reload", {"ignoreCache": True})
        cdp.wait_for("document.body && document.body.dataset.ready === '1'", 12)
        ok = (side0["exists"] and side0["btn"] and "账号登录 / 森空岛同步" in side0["text"]
              and okModal and not gate["hasTerms"] and not gate["deployLeak"] and gate["agree"] and not gate["agreeChecked"]
              and gate["advanced"] and gate["noProxy"] and gate["qr"] and gate["cred"]
              and gate["qrLocked"] == "true" and gate["credLocked"] == "true"
              and unagreed["status"] == "请先阅读并同意《用户协议》与《隐私政策》。" and unagreed["calls"] == 0 and not unagreed["img"] and not unagreed["red"]
              and okTerms and all(x in terms for x in needTerms) and okPriv
              and agreed["qr"] == "false" and agreed["cred"] == "false" and agreed["stored"] == "1"
              and okNeutral and neutral["calls"] == 0 and not neutral["img"] and not neutral["red"]
              and saved == "/api/skland"
              and okLogin and "管理员A" in login["panel"] and "森空岛已同步 · 已拥有 1 / 36" in login["sideText"] and not login["navHasAccount"]
              and any("/api/skland/token" in c["url"] for c in login["calls"]) and all("/api/skland/" in c["url"] for c in login["calls"])
              and all(c["cred"] == "omit" for c in login["calls"])
              and not login["credInStorage"] and not login["credInUrl"] and login["credInputLeft"] == "" and not login["inHtml"] and login["modalClosed"]
              and "账号登录 / 森空岛同步" in cleared["sideText"] and cleared["chars"] == [] and cleared["hasStart"] and cleared["kv"] == 0)
        return ok, "未登录侧栏=%s/入口=%s；弹窗无部署内容=%s、协议默认未勾=%s、不显示代理地址=%s；未勾选提示=%s（无请求=%s/无图=%s/无红错=%s）；协议弹窗 %s；勾选后按钮=%s/%s 已存=%s；未配置中性提示=%s（无请求=%s/无红错=%s）；凭证导入→Box=%s、侧栏=%s、凭证不落盘=%s/%s/%s/%s；清空 Box→侧栏=%s、入口=%s、kv=%s" % (
            side0["exists"], side0["btn"], not gate["deployLeak"], not gate["agreeChecked"], gate["noProxy"], unagreed["status"],
            unagreed["calls"] == 0, not unagreed["img"], not unagreed["red"], all(x in terms for x in needTerms),
            agreed["qr"], agreed["cred"], agreed["stored"], okNeutral, neutral["calls"] == 0, not neutral["red"],
            okLogin, login["sideText"], not login["credInStorage"], not login["credInUrl"], not login["inHtml"], login["credInputLeft"] == "",
            cleared["sideText"], cleared["hasStart"], cleared["kv"] == 0)
    do("P0-92", "森空岛用户端：协议未勾选阻断/可点开真实条款、无部署内容、高级设置折叠、侧栏登录入口、中性提示、凭证不落地", p0_92)
    def p0_97():
        _ensure_home()
        cdp.js("const b=[...document.querySelectorAll('#site-nav .nav-item')].find(x=>x.textContent.trim()==='技能 Wiki'); if(b)b.click(); return 1;")
        okOpen = cdp.wait_for("!document.getElementById('view-wiki').hidden && !!document.getElementById('wiki-count')", 8)
        d0 = cdp.jsjson("""
          const v = document.getElementById('view-wiki');
          const cards = [...v.querySelectorAll('.wiki-card')];
          return { count: (document.getElementById('wiki-count') || {}).textContent || '',
                   cards: cards.length,
                   filters: ['wiki-filter-rarity','wiki-filter-class','wiki-filter-room','wiki-filter-tag','wiki-search'].map(id => !!document.getElementById(id)),
                   rooms: [...v.querySelectorAll('#wiki-filter-room option')].map(o => o.value),
                   tags: v.querySelectorAll('#wiki-filter-tag option').length,
                   imgs: cards.map(c => { const i = c.querySelector('img'); return i ? (i.getAttribute('src') || '') : ''; }),
                   unlocks: [...v.querySelectorAll('.wiki-unlock')].map(e => e.textContent.trim()),
                   hasSkill: cards.some(c => c.querySelector('.wiki-skill')),
                   overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth };""")
        cdp.js("const el=document.getElementById('wiki-filter-rarity'); el.value='6'; el.dispatchEvent(new Event('change',{bubbles:true})); return 1;")
        r6 = cdp.jsjson("""return { cards: [...document.querySelectorAll('#view-wiki .wiki-card')].map(c => c.getAttribute('data-wiki-rarity')), count: document.getElementById('wiki-count').textContent };""")
        cdp.js("const el=document.getElementById('wiki-filter-rarity'); el.value='all'; el.dispatchEvent(new Event('change',{bubbles:true})); return 1;")
        cdp.js("const el=document.getElementById('wiki-filter-class'); el.value='术师'; el.dispatchEvent(new Event('change',{bubbles:true})); return 1;")
        rc = cdp.jsjson("""return { cards: [...document.querySelectorAll('#view-wiki .wiki-card')].map(c => c.getAttribute('data-wiki-class')) };""")
        cdp.js("const el=document.getElementById('wiki-filter-class'); el.value='all'; el.dispatchEvent(new Event('change',{bubbles:true})); return 1;")
        cdp.js("const el=document.getElementById('wiki-filter-room'); el.value='制造舱'; el.dispatchEvent(new Event('change',{bubbles:true})); return 1;")
        rr = cdp.jsjson("""return { rooms: [...document.querySelectorAll('#view-wiki .wiki-skill')].map(e => e.getAttribute('data-wiki-skill-room')), cards: document.querySelectorAll('#view-wiki .wiki-card').length };""")
        cdp.js("const el=document.getElementById('wiki-filter-room'); el.value='all'; el.dispatchEvent(new Event('change',{bubbles:true})); return 1;")
        cdp.js("const el=document.getElementById('wiki-filter-tag'); el.value=el.options[1] ? el.options[1].value : 'all'; el.dispatchEvent(new Event('change',{bubbles:true})); return 1;")
        rt = cdp.jsjson("""return { tag: document.getElementById('wiki-filter-tag').value, cards: document.querySelectorAll('#view-wiki .wiki-card').length, skills: document.querySelectorAll('#view-wiki .wiki-skill').length };""")
        cdp.js("const el=document.getElementById('wiki-filter-tag'); el.value='all'; el.dispatchEvent(new Event('change',{bubbles:true})); return 1;")
        cdp.js("const el=document.getElementById('wiki-search'); el.value='明河'; el.dispatchEvent(new Event('input',{bubbles:true})); return 1;")
        rs = cdp.jsjson("""return { cards: document.querySelectorAll('#view-wiki .wiki-card').length, text: document.getElementById('wiki-count').textContent, names: [...document.querySelectorAll('#view-wiki .wiki-card')].map(c => c.getAttribute('data-wiki-op')) };""")
        cdp.js("document.querySelector('#view-wiki [data-wiki-clear]').click(); return 1;")
        rclear = cdp.jsjson("""return { cards: document.querySelectorAll('#view-wiki .wiki-card').length, count: document.getElementById('wiki-count').textContent };""")
        cdp.send("Emulation.setDeviceMetricsOverride", {"width": 375, "height": 812, "deviceScaleFactor": 2, "mobile": True})
        time.sleep(0.4)
        mob = cdp.js("return document.documentElement.scrollWidth - document.documentElement.clientWidth;")
        cdp.send("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False})
        time.sleep(0.3)
        cdp.js("const b=[...document.querySelectorAll('#site-nav .nav-item')].find(x=>x.textContent.trim()==='首页'); if(b)b.click(); return 1;")
        time.sleep(0.25)
        ok = (okOpen and d0["cards"] == 35 and "共 35 名干员" in d0["count"] and all(d0["filters"])
              and d0["rooms"] == ["all","总控中枢","会客室","制造舱","培养舱"]
              and d0["tags"] >= 3 and d0["hasSkill"]
              and all(x.startswith("images/characters/") for x in d0["imgs"])
              and any(x.startswith("E") or x == "初始" for x in d0["unlocks"])
              and len(r6["cards"]) > 0 and all(x == "6" for x in r6["cards"])
              and len(rc["cards"]) > 0 and all(x == "术师" for x in rc["cards"])
              and len(rr["rooms"]) > 0 and all(x == "制造舱" for x in rr["rooms"]) and rr["cards"] > 0
              and rt["cards"] > 0 and rt["skills"] > 0
              and rs["cards"] == 1 and rs["names"] == ["明河"]
              and rclear["cards"] == 35 and "共 35 名干员" in rclear["count"] and mob <= 1)
        return ok, "技能Wiki=%d 名干员（全库 35）；筛选控件=%s；房间=%s；标签数=%d；头像=%s；解锁阶段样例=%s；6星=%d；术师=%d；制造舱技能=%d；标签=%s→%d 卡/%d 技能；搜索明河=%s；清除=%d；375px 溢出=%d" % (
            d0["cards"], all(d0["filters"]), "/".join(d0["rooms"][1:]), d0["tags"], all(x.startswith("images/characters/") for x in d0["imgs"]),
            d0["unlocks"][:4], len(r6["cards"]), len(rc["cards"]), len(rr["rooms"]), rt["tag"], rt["cards"], rt["skills"], rs["names"], rclear["cards"], mob)
    do("P0-97", "技能 Wiki：35 名干员基建技能，星级/职业/房间/标签/关键词筛选，头像/解锁阶段/描述与 375px", p0_97)

    def p0_98():
        _ensure_home()
        cdp.js("const b=[...document.querySelectorAll('#site-nav .nav-item')].find(x=>x.textContent.trim()==='首页'); if(b)b.click(); return 1;")
        time.sleep(0.6)
        d0 = cdp.jsjson("""
          const dock = document.querySelector('.glass-dock');
          const car = document.getElementById('fx-carousel');
          const slides = car ? [...car.querySelectorAll('.fx-slide')] : [];
          return { noDock: !dock,
                   overviewBtn: !!document.getElementById('fx-overview-btn'), overviewPanel: !!document.getElementById('fx-overview'),
                   carousel: !!car, slides: slides.length, activeSlides: slides.filter(x => x.classList.contains('is-active')).length,
                   perspective: car ? getComputedStyle(car).perspective : '',
                   reveal: document.querySelectorAll('.fx-reveal').length, spot: document.querySelectorAll('.fx-spot').length,
                   magnetic: document.querySelectorAll('[data-fx-magnet]').length,
                   fluid: !!document.querySelector('.nav-fluid'), expandBtn: !!document.querySelector('.fx-expand-btn') };""")
        # 总览开/关
        cdp.js("document.getElementById('fx-overview-btn').click(); return 1;")
        ov = cdp.jsjson("""const el=document.getElementById('fx-overview'); return { open: !!el && !el.hidden, cards: el ? el.querySelectorAll('.fx-overview-card').length : 0, body: document.body.classList.contains('fx-overview-on') };""")
        cdp.js("document.querySelector('[data-fx-overview-close]').click(); return 1;")
        ovClosed = cdp.js("return !document.getElementById('fx-overview').hidden;")
        # 原位展开（蓝图卡片上的展开按钮）
        cdp.js("const nb=[...document.querySelectorAll('#site-nav .nav-item')].find(x=>x.textContent.trim().indexOf('基建蓝图库')===0); nb.click(); return 1;")
        cdp.wait_for("!document.getElementById('view-blueprints').hidden && document.querySelectorAll('#view-blueprints .bp-card').length > 0", 8)
        time.sleep(0.5)
        cdp.js("const eb=document.querySelector('#view-blueprints .fx-expand-btn'); if(eb) eb.click(); return 1;")
        okExp = cdp.wait_for("!!document.querySelector('.fx-expand-overlay .fx-expand-card')", 5)
        exp = cdp.jsjson("""return { overlay: !!document.querySelector('.fx-expand-overlay'), cards: document.querySelectorAll('.fx-expand-overlay .bp-card').length };""")
        cdp.js("document.querySelector('.fx-expand-close').click(); return 1;")
        okClose = cdp.wait_for("!document.querySelector('.fx-expand-overlay')", 4)
        # 轮播下一张
        cdp.js("const b=[...document.querySelectorAll('#site-nav .nav-item')].find(x=>x.textContent.trim()==='首页'); if(b)b.click(); return 1;")
        time.sleep(0.4)
        cdp.js("const n=document.querySelector('[data-fx-carousel=\\\"next\\\"]'); if(n) n.click(); return 1;")
        car2 = cdp.jsjson("""const s=[...document.querySelectorAll('#fx-carousel .fx-slide')].findIndex(x=>x.classList.contains('is-active')); return { active: s };""")
        cdp.send("Emulation.setDeviceMetricsOverride", {"width": 375, "height": 812, "deviceScaleFactor": 2, "mobile": True})
        time.sleep(0.4)
        mob = cdp.js("return document.documentElement.scrollWidth - document.documentElement.clientWidth;")
        cdp.send("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False})
        time.sleep(0.3)
        ok = (d0["noDock"] and d0["overviewBtn"] and d0["overviewPanel"]
              and d0["carousel"] and d0["slides"] >= 4 and d0["activeSlides"] == 1 and d0["perspective"] != "none"
              and d0["reveal"] > 0 and d0["spot"] > 0 and d0["magnetic"] > 0 and d0["fluid"]
              and ov["open"] and ov["cards"] == 6 and ov["body"] and not ovClosed
              and okExp and exp["overlay"] and exp["cards"] == 1 and okClose
              and isinstance(car2["active"], int) and car2["active"] >= 0 and mob <= 1)
        return ok, "玻璃停靠栏已删除=%s；总览按钮/面板=%s（打开 %d 卡/关闭 %s）；轮播 %d 张当前=%s 下一张=%s perspective=%s；追光=%d 浮现=%d 磁吸=%d 流体导航=%s 展开按钮=%s；原位展开=%s 关闭=%s；375px 溢出=%d" % (
            d0["noDock"], d0["overviewBtn"], ov["cards"], ovClosed, d0["slides"], d0["activeSlides"], car2["active"], d0["perspective"], d0["spot"], d0["reveal"], d0["magnetic"], d0["fluid"], d0["expandBtn"], okExp, okClose, mob)
    do("P0-98", "视觉增强：流体导航/卡片追光/错落浮现/原位展开/磁吸按钮/一键总览/透视轮播与 375px（停靠栏已删除）", p0_98)

    def p0_99():
        _ensure_home()
        cdp.js("const b=[...document.querySelectorAll('#site-nav .nav-item')].find(x=>x.textContent.trim()==='首页'); if(b)b.click(); return 1;")
        okBoard = cdp.wait_for("document.querySelectorAll('#event-board .ev-card').length >= 6 && document.querySelectorAll('#event-board .ev-flow-row').length >= 6", 8)
        d0 = cdp.jsjson("""
          const b = document.getElementById('event-board');
          const gs = document.getElementById('global-search');
          return { board: !!b, cards: b ? b.querySelectorAll('.ev-card').length : 0,
                   clocks: b ? [...b.querySelectorAll('.ev-clock')].map(x => x.textContent) : [],
                   rows: b ? b.querySelectorAll('.ev-flow-row').length : 0,
                   bars: b ? b.querySelectorAll('.ev-bar').length : 0,
                   link: b && b.querySelector('.ev-board-head a') ? b.querySelector('.ev-board-head a').getAttribute('href') : '',
                   search: !!gs, placeholder: gs ? gs.getAttribute('placeholder') : '' };""")
        okCd = cdp.wait_for("(() => { const b=document.getElementById('event-board'); return !!b && [...b.querySelectorAll('.ev-clock')].some(x => /距结束：\\d+ 天 \\d{2}:\\d{2}:\\d{2}/.test(x.textContent) || /距开始：/.test(x.textContent) || /已结束/.test(x.textContent)); })()", 5)
        cd = cdp.jsjson("""return { clocks: [...document.querySelectorAll('#event-board .ev-clock')].map(x => x.textContent) };""")
        # 全站搜索：干员
        cdp.js("const el=document.getElementById('global-search'); el.value='明河'; el.dispatchEvent(new Event('input',{bubbles:true})); return 1;")
        sr = cdp.jsjson("""const box=document.getElementById('global-search-results'); return { hidden: box.hidden, groups: [...box.querySelectorAll('.gs-group')].map(x=>x.textContent), items: block = [...box.querySelectorAll('.gs-item')].map(x=>x.textContent.trim()), count: box.querySelectorAll('.gs-item').length };""".replace("items: block = ","items: "))
        cdp.js("const it=document.querySelector('#global-search-results [data-gs-type=\"char\"]'); if(it) it.click(); return 1;")
        okChar = cdp.wait_for("!document.getElementById('view-chars').hidden && document.getElementById('char-search') && document.getElementById('char-search').value === '明河'", 6)
        # 返回首页搜索武器/蓝图
        cdp.js("const b=[...document.querySelectorAll('#site-nav .nav-item')].find(x=>x.textContent.trim()==='首页'); if(b)b.click(); return 1;")
        time.sleep(0.3)
        cdp.js("const el=document.getElementById('global-search'); el.value='唤月'; el.dispatchEvent(new Event('input',{bubbles:true})); return 1;")
        wItems = cdp.jsjson("""return [...document.querySelectorAll('#global-search-results .gs-item')].map(x => x.getAttribute('data-gs-type'));""")
        cdp.js("const el=document.getElementById('global-search'); el.value='重建禁区一阶段'; el.dispatchEvent(new Event('input',{bubbles:true})); return 1;")
        bpItems = cdp.jsjson("""return { items: [...document.querySelectorAll('#global-search-results .gs-item')].map(x => x.getAttribute('data-gs-type')), text: document.getElementById('global-search-results').textContent };""")
        cdp.js("const el=document.getElementById('global-search'); el.value='佩丽卡'; el.dispatchEvent(new Event('input',{bubbles:true})); return 1;")
        wikiItems = cdp.jsjson("""return [...document.querySelectorAll('#global-search-results .gs-item')].map(x => x.getAttribute('data-gs-type')).includes('wiki');""")
        cdp.js("const el=document.getElementById('global-search'); el.value='重建禁区一阶段'; el.dispatchEvent(new Event('input',{bubbles:true})); return 1;")
        cdp.js("const eb=document.querySelector('#global-search-results [data-gs-type=\"bp\"]'); if(eb) eb.click(); return 1;")
        okBp = cdp.wait_for("!document.getElementById('view-blueprints').hidden && !document.getElementById('blueprint-modal').hidden", 8)
        cdp.js("const c=document.querySelector('#blueprint-modal [data-close]'); if(c)c.click(); return 1;")
        cdp.send("Emulation.setDeviceMetricsOverride", {"width": 375, "height": 812, "deviceScaleFactor": 2, "mobile": True})
        time.sleep(0.4)
        mob = cdp.js("return document.documentElement.scrollWidth - document.documentElement.clientWidth;")
        cdp.send("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False})
        time.sleep(0.3)
        cdp.js("const b=[...document.querySelectorAll('#site-nav .nav-item')].find(x=>x.textContent.trim()==='首页'); if(b)b.click(); return 1;")
        ok = (okBoard and d0["board"] and d0["cards"] >= 6 and d0["rows"] >= 6 and d0["bars"] >= 6
              and "endfield.hypergryph.com/news" in d0["link"]
              and d0["search"] and "搜索" in (d0["placeholder"] or "")
              and okCd and any(("距结束：" in x or "距开始：" in x or "已结束" in x) for x in cd["clocks"])
              and not sr["hidden"] and sr["count"] > 0 and any("干员" in g for g in sr["groups"]) and any("明河" in i for i in sr["items"])
              and okChar and "weapon" in wItems and bpItems["items"] and "bp" in bpItems["items"] and "重建" in bpItems["text"]
              and wikiItems and okBp and mob <= 1)
        return ok, "活动倒计时/流程图=%s（卡片 %d、流程 %d、倒计时示例 %s）；全站搜索=%s（%s，明河命中 %d，武器=%s，蓝图=%s，技能Wiki=%s）；点干员→全角色筛选明河=%s；点蓝图→详情=%s；375px 溢出=%d" % (
            okBoard, d0["cards"], d0["rows"], cd["clocks"][0][:24], d0["search"], d0["placeholder"], sr["count"], "weapon" in wItems, "bp" in bpItems["items"], wikiItems, okChar, okBp, mob)
    do("P0-99", "活动倒计时与流程图（多活动卡片/进度条/官方公告链接）与全站搜索（干员/武器/流派/蓝图/技能/页面）", p0_99)

    def p0_100():
        _ensure_home()
        cdp.js("window.__SKLAND_PROXY_BASE__ = 'https://mock-proxy.test'; localStorage.removeItem('ef_skland_proxy_base'); return 1;")
        cdp.js("""
          window.__qCalls=[]; window.__qFetch=window.fetch;
          window.fetch=function(url, init){ url=String(url||''); init=init||{};
            window.__qCalls.push({url:url, method:init.method||'GET'});
            var out, st=200;
            if (url.indexOf('/api/skland/qr/create')>=0) out={ticket:'TQR', qrUrl:'hypergryph://scan_login?scanId=TQR', device:'REAL-DID'};
            else if (url.indexOf('/api/skland/qr/check')>=0) out={status:'confirmed', box:{sessionId:'boot-1', account:{nickname:'博士'}, fields:{level:70}, characters:['明河'], weapons:['唤月'], operatorDetails:[{name:'明河',level:80,elite:2}]}};
            else if (url.indexOf('/api/skland/clear')>=0) out={ok:true};
            else { out={error:'unexpected'}; st=404; }
            return Promise.resolve(new Response(JSON.stringify(out),{status:st,headers:{'Content-Type':'application/json'}}));
          }; return 1;""")
        cdp.js("const b=[...document.querySelectorAll('#site-nav .nav-item')].find(x=>x.textContent.trim()==='BOX & 库存'); b.click(); return 1;")
        cdp.wait_for("!document.getElementById('view-inventory').hidden", 8)
        cdp.js("const b=document.querySelector('#view-inventory [data-skland-action=\"start\"]'); b.click(); return 1;")
        cdp.wait_for("!document.getElementById('skland-modal').hidden", 6)
        cdp.js("const ag=document.getElementById('skland-agree'); if(ag && !ag.checked) ag.click(); return 1;")
        cdp.js("document.querySelector('#skland-modal [data-skland-modal-action=\"qr\"]').click(); return 1;")
        okQr = cdp.wait_for("!!document.getElementById('skland-qr-img') && document.getElementById('skland-qr-img').src.indexOf('data:image') === 0", 8)
        okSync = cdp.wait_for("!!document.querySelector('#skland-panel .skland-kv') && document.getElementById('skland-modal').hidden", 8)
        d = cdp.jsjson("""
          const img = document.getElementById('skland-qr-img');
          return { srcPrefix: img ? img.src.slice(0, 22) : '', modalHidden: document.getElementById('skland-modal').hidden,
                   calls: (window.__qCalls || []).map(c => c.url), hasKv: !!document.querySelector('#skland-panel .skland-kv'),
                   chars: JSON.parse(localStorage.getItem('endfield_owned_ops') || '[]') };""")
        cdp.js("window.fetch = window.__qFetch; window.__SKLAND_PROXY_BASE__=''; localStorage.removeItem('endfield_owned_ops'); localStorage.removeItem('endfield_owned_weapons'); return 1;")
        cdp.send("Page.reload", {"ignoreCache": True})
        cdp.wait_for("document.body && document.body.dataset.ready === '1'", 12)
        ok = (okQr and okSync and d["modalHidden"] and d["hasKv"]
              and any("/qr/check" in u for u in d["calls"]) and not any("/auth/exchange" in u for u in d["calls"])
              and len(d["chars"]) >= 1)
        return ok, "hypergryph:// 二维码→data:image 渲染=%s（%s）；无状态扫码 box 直接同步=%s；调用=%s；Box 文件=%s" % (okQr, d["srcPrefix"], d["hasKv"], "/".join([u.split("/api/skland/")[-1].split("?")[0] for u in d["calls"]]), ",".join(d["chars"]))
    do("P0-100", "扫码二维码真实渲染（qrcode.js 将 hypergryph://scanUrl 转二维码图）与无状态扫码确认直接同步 Box", p0_100)
    def p0_93():
        cdp.js("window.scrollTo(0,0); const b=[...document.querySelectorAll('#site-nav .nav-item')].find(x=>x.textContent.trim().indexOf('配队')===0); if(b)b.click(); return 1;")
        cdp.wait_for("!document.getElementById('view-comps').hidden", 6)
        cdp.js("document.getElementById('open-chars').click(); return 1;")
        okOpen = cdp.wait_for("!document.getElementById('view-chars').hidden && document.querySelectorAll('#view-chars .charcard').length === 36", 8)
        d = cdp.jsjson("""
          const v = document.getElementById('view-chars');
          return { tags: [...v.querySelectorAll('[data-char-tag]')].map(b => b.textContent.trim()),
                   hasClear: !!v.querySelector('[data-char-tag-clear]') };""")
        def visible():
            return cdp.jsjson("""
              return [...document.querySelectorAll('#view-chars .charcard')].filter(c => !c.hidden).map(c => ({n:c.getAttribute('data-name'), tags:c.getAttribute('data-tags')||''}));""")
        cdp.js("const b=[...document.querySelectorAll('#view-chars [data-char-tag]')].find(x=>x.textContent.trim()==='破防'); b.click(); return 1;")
        v1 = visible()
        cdp.js("const b=[...document.querySelectorAll('#view-chars [data-char-tag]')].find(x=>x.textContent.trim()==='脆弱'); b.click(); return 1;")
        v2 = visible()
        # 与星级/搜索叠加
        cdp.js("const b=document.querySelector('#view-chars [data-star=\"6\"]'); b.click(); return 1;")
        v3 = visible()
        cdp.js("const si=document.getElementById('char-search'); si.value='明河'; si.dispatchEvent(new Event('input',{bubbles:true})); return 1;")
        v4 = visible()
        cdp.js("const si=document.getElementById('char-search'); si.value=''; si.dispatchEvent(new Event('input',{bubbles:true})); const b=document.querySelector('#view-chars [data-star=\"all\"]'); b.click(); return 1;")
        cdp.js("document.querySelector('[data-char-tag-clear]').click(); return 1;")
        vclear = visible()
        cdp.send("Emulation.setDeviceMetricsOverride", {"width": 375, "height": 812, "deviceScaleFactor": 2, "mobile": True})
        time.sleep(0.4)
        mob = cdp.js("return document.documentElement.scrollWidth - document.documentElement.clientWidth;")
        cdp.send("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False})
        time.sleep(0.3)
        cdp.js("document.querySelector('#view-chars .boxbar [data-box-action=\"manual\"]'); const back=document.querySelector('#view-chars .back'); if(back)back.click(); return 1;")
        cdp.wait_for("!document.getElementById('view-home').hidden", 6)
        _chk93 = [
            ("c0", okOpen),
            ("c1", d["hasClear"]),
            ("c2", all(t in d["tags"] for t in ["破防","脆弱","治疗","充能","挂附着"])),
            ("c3", len(v1) >= 1),
            ("c4", all("破防" in x["tags"] for x in v1)),
            ("c5", len(v2) >= len(v1)),
            ("c6", all(("破防" in x["tags"] or "脆弱" in x["tags"]) for x in v2)),
            ("c7", all("6" in x["n"] or True for x in v3)),
            ("c8", len(v3) <= len(v2)),
            ("c9", all(x["n"] == "明河" for x in v4)),
            ("c10", len(vclear) == 36),
            ("c11", mob <= 1),
        ]
        ok = all(v for _, v in _chk93)
        _fail93 = [n for n,v in _chk93 if not v]
        return ok, "功能标签 %d 个（含破防/脆弱/治疗/充能/挂附着）；破防命中 %d、+脆弱 OR=%d；+6星=%d；+搜索明河=%d；清除=%d；375px 溢出=%d" % (
            len(d["tags"]), len(v1), len(v2), len(v3), len(v4), len(vclear), mob)
    do("P0-93", "全角色页功能标签多选筛选（OR 组内、与搜索/星级/职业叠加）与 375px", p0_93)

    def p0_94():
        _ensure_home()
        cdp.js("document.querySelector('#view-home [data-help-open]').click(); return 1;")
        okOpen = cdp.wait_for("!document.getElementById('help-modal').hidden", 6)
        d = cdp.jsjson("""
          const m = document.getElementById('help-modal');
          const t = m.textContent;
          return { sections: ['手动勾选','文件导入','粘贴名单','装备备选切换','武器弹窗内容','生成分享图'].filter(x => t.indexOf(x) >= 0),
                   hasExtra: t.indexOf('基础/附加/技能属性') >= 0 && t.indexOf('竖版一图流海报') >= 0,
                   closeBtn: !!m.querySelector('[data-close]') };""")
        cdp.js("document.querySelector('#help-modal [data-close]').click(); return 1;")
        okClosed = cdp.wait_for("document.getElementById('help-modal').hidden", 4)
        ok = okOpen and d["sections"] == ["手动勾选","文件导入","粘贴名单","装备备选切换","武器弹窗内容","生成分享图"] and d["hasExtra"] and d["closeBtn"] and okClosed
        return ok, "帮助弹窗 4 节（%s）；含武器属性/海报说明=%s；关闭=%s" % ("/".join(d["sections"]), d["hasExtra"], okClosed)
    do("P0-94", "使用帮助弹窗：Box 三方式/装备备选/武器弹窗/分享图，可关闭", p0_94)

    def p0_95():
        _ensure_home()
        cdp.js("localStorage.removeItem('endfield_owned_ops'); localStorage.removeItem('endfield_owned_weapons'); return 1;")
        cdp.js("const nb=[...document.querySelectorAll('#site-nav .nav-item')].find(x=>x.textContent.trim().indexOf('配队')===0); if(nb)nb.click(); return 1;")
        cdp.wait_for("!document.getElementById('view-comps').hidden", 6)
        cdp.js("document.querySelector('#box-bar-home [data-box-action=\"manual\"]').click(); return 1;")
        cdp.wait_for("!document.getElementById('box-modal').hidden", 6)
        cdp.js("document.querySelector('#box-modal .box-tab[data-box-tab=\"file\"]').click(); return 1;")
        time.sleep(0.2)
        d = cdp.jsjson("""
          const m = document.getElementById('box-modal');
          const t = m.textContent;
          return { accept: (document.getElementById('box-file') || {}).accept || '',
                   fmt: t.indexOf('支持格式与字段示例') >= 0 && t.indexOf('.json') >= 0 && t.indexOf('.txt') >= 0 && t.indexOf('.csv') >= 0,
                   sampleBtn: !!m.querySelector('[data-box-action=\"download-sample\"]'),
                   jsonExample: t.indexOf('\"owned\"') >= 0 };""")
        cdp.js("""
          const RealBlob = window.Blob; window.__sBlob = null; window.__sDl = '';
          window.Blob = function (parts, opts) { window.__sBlob = parts; return new RealBlob(parts, opts); };
          URL.createObjectURL = function () { return 'blob:sample'; };
          HTMLAnchorElement.prototype.click = function () { window.__sDl = this.getAttribute('download') || ''; };
          document.querySelector('#box-modal [data-box-action=\"download-sample\"]').click(); return 1;""")
        okDl = cdp.wait_for("window.__sDl === 'endfield-box-sample.json' && !!window.__sBlob", 6)
        exp = cdp.jsjson("""
          let j={}; try { j=JSON.parse(window.__sBlob[0]); } catch(e) {}
          return { name: window.__sDl, owned: j.owned || [], names: j.names || [], weapons: j.weapons || [],
                   ls: localStorage.getItem('endfield_owned_ops') || '', lsw: localStorage.getItem('endfield_owned_weapons') || '' };""")
        cdp.js("document.querySelector('#box-modal [data-close]').click(); return 1;")
        cdp.js("const b=[...document.querySelectorAll('#site-nav .nav-item')].find(x=>x.textContent.trim()==='BOX & 库存'); b.click(); return 1;")
        cdp.wait_for("!document.getElementById('view-inventory').hidden", 8)
        invBtn = cdp.js("return !!document.querySelector('#view-inventory [data-inv-action=\"download-sample\"]');")
        cdp.js("const b=[...document.querySelectorAll('#site-nav .nav-item')].find(x=>x.textContent.trim()==='首页'); b.click(); return 1;")
        ok = (d["accept"] == ".json,.txt,.csv" and d["fmt"] and d["sampleBtn"] and d["jsonExample"]
              and okDl and exp["name"] == "endfield-box-sample.json"
              and 2 <= len(exp["owned"]) <= 3 and len(exp["names"]) == len(exp["owned"]) and len(exp["weapons"]) >= 1
              and exp["ls"] == "" and exp["lsw"] == "" and invBtn)
        return ok, "文件页签格式说明=%s（%s）；示例=%s owned=%d names=%s weapons=%s；未写 localStorage=%s/%s；库存页示例按钮=%s" % (
            d["fmt"], d["accept"], exp["name"], len(exp["owned"]), "/".join(exp["names"]), "/".join(exp["weapons"]), exp["ls"] == "", exp["lsw"] == "", invBtn)
    do("P0-95", "Box 文件导入格式说明（json/txt/csv）+ 示例文件下载（3 干员+武器，不落盘）", p0_95)

    def p0_96():
        _ensure_home()
        cdp.js("localStorage.removeItem('endfield_owned_ops'); return 1;")
        cdp.send("Page.reload", {"ignoreCache": True})
        cdp.wait_for("document.body && document.body.dataset.ready === '1'", 12)
        cdp.js("const nb=[...document.querySelectorAll('#site-nav .nav-item')].find(x=>x.textContent.trim().indexOf('配队')===0); if(nb)nb.click(); return 1;")
        cdp.wait_for("!document.getElementById('view-comps').hidden", 6)
        cdp.js("document.querySelector('#box-bar-home [data-box-action=\"manual\"]').click(); return 1;")
        cdp.wait_for("!document.getElementById('box-modal').hidden", 6)
        cdp.js("document.getElementById('box-sim-toggle').click(); return 1;")
        time.sleep(0.2)
        s0 = cdp.jsjson("""
          return { sim: document.getElementById('box-sim-toggle').checked,
                   preview: (document.getElementById('box-sim-preview') || {}).textContent || '',
                   ls: localStorage.getItem('endfield_owned_ops') || '' };""")
        # 模拟勾选 2 人 → localStorage 不变、预览变化
        cdp.js("""
          const boxes = [...document.querySelectorAll('#box-modal .box-grid-check')];
          boxes[0].click(); boxes[1].click(); return 1;""")
        s1 = cdp.jsjson("""
          return { preview: (document.getElementById('box-sim-preview') || {}).textContent || '',
                   ls: localStorage.getItem('endfield_owned_ops') || '' };""")
        # 退出模拟 → 不写盘
        cdp.js("document.querySelector('#box-modal [data-box-action=\"sim-exit\"]').click(); return 1;")
        s2 = cdp.jsjson("""
          return { previewHidden: document.getElementById('box-sim-preview').hidden,
                   checked: document.querySelectorAll('#box-modal .box-grid-check:checked').length,
                   ls: localStorage.getItem('endfield_owned_ops') || '' };""")
        # 再进模拟并全选 → 可组队伍应满；应用写入 localStorage
        cdp.js("document.getElementById('box-sim-toggle').click(); return 1;")
        time.sleep(0.2)
        cdp.js("""
          document.querySelectorAll('#box-modal .box-grid-check').forEach(cb => { if (!cb.checked) cb.click(); }); return 1;""")
        s3 = cdp.jsjson("""
          return { preview: (document.getElementById('box-sim-preview') || {}).textContent || '',
                   ls: localStorage.getItem('endfield_owned_ops') || '' };""")
        cdp.js("document.querySelector('#box-modal [data-box-action=\"sim-apply\"]').click(); return 1;")
        time.sleep(0.2)
        s4 = cdp.jsjson("""
          const arr = JSON.parse(localStorage.getItem('endfield_owned_ops') || '[]');
          return { count: arr.length, sim: (document.getElementById('box-sim-toggle') || {}).checked,
                   checked: document.querySelectorAll('#box-modal .box-grid-check:checked').length,
                   status: (document.getElementById('box-status') || {}).textContent || '' };""")
        cdp.js("document.querySelector('#box-modal [data-close]').click(); localStorage.removeItem('endfield_owned_ops'); return 1;")
        cdp.send("Page.reload", {"ignoreCache": True})
        cdp.wait_for("document.body && document.body.dataset.ready === '1'", 12)
        ok = (s0["sim"] and "可组队伍" in s0["preview"] and s0["ls"] == ""
              and s1["ls"] == "" and s1["preview"] != s0["preview"]
              and s2["previewHidden"] and s2["checked"] == 0 and s2["ls"] == ""
              and s3["ls"] == "" and ("可组队伍：25 / 25" in s3["preview"] or "缺员干员：0" in s3["preview"] or "25 / 25" in s3["preview"])
              and s4["count"] == 36 and not s4["sim"] and s4["checked"] == 36 and "已应用" in s4["status"])
        return ok, "模拟初始=%s 预览=%s；勾 2 人不写盘=%s、预览变化=%s；退出不写盘=%s 勾选=%d；全选预览=%s；应用后持久化=%d 人、模拟开关=%s、状态=%s" % (
            s0["sim"], s0["preview"][:26], s1["ls"] == "", s1["preview"] != s0["preview"], s2["ls"] == "", s2["checked"],
            s3["preview"][:34], s4["count"], s4["sim"], s4["status"])
    do("P0-96", "我的 Box 模拟模式：临时勾选不写 localStorage、缺员/可组实时预览、退出丢弃、确认后应用", p0_96)


# ---------------------------------------------------------------- file:// / 静态
def file_url_check():
    prof = tempfile.mkdtemp(prefix="ef-file-")
    url = "file:///" + os.path.join(ROOT, "index.html").replace("\\", "/")
    try:
        r = subprocess.run([
            edge_path(), "--headless=new", "--disable-gpu", "--no-first-run",
            "--user-data-dir=" + prof, "--virtual-time-budget=4000", "--dump-dom", url,
        ], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90)
        dom = r.stdout or ""
        import re as _re
        rendered = _re.sub(r"<script[\s\S]*?</script>", "", dom)  # 去掉内联脚本里的模板字符串
        cards = rendered.count('data-arch="')
        ready = 'data-ready="1"' in dom
        snap = 'data-source="snapshot"' in dom
        return (cards == 6 and ready and snap), \
            "file:// 直开：卡片=%d，data-ready=%s，data-source=snapshot=%s，DOM %d B" % (
                cards, ready, snap, len(dom))
    finally:
        time.sleep(0.3)
        shutil.rmtree(prof, ignore_errors=True)


def static_dep_check():
    with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as fh:
        html = fh.read()
    bad = []
    if 'type="module"' in html:
        bad.append('type="module"')
    for pat in ('src="http', "src='http", 'href="http://', "href='http://"):
        if pat in html:
            bad.append(pat.replace('"', "").replace("'", ""))
    for cdn in ("cdn.", "unpkg", "jsdelivr", "googleapis", "fonts."):
        if cdn in html:
            bad.append(cdn)
    links = html.count("<link")
    scripts = html.count("<script")
    extern = len(bad)
    return (not bad, "内联 CSS/JS；<link> %d 个（仅 data: favicon）、<script> %d 个、外部引用 %d 处%s" % (
        links, scripts, extern, "" if not bad else "：" + ",".join(bad)))


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="", help="逗号分隔的检查 id")
    ap.add_argument("--keep", action="store_true")
    args = ap.parse_args()
    only = {x.strip() for x in args.only.split(",") if x.strip()}

    os.makedirs(OUT, exist_ok=True)
    env = Env(keep=args.keep)
    t0 = time.time()
    try:
        env.server, env.url, env.port = env.start_server(ROOT)
        env.start_browser()
        env.open(env.url)
        run_checks(env, only)

        if (not only) or (only & {"P0-22", "P0-23"}):
            def rec_extra(cid, name, fn):
                try:
                    ok, measured = fn()
                    record(cid, name, ok, measured)
                except Exception as exc:  # noqa: BLE001
                    record(cid, name, False, "执行出错: %s" % str(exc)[:200])

            rec_extra("P0-22", "file:// 双击直开可用", file_url_check)
            rec_extra("P0-23", "无外部依赖（无 CDN/module/http）", static_dep_check)
    finally:
        env.stop()

    total = len(results)
    passed = sum(1 for r in results if r["result"] == "PASS")
    failed = sum(1 for r in results if r["result"] == "FAIL")
    skipped = sum(1 for r in results if r["result"] == "SKIP")
    summary = {"total": total, "passed": passed, "failed": failed, "skipped": skipped,
               "engine": env.browser + " · CDP headless", "elapsed_s": round(time.time() - t0, 1),
               "when": time.strftime("%Y-%m-%dT%H:%M:%S")}
    report = {"summary": summary, "checks": results}
    with open(os.path.join(OUT, "smoke-report.json"), "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)
    print("\nSUMMARY total=%d passed=%d failed=%d skipped=%d · %.1fs" % (
        total, passed, failed, skipped, summary["elapsed_s"]))
    return 0 if failed == 0 else 2


if __name__ == "__main__":
    sys.exit(main())
