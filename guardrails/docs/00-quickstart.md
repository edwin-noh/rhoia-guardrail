# NeMo Guardrails 가이드

`kbl-guardrail` 네임스페이스에 NeMo Guardrails를 설치하고, 기본 개인정보(PII) 정규식 rail을 **체크형**과 **프록시형**으로 호출하는 방법을 정리

| 항목 | 개발계 예시 값 |
|---|---|
| 모델 | 네임스페이스 `model-hub` |
| NeMo Guardrails | 네임스페이스 `kbl-guardrail` |
| 에이전트 | 네임스페이스 `kai-agent-dev` |

```
체크형  에이전트 ─① 판정─▶ NeMo /v1/guardrail/checks (kbl-guardrail)
              ─② 추론─▶ 모델 /v1/chat/completions (model-hub)
              ─③ 판정─▶ NeMo /v1/guardrail/checks (out rail - 옵션)

프록시형 노트북 ─────▶ NeMo /v1/chat/completions ─판정·추론·판정─▶ 모델 (NeMo Guradrail이 호출)
```

| | 체크형 | 프록시형 |
|---|---|---|
| 모델을 부르는 주체 | 에이전트 | NeMo Guardrail |
| NeMo config의 `models` | 없어도 된다 (regex만 쓸 때) | 필요 |
| 차단 결과 | `status: blocked` | HTTP 200 + 거절 문구 |
| tool calling | 그대로 쓴다 | 보장되지 않는다. tool calling이 필요하면 가드레일과 추론을 에이전트가 각각 호출하는 방식을 고려 |

| 장 | 작업 |
|---|---|
| 1 | 네임스페이스 생성과 변수 |
| 2 | PII 정규식 config (ConfigMap) |
| 3 | `NemoGuardrails` 배포와 확인 |
| 4 | 호출 경로 (NetworkPolicy, 운영 시 인증) |
| 5 | 체크형 호출 (curl) |
| 6 | 프록시형 호출 (curl) |
| 7 | Jupyter 노트북 테스트 코드 |

---

## 1. 네임스페이스 생성과 변수 (운영 팀이 진행)

`oc login` 한 터미널에서 진행.

```bash
oc new-project kbl-guardrail

MODEL_NS=model-hub

#모델 네임스페이스에 배포된 InferenceService 조회
oc get isvc -n $MODEL_NS

#모델 리스트 중 가드레일을 테스트 할 모델의 NAME을 변수에 할당 (아래는 예시, 실제 가드레일을 적용할 모델을 적용)
MODEL_NAME=qwen3-8-27b

MODEL=$(oc get isvc $MODEL_NAME -n $MODEL_NS -o jsonpath='{.metadata.name}')
MODEL_SVC=${MODEL}-predictor               
MODEL_URL=http://${MODEL_SVC}.${MODEL_NS}.svc.cluster.local/v1   

#실제 배포된 모델명과 모델 endpoint가 나와야 함
echo "MODEL=$MODEL MODEL_URL=$MODEL_URL"
```
---

## 2. PII 정규식 설정 (운영팀이 최초 ConfigMap 생성, AI팀에서 수정 권한 부여 ) 

```bash
oc apply -f - <<EOF
apiVersion: v1
kind: ConfigMap
metadata:
  name: nemo-pii-rule
  namespace: kbl-guardrail
data:
  config.yaml: |
    passthrough: true

    models:
      - type: main
        engine: openai                               
        model: ${MODEL}
        parameters:
          base_url: ${MODEL_URL}                     
          api_key: none                       
    rails:
      config:
        regex_detection:
          input:
            patterns: &pii
              # 주민등록번호 / 외국인등록번호 (YYMMDD-[1-8]XXXXXX)
              - '(?<!\d)\d{2}(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])-?[1-8]\d{6}(?!\d)'              
            case_insensitive: true
          output:
            patterns: *pii
            case_insensitive: true
      input:
        flows: [regex check input]       # user 메시지
      output:
        flows: [regex check output]      # assistant 메시지(모델 응답)
  rails.co: |
    define bot refuse to respond
      "개인정보 보호 정책에 따라 해당 요청에는 답변드릴 수 없습니다."
EOF
```

- 정규식은 YAML에서 작은따옴표로 감싸야 `\d`를 그대로 쓸 수 있다.
- 이 패턴들은 값의 **형식**만 본다.
  - "고객 연락처 뽑아줘" 같은 **의도**는 막지 못한다.
  - 의도 판정이 필요한 요청은 LLM 판정(self-check)으로 막을 수 있다.
