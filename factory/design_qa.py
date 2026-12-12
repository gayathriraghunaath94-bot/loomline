"""Design QA: open the running app in a real browser, on a phone and on a desktop.

Writes a small Playwright script into the job's log folder (inside the app repo, so
it can use the app's own Playwright install), then reads back a JSON report:
screenshots, console errors, sideways scrolling on the phone, tiny tap targets,
images without alt text and unlabeled buttons. This is the "Looks right" check.
"""
from __future__ import annotations

import json
import shlex
import os
import signal
import subprocess
import time
import urllib.request
from pathlib import Path

from .util import ROOT, run, write

QA_SCRIPT = r"""
import { createRequire } from 'node:module';
import { readdirSync, existsSync } from 'node:fs';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
const [,, repoRoot, baseUrl, outDir, ...paths] = process.argv;
// pnpm keeps packages per workspace, so look for Playwright in every package folder.
const dirs = [repoRoot];
for (const group of ['apps', 'packages']) {
  const g = join(repoRoot, group);
  if (existsSync(g)) for (const d of readdirSync(g)) dirs.push(join(g, d));
}
// Last resort: the factory's own copy (tools/), so screens are checked even when the app has no Playwright.
if (process.env.LOOMLINE_TOOLS) dirs.push(process.env.LOOMLINE_TOOLS);
let chromium;
for (const d of dirs) {
  for (const name of ['playwright', '@playwright/test']) {
    try { chromium = (await import(pathToFileURL(createRequire(join(d, 'package.json')).resolve(name)).href)).chromium; } catch {}
    if (chromium) break;
  }
  if (chromium) break;
}
if (!chromium) { console.log('QA_REPORT []'); console.error('Playwright not found in the app repo'); process.exit(0); }
const views = [ { name: 'phone', width: 390, height: 844 }, { name: 'desktop', width: 1440, height: 900 } ];
const report = [];
const browser = await chromium.launch();
for (const path of (paths.length ? paths : ['/'])) {
  for (const v of views) {
    const page = await browser.newPage({ viewport: { width: v.width, height: v.height } });
    const errors = [];
    page.on('console', m => { if (m.type() === 'error') errors.push(m.text().slice(0, 200)); });
    page.on('pageerror', e => errors.push(String(e).slice(0, 200)));
    let status = 0;
    try { const r = await page.goto(baseUrl + path, { waitUntil: 'networkidle', timeout: 30000 }); status = r ? r.status() : 0; }
    catch (e) { errors.push('navigation: ' + String(e).slice(0, 200)); }
    const checks = await page.evaluate(() => {
      const overflow = document.documentElement.scrollWidth > window.innerWidth + 1;
      const smallTargets = [...document.querySelectorAll('button, a, [role=button], input')]
        .filter(el => { const r = el.getBoundingClientRect(); return r.width > 0 && (r.width < 24 || r.height < 24); }).length;
      const noAlt = [...document.querySelectorAll('img')].filter(i => !i.hasAttribute('alt')).length;
      const unlabeled = [...document.querySelectorAll('button')]
        .filter(b => !(b.innerText || '').trim() && !b.getAttribute('aria-label') && !b.getAttribute('title')).length;
      return { overflow, smallTargets, noAlt, unlabeled, title: document.title };
    }).catch(() => ({}));
    const shot = `${outDir}/${v.name}${path.replace(/[^a-z0-9]+/gi, '_')}.png`;
    await page.screenshot({ path: shot, fullPage: true }).catch(() => {});
    report.push({ path, view: v.name, status, errors, ...checks, screenshot: shot });
    await page.close();
  }
}
await browser.close();
console.log('QA_REPORT ' + JSON.stringify(report));
"""


def _port_open(url: str) -> bool:
    try:
        urllib.request.urlopen(url, timeout=3).close()
        return True
    except Exception:  # noqa: BLE001
        return False


def run_qa(repo_path: Path, log_dir: Path, start_cmd: str, app_url: str, paths: list[str]) -> dict:
    """Returns {"ok": bool, "report": [...], "notes": str}."""
    if not start_cmd:
        return {"ok": True, "report": [], "notes": "No start command, design QA skipped."}
    server = None
    if not _port_open(app_url):
        server = subprocess.Popen(start_cmd, cwd=str(repo_path), shell=True, start_new_session=True,
                                  stdout=open(log_dir / "app-server.log", "w"), stderr=subprocess.STDOUT)
        for _ in range(90):
            if _port_open(app_url):
                break
            time.sleep(2)
    try:
        shots = log_dir / "screens"
        shots.mkdir(parents=True, exist_ok=True)
        script = write(log_dir / "design-qa.mjs", QA_SCRIPT)
        args = " ".join(shlex.quote(p) for p in paths)
        code, out = run(f"node {shlex.quote(str(script))} {shlex.quote(str(repo_path))} {shlex.quote(app_url)} "
                        f"{shlex.quote(str(shots))} {args}", repo_path, timeout=300,
                        env={"LOOMLINE_TOOLS": str(ROOT / "tools")})
        report = []
        for line in out.splitlines():
            if line.startswith("QA_REPORT "):
                report = json.loads(line[len("QA_REPORT "):])
        problems = []
        for r in report:
            where = f"{r['path']} on {r['view']}"
            if r.get("status", 0) >= 400 or r.get("status") == 0:
                problems.append(f"{where}: page did not load (status {r.get('status')})")
            if r.get("errors"):
                problems.append(f"{where}: console errors: {r['errors'][:3]}")
            if r.get("overflow") and r["view"] == "phone":
                problems.append(f"{where}: page scrolls sideways on a phone")
            if r.get("unlabeled"):
                problems.append(f"{where}: {r['unlabeled']} button(s) without a label")
            if r.get("noAlt"):
                problems.append(f"{where}: {r['noAlt']} image(s) without alt text")
        if not report and "Playwright not found" in out:
            # A missing browser is a machine problem, not the builder's fault: do not send work back for it.
            return {"ok": True, "report": [], "notes": "",
                    "skipped": "Playwright is not installed in the app, browser check skipped"}
        if not report:
            problems.append("design QA script produced no report: " + out[-800:])
        return {"ok": not problems, "report": report, "notes": "\n".join(problems)}
    finally:
        if server:
            try:
                os.killpg(server.pid, signal.SIGTERM)  # stop the dev server and its children
            except OSError:
                server.terminate()
