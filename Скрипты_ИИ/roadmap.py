#!/usr/bin/env python3
"""Roadmap manager «Добыча».

Источник истины: docs/plans/tasks/<ID>.md (одна задача = один файл, имя = ID).
Индекс: docs/plans/2026-11-28-roadmap.md (таблица между <!-- tasks:start -->
и <!-- tasks:end --> — генерируется скриптом, руками не править).

Команды:
  roadmap.py add --title "..." --phase S [--deps S64,S57] [--body "@file"|"-"]
      → создаёт tasks/S<next>.md (ID сам) + обновляет индекс. Печатает ID.
        Без тела — scaffolds стандартный шаблон (Goal/Non-goals/Work steps/Acceptance).
  roadmap.py update <ID> [--title ..] [--phase X] [--deps S1,S2|none]
                     [--state done|wip|todo] [--body "..."|"@file"|"-" ]
      → меняет поля задачи БЕЗ смены ID; без флага — только перестроить индекс.
        (--deps none = очистить список зависимостей)
  roadmap.py status <ID> done|wip|todo     → меняет статус задачи+индекса.
  roadmap.py remove <ID>                   → удаляет задачу, вычищает ID из
                                               deps других задач + check.
  roadmap.py list [--phase S] [--status todo]
  roadmap.py list [--phase S] [--status todo]
  roadmap.py reindex                        → пересобрать таблицу индекса из tasks/
  roadmap.py check [--strict]              → сверка index↔tasks + целостность deps;
                                              --strict: done без секции «Acceptance».

Frontmatter задачи:
---
id: S79
title: ...
phase: D
status: todo          # todo | wip | done
added: 2026-11-30
deps: []              # [S64, S57]
---
<тело>
"""
import argparse
import datetime as dt
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
INDEX = ROOT / "docs" / "plans" / "2026-11-28-roadmap.md"
TASKS = ROOT / "docs" / "plans" / "tasks"
STATUSES = {"todo": "⬜", "wip": "🔧", "done": "✅"}
START, END = "<!-- tasks:start -->", "<!-- tasks:end -->"

# Шаблон тела новой задачи: цель ↔ работа согласованы по структуре.
TASK_TEMPLATE = """## Goal
(что и зачем — цель на языке игрока/системы)

## Non-goals
(чего НЕ будет в этом срезе)

## Work steps
- [ ] шаг 1 (конкретный, верифицируемый)
- [ ] шаг 2

## Acceptance
(критерии «сделано»: какой тест / команда / что видим в игре)
"""


def parse_task(path: pathlib.Path):
    text = path.read_text()
    m = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.S)
    if not m:
        raise SystemExit(f"{path.name}: нет frontmatter")
    meta, body = {}, m.group(2)
    for line in m.group(1).splitlines():
        k, _, v = line.partition(":")
        v = v.strip()
        if k == "deps":
            v = [d.strip().rstrip(",)]") for d in re.findall(r"S\d+[a-z]?", v)]
        meta[k.strip()] = v
    return meta, body


def all_tasks():
    out = {}
    for p in sorted(TASKS.glob("*.md")):
        meta, body = parse_task(p)
        out[meta["id"]] = (p, meta, body)
    return out


def sort_key(task_id):
    m = re.match(r"S(\d+)", task_id)
    phase, num = "", 0
    t = all_tasks().get(task_id)
    if t:
        phase = t[1].get("phase", "")
    if m:
        num = int(m.group(1))
    return (phase, num, task_id)


def render_table():
    rows = []
    for tid in sorted(all_tasks(), key=sort_key):
        p, meta, _ = all_tasks()[tid]
        deps = ", ".join(meta.get("deps") or [])
        rows.append(
            f"| {tid} | {meta['title']} | {meta.get('phase', '')} "
            f"| {STATUSES[meta['status']]} | {meta.get('added', '')} "
            f"| {deps} | [{p.name}](tasks/{p.name}) |"
        )
    return "\n".join(rows)


def write_index(table: str):
    text = INDEX.read_text()
    if not (START in text and END in text):
        raise SystemExit("в индексе нет разметки tasks:start/end")
    new = re.sub(
        re.escape(START) + r".*?" + re.escape(END),
        START + "\n" + table + "\n" + END,
        text, flags=re.S)
    INDEX.write_text(new)