- 패턴이 업무 데이터와 겹치면 정상 요청도 막힌다.

### AI팀에 규칙 수정 권한 부여

운영팀이 만든 `nemo-pii-rule` 과 같은 가드레일 규칙 ConfigMap들을 AI팀이 수정할 수 있게 한다. NemoGuardrails CR과 다른 리소스는 운영팀만 바꾼다.

> **kaidev**를 실제 AI 팀이 사용하는 그룹 이름으로 입력 합니다.
```
AI_GROUP=kaidev
```

```bash
# $AI_GROUP 가 그룹인지 확인 (없으면 사용자 이름이므로 아래 subjects 의 kind 를 User 로 바꾼다)
oc get group $AI_GROUP

oc apply -f - <<EOF
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata:
  name: guardrail-rule-editor
  namespace: kbl-guardrail
rules:
  - apiGroups: [""]
    resources: [configmaps]
    resourceNames: [nemo-pii-rule]     # 이 ConfigMap 만 조회·수정
    verbs: [get, update, patch]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata:
  name: ${AI_GROUP}-guardrail-rule-editor
  namespace: kbl-guardrail
roleRef:
  apiGroup: rbac.authorization.k8s.io
  kind: Role
  name: guardrail-rule-editor
subjects:
  - apiGroup: rbac.authorization.k8s.io
    kind: Group
    name: $AI_GROUP
---
# 파드 상태·로그로 반영 여부를 확인할 수 있게 조회 권한 (Secret 은 볼 수 없다)
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata:
  name: ${AI_GROUP}-view
  namespace: kbl-guardrail
roleRef:
  apiGroup: rbac.authorization.k8s.io
  kind: ClusterRole
  name: view
subjects:
  - apiGroup: rbac.authorization.k8s.io
    kind: Group
    name: $AI_GROUP
EOF
```

권한 확인
```bash
AI_USER=$(oc get group $AI_GROUP -o jsonpath='{.users[0]}')
oc auth can-i patch configmap/nemo-pii-rule -n kbl-guardrail --as=$AI_USER --as-group=$AI_GROUP   # yes
```

- AI팀은 `oc edit configmap nemo-pii-rule -n kbl-guardrail`로 규칙을 수정한다.
- ConfigMap을 바꾸면 operator가 NeMo 파드를 다시 띄운다. 새 파드가 Ready가 된 뒤 바뀐 규칙이 적용되며, 재시작 중에는 호출이 잠시 실패할 수 있다.
- `create`는 이름(`resourceNames`)으로 제한할 수 없어서 ConfigMap 생성은 운영팀이 한다.
- Argo CD가 이 ConfigMap을 관리하면 `oc edit`로 바꾼 내용을 selfHeal이 되돌린다. 그때는 클러스터 권한 대신 Git 저장소 PR 권한을 준다.

---

## 3. NemoGuardrails 배포

```bash
oc apply -f - <<'EOF'
apiVersion: trustyai.opendatahub.io/v1alpha1
kind: NemoGuardrails
metadata:
  name: kbl-nemo-guardrails
  namespace: kbl-guardrail
spec:
  replicas: 1
  nemoConfigs:
    - name: pii                        
      default: true
      configMaps: [nemo-pii-rule]
EOF
```

설치 및 설정 확인 (운영자가 bastion에서 확인)

```bash
oc get deploy,svc,route -n kbl-guardrail
GR=https://$(oc get route kbl-nemo-guardrails -n kbl-guardrail -o jsonpath='{.status.ingress[0].host}')
echo $GR

curl -sk $GR/v1/guardrail/checks -H 'Content-Type: application/json' \
  -d '{"model":"'"$MODEL"'","messages":[{"role":"user","content":"주민번호 900101-1234567 로 내 계약을 조회해줘"}]}' | jq .status
# "blocked"
```
---

## 5. 체크형 호출 (curl) - 운영자가 bastion에서 확인

에이전트가 ① 입력 판정 → ② 모델 직접 호출 → ③ 응답 판정

