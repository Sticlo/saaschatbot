#!/usr/bin/env bash
# Reinicio diario de los workers de IA. Acumulan memoria con los días y el servidor tiene poca RAM.
# Se corre a la 1:00 a.m. hora de Bogotá, cuando casi no hay mensajes.
# Primero el worker secundario; el principal se reinicia después y al arrancar reencola
# los chats que hayan quedado sin respuesta.
set -euo pipefail

log() { logger -t omitel-ai-restart "$*"; echo "$(date '+%F %T') $*"; }

log "reinicio diario de workers IA"
docker restart deploy-worker-ai-1
sleep 8
docker restart deploy-worker-ai-primary-1
sleep 8
docker inspect deploy-worker-ai-1 deploy-worker-ai-primary-1 --format '{{.Name}} {{.State.Status}}'
log "workers IA reiniciados"