def refresh_index():
    write_index(render_table())
def refresh_index():
    write_index(render_table())


def cmd_reindex(args):
    """Явное пересобрание таблицы индекса из tasks/ (без смены полей задач)."""
    refresh_index()
    print(f"индекс пересобран из tasks/: {len(all_tasks())} задач")


def read_body(spec: str) -> str:
    """Тело из аргумента: "-" = stdin, "@file" = файл, иначе — литерал."""
    if spec == "-":
        return sys.stdin.read()
    if spec.startswith("@"):
        return pathlib.Path(spec[1:]).read_text()
    return spec or ""


def cmd_add(args):
    body = read_body(args.body)
    ids = [int(re.match(r"S(\d+)", tid).group(1))
           for tid in all_tasks() if re.match(r"S\d+$", tid)]
    new_id = f"S{max(ids, default=0) + 1}"
    path = TASKS / f"{new_id}.md"
    if not body.strip():
        body = TASK_TEMPLATE          # B: пустое тело → стандартный скелет
    body = body.rstrip("\n") + "\n"
    deps = [d.strip() for d in args.deps.split(",") if d.strip()] if args.deps else []
    content = (
        "---\n"
        f"id: {new_id}\n"
        f"title: {args.title}\n"
        f"phase: {args.phase}\n"
        "status: todo\n"
        f"added: {dt.date.today()}\n"
        f"deps: [{', '.join(deps)}]\n"
        "---\n" + body)
    path.write_text(content)
    refresh_index()
    print(new_id)


def cmd_update(args):
    state = getattr(args, "state", None)
    touched = bool(args.title or args.phase or args.deps or args.body) or state is not None
    if not touched:
        refresh_index()               # без флага — как раньше: только индекс
        print(f"индекс обновлён: {len(all_tasks())} задач")
        return 0
    path = TASKS / f"{args.id}.md"
    if not path.exists():
        raise SystemExit(f"нет задачи {args.id}")
    text = path.read_text()
    if args.title:
        text = re.sub(r"^title: .*$", f"title: {args.title}", text, count=1, flags=re.M)
    if args.phase:
        text = re.sub(r"^phase: .*$", f"phase: {args.phase}", text, count=1, flags=re.M)
    if state is not None:
        text = re.sub(r"^status: .*$", f"status: {state}", text, count=1, flags=re.M)
    if args.deps:
        newdeps = ([] if args.deps.strip().lower() == "none"
                   else [d.strip() for d in args.deps.split(",") if d.strip()])
        text = re.sub(r"^deps: \[.*\]$", f"deps: [{', '.join(newdeps)}]",
                      text, count=1, flags=re.M)
    if args.body:
        nb = read_body(args.body).rstrip("\n") + "\n"
        m = re.match(r"^(---\n.*?\n---\n)(.*)$", text, re.S)
        if not m:
            raise SystemExit(f"{args.id}: не найден frontmatter для замены тела")
        text = m.group(1) + nb
    path.write_text(text)
    parse_task(path)                  # sanity: frontmatter ещё валиден
    refresh_index()
    print(f"{args.id} обновлён (только поля из флагов; ID не меняется)")
    return 0


def cmd_status(args):
    path = TASKS / f"{args.id}.md"
    if not path.exists():
        raise SystemExit(f"нет задачи {args.id}")
    text = path.read_text().replace(
        "status: todo", "status: X").replace("status: wip", "status: X") \
        .replace("status: done", "status: X").replace("status: X", f"status: {args.state}")
    path.write_text(text)
    refresh_index()
    print(f"{args.id} → {STATUSES[args.state]}")


def cmd_list(args):
    for tid in sorted(all_tasks(), key=sort_key):
        p, meta, _ = all_tasks()[tid]
        if args.phase and meta.get("phase") != args.phase:
            continue
        if args.status and meta["status"] != args.status:
            continue
        print(f"{STATUSES[meta['status']]} {tid} [{meta.get('phase','')}] "
              f"{meta['title']}  (deps: {', '.join(meta.get('deps') or [])})")