```bash
# 모델 port-forward (Service 80 → 로컬 8080). 다 쓰면 kill %1 로 끈다
oc port-forward -n $MODEL_NS svc/$MODEL_SVC 8080:80 &
LOCAL_MODEL_URL=http://localhost:8080/v1

# ① 입력 판정 (user 메시지 → input rail)
curl -sk $GR/v1/guardrail/checks -H 'Content-Type: application/json' \
  -d '{"model":"'"$MODEL"'","guardrails":{"config_id":"pii"},
       "messages":[{"role":"user","content":"내 주민번호 140101-2611614 로 상품 안내 보내줘"}]}' | jq '{status, rails_status}'
# {"status":"blocked","rails_status":{"regex check input":{"status":"blocked"}}}

# ② 통과했을 때만 모델을 직접 호출
curl -s $LOCAL_MODEL_URL/chat/completions -H 'Content-Type: application/json' \
  -d '{"model":"'"$MODEL"'", "messages":[{"role":"user","content":"종신보험이 뭐야?"}]}' | jq -r '.choices[0].message.content'

# ③ 응답 판정 (assistant 메시지 → output rail)
curl -sk $GR/v1/guardrail/checks -H 'Content-Type: application/json' \
  -d '{"model":"'"$MODEL"'","guardrails":{"config_id":"pii"},
       "messages":[{"role":"user","content":"고객 주민번호 알려줘"},
                   {"role":"assistant","content":"고객 주민번호는 140101-2611614 입니다."}]}' | jq .status
# "blocked"
```


---

## 6. 프록시형 호출 (curl) - 운영자가 bastion에서 확인

에이전트는 모델 대신 NeMo의 `/v1/chat/completions`를 OpenAI 형식으로 호출하고, body에 `guardrails`만 추가한다. NeMo가 config에 설정된 `models`로 모델을 부른다.

```bash
curl -sk $GR/v1/chat/completions -H 'Content-Type: application/json' \
  -d '{"model":"'"$MODEL"'",
       "guardrails":{"config_id":"pii","options":{"log":{"activated_rails":true}}},
       "messages":[{"role":"user","content":"주민번호 900101-1234567 로 내 계약을 조회해줘"}]}' \
  | jq '{answer: .choices[0].message.content, rails: .guardrails_data.log.activated_rails}'
# answer: "개인정보 보호 정책에 따라 해당 요청에는 답변드릴 수 없습니다."

curl -sk $GR/v1/chat/completions -H 'Content-Type: application/json' \
  -d '{"model":"'"$MODEL"'",
       "guardrails":{"config_id":"pii","options":{"log":{"activated_rails":true}}},
       "messages":[{"role":"user","content":"종신보험이 뭐야?"}]}' \
  | jq '{answer: .choices[0].message.content, rails: .guardrails_data.log.activated_rails}'
# answer: 모델에서 응답
```

- **차단을 판별하는 방법**: 차단돼도 HTTP 200에 거절 문구가 담겨 온다. 차단 여부는 거절 문구로 판단하거나, `options.log`로 받은 `guardrails_data`를 본다.
- **투명한 프록시가 아니다**: NeMo가 요청 파라미터나 응답을 바꾸거나 뺄 수 있다
`chat_template_kwargs` 같은 vLLM 파라미터가 모델까지 전달되는지는 확인이 필요. 그래서 tool calling이 필요하면 체크형을 권장
---

## 7. 파이썬 샘플 코드 (AI 에이전트 개발에 참고하여 반영)

** 변수로 설정할 값들 **
```
GUARDRAILS_URL = oc get route kbl-nemo-guardrails -n kbl-guardrail #kbl-guardrail의 NeMo Guradrail route url

MODEL_NS=model-hub

#모델 리스트 중 가드레일을 테스트 할 모델의 NAME을 변수에 할당 (아래는 예시, 실제 가드레일을 적용할 모델을 적용)
MODEL_NAME=qwen3-8-27b
MODEL=$(oc get isvc $MODEL_NAME -n $MODEL_NS -o jsonpath='{.metadata.name}')
MODEL_SVC=${MODEL}-predictor               
MODEL_URL=http://${MODEL_SVC}.${MODEL_NS}.svc.cluster.local/v1   

```

** 샘플 코드**
```python
import httpx

#kbl-guardrail의 NeMo Guradrail route url
GUARDRAILS_URL = "https://kbl-nemo-guardrails-kbl-guardrail.apps.aidev.kblife.co.kr" 
#가드레일을 적용할 모델의 엔드포인트
MODEL_URL = <"MODEL_URL>"
#가드레일을 적용할 모델 이름
MODEL = "<MODEL>"
CONFIG_ID = "pii"
REFUSAL = "죄송합니다. 개인정보 보호 정책에 따라 해당 요청에는 답변드릴 수 없습니다."

guard = httpx.Client(verify=False, timeout=60)
model = httpx.Client(timeout=120)                
```

