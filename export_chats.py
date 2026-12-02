#!/usr/bin/env python3
"""Экспортирует чаты Ollama TUI (~/.ollama/chats/*.json) в markdown.

Вход:  ~/.ollama/chats/*.json — поддерживаются оба формата (автоопределение):
  - /save (новый):    saved_at/session_start/model/message_count/messages[{role,sent_at,content}]
  - /save-clear, старый TUI и pre-save:
                      model/messages/tools/options/think; роли user/assistant/tool/system
Выход: ~/.ollama/knowledge/chat_export/<имя_чата>.md

Формат md — как в knowledge-базе:
  # заголовок (первое сообщение пользователя, обрезано)
  > создано/изменено (mtime json)
  **Пользователь:** / **AI:** блоки
  thinking — в <details>, tool-вызовы — одной строкой 🔧 + результат в <details> (обрезан).

Использование:
  python3 export_chats.py            # все чаты
  python3 export_chats.py chat.json  # конкретный файл(ы)
"""
import json
import os
import re
import sys
from datetime import datetime, timezone

CHATS_DIR = os.path.expanduser("~/.ollama/chats")
OUT_DIR = os.path.expanduser("~/.ollama/knowledge/chat_export")

TOOL_RESULT_PREVIEW = 800   # сколько символов показывать из результата инструмента
THINKING_MAX = 2000         # thinking длиннее этого — обрезаем


def _clean(text: str) -> str:
    text = (text or "").strip()
    return re.sub(r"\n{3,}", "\n\n", text)


def _tool_call_line(tc):
    fn = tc.get("function", {})
    name = fn.get("name", "?")
    args = json.dumps(fn.get("arguments", {}), ensure_ascii=False)
    if len(args) > 200:
        args = args[:200] + "…"
    return f"🔧 `{name}` {args}"


def _details(summary, body):
    body = body.strip()
    return f"<details>\n<summary>{summary}</summary>\n\n{body}\n\n</details>"


def render_chat(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)

    msgs = data.get("messages", [])
    model = data.get("model", "?")

    # заголовок — первое содержательное сообщение пользователя
    title = os.path.splitext(os.path.basename(path))[0]
    for m in msgs:
        if m.get("role") == "user" and (m.get("content") or "").strip():
            t = _clean(m["content"]).splitlines()[0].strip()
            title = re.sub(r"[^\w]+", "_", t[:70], flags=re.UNICODE).strip("_") or title
            break

    mtime = os.path.getmtime(path)
    ts = datetime.fromtimestamp(mtime, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    # новый /save: есть saved_at — показываем его вместо mtime
    if data.get("saved_at"):
        meta = f"сохранено: {data['saved_at']}"
        if data.get("session_start"):
            meta += f" · сессия: {data['session_start']}"
    else:
        meta = f"создано: {ts}"

    lines = [
        f"# {title}",
        "",
        f"> {meta} · модель: `{model}`",
        "",
    ]

    for m in msgs:
        role = m.get("role", "?")
        content = _clean(m.get("content") or "")
        thinking = (m.get("thinking") or "").strip()
        tool_calls = m.get("tool_calls") or []

        if role == "system":
            continue  # системный промпт — не интересен в экспорте

        elif role == "user":
            if not content:
                continue
            t = m.get("sent_at")
            lines += [f"**Пользователь:**{ ' · ' + t if t else ''}", "", content, ""]

        elif role == "assistant":
            block = []
            for tc in tool_calls:
                block.append(_tool_call_line(tc))
            t = m.get("sent_at")
            if content:
                block += [f"**AI:**{ ' · ' + t if t else ''}", "", content]
            if thinking:
                th = thinking[:THINKING_MAX] + ("…" if len(thinking) > THINKING_MAX else "")
                block.append(_details("💭 thinking", th))
            lines += block + ([""] if block else [])

        elif role == "tool":
            name = m.get("tool_name", "?")
            preview = content[:TOOL_RESULT_PREVIEW]
            if len(content) > TOOL_RESULT_PREVIEW:
                preview += f"\n… [обрезано, всего {len(content)} симв.]"
            lines.append(_details(f"📥 результат `{name}`", preview))
            lines.append("")

    body = "\n".join(lines[4:])
    if not body.strip():
        lines += ["*(пустой чат — только системное сообщение)*", ""]

    return "\n".join(lines).rstrip() + "\n"


def main():
    if len(sys.argv) > 1:
        paths = sys.argv[1:]
    else:
        paths = sorted(os.path.join(CHATS_DIR, f) for f in os.listdir(CHATS_DIR)
                       if f.endswith(".json"))

    os.makedirs(OUT_DIR, exist_ok=True)
    ok = err = 0
    for p in paths:
        if not os.path.isfile(p):
            print(f"⚠ не найден: {p}")
            continue
        try:
            md = render_chat(p)
            out = os.path.join(OUT_DIR, os.path.splitext(os.path.basename(p))[0] + ".md")
            with open(out, "w", encoding="utf-8") as f:
                f.write(md)
            print(f"✅ {os.path.basename(out)}  ({len(md)//1024} KB)")
            ok += 1
        except Exception as e:
            print(f"❌ {p}: {e}")
            err += 1
    print(f"\nГотово: {ok} файлов, ошибок: {err}. Вывод: {OUT_DIR}")


if __name__ == "__main__":
    main()
