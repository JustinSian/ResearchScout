#!/usr/bin/env bash
# 上线前 smoke：health / status / 一次真实对话。
# 用法：BASE=http://127.0.0.1 bash scripts/smoke.sh
set -euo pipefail

BASE="${BASE:-http://127.0.0.1}"
QUERY="${QUERY:-钟南山是谁}"

fail() { echo "SMOKE FAIL: $*" >&2; exit 1; }

echo "[1/3] /health"
health="$(curl -fsS --max-time 10 "$BASE/health")" || fail "/health 不可达"
echo "$health" | grep -q '"ok"' || fail "/health 不是 ok: $health"

echo "[2/3] /status"
status="$(curl -fsS --max-time 10 "$BASE/status")" || fail "/status 不可达"
echo "$status" | grep -q '"configured":true' || fail "/status 模型未配置"
echo "$status" | grep -qE '"engine": ?"llm"' || fail "/status engine 不是 llm（检查 ST_CHAT_ENGINE）"

echo "[3/3] /chat 真实对话"
resp="$(curl -fsS --max-time 120 -X POST "$BASE/chat" \
  -H 'Content-Type: application/json' \
  -d "{\"query\":\"$QUERY\"}")" || fail "/chat 请求失败"
echo "$resp" | grep -q "钟南山" || fail "/chat 未返回预期内容"

echo "SMOKE OK"
