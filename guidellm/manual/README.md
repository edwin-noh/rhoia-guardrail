# 파이썬 없이 GuideLLM job 하나 돌려 보기 (EvalHub REST API)

EvalHub job 은 REST API(`POST /api/v1/evaluations/jobs`)로 제출한다 (*Evaluating AI systems* 2장 "Submit an evaluation job").
여기 파일은 JSON 본문 두 개와, 그것을 `curl` 로 제출하고 결과를 출력하는 `submit.sh` 다.

| 파일 | 대상 모델 | 모델 인증 | provider | MLflow |
|---|---|---|---|---|
| `simple-job.json` | `model-hub/qwen3-1-7b` (`http://…-predictor.model-hub.svc.cluster.local/v1`, 80) | **없음** | `guidellm` (RHOAI 시스템, 설정 불필요) | 기록 안 됨 |
| `raw-job.json` | `kbl-models/qwen3-1-7b` (`https://…-predictor.kbl-models.svc.cluster.local:8443/v1`) | SA 토큰 (kube-rbac-proxy) | `kbl_guidellm` (adapter v0.7.2) | experiment `guidellm-manual` |

```bash
oc login ...                      # EvalHub API 호출 토큰(oc whoami -t)으로 쓴다. 모델 인증과는 별개로 항상 필요
./submit.sh simple-job.json       # 20초 측정 + 대기. 처음이면 이미지 받느라 몇 분 더 걸린다
./submit.sh raw-job.json
```
필요한 것: `oc`(로그인), `curl`, `jq`. 환경변수 `EVALHUB_URL`, `TOKEN`, `TENANT`(기본 `kbl-eval`)로 바꿀 수 있다.

## 1. 가장 간단한 예 — `simple-job.json`
인증 없이 배포한 모델에 시스템 provider 로 부하를 준다. 준비할 것이 없다.
- `model.auth` 가 없다. 모델이 인증 없이 HTTP 80 으로 받는다(`model-hub/qwen3-1-7b`, `enable-auth` 없음).
- `provider_id: guidellm` 은 RHOAI 3.5 가 제공하는 시스템 provider 다(EvalHub CR `spec.providers` 에 있어야 한다). adapter 가 v0.5.x 라 MLflow 에 기록하지 않는다. 결과는 EvalHub 응답과 대시보드 Evaluations 에서 본다.
- 부하: 동시 2명, 20초, 입력 128 / 출력 64 토큰(합성).

## 2. 운영 경로 예 — `raw-job.json`
고객이 실제로 호출하는 Raw 모델 경로(kube-rbac-proxy 8443)로 잰다. `../targets.yaml` 의 `raw` 대상, `../run.py` 가 만드는 본문과 같다.
- `model.auth.secret_ref: kbl-perf-raw`: Secret 의 `ca_cert` 로 sidecar 가 TLS 를 검증하고, job SA 토큰을 Bearer 로 넣는다. 처음 한 번 `../setup-targets.sh raw` 로 만든다.
  job SA 의 호출 권한은 rhoai-serving-gitops `ops/agent/kbl-eval.yaml` 에 있다.
- `provider_id: kbl_guidellm`: adapter v0.7.2 라 `experiment` 가 있으면 MLflow 에 지표와 파일(`benchmarks.json` 등, p95 포함)을 남긴다. EvalHub CR 에 켜져 있어야 한다(`../../evaluation/evalhub/hub/provider-kbl-guidellm.yaml`).
- `outputs: json,csv,yaml`: `html` 은 템플릿을 인터넷에서 받으므로 폐쇄망에서는 뺀다.

## 파라미터 (두 파일 공통)
| 키 | 의미 |
|---|---|
| `id` | provider 의 벤치마크 id. 실제 부하는 아래 `parameters` 가 정한다 |
| `profile`, `rate` | `concurrent` + 동시 요청 수. `synchronous`(1명씩), `throughput`(rate = 동시 상한, 필수), `constant`/`poisson`(rate = 초당 요청) |
| `max_seconds` | 측정 시간(초). SLA 판정용이면 120 이상 |
| `data` | `prompt_tokens=<입력>,output_tokens=<출력>` 합성 데이터 |
| `processor` | 합성 데이터 토큰 수를 셀 tokenizer. 기본은 Hugging Face 에서 받는다(폐쇄망은 [../docs/04-airgap-import-guide.md](../docs/04-airgap-import-guide.md)) |
| `request_type` | `text_completions`(`/v1/completions`). `qwen3-1-7b` 는 `--reasoning-parser` 로 떠 있어 `chat_completions` 로는 TTFT 가 0 으로 기록된다(`../targets.yaml`) |

## curl 만으로 할 때
```bash
EVALHUB_URL=https://$(oc get route evalhub -n redhat-ods-applications -o jsonpath='{.spec.host}')
api() { curl -sk -H "Authorization: Bearer $(oc whoami -t)" -H "X-Tenant: kbl-eval" -H 'Content-Type: application/json' "$@"; }

JOB=$(api -X POST $EVALHUB_URL/api/v1/evaluations/jobs -d @simple-job.json | jq -r .resource.id)
api $EVALHUB_URL/api/v1/evaluations/jobs/$JOB | jq .status.state     # pending → running → completed
api $EVALHUB_URL/api/v1/evaluations/jobs/$JOB | jq .results
```

## 참고
- 3.5 문서의 curl 예시는 벤치마크를 `"benchmark_id"` 로 쓴다. 이 리포(`../run.py`)는 `"id"` 로 제출해 동작을 확인했으므로 `"id"` 를 쓴다.
- 같은 job 을 `evalhub` CLI(`pip install "eval-hub-sdk[cli]"`, `evalhub eval run --config job.yaml`)나 대시보드 Develop & train → Evaluations 로도 제출할 수 있다 (*Evaluating AI systems* 2장, 3장).
- 여러 시나리오를 차례로 돌리고 SLA 리포트를 만들려면 `../run.sh` 를 쓴다.
