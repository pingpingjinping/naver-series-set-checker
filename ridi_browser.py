#!/usr/bin/env python3
"""Read the public Ridi calendar from Chromium on a private Xvfb display."""

import json
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import time
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener


RIDI_URL = "https://ridibooks.com/event/11339"
READ_CALENDAR = r"""(() => {
  const title = document.title;
  const edition = /20\d{2}\s*년\s*(\d{1,2})\s*월\s*만화\s*캘린더/.exec(title);
  const calendar = location.origin === 'https://ridibooks.com' &&
    location.pathname === '/event/11339' &&
    document.readyState !== 'loading' && edition &&
    [...document.querySelectorAll('section > h3')].some(heading => {
      const date = /^(\d{1,2})\.\d{1,2}\.\s*\([^)]+\)$/.exec(heading.textContent.trim());
      return date && Number(date[1]) === Number(edition[1]) &&
        heading.parentElement.querySelector(':scope > ul > li');
    }) &&
    [...document.querySelectorAll('button')].some(button => button.textContent.trim() === '캘린더 안내');
  return {title, html: calendar ? document.documentElement.outerHTML : null};
})()"""


def stop_process(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def capture_from_chromium(profile, display):
    from websocket import create_connection

    with subprocess.Popen(
        ["chromium", f"--user-data-dir={profile}", "--no-first-run",
         "--no-default-browser-check", "--remote-debugging-address=127.0.0.1",
         "--remote-debugging-port=0", "about:blank"],
        env={**os.environ, "DISPLAY": display},
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    ) as browser:
        try:
            port_file = profile / "DevToolsActivePort"
            deadline = time.monotonic() + 25
            opener = build_opener(ProxyHandler({}))
            target_url = None
            while time.monotonic() < deadline:
                if browser.poll() is not None:
                    raise RuntimeError(f"Chromium exited during startup ({browser.returncode})")
                if port_file.exists():
                    lines = port_file.read_text(encoding="ascii").splitlines()
                    if lines:
                        port = int(lines[0])
                        try:
                            with opener.open(f"http://127.0.0.1:{port}/json/list", timeout=2) as response:
                                targets = json.load(response)
                        except (URLError, TimeoutError):
                            targets = []
                        target_url = next(
                            (row["webSocketDebuggerUrl"] for row in targets if row["type"] == "page"
                             and row["url"] == "about:blank"), None
                        )
                        if target_url:
                            break
                time.sleep(0.25)
            # This browser has a temporary profile and exposes its DevTools endpoint
            # only on the Pi's loopback interface.
            if not target_url or not target_url.startswith(f"ws://127.0.0.1:{port}/"):
                raise TimeoutError("Chromium did not provide a local page endpoint")
            socket = create_connection(target_url, timeout=10, suppress_origin=True,
                                       http_no_proxy=["127.0.0.1"])
            try:
                return read_calendar(socket)
            finally:
                socket.close()
        finally:
            stop_process(browser)


def read_calendar(socket):
    request_id = 0

    def call(method, params):
        nonlocal request_id
        request_id += 1
        socket.send(json.dumps({"id": request_id, "method": method, "params": params}))
        while True:
            response = json.loads(socket.recv())
            if response.get("id") == request_id:
                if "error" in response:
                    raise RuntimeError(response["error"]["message"])
                return response["result"]

    navigation = call("Page.navigate", {"url": RIDI_URL})
    if navigation.get("errorText"):
        raise RuntimeError(f"Ridi navigation failed: {navigation['errorText']}")
    deadline = time.monotonic() + 60
    page = {}
    while time.monotonic() < deadline:
        try:
            response = call("Runtime.evaluate", {"expression": READ_CALENDAR, "returnByValue": True})
        except RuntimeError as error:
            if not any(message in str(error) for message in
                       ("Cannot find context", "Execution context was destroyed")):
                raise
        else:
            page = response.get("result", {}).get("value", {})
            if page.get("html"):
                return page["html"]
        time.sleep(0.5)
    raise TimeoutError(f"Ridi's public calendar did not load (browser title: {page.get('title', '')})")


def capture_calendar_html():
    read_fd, write_fd = os.pipe()
    with os.fdopen(read_fd, "rb") as ready:
        try:
            xvfb = subprocess.Popen(
                ["Xvfb", "-displayfd", str(write_fd), "-screen", "0", "1280x800x24",
                 "-nolisten", "tcp"],
                pass_fds=(write_fd,), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        finally:
            os.close(write_fd)
        try:
            if not select.select([ready], [], [], 10)[0]:
                raise TimeoutError("Xvfb did not become ready")
            number = ready.readline(16).strip().decode("ascii")
            if not number.isdecimal():
                raise RuntimeError("Xvfb did not provide a display number")
            with tempfile.TemporaryDirectory(prefix="walnutpi-ridi-") as directory:
                return capture_from_chromium(Path(directory), f":{number}")
        finally:
            stop_process(xvfb)


if __name__ == "__main__":
    sys.stdout.write(capture_calendar_html())
