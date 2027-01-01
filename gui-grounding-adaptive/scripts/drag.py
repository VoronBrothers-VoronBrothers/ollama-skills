#!/usr/bin/env python3
"""drag.py <x1> <y1> <x2> <y2> [--steps N] [--backend cdp|xdotool]
Drag (slider / drag-and-drop) in VIEWPORT coordinates (Chrome/CDP) or
SCREEN coordinates (xdotool fallback). Slow stepped moves so the UI
tracks the thumb; release only at the target.
Usage (Chrome/CDP): python3 drag.py 100 400 300 400 --backend cdp
Usage (any window): python3 drag.py 500 400 700 400 --backend xdotool
"""
import json, subprocess, sys, time, urllib.request, websocket

def cdp_drag(x1, y1, x2, y2, steps):
    targets = json.load(urllib.request.urlopen("http://127.0.0.1:9222/json/list"))
    ws_url = next(t["webSocketDebuggerUrl"] for t in targets if t["type"] == "page")
    ws = websocket.create_connection(ws_url, timeout=10)
    def send(m, p=None):
        ws.send(json.dumps({"id": 1, "method": m, "params": p or {}}))
        return json.loads(ws.recv())
    send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x1, "y": y1})
    send("Input.dispatchMouseEvent", {"type": "mousePressed", "x": x1, "y": y1, "button": "left", "clickCount": 1})
    for i in range(1, steps + 1):
        send("Input.dispatchMouseEvent", {"type": "mouseMoved",
            "x": x1 + (x2 - x1) * i / steps, "y": y1 + (y2 - y1) * i / steps})
        time.sleep(0.05)
    send("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": x2, "y": y2, "button": "left", "clickCount": 1})
    ws.close()
    print(f"cdp_drag ({x1},{y1}) -> ({x2},{y2}) steps={steps}")

def xdotool_drag(x1, y1, x2, y2, steps):
    subprocess.run(["xdotool", "mousemove", str(x1), str(y1), "mousedown", "1"])
    for i in range(1, steps + 1):
        subprocess.run(["xdotool", "mousemove", str(round(x1 + (x2 - x1) * i / steps)),
                       str(round(y1 + (y2 - y1) * i / steps))])
        time.sleep(0.05)
    subprocess.run(["xdotool", "mouseup", "1"])
    print(f"xdotool_drag ({x1},{y1}) -> ({x2},{y2}) steps={steps}")

def main():
    x1, y1, x2, y2 = map(float, sys.argv[1:5])
    steps = 20
    backend = "cdp"
    if "--steps" in sys.argv:
        steps = int(sys.argv[sys.argv.index("--steps") + 1])
    if "--backend" in sys.argv:
        backend = sys.argv[sys.argv.index("--backend") + 1]
    if backend == "cdp":
        cdp_drag(x1, y1, x2, y2, steps)
    else:
        xdotool_drag(int(x1), int(y1), int(x2), int(y2), steps)

if __name__ == "__main__":
    main()
