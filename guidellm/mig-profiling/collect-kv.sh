#!/usr/bin/env bash
# 0단계 (부하 없음, 조회만): 프로파일별 vLLM 기동 로그에서 KV 캐시 크기와 최대 동시 요청 수를 뽑는다.
#   ./collect-kv.sh [namespace]      (기본 kbl-mig-bench)
# 운영 네임스페이스의 ISVC 에도 쓸 수 있다: ./collect-kv.sh kbl-models
# vLLM 로그 문구는 버전에 따라 조금 다르다. 표가 비면 'oc logs <pod> -c kserve-container | grep -i -E "kv cache|concurrency|took"' 로 직접 본다.
set -euo pipefail
NS=${1:-kbl-mig-bench}

printf '| ISVC | GPU 리소스 | 가중치 로드 | GPU KV cache size | Maximum concurrency |\n|---|---|---|---|---|\n'
for isvc in $(oc get isvc -n "$NS" -o jsonpath='{.items[*].metadata.name}'); do
  pod=$(oc get pods -n "$NS" -l "serving.kserve.io/inferenceservice=$isvc" -o jsonpath='{.items[0].metadata.name}' 2>/dev/null || true)
  [ -z "$pod" ] && { printf '| %s | - | (파드 없음) | | |\n' "$isvc"; continue; }
  gpu=$(oc get pod -n "$NS" "$pod" -o json \
        | python3 -I -c 'import json,sys; c=json.load(sys.stdin)["spec"]["containers"]; print(",".join(f"{k}={v}" for x in c for k,v in (x.get("resources",{}).get("limits") or {}).items() if k.startswith("nvidia.com")))')
  log=$(oc logs -n "$NS" "$pod" -c kserve-container 2>/dev/null || oc logs -n "$NS" "$pod" 2>/dev/null || true)
  load=$(grep -o -E 'Model loading took [0-9.]+ ?GiB[^,]*' <<<"$log" | tail -1)
  kv=$(grep -o -E 'GPU KV cache size: [0-9,]+ tokens' <<<"$log" | tail -1 | sed 's/GPU KV cache size: //')
  conc=$(grep -o -E 'Maximum concurrency for [0-9,]+ tokens per request: [0-9.]+x' <<<"$log" | tail -1 | sed 's/Maximum concurrency for //')
  printf '| %s | %s | %s | %s | %s |\n' "$isvc" "$gpu" "${load:--}" "${kv:--}" "${conc:--}"
done
