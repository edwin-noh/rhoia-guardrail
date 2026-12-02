#!/usr/bin/env bash
# EvalHub job(JSON 파일)을 REST API 로 제출하고, 끝날 때까지 기다린 뒤 지표를 출력한다. 파이썬 없이 curl + jq 만 쓴다.
#   ./submit.sh simple-job.json      # 가장 간단한 예 (인증 없는 모델, 시스템 provider)
#   ./submit.sh raw-job.json         # 토큰 인증 모델(kube-rbac-proxy 8443) + MLflow 기록
# 필요: oc 로그인(EvalHub 호출 토큰), curl, jq
set -euo pipefail
JOB_FILE=${1:?사용법: ./submit.sh <job.json>}
TENANT=${TENANT:-kbl-eval}                       # job 이 실행될 네임스페이스 (X-Tenant)
EVALHUB_URL=${EVALHUB_URL:-https://$(oc get route evalhub -n redhat-ods-applications -o jsonpath='{.spec.host}')}
TOKEN=${TOKEN:-$(oc whoami -t)}                  # EvalHub API 는 토큰이 필요하다 (모델 인증과는 별개)
api() { curl -sk -H "Authorization: Bearer $TOKEN" -H "X-Tenant: $TENANT" -H 'Content-Type: application/json' "$@"; }

res=$(api -X POST "$EVALHUB_URL/api/v1/evaluations/jobs" -d @"$JOB_FILE")
JOB=$(echo "$res" | jq -r '.resource.id // empty')
[[ -n $JOB ]] || { echo "제출 실패: $res" >&2; exit 1; }
echo "job id: $JOB  (이미지를 처음 받으면 몇 분 더 걸린다)"

while :; do
  res=$(api "$EVALHUB_URL/api/v1/evaluations/jobs/$JOB")
  state=$(echo "$res" | jq -r '.status.state')
  printf '\r상태: %-12s' "$state"
  case $state in completed|failed|cancelled) echo; break;; esac
  sleep 10
done

if [[ $state != completed ]]; then
  echo "$res" | jq '.status'
  exit 1
fi
# 벤치마크별 지표 (요청/초, 토큰/초, TTFT·ITL 평균). 구조가 다르면 results 를 그대로 출력한다
echo "$res" | jq -r '
  (.results.benchmarks // []) as $b
  | if ($b | length) == 0 then (.results | tostring)
    else $b[] | "벤치마크 \(.id // .benchmark_id) (\(.provider_id))",
                (.metrics // {} | to_entries[] | "  \(.key): \(.value)"),
                (if .mlflow_run_id then "  MLflow run: \(.mlflow_run_id)" else empty end)
    end'
echo "p95 등 분포: MLflow artifact benchmarks.json (raw-job) 또는 oc logs -n $TENANT <job pod> 의 'Request Latency Statistics'"
