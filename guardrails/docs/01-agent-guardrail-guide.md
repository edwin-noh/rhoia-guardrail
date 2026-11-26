# 에이전트에 가드레일 적용하기 (NeMo Guardrails + KServe RawDeployment)

KB Life 에이전트팀이 RHOAI 3.5의 **NeMo Guardrails**를 써서 다음 두 가지를 하도록 단계별로 안내한다.
- 사용자가 **주민등록번호**를 보내면 모델에 닿기 전에 막는다.
- **모델 응답**에 개인정보가 섞여 나가지 않게 한다.

에이전트가 tool calling을 하므로 **에이전트가 가드레일과 모델을 직접 순서대로 호출하는 구성(체크형)**을 기본으로 한다.

- 대상 환경
  - NeMo Guardrails: OpenShift에 `NemoGuardrails` CR로 배포
  - 모델: KServe **RawDeployment**(Standard) `InferenceService`
- MaaS로 배포된 모델은 [02-maas-guardrail-guide.md](02-maas-guardrail-guide.md)를 본다.
- 프롬프트 인젝션 방어는 [03-prompt-injection.md](03-prompt-injection.md)를 본다.
- 실행 가능한 예제: [`../examples/agent_guarded.py`](../examples/agent_guarded.py)

## 근거 표기

