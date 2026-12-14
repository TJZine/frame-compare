// Isolated Chromium capture for the report stills and film. Node 24, no npm install.
import { spawn } from "node:child_process";
import { once } from "node:events";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { setTimeout as delay } from "node:timers/promises";

async function pageSocket(profile, child) {
  for (let i = 0; i < 100; ++i) {
    if (child.exitCode !== null) throw new Error("Browser exited before capture");
    try {
      const port = parseInt(await readFile(join(profile, "DevToolsActivePort"), "utf8"), 10);
      const response = await fetch(`http://127.0.0.1:${port}/json/list`, {
        signal: AbortSignal.timeout(1000),
      });
      const page = (await response.json()).find(t => t.type === "page" && t.url === "about:blank");
      if (page) return new WebSocket(page.webSocketDebuggerUrl);
    } catch (error) {
      if (error.code !== "ENOENT" && !error.cause?.code) throw error;
    }
    await delay(100);
  }
  throw new Error("Browser did not open a capture tab");
}

export async function withBrowser(url, {width, height, scale = 1}, callback) {
  const browser = process.env.REPORT_BROWSER || (process.platform === "win32"
    ? "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe" : "chromium");
  const profile = await mkdtemp(join(tmpdir(), "frame-compare-capture-"));
  const child = spawn(browser, [
    "--headless=new", "--no-first-run", "--no-default-browser-check",
    "--disable-extensions", "--disable-background-networking", "--force-color-profile=srgb",
    "--remote-debugging-port=0", "--user-data-dir=" + profile, "about:blank",
  ], {windowsHide: true, stdio: "ignore"});
  const exited = once(child, "exit").catch(() => {});
  let ws;
  const pending = new Map();
  let serial = 0;
  function send(method, params = {}) {
    return new Promise((resolve, reject) => {
      const id = ++serial;
      const timer = setTimeout(() => {
        pending.delete(id);
        reject(new Error("Timed out at " + method));
      }, 30000);
      pending.set(id, message => {
        clearTimeout(timer);
        pending.delete(id);
        if (message.error) reject(new Error(method + ": " + message.error.message));
        else resolve(message.result);
      });
      ws.send(JSON.stringify({id, method, params}));
    });
  }
  async function evaluate(expression) {
    const result = await send("Runtime.evaluate", {expression, returnByValue: true, awaitPromise: true});
    if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || expression);
    return result.result.value;
  }
  async function screenshot(clip) {
    const {data} = await send("Page.captureScreenshot", {format: "png", clip});
    return Buffer.from(data, "base64");
  }
  try {
    await once(child, "spawn");
    ws = await pageSocket(profile, child);
    await once(ws, "open", {signal: AbortSignal.timeout(10000)});
    ws.onmessage = event => {
      const message = JSON.parse(event.data);
      pending.get(message.id)?.(message);
    };
    await send("Emulation.setDeviceMetricsOverride", {width, height, deviceScaleFactor: scale, mobile: false});
    await send("Page.enable");
    const loaded = new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error("Page load timed out")), 30000);
      function check(event) {
        if (JSON.parse(event.data).method === "Page.loadEventFired") {
          clearTimeout(timer);
          ws.removeEventListener("message", check);
          resolve();
        }
      }
      ws.addEventListener("message", check);
    });
    const [navigation] = await Promise.all([send("Page.navigate", {url: String(url)}), loaded]);
    if (navigation.errorText) throw new Error(navigation.errorText);
    await evaluate("document.fonts.ready.then(() => true)");
    return await callback({send, evaluate, screenshot});
  } finally {
    if (ws?.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({id: ++serial, method: "Browser.close"}));
      ws.close();
    }
    await Promise.race([exited, delay(3000, null, {ref: false})]);
    if (child.pid && child.exitCode === null && child.signalCode === null) child.kill();
    await exited;
    await rm(profile, {recursive: true, force: true, maxRetries: 5, retryDelay: 250});
  }
}