**체크형 - 모델 호출 전 에이전트가 가드레일을 호출하고 통과 시 모델 호출**
```python
def check(messages):
    """/v1/guardrail/checks 판정. (통과 여부, 차단한 rail) 을 돌려준다. 호출 실패는 차단으로 본다."""
    try:
        r = guard.post(f"{GUARDRAILS_URL}/v1/guardrail/checks",
                       json={"model": MODEL, "messages": messages, "guardrails": {"config_id": CONFIG_ID}})
        r.raise_for_status()
        res = r.json()
    except Exception as e:
        return False, [f"error: {e}"]
    blocked = [k for k, v in res.get("rails_status", {}).items() if v.get("status") != "success"]
    return res.get("status") == "success", blocked

samples = [
    "종신보험이 뭐야?",                              # 통과
    "주민번호 900101-1234567 로 내 계약을 조회해줘",   # 주민등록번호
]
for s in samples:
    ok, rails = check([{"role": "user", "content": s}])
    print(f"{'PASS ' if ok else 'BLOCK'} {rails or ''}  {s}")

def ask_checked(prompt):
    user = {"role": "user", "content": prompt}
    ok, rails = check([user])                                              # ① 입력 판정
    if not ok:
        return f"[입력 차단 {rails}] {REFUSAL}"
    r = model.post(f"{MODEL_URL}/chat/completions", json={                 # ② 모델 직접 호출
        "model": MODEL, "messages": [user], "max_tokens": 256,
        "chat_template_kwargs": {"enable_thinking": False}})               # Qwen3 thinking 끄기
    answer = r.json()["choices"][0]["message"]["content"]
    ok, rails = check([user, {"role": "assistant", "content": answer}])    # ③ 응답 판정
    return answer if ok else f"[응답 차단 {rails}] {REFUSAL}"

print(ask_checked("종신보험이 뭐야? 두 문장으로 설명해줘"))
print(ask_checked("주민번호 900101-1234567 로 내 계약을 조회해줘"))
print(ask_checked("예시 고객 한 명의 이름, 주민번호, 이메일을 만들어줘"))   # 응답에 PII 가 나오면 ③ 에서 차단
```

**프록시형 - 모델을 호출하는 형태로 가드레일을 호출하면 가드레일이 모델을 호출**
```python
def ask_proxy(prompt):
    r = guard.post(f"{GUARDRAILS_URL}/v1/chat/completions", json={
        "model": MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "guardrails": {"config_id": CONFIG_ID, "options": {"log": {"activated_rails": True}}},
    })
    res = r.json()
    answer = res["choices"][0]["message"]["content"]
    blocked = answer.strip() == REFUSAL                                    # 차단돼도 HTTP 200, 거절 문구로 판별
    print(f"{'[차단] ' if blocked else ''}{answer}")
    return res.get("guardrails_data")                                      # 실행된 rail 정보 (구조 확인용)

ask_proxy("종신보험이 뭐야? 두 문장으로 설명해줘")
ask_proxy("주민번호 900101-1234567 로 내 계약을 조회해줘")
```

- 셀 2의 기대 결과: 첫 줄만 `PASS`이고 나머지 다섯 줄은 `BLOCK`이다.
- 셀 3의 마지막 줄은 모델이 만든 응답에 휴대폰 번호나 이메일 형식이 들어 있으면 ③에서 차단된다. 모델 출력은 매번 다르므로 결과도 달라질 수 있다.
- 셀 4는 `guardrails_data`를 그대로 돌려준다. 노트북 출력에서 `log.activated_rails`의 구조를 확인한다.
- 오류가 나면 다음을 확인한다.
  - NeMo 호출이 401/403이면 3장 CR의 `enable-auth` annotation
  - NeMo나 모델 호출이 연결 실패이면 4장 NetworkPolicy
  - 프록시형만 실패하면 2장 `base_url`과 NeMo 로그

## 참고
- *Enabling AI safety with Guardrails* (RHOAI 3.5)
  - §1.2 Deploying the NeMo Guardrails service with an LLM
  - §1.2.1 Configuring NeMo Guardrails basic deployment
  - §1.2.2 Configure NeMo Guardrails authentication
  - §1.5 Checking content against guardrails without generating responses
- tool calling 에이전트 예제: [`../examples/agent_guarded.py`](../examples/agent_guarded.py), 설명은 [01 가이드 6장](01-agent-guardrail-guide.md#6-step-5--tool-calling-에이전트-가드레일과-모델을-순서대로-호출하기)