def cmd_remove(args):
    path = TASKS / f"{args.id}.md"
    if not path.exists():
        raise SystemExit(f"нет задачи {args.id}")
    cleaned = []
    for tid, (p, meta, body) in all_tasks().items():
        if p == path:
            continue
        m = re.search(r"^deps: \[(.*)\]$", p.read_text(), re.M)
        if m and args.id in re.findall(r"S\d+[a-z]?", m.group(1)):
            rest = [d for d in re.findall(r"S\d+[a-z]?", m.group(1)) if d != args.id]
            p.write_text(p.read_text().replace(m.group(0), f"deps: [{', '.join(rest)}]"))
            cleaned.append(tid)
    path.unlink()
    refresh_index()
    print(f"{args.id} удалён; deps вычищено в: {', '.join(cleaned) if cleaned else '—'}")
    return cmd_check(None)


def cmd_check(args):
    problems, warnings = [], []
    tasks = all_tasks()
    table = render_table()
    text = INDEX.read_text()
    cur = re.search(re.escape(START) + r"\n(.*?)\n" + re.escape(END), text, re.S)
    if not cur:
        problems.append("нет таблицы в индексе")
    elif cur.group(1) != table:
        problems.append("индекс не совпадает с tasks/ (выполни update)")
    # Целостность зависимостей: каждый dep должен существовать.
    for tid, (_, meta, _) in tasks.items():
        for d in meta.get("deps") or []:
            if d not in tasks:
                problems.append(f"{tid}: dep {d} не существует")
    # Soft (только --strict): done-задачи должны иметь секцию «Acceptance».
    strict = bool(getattr(args, "strict", False))
    if strict:
        for tid, (_, meta, body) in tasks.items():
            if meta["status"] == "done" and "## Acceptance" not in body:
                warnings.append(f"{tid}: done без секции «Acceptance»")
    print("OK" if not problems else "ДРЕЙФ/ПРОБЛЕМЫ:\n" + "\n".join(problems))
    if warnings:
        print("предупреждения:\n" + "\n".join(warnings))
    return 1 if problems else 0


def cmd_dump(args):
    out = pathlib.Path(args.out)
    parts = ["# Roadmap «Добыча» — single-file (сгенерировано `roadmap.py dump`; править tasks/!)", ""]
    for tid in sorted(all_tasks(), key=sort_key):
        p, meta, body = all_tasks()[tid]
        parts.append(f"### {tid}. {STATUSES[meta['status']]} {meta['title']} [фаза {meta.get('phase','')}]")
        parts.append(body.strip("\n"))
        parts.append("")
    out.write_text("\n".join(parts))
    print(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add")
    a.add_argument("--title", required=True)
    a.add_argument("--phase", required=True)
    a.add_argument("--deps", default="")
    a.add_argument("--body", default="", help='текст | "@file" | "-" (stdin)')
    s = sub.add_parser("status")
    s.add_argument("id")
    s.add_argument("state", choices=["todo", "wip", "done"])
    l = sub.add_parser("list")
    l.add_argument("--phase")
    l.add_argument("--status")
    c = sub.add_parser("check")
    c.add_argument("--strict", action="store_true",
                   help="также предупреждать: done без секции Acceptance")
    r = sub.add_parser("remove")
    r.add_argument("id")
    u = sub.add_parser("update")
    u.add_argument("id")
    u.add_argument("--title")
    u.add_argument("--phase")
    u.add_argument("--deps", default="", help="S1,S2 | none(очистить) | пусто=не трогать")
    u.add_argument("--state", choices=["todo", "wip", "done"])
    u.add_argument("--body", default="", help='текст | "@file" | "-" (stdin)')
    d = sub.add_parser("dump")
    d.add_argument("out")
    d.add_argument("out")
    sub.add_parser("reindex", help="пересобрать таблицу индекса из tasks/ без смены полей")
    {"add": cmd_add, "status": cmd_status, "list": cmd_list,
     "check": cmd_check, "update": cmd_update, "dump": cmd_dump,
     "reindex": cmd_reindex, "remove": cmd_remove}[ap.parse_args().cmd](ap.parse_args())


if __name__ == "__main__":
    sys.exit(main() or 0)
