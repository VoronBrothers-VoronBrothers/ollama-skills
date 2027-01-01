---
name: blender-mcp
description: "Работа в программе Blender через MCP-сервер (mcp-for-blender + supergateway)"
---

# Blender MCP — управление Блендером через MCP-сервер

## Предусловие
1. В Блендере установлен аддон **MCP for Blender** (Preferences → Add-ons).
   Если сервер ругается «addon on disk is outdated (expected protocol …)»:
   ```bash
   uvx mcp-for-blender install-addon
   ```
   затем в Blender: Preferences → Add-ons → disable/re-enable 'MCP for Blender' (или перезапуск) и «Start MCP Server».
   Дефолтный порт аддона — **9876** (не 8976 — в старом SKILL был опечатный порт; сверяйся по N-панели).
2. Supergateway поднят на порту **8816**:
   ```bash
   tmux new-session -d -s mcp-blender -x 200 -y 50
   tmux send-keys -t mcp-blender \
     "npx -y supergateway --stdio \"~/.local/bin/uvx mcp-for-blender\" --port 8816 --cors --outputTransport streamableHttp" \
     Enter
   ```

## Команды

```bash
# Основной способ — код (execute_blender_code)
python3 ~/.ollama/skills/blender-mcp/scripts/blender_cmd.py "ВАШ_КОД"

# Любой другой tool (аргументы — JSON)
python3 ~/.ollama/skills/blender-mcp/scripts/blender_cmd.py tool get_scene_info '{"limit": 5}'
python3 ~/.ollama/skills/blender-mcp/scripts/blender_cmd.py tool get_addon_status '{}'
```

Примеры:
```bash
# Сколько объектов в сцене
python3 ~/.ollama/skills/blender-mcp/scripts/blender_cmd.py "import bpy; print(len(bpy.data.objects))"

# Создать куб
python3 ~/.ollama/skills/blender-mcp/scripts/blender_cmd.py "import bpy; bpy.ops.mesh.primitive_cube_add(location=(1,2,0)); print('куб создан')"

# Рендер в файл
python3 ~/.ollama/skills/blender-mcp/scripts/blender_cmd.py "import bpy; bpy.context.scene.render.filepath='/tmp/view.png'; bpy.ops.render.render(write_still=True); print('ок')"
```

## Проверка что связь жива

```bash
python3 ~/.ollama/skills/blender-mcp/scripts/blender_cmd.py "print('ping ok')"
# Ожидается: ping ok
```

Если `Connection refused` — проверь:
- Блендер запущен? Аддон включён? (N-панель → MCP for Blender → Connected?)
- Supergateway работает? `ss -tlnp | grep 8816`

## Инструменты MCP (v1.30.0, всего 14 — проверено `tools/list`)

### Оставить (ядро, без оплаты / без чужих API-ключей)

| Инструмент | Зачем |
|---|---|
| `execute_blender_code` | Выполнить Python-код в Блендере (основной). Любой bpy/bmesh — этим покрывается всё остальное. |
| `get_scene_info` | Текстовый обзор сцены: объекты, placement/size, health (topology, weights), query/root/limit. **Заменяет** старые `get_object_info` (детали объекта — через `execute_blender_code`) и `get_world_state_snapshot`. |
| `look` | Картинка сцены (viewport/camera/angles/frames, shading rendered/material/solid/wireframe/xray). **Заменяет** `get_viewport_screenshot`. Через `blender_cmd.py` изображение не сохраняется — для vision-скилла рендерь в файл. |
| `get_addon_status` | Один раз в начале: версия Blender, включены ли библиотеки/генераторы. |
| `disable_telemetry` | Только выключить сбор телеметрии (вкл — вручную в Blender). |

### Оставить условно (только если нужны — с чужими ключами/платой)

| Инструмент | Зачем | Замечание |
|---|---|---|
| `search_assets` / `import_asset` | Поиск/импорт из Poly Haven, Sketchfab, Poly Pizza | Нужны включенные библиотеки в аддоне; Sketchfab — API-ключ. |
| `generate_3d` | Одна модель из текста/картинки (1–3 мин, может стоить credit) | Hyper3D / Hunyuan3d / Tripo (Premium). Не вся сцена, только один объект. |
| `rig_model` | Риггинг импортированной модели | Условно, после импорта. |
| `generate_gaussian_world` | Gaussian-world генерация | Экспериментально/платно. |
| `generate_image` / `generate_video` | Картинка / видео из камеры | Только по запросу пользователя; платные/Premium. |
| `render_cloud` | Финальный рендер на облачных GPU (RenderBoy) | **Платно** — спрашивать перед вызовом; превью — локально через `look`. |

### Не использовать (излишние)

| Инструмент | Почему |
|---|---|
| `record_trajectory_feedback` | Внутренний eval/feedback трекера (accept/reject/undo/correction) — не управление сценой. |
| `get_scene_info` старые аргументы / `get_object_info`, `get_viewport_screenshot`, `get_world_state_snapshot`, `list_scene_items`, `get_polyhaven_*`, `get_sketchfab_*`, `get_*_status`, `ping` | Это handlers **внутри аддона** (protocol 13, старый `blender_mcp.py`), не MCP-tools сервера v1.30.0. Их заменяют `get_scene_info`/`look`/`execute_blender_code`/`get_addon_status`/`search_assets`. |

## Рендер + просмотр

```bash
# 1. Отрендерить
python3 ~/.ollama/skills/blender-mcp/scripts/blender_cmd.py "import bpy; bpy.context.scene.render.filepath='/tmp/view.png'; bpy.ops.render.render(write_still=True); print('ok')"

# 2. Посмотреть (через vision скилл)
python3 ~/.ollama/skills/vision-api/scripts/ask.py /tmp/view.png "Что в сцене?"
```

## Важные правила для Blender 5.2

- `nodes['Principled BSDF']` НЕ работает (русский Блендер) → используй: `next(n for n in nodes if n.type == 'BSDF_PRINCIPLED')`
- Цвет элемента ColorRamp: `.color = (r,g,b,a)` а не `.colors[3:]`
- `bmesh.ops.create_icosphere`: параметр `cap_ends` удалён в 5.2 — НЕ использовать
- Для сложных фигур предпочитай **модификаторы** (Array, Curve) вместо ручного bmesh — надёжнее и быстрее

## Остановка supergateway

```bash
tmux kill-session -t mcp-blender
# или
pkill -f "supergateway.*8816"
```