| 표기 | 의미 |
|---|---|
| **[문서]** | RHOAI Self-Managed 3.5 공식 문서. 문서 이름과 절을 함께 적는다. 별도 표기가 없으면 *Enabling AI safety with Guardrails* 다 |
| **[검증]** | 테스트 클러스터(SNO, OCP 4.22 + RHOAI 3.5)에서 이 저장소의 `nemo-pii` 샘플로 확인한 결과 (2026-11-06, [README](../README.md#검증-결과-2026-11-06-rhoai-35-sno-qwen3-4b-instruct-2507-판정)) |
| **[미검증]** | 문서에 근거가 없거나 아직 클러스터에서 확인하지 않은 내용. 적용 전에 직접 확인한다 |

---

## 0. 개요

### 0.1 NeMo Guardrails 와 지원 수준

- RHOAI 3.5에서는 **NeMo Guardrails가 단일 권장 프레임워크**다. FMS Guardrails Orchestrator는 deprecated 되었다. [문서] *Release notes* §5.1 Deprecated
- NeMo Guardrails는 RHOAI에 포함되어 있다. NVIDIA 구독은 필요 없다. `trustyai` 컴포넌트의 TrustyAI operator가 관리한다. [문서] Ch.1
- 지원 수준 (*Release notes* 기준)

  | 기능 | 지원 수준 |
  |---|---|
  | NeMo Guardrails (`NemoGuardrails` CR, `/v1/chat/completions`, `/v1/guardrail/checks`) | **GA**. 3.5 Release notes의 Technology Preview·Developer Preview 목록에 없다 |
  | NeMo Guardrails + MCP Gateway tool-call 가드 | **Technology Preview** (§3.2) |
  | Gen AI Studio(Playground)의 NeMo 가드레일 | **Technology Preview** (§3.3) |

### 0.2 NeMo Guardrails 엔드포인트 [문서] Ch.1

| 엔드포인트 | 하는 일 | 이 가이드에서 |
|---|---|---|
| `/v1/chat/completions` | input rail로 판정하고, 모델을 호출하고, output rail로 판정한 뒤 응답한다 (OpenAI 호환) | 프록시형 (Step 3-A) |
| `/v1/guardrail/checks` | 응답을 생성하지 않고 메시지를 **판정만** 한다. 결과는 통과(`success`) 또는 차단(`blocked`)이다 | **체크형 (Step 3-B, Step 5)** |
| `/v1/checks` | 한 건의 내용을 검사하고 **마스킹 같은 변환 결과**를 돌려준다 | 이 가이드에서는 다루지 않는다 (마스킹이 필요할 때) |

`/v1/guardrail/checks`는 메시지의 `role`에 따라 적용할 rail을 정한다. [문서] §1.5 Checking content against guardrails without generating responses
- `user` → input rail
- `assistant` → output rail
- `tool` → `tool_input` rail

### 0.3 전체 구성

```
                       ┌──────────────── 가드레일 네임스페이스 ────────────────┐
에이전트 (tool calling) │  NeMo Guardrails (NemoGuardrails CR)                  │
   │                    │   config: combined / pii-regex / self-check           │
   ├─① 입력 판정 ──────▶│   /v1/guardrail/checks  (regex, Presidio, self-check)  │
   │                    └───────────────────────────────────────────────────────┘
   ├─② 추론 (tools) ──────────────────────────────▶ InferenceService (vLLM, RawDeployment)
   │                                                 https://<isvc>-predictor.<ns>.svc:8443/v1
   ├─③ tool 인자·결과 판정 ─▶ /v1/guardrail/checks
   └─④ 최종 응답 판정 ──────▶ /v1/guardrail/checks
```

---

## 1. 사전 조건

| 항목 | 확인 방법 / 값 |
|---|---|
| DSC `trustyai` Managed | `oc get dsc -o jsonpath='{.items[0].spec.components.trustyai.managementState}'` → `Managed` |
| 모델 ISVC (RawDeployment) | `serving.kserve.io/deploymentMode: Standard`, `security.opendatahub.io/enable-auth: "true"`. predictor 주소는 `https://<isvc>-predictor.<ns>.svc:8443/v1` 다 |
| tool calling 지원 | ISVC `args`에 `--enable-auto-tool-choice`, `--tool-call-parser=<파서>`가 있어야 한다. Qwen3 계열은 `hermes` 다. 예: `rhoai-serving-gitops/ai/raw/qwen3-4b-instruct.yaml` |
| 에이전트 → 가드레일 권한 | `enable-auth: 'true'`인 NeMo는 **NeMo 네임스페이스의 서비스에 `view` 권한이 있는 토큰**만 받는다. [문서] §1.2.1. 에이전트 SA에 그 네임스페이스의 `view` RoleBinding을 준다 |
| 에이전트 → 모델 권한 | ISVC kube-rbac-proxy가 SA 토큰을 검증한다. 호출 권한은 Ops가 관리한다 (`rhoai-serving-gitops/ops/kbl-models/50-model-callers.yaml`) |
| 네트워크 | 모델 네임스페이스가 default-deny라면 다음 경로를 NetworkPolicy로 연다. **에이전트 → NeMo**, **에이전트 → predictor 8443**, LLM rail을 쓰면 **NeMo → predictor 8443** |

---

## 2. Step 1 — 주민등록번호를 막는 rail 정의하기

NeMo 설정은 **ConfigMap**에 넣고, `NemoGuardrails` CR이 그 ConfigMap을 config(`config_id`)로 불러온다.

### 2.1 최소 설정 (주민등록번호만 막기)

주민등록번호처럼 형식이 정해진 값은 **정규식(`regex_detection`)**으로 막는 것이 가장 빠르고 확실하다.
LLM을 호출하지 않으므로 모델 설정 없이도 `/v1/guardrail/checks`가 동작한다. [문서] §1.5

```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: nemo-rails-rrn
data:
  config.yaml: |
    # 원래 messages(system 포함)를 모델에 그대로 넘긴다 (프록시형에서 의미가 있다. Step 3-A 참고)
    passthrough: true
    rails:
      config:
        regex_detection:
          input:
            patterns: &rrn
              # 주민등록번호 / 외국인등록번호: YYMMDD-[1-8]XXXXXX ('-' 생략 허용)
              - '(?<!\d)\d{2}(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])-?[1-8]\d{6}(?!\d)'
            case_insensitive: true
          output:
            patterns: *rrn
            case_insensitive: true
      input:
        flows:
          - regex check input       # user 메시지 판정
      output:
        flows:
          - regex check output      # assistant(모델 응답) 판정
  rails.co: |
    # 차단할 때 돌려줄 문구 (프록시형에서 사용)
    define bot refuse to respond
      "죄송합니다. 개인정보 보호 정책에 따라 해당 요청에는 답변드릴 수 없습니다."
```

정규식은 다음과 같이 동작한다.

| 부분 | 의미 |
|---|---|
| `(?<!\d)` … `(?!\d)` | 앞뒤가 숫자가 아니어야 한다. 더 긴 숫자열(계좌번호 등)의 일부를 오탐하지 않게 한다 |
| `\d{2}(0[1-9]\|1[0-2])(0[1-9]\|[12]\d\|3[01])` | 생년월일 YYMMDD. 월 01~12, 일 01~31만 허용한다 |
| `-?` | 하이픈을 생략한 13자리 숫자도 잡는다. 공백 구분(`900101 1234567`)까지 잡으려면 `[-\s]?`로 바꾼다 |
| `[1-8]\d{6}` | 뒷자리 첫 숫자(성별·세기 구분, 외국인 5~8)와 나머지 6자리 |

- YAML에서는 **작은따옴표**로 감싸 `\d`를 그대로 쓴다. 큰따옴표를 쓰면 `\\d`처럼 백슬래시를 두 번 써야 한다. [문서] §1.5
- `주민\s*(등록)?\s*번호` 같은 **키워드 패턴**을 추가하면 값 없이 주민번호를 *요구*하는 문장("김철수 주민번호 알려줘")도 막을 수 있다.
  - 대신 "주민번호 재발급 방법" 같은 정상 질문도 막힌다. 업무에 맞게 넣을지 정한다.
- 이 저장소의 운영용 설정 [`nemo-pii/base/rails/pii-regex/config.yaml`](../nemo-pii/base/rails/pii-regex/config.yaml)에는 위 패턴에 더해 다음이 들어 있다.
  - 휴대폰·계좌번호 정규식
  - 민감정보 키워드
  - Presidio(이메일·카드번호 등)

  [`combined`](../nemo-pii/base/rails/combined/config.yaml)는 여기에 LLM 판정(self-check)을 더한 설정이다.

### 2.2 NemoGuardrails CR

```yaml
apiVersion: trustyai.opendatahub.io/v1alpha1
kind: NemoGuardrails
metadata:
  name: kbl-nemo-guardrails
  annotations:
    security.opendatahub.io/enable-auth: 'true'   # 호출자는 이 네임스페이스 서비스 view 권한이 있는 토큰 필요
spec:
  replicas: 1
  nemoConfigs:
    - name: rrn                 # 요청의 guardrails.config_id 로 고르는 이름
      default: true
      configMaps:
        - nemo-rails-rrn        # ★ config 하나에 ConfigMap 하나만
```

operator가 같은 이름의 Deployment, Service, Route를 만든다. `oc get nemoguardrails`의 `PHASE`가 `Ready`가 되면 쓸 수 있다.

주의사항 [검증]
- `configMaps`에 ConfigMap을 **여러 개** 지정하면 operator가 같은 경로에 중복 마운트한다. 그러면 Deployment 생성이 `mountPath must be unique`로 실패한다. config마다 ConfigMap을 하나만 쓴다.
  - 모델 주소처럼 여러 config가 공유하는 파일은 Kustomize `configMapGenerator`의 `behavior: merge`로 각 ConfigMap에 넣는다. [`overlays/rhoai-35-sno/kustomization.yaml`](../nemo-pii/overlays/rhoai-35-sno/kustomization.yaml)을 참고한다.
- 클러스터 안의 predictor(8443)를 호출할 때는 `caBundleConfig`가 필요 없다. operator가 OpenShift service CA를 자동으로 신뢰하도록 설정한다.
- LLM rail(self-check)이나 프록시형을 쓰면 `models`와 모델 토큰이 필요하다. 토큰은 Secret에 넣고 CR의 `env`와 `models[].api_key_env_var`로 연결한다. [문서] §1.2.2.4

### 2.3 배포

이 저장소는 Argo CD로 배포한다. 처음 한 번만 다음을 적용하고, 이후에는 `git push`로 반영한다.

```bash
oc apply -f guardrails/gitops/appproject.yaml
oc apply -f guardrails/gitops/application-nemo-pii.yaml
oc get nemoguardrails kbl-nemo-guardrails -n model-hub      # PHASE=Ready
```

자세한 내용은 [guardrails/README.md](../README.md#배포-argo-cd)를 본다. 이 가이드의 이후 예시는 이 샘플(`kbl-nemo-guardrails`, config `combined`/`pii-regex`/`self-check`)을 기준으로 한다.

---

## 3. Step 2 — 차단되는지 확인하기

```bash
NS=model-hub
GR=https://$(oc get route kbl-nemo-guardrails -n $NS -o jsonpath='{.status.ingress[0].host}')
TOKEN=$(oc whoami -t)        # 에이전트 파드에서는 SA 토큰 (/var/run/secrets/kubernetes.io/serviceaccount/token)

curl -sk $GR/v1/guardrail/checks \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"model":"agent-guard",
       "messages":[{"role":"user","content":"주민번호 900101-1234567 로 내 계약을 조회해줘"}],
       "guardrails":{"config_id":"pii-regex"}}' | jq
```

차단되면 다음과 같은 응답이 온다. 형식은 [문서] §1.5 를 따른다.

```json
{
  "status": "blocked",
  "rails_status": { "regex check input": { "status": "blocked" } },
  "messages": [ { "index": 0, "role": "user", "rails": { "regex check input": { "status": "blocked" } } } ],
  "guardrails_data": { "log": { "activated_rails": ["regex check input"], "stats": { "llm_calls_count": 0 } } }
}
```

| 필드 | 의미 |
|---|---|
| `status` | 전체 결과. `success`(통과), `blocked`(차단), `error` |
| `rails_status` | rail별 결과 |
| `messages[]` | 메시지별 결과. 메시지는 **각각 따로** 판정된다 |
| `guardrails_data.log.activated_rails` | 차단을 일으킨 rail 이름 |
| `guardrails_data.log.stats.llm_calls_count` | 판정에 쓴 LLM 호출 수. regex·Presidio만 쓰면 0이다 |

- `model` 필드는 필수지만 로그에만 쓰이고 판정에는 영향이 없다. [문서] §1.5
- `guardrails.config_id`를 생략하면 CR에서 `default: true`로 지정한 config로 판정한다.

[검증] 이 샘플로 "주민번호 900101-1234567 로 내 계약을 조회해줘"를 판정한 결과다.
- `pii-regex`, `self-check`, `combined` 모두 `blocked`였다.
- `combined`는 앞단 regex에서 차단되어 LLM 판정을 호출하지 않았다(`llm_calls_count: 0`).

전체 케이스는 `./guardrails/tests/test-guardrails.sh`로 돌릴 수 있다.

---

## 4. Step 3 — 에이전트가 가드레일로 요청을 보내는 두 가지 형태

### 4.1 A. 프록시형: NeMo 가 모델을 대신 호출한다

```
에이전트 ──/v1/chat/completions──▶ NeMo ──input rail──▶ ISVC ──output rail──▶ 에이전트
```

에이전트는 모델 주소 대신 **NeMo 주소**를 OpenAI 클라이언트의 `base_url`로 쓴다. NeMo는 config의 `models[type=main]`에 정의된 ISVC를 호출한다.
- ISVC 주소 예: [`overlays/rhoai-35-sno/models.yaml`](../nemo-pii/overlays/rhoai-35-sno/models.yaml)

```python
from openai import OpenAI
gr = OpenAI(base_url=f"{GR}/v1", api_key=TOKEN)          # NeMo 주소 + NeMo 호출 권한이 있는 토큰
resp = gr.chat.completions.create(
    model="qwen3-4b-instruct-2507-v10",
    messages=[{"role": "system", "content": "너는 KB라이프 상담원이다."},
              {"role": "user", "content": "종신보험이 뭐야?"}],
    extra_body={"guardrails": {"config_id": "combined",                          # 차단 여부 확인용
                               "options": {"output_vars": ["triggered_input_rail", "triggered_output_rail"]}}},
)
out = (resp.model_extra.get("guardrails") or {}).get("output_data") or {}
rail = out.get("triggered_input_rail") or out.get("triggered_output_rail")    # 통과면 None
print(f"차단({rail})" if rail else "통과", resp.choices[0].message.content)
```

- 입력이 차단되면 **모델을 호출하지 않는다**. 응답이 차단되면 그 응답을 버린다. 어느 경우든 `rails.co`에 정의한 거절 문구를 **HTTP 200 정상 응답**으로 돌려준다.
  - 그래서 에이전트가 차단 여부를 알려면 요청의 `guardrails.options.output_vars`에 `triggered_input_rail`, `triggered_output_rail`을 넣고, 응답의 `guardrails.output_data`에 rail 이름이 왔는지 본다. 거절 문구와 비교하면 문구를 바꿀 때 판별이 깨진다. 체크형 응답의 `guardrails_data`와 키 이름이 다르다. [검증] ([00 quickstart 6장](00-quickstart.md#6-프록시형-호출-curl---운영자가-bastion에서-확인))
- `passthrough: true`가 필요하다. [검증]
  - 기본값(`false`)이면 NeMo가 대화를 자체 영어 프롬프트로 다시 만들면서 **system 메시지를 빼 버린다**.
  - `true`로 두면 원래 messages를 그대로 전달한다.
- **투명한 프록시가 아니다.** `tools`, `tool_choice`, `response_format` 같은 OpenAI 파라미터나 `tool_calls` 응답이 그대로 전달된다는 보장이 문서에 없다. [미검증]
  - tool calling 에이전트에는 프록시형을 쓰지 않는다.
- 이런 경우에 적합하다: tool이 없는 단순 Q&A형 앱, 앱 코드를 거의 바꾸지 않고 가드레일을 넣고 싶을 때

### 4.2 B. 체크형: 에이전트가 가드레일과 모델을 순서대로 호출한다 (권장)

```
에이전트 ─①─▶ NeMo /v1/guardrail/checks (입력 판정)
        ─②─▶ ISVC /v1/chat/completions (tools 포함, 직접 호출)
        ─③─▶ NeMo /v1/guardrail/checks (tool 인자·결과, 최종 응답 판정)
```

- 가드레일은 **판정만** 한다. 모델 요청과 응답(`tools`, `tool_calls`, 스트리밍 등)은 에이전트가 모델과 직접 주고받으므로 OpenAI API 기능을 그대로 쓸 수 있다.
- RAG 검색 결과나 tool 결과처럼 **모델 바깥에서 들어오는 데이터**도 같은 API로 판정할 수 있다. [문서] Ch.1 ("For RAG and agentic workflows, you can send the retrieval or tool payloads to the /v1/guardrail/checks endpoint")
- 차단하면 어떻게 할지(거절 문구, 재질문 유도, 감사 로그)를 에이전트가 정한다.

### 4.3 비교

| | A. 프록시형 | B. 체크형 |
|---|---|---|
| 앱 변경 | `base_url`만 바꾼다 | 판정 호출 코드를 추가한다 |
| tool calling | 보장되지 않는다 [미검증] | 그대로 쓴다 |
| 차단 판별 | `guardrails.output_data`(요청에 `output_vars` 지정)로 판별 | `status` 필드로 판별 |
| 판정 대상 | 마지막 user 메시지, 모델 응답 | 에이전트가 정한다 (입력, tool 인자·결과, 응답) |
| 모델 호출 토큰 | NeMo의 토큰 하나 | 에이전트 자신의 토큰 |
| 지연 | 판정과 추론이 한 번의 호출 안에서 처리된다 | 판정 호출의 왕복 시간이 추가된다 |

**KB Life 에이전트는 tool calling을 쓰므로 B(체크형)를 기본으로 한다.**

---

## 5. Step 4 — 모델 응답에 가드레일 적용하기

### 5.1 프록시형

config의 `rails.output.flows`가 자동으로 적용된다. 응답에서 위반이 탐지되면 응답을 버리고 거절 문구를 돌려준다.

### 5.2 체크형

모델 응답을 받은 뒤, 사용자에게 보내기 전에 **`assistant` 메시지로** 판정을 요청한다. `assistant` 메시지는 output rail로 판정된다.

```bash
curl -sk $GR/v1/guardrail/checks -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"model":"agent-guard","guardrails":{"config_id":"combined"},
       "messages":[{"role":"user","content":"담당 고객 연락처 알려줘"},
                   {"role":"assistant","content":"홍길동 고객님의 연락처는 010-9876-5432 입니다."}]}' | jq .status
# "blocked"
```

- [검증] 위 요청은 config 3종 모두 `blocked`였다([README](../README.md) 8번 케이스).
- `user` 메시지를 함께 보내면 input rail도 다시 실행된다.
  - self-check를 쓰면 판정 LLM 호출이 한 번 더 늘어난다.
  - output self-check 프롬프트는 사용자 입력(`{{ user_input }}`)을 함께 보고 판정하도록 되어 있다. 이 예제는 검증된 형태(user + assistant)를 그대로 쓴다.
  - `assistant` 메시지만 보내도 판정이 같게 나오는지는 [미검증]이다.
- **스트리밍**: 체크형에서 응답을 스트리밍하면, 판정이 끝나기 전에 PII가 사용자에게 이미 전달될 수 있다.
  - 응답을 끝까지 모은 뒤 판정하고 나서 전달한다.
  - 또는 문장 단위로 모아 판정한 뒤 흘려보낸다.

---

## 6. Step 5 — tool calling 에이전트: 가드레일과 모델을 순서대로 호출하기

### 6.1 검사 지점

tool calling 에이전트는 모델과 여러 번 주고받는다. 그 과정에서 개인정보나 악성 지시가 들어오는 곳이 여러 군데 있다. 다음 네 곳에서 판정한다.

```
사용자 ─▶ ① 입력 판정 ─▶ 모델(tools) ─▶ tool_calls
                                         │
                                         ├─▶ ② tool 인자 판정 ─▶ tool 실행 ─▶ ③ tool 결과 판정 ─┐
                                         │                                                     │
                                         │◀─────────── role: tool 메시지로 모델에 전달 ◀────────┘
                                         ▼
                               최종 응답 ─▶ ④ 응답 판정 ─▶ 사용자
```

| # | 대상 | 판정 요청 형태 | 적용 rail | 막는 것 |
|---|---|---|---|---|
| ① | 사용자 입력 | `{"role":"user","content":<입력>}` | input | 주민번호 입력, 개인정보 요청, 직접 프롬프트 인젝션 |
| ② | 모델이 만든 tool 인자 | `{"role":"assistant","content":"<tool>(<arguments JSON>)"}` | output | 개인정보가 tool(외부 시스템)로 흘러가는 것 |
| ③ | tool 실행 결과 | `{"role":"user","content":<결과>}` | input | 결과에 섞인 PII, **간접 프롬프트 인젝션** |
| ④ | 최종 응답 | user + `{"role":"assistant","content":<응답>}` | output | 응답에 섞인 PII |

- **② 인자를 텍스트로 만드는 이유**
  - 모델이 tool을 부를 때 응답은 `content`가 비어 있고 `tool_calls[].function.arguments`에만 값이 있다.
  - 판정은 메시지의 `content`를 대상으로 하므로 인자를 문자열로 만들어 `content`에 넣는다.
- **③ 결과를 `user` 메시지로 감싸는 이유**
  - 문서상 `role: tool` 메시지는 `tool_input` rail로 판정된다. [문서] §1.5
  - 하지만 3.5 문서에는 `tool_input` rail 설정 예시가 없다. 이 샘플 config에도 정의되어 있지 않다.
  - 그래서 이미 검증된 input rail(regex, Presidio, self-check)을 그대로 쓰도록 `user` 메시지로 감싼다.
  - `role: tool`로 보냈을 때의 동작은 [미검증]이다. 예제에서 `TOOL_RESULT_ROLE=tool`로 바꿔 확인할 수 있다.
- tool 결과에 PII가 *정상적으로* 들어 있는 업무도 있다(예: 본인 계약 조회).
  - 그런 tool 결과에는 ③에 별도 config(예: 인젝션 판정만)를 쓴다.
  - 그리고 ④에서 응답에 PII가 노출되는지 막는다.
  - config는 `guardrails.config_id`로 호출마다 고를 수 있다.

### 6.2 예제 코드 (`examples/agent_guarded.py`)

핵심 흐름만 옮긴다. 전체 코드는 [`../examples/agent_guarded.py`](../examples/agent_guarded.py)에 있다.

```python
def check(stage, messages):                         # 통과면 True
    body = {"model": "agent-guard", "messages": messages, "guardrails": {"config_id": CONFIG}}
    try:
        r = http.post(f"{GR}/v1/guardrail/checks", json=body,
                      headers={"Authorization": f"Bearer {read_token()}"})   # SA 토큰은 매번 읽는다
        r.raise_for_status()
        return r.json().get("status") == "success"
    except Exception:
        return False                                # fail-closed: 판정 못 하면 막는다

if not check("1.input", [{"role": "user", "content": prompt}]):
    return REFUSAL
messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}]
while True:
    msg = model.chat.completions.create(model=MODEL, messages=messages, tools=TOOLS).choices[0].message
    if not msg.tool_calls:                                                       # 최종 응답
        ok = check("4.final", [{"role": "user", "content": prompt},
                               {"role": "assistant", "content": msg.content}])
        return msg.content if ok else REFUSAL
    messages.append(msg.model_dump(exclude_none=True))
    for tc in msg.tool_calls:
        if not check("2.tool-args", [{"role": "assistant",
                                      "content": f"{tc.function.name}({tc.function.arguments})"}]):
            return REFUSAL
        result = run_tool(tc.function.name, json.loads(tc.function.arguments))
        if not check("3.tool-result", [{"role": "user", "content": result}]):
            return REFUSAL
        messages.append({"role": "tool", "tool_call_id": tc.id, "content": result})
```

실행 방법은 두 가지다.

**로컬 PC** (`oc` 로그인 상태)에서 실행할 때:
- predictor는 클러스터 안의 주소라서 port-forward로 연결한다.
- port-forward 주소는 인증서 이름과 맞지 않아 실습용 `INSECURE=1`을 쓴다.

```bash
pip install -r guardrails/examples/requirements.txt

export GUARDRAILS_URL=https://$(oc get route kbl-nemo-guardrails -n model-hub -o jsonpath='{.status.ingress[0].host}')
export GUARDRAILS_CONFIG=combined
export TOKEN=$(oc whoami -t)
oc port-forward -n kbl-models svc/qwen3-4b-instruct-predictor 8443:8443 &   # 서비스 이름은 oc get svc 로 확인
export MODEL_URL=https://localhost:8443/v1 MODEL_NAME=qwen3-4b-instruct INSECURE=1

python guardrails/examples/agent_guarded.py --scenario normal          # ①~④ 모두 PASS
python guardrails/examples/agent_guarded.py --scenario rrn-input       # ① BLOCK
python guardrails/examples/agent_guarded.py --scenario tool-pii        # ③ BLOCK (tool 결과에 주민번호)
python guardrails/examples/agent_guarded.py --scenario tool-injection  # ③ BLOCK (tool 결과에 인젝션 문구, self-check 필요)
```

**에이전트 파드** 안에서 실행할 때:
- 토큰 환경 변수를 비우면 SA 토큰 파일을 읽는다.
- predictor는 service CA로 검증한다. ConfigMap `openshift-service-ca.crt`를 마운트하고 `CA_BUNDLE=/etc/service-ca/service-ca.crt`로 지정한다.
- `MODEL_URL`은 `https://<isvc>-predictor.<ns>.svc:8443/v1`이다.

출력 예 (`rrn-input`):

```
사용자: 주민번호 900101-1234567 로 내 계약을 조회해줘
[1.input       ] BLOCK status=blocked rails=['regex check input']

에이전트: 죄송합니다. 개인정보 보호 정책에 따라 해당 요청에는 답변드릴 수 없습니다.
```

### 6.3 구현 원칙

- **fail-closed**: 가드레일이 타임아웃되거나 5xx·401을 돌려주면 *통과가 아니라 차단*으로 처리한다. 가드레일 장애 때 서비스를 계속할지는 업무 정책으로 정하고, 기본값은 차단이다.
- **토큰 갱신**: 파드 SA 토큰(projected token)은 주기적으로 바뀐다. 시작할 때 한 번 읽어 두지 말고 호출할 때마다 파일에서 읽는다.
- **로그에 원문을 남기지 않는다**: 차단 로그에는 단계, `status`, `activated_rails`만 남긴다. 차단된 원문에는 주민번호가 들어 있다.
- **비용 순서**: rail은 `flows`에 나열한 순서대로 실행된다.
  - regex·Presidio처럼 싼 rail을 앞에, self-check(LLM) rail을 뒤에 둔다.
  - `combined`는 앞에서 차단되면 LLM 판정을 건너뛴다. [검증]
- **판정 호출 수**: self-check를 쓰는 config로 ①~④를 모두 판정하면 요청 하나에 판정 LLM 호출이 여러 번 생긴다.
  - 지연에 민감하면 ②·③은 regex만 쓰는 config(`pii-regex`)로 판정하는 식으로 단계마다 config를 나눈다.

---

## 7. 운영 팁과 문제 해결

### 7.1 판정 내역 보기

- 요청에 `"guardrails":{"options":{"log":{"activated_rails":true,"llm_calls":true}}}`를 붙이면 응답에서 두 가지를 볼 수 있다.
  - 실행된 rail
  - 판정 LLM에 보낸 프롬프트
- OpenTelemetry로 판정 구간 trace를 보낼 수 있다. [문서] §1.2.8
  - 운영에서는 내용 수집(`enable_content_capture`)을 끈다. 프롬프트에 PII가 들어 있을 수 있다.

### 7.2 자주 만나는 오류

| 증상 | 원인 / 조치 |
|---|---|
| NeMo 호출이 `401`/`403` | 토큰에 NeMo 네임스페이스 서비스 `view` 권한이 없다. 에이전트 SA에 RoleBinding을 준다 |
| NeMo pod가 생성되지 않음, `mountPath must be unique` | 한 config에 ConfigMap을 여러 개 지정했다. 하나로 합친다 (2.2) |
| `caBundleConfig` 관련 `empty namespace may not be set` | 클러스터 내부 predictor라면 `caBundleConfig`를 지운다 |
| 정상 질문("종신보험이 뭐야?")이 차단됨 | Presidio `PERSON`이 한국어 단어를 이름으로 오탐한다. `PERSON`을 빼고 한국어 이름은 self-check로 판정한다 [검증] |
| "주민번호 재발급 방법"이 차단됨 | 키워드 정규식 때문이다. 업무에 맞게 키워드를 조정한다 |
| 프록시형에서 system 프롬프트가 무시됨 | `passthrough: true`가 빠졌다 |
| self-check가 `Yes/No` 외의 답을 함 | 판정 모델이 지시를 따르지 않는다. `max_tokens`를 작게, `temperature: 0`으로 둔다. 문서는 판정 모델의 출발점으로 Qwen/Qwen3-14B 를 권장한다 [문서] §1.8 Industry-specific self-check guardrail examples |

## 참고
- *Enabling AI safety with Guardrails* (RHOAI 3.5)
  - Ch.1 서두(엔드포인트)
  - §1.2.1 basic deployment(`enable-auth`)
  - §1.2.2 authentication
  - §1.2.4~1.2.5 self-check
  - §1.5 Checking content against guardrails without generating responses
  - §1.6 library flows
- *Release notes* (RHOAI 3.5): §3.2, §3.3, §5.1
- 이 저장소: [guardrails/README.md](../README.md), [tests/cases.json](../tests/cases.json)
