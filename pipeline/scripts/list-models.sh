#!/bin/bash
# Список моделей из `ollama list` для выбора модели в pipeline.sh (-m MODEL).
# Использование:
#   scripts/list-models.sh            # таблица (как ollama list)
#   scripts/list-models.sh --names    # только имена (для -m), без proxyapi
set -u
if [ "${1:-}" = "--names" ]; then
    ollama list 2>/dev/null | awk 'NR>1 {print $1}' | grep -v '^proxyapi/' 
else
    ollama list
fi
