#!/usr/bin/env python3
"""
Blender MCP — отправить код / вызвать tool в Блендере через supergateway HTTP.

Использование:
    # legacy: код -> execute_blender_code
    python3 blender_cmd.py "import bpy; print(len(bpy.data.objects))"

    # generic: любой MCP tool (аргументы — JSON)
    python3 blender_cmd.py tool get_scene_info '{"limit": 5}'
    python3 blender_cmd.py tool look '{"mode": "camera", "max_size": 768}'

Требования:
    - Supergateway на порту 8816 (tmux-сессия mcp-blender)
    - Блендер запущен с аддоном MCP for Blender (порт 9876 по умолчанию)
"""

import sys
import json
import urllib.request


PORT = 8816
URL = f"http://localhost:{PORT}/mcp"


def call_tool(name: str, arguments: dict) -> str:
    """Вызвать MCP tool, вернуть текстовый результат."""
    payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": name,
            "arguments": arguments,
        },
    }

    req = urllib.request.Request(
        URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            body = resp.read().decode("utf-8")
    except Exception as e:
        print(f"ERR: не удалось подключиться к Блендеру: {e}")
        sys.exit(1)

    # Парсим SSE-ответ (строки data: ...)
    for line in body.splitlines():
        if line.startswith("data: "):
            data = json.loads(line[6:])
            result = data.get("result", {})
            content = result.get("content", [])
            # Текст + пометка, если tool вернул картинку (look и др.):
            # через этот скрипт изображение не сохраняется — нужен MCP-клиент
            # с vision или рендер в файл + vision-скилл.
            texts = [c.get("text", "") for c in content if c.get("type") == "text"]
            has_image = any(c.get("type") == "image" for c in content)
            text = "".join(texts)

            if result.get("isError"):
                print(f"ERR: {text.strip()}")
                sys.exit(1)

            # Убираем префикс "Code executed successfully: "
            prefix = "Code executed successfully: "
            if text.startswith(prefix):
                text = text[len(prefix):]

            if has_image and not text.strip():
                print("(tool вернул изображение — для просмотра используй рендер в файл + vision-скилл)")
            print(text.strip())
            return text

    print("ERR: пустой ответ от MCP-сервера")
    sys.exit(1)


def send_code(code: str) -> str:
    return call_tool("execute_blender_code", {"code": code})


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print('Использование: python3 blender_cmd.py "код"  |  python3 blender_cmd.py tool <name> \'<json-args>\'')
        sys.exit(1)

    if sys.argv[1] == "tool":
        if len(sys.argv) < 4:
            print('Использование: python3 blender_cmd.py tool <name> \'<json-args>\'')
            sys.exit(1)
        try:
            args = json.loads(sys.argv[3])
        except json.JSONDecodeError as e:
            print(f"ERR: аргументы не JSON: {e}")
            sys.exit(1)
        call_tool(sys.argv[2], args)
    else:
        send_code(sys.argv[1])
