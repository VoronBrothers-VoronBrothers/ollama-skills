#!/bin/bash
# Переход между сессиями: убивает tmux и поднимает новую ollama TUI.
# Имя tmux-сессии = compact дата вида 261115204655 (ггммддччммсс).
#
# Использование:
#   pipeline.sh [-m MODEL] ["текст контекста"]                 # сразу
#   pipeline.sh [-m MODEL] <delay> "текст контекста"           # отложенный подъём
#     delay: число + опц. суффикс s/m/h (сек/минуты/часы). Примеры: 180, 5m, 2h.
#     -m MODEL: модель для НОВОЙ сессии (из `ollama list`, см. scripts/list-models.sh).
#              По умолчанию lama. Пример: pipeline.sh -m lama-gamer "контекст"
#
# Безопасность контекста (фикс 2026-11-30): CONTEXT и MODEL НИКОГДА не встраиваются
# в строку bash -c — спавнер пишется отдельным файлом, а контекст передаётся через
# temp-файл; внутри tmux-команды они заворачиваются жёстким single-quoting (q()).
# Любые символы в тексте (кавычки, $(...), `...`, переносы строк) безопасны.
# VB_PIPELINE_DRY=1 — не убивать сессию и не поднимать tmux: выполнить команду
# напрямую (для проверки; обычно вместе с фейковым ollama на PATH).
#
# ВАЖНО: текущая (первая) сессия агента закрывается ВСЕГДА СРАЗУ, в любом режиме.
# Отложенным является только ПОДЪЁМ нового (второго/последующего) агента.
# Отложенный режим полезен чтобы освободить VRAM, выполнить GPU-работу и через N
# минут автоматически поднять нового агента со стартовым контекстом.

set -u
TS=$(date +%y%m%d%H%M%S)
LOG=/tmp/vb-pipeline.log
MODEL="lama"          # модель для новой сессии; переопределяется через -m

tmp_args=()
while [ $# -gt 0 ]; do
    case "$1" in
        -m|--model) MODEL="$2"; shift 2 ;;
        *) tmp_args+=("$1"); shift ;;
    esac
done
set -- "${tmp_args[@]}"

parse_args() {
    if [ $# -ge 2 ]; then
        DELAY_RAW="$1"; CONTEXT="$2"
    else
        DELAY_RAW="0"; CONTEXT="${1:-Переход между сессиями.}"
    fi
    # delay -> секунды; не число => 0 (сразу)
    case "$DELAY_RAW" in
        *h|*H) DELAY_SECS=$(( ${DELAY_RAW%[hH]} * 3600 )) ;;
        *m|*M) DELAY_SECS=$(( ${DELAY_RAW%[mM]} * 60 )) ;;
        *)    DELAY_SECS="$DELAY_RAW" ;;
    esac
    case "$DELAY_SECS" in ''|*[!0-9]*) DELAY_SECS=0 ;; esac
}

parse_args "$@"

# Контекст — в temp-файл (printf '%s' сохраняет ВСЁ: кавычки, $, переносы строк).
CTX_FILE=$(mktemp /tmp/vb-pipeline-ctx.XXXXXX) || exit 1
printf '%s' "$CONTEXT" > "$CTX_FILE"

DRY="${VB_PIPELINE_DRY:-0}"

# Spawner — отдельный ФАЙЛ (не строка bash -c): значения приходят аргументами,
# поэтому на этом уровне вообще не нужно ничего экранировать.
SPAWNER=$(mktemp /tmp/vb-pipeline-spawn.XXXXXX.sh) || exit 1
cat > "$SPAWNER" <<'EOSPAWNER'
#!/bin/bash
# args: $1=sess  $2=delay_secs  $3=model  $4=ctx_file  $5=log  $6=dry(0|1)
set -u
sess="$1"; delay="$2"; model="$3"; ctxfile="$4"; log="$5"; dry="${6:-0}"

# жёсткое single-quoting: безопасно для ЛЮБЫХ символов в строке
q() { printf "'%s'" "${1//\'/\'\\\'\'}"; }

if [ "$dry" != "1" ]; then
    # --- 1) сразу: первый агент закрывается мгновенно, VRAM освобождается ---
    echo "[$(date '+%F %T')] spawner: killing current session immediately (delay for NEW spawn = ${delay}s)" >> "$log"
    ollama stop >/dev/null 2>&1 || true
    tmux kill-server 2>/dev/null; sleep 1
fi

# --- 2) задержка до ПОДЪЁМА нового (второго/последующего) агента ---
if [ "${delay:-0}" -gt 0 ]; then
    echo "[$(date '+%F %T')] spawner: sleeping ${delay}s before new spawn" >> "$log"
    sleep "$delay"
fi

# --- 3) подъём сервера и новой сессии ---
if [ "$dry" != "1" ] && ! curl -s --max-time 3 http://localhost:11434/api/version >/dev/null 2>&1; then
    echo "[$(date '+%F %T')] spawner: ollama server down, starting..." >> "$log"
    systemctl start ollama 2>/dev/null || true
    for i in $(seq 1 60); do
        curl -s --max-time 2 http://localhost:11434/api/version >/dev/null 2>&1 && break
        sleep 1
    done
fi

ctx="$(cat "$ctxfile" 2>/dev/null)"
cmd="ollama tui $(q "$model") $(q "$ctx")"
if [ "$dry" = "1" ]; then
    echo "[$(date '+%F %T')] DRY exec: $cmd" >> "$log"
    bash -c "$cmd" >> "$log" 2>&1 && \
        echo "[$(date '+%F %T')] DRY exec OK" >> "$log" || \
        echo "[$(date '+%F %T')] DRY exec FAILED (rc=$?)" >> "$log"
else
    if tmux new-session -d -s "$sess" "$cmd"; then
        echo "[$(date '+%F %T')] session $sess started OK (model=$model)" >> "$log"
    else
        echo "[$(date '+%F %T')] FAILED to start session $sess" >> "$log"
    fi
fi
rm -f "$ctxfile"
EOSPAWNER

echo "[$(date '+%F %T')] pipeline started: new session=$TS model=$MODEL delay=${DELAY_SECS}s context: ${CONTEXT:0:60}" > "$LOG"

# Spawner полностью отделяем (setsid), чтобы он пережил ollama stop / kill tmux-сессий.
if [ "$DRY" = "1" ]; then
    bash "$SPAWNER" "$TS" "$DELAY_SECS" "$MODEL" "$CTX_FILE" "$LOG" 1 >> "$LOG" 2>&1
else
    setsid nohup bash "$SPAWNER" "$TS" "$DELAY_SECS" "$MODEL" "$CTX_FILE" "$LOG" 0 \
        >> "$LOG" 2>&1 < /dev/null &
fi

echo "pipeline scheduled: model=$MODEL delay=${DELAY_SECS}s, new session=$TS. Log: $LOG"
