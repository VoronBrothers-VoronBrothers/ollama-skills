# Конвенции проекта RPG-добыча

Карты «что хочу поменять → файл» здесь нет намеренно: её заменяет AST-граф
(`scripts/codegraph.py`). Спрашивай граф, а не этот файл — он всегда свежий.

## Граф зависимостей (первым делом)

Единственный источник правды о связях файлов = `scripts/codegraph.py` + `codegraph.db`.

```bash
python3 scripts/codegraph.py build      # пересобрать индекс (секунды)
python3 scripts/codegraph.py check      # fresh/stale без пересборки
python3 scripts/codegraph.py impact <file|module|symbol>   # blast radius: кто сломается
python3 scripts/codegraph.py callers <qname>   # кто вызывает функцию
python3 scripts/codegraph.py callees <qname>   # кого вызывает функция
python3 scripts/codegraph.py symbol <подстрока> # где определён + cross-file связи
python3 scripts/codegraph.py paths A B         # цепочка вызовов A → B
python3 scripts/codegraph.py actions           # каталог action-ключей producer/consumer
python3 scripts/codegraph.py ref <key>         # строки producer+consumer одного ключа
python3 scripts/codegraph.py dead              # фасады (re-export) / сироты / маркеры пакета
```

**Правило чтения:** перед правкой файла — `impact` (кого заденет); чтобы понять,
кто им пользуется — `callers`/`imports`. Вывод ограничен CAP=40, окно не раздувается.

**Recipe «безопасно удалить файл»:**
1. `impact <file>` → «всего затронуты файлы: 0»;
2. `grep -rn "<module>" game tests main.py` → нет живых импортов;
3. удалить, `build`, `dead` (файла нет в списке), `pytest -q`.
Если `impact` не пуст — файл живой: либо мигрируй импорты, либо оставь фасадом.

## Фасады и `dead`

Файл без своих `def`, только `import`→реэкспорт, — это **фасад** (агрегатор имён).
Его не удаляют, а помечают docstring'ом в первой строке: `FAÇADE / агрегатор: …`.
`dead` показывает три категории: ФАСАДЫ (живые, их импортируют), СИРОТЫ (реэкспорт
без потребителей — кандидат в мусор), МАРКЕРЫ (`__init__.py`/`conftest.py`).
Проверка «не призрак ли файл» = есть ли он в `dead`/`actions` как производитель.

## Контракт обработчика действий

`game/building/actions/<здание>.py` отдаёт `handle(sys_, action, player, inv)`:
- `return action` — «это моё, я обработал»;
- `return None` — «не моё», диспетчер пробует следующий модуль.

Диспетчер — `game/building/system.py`. Добавляя кнопку, добавь ключ в
`game/building/panels/common.py` (единственное место id действий) и обработку
в `actions/`. Проверка связности: `codegraph.py ref <key>` → producer и consumer
оба непустые (ключ без producer = мёртвая кнопка).

## Тесты

```bash
./.venv/bin/python -m pytest tests/ -q          # весь набор, ~2 с
./.venv/bin/python -m pytest tests/test_chest.py -q   # точечно
```
Тесты — последний рубеж: не удаляй файл, пока зелёный прогон не подтвердил миграцию.

## Самодокументируемость

Роль модуля должна быть видна из его docstring, без внешних заметок:
- что это (`FAÇADE`/движок/панель/данные);
- что здесь править, а что — в соседнем файле.
Устаревший docstring = баг: он врёт следующему агенту.

## Размер файла

Цель: **≤ 250 строк**. Исключения по делу: `system.py` (~700, координатор сцены)
и `inventory/ui.py` (~390, поведение оверлея). Файл растёт — выноси новый рядом.
