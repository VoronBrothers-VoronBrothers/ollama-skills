#!/usr/bin/env python3
"""cdp_click.py <x_viewport> <y_viewport> [--hold_ms N]
Click via Chrome DevTools Protocol (Input.dispatchMouseEvent) — synthetic
X11 xdotool clicks are unreliable in this environment (focus ok, events
ignored by Chrome). Requires Chrome launched with --remote-debugging-port=9222.
For non-Chrome windows, use xdotool fallback (see SKILL.md).
Usage: python3 cdp_click.py 571 316
"""
import json, sys, time, urllib.request, websocket

def main():
    x, y = float(sys.argv[1]), float(sys.argv[2])
    hold = 0
    if "--hold_ms" in sys.argv:
        hold = int(sys.argv[sys.argv.index("--hold_ms") + 1])
    targets = json.load(urllib.request.urlopen("http://127.0.0.1:9222/json/list"))
    ws_url = next(t["webSocketDebuggerUrl"] for t in targets if t["type"] == "page")
    ws = websocket.create_connection(ws_url, timeout=10)
    def send(m, p=None):
        ws.send(json.dumps({"id": 1, "method": m, "params": p or {}}))
        return json.loads(ws.recv())
    send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
    send("Input.dispatchMouseEvent", {"type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1})
    if hold:
        time.sleep(hold / 1000)
    send("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1})
    ws.close()
    print(f"cdp_click viewport=({x},{y}) hold={hold}ms")

if __name__ == "__main__":
    main()
