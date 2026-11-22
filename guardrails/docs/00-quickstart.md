# NeMo Guardrails 퀵스타트 (체크형 / 프록시형)

이미 설치된 NeMo Guardrails를 에이전트에서 호출하는 가장 짧은 경로를 안내한다. 예시로 주민등록번호가 들어간 요청을 막는다.
배경과 상세 설명은 [01-agent-guardrail-guide.md](01-agent-guardrail-guide.md)를 본다. 근거 문서는 RHOAI 3.5 *Enabling AI safety with Guardrails* 다.

| 항목 | 예시 값 |
|---|---|
| NeMo Guardrails 네임스페이스 | `kbl-guardrail` (`NemoGuardrails` CR `kbl-nemo-guardrails`) |
| 모델 | `kbl-models`의 RawDeployment ISVC `qwen3-1-7b` |
| 에이전트 | 네임스페이스 `kai-agent`, SA `agent` |
| 예제 코드 | [`../examples/quickstart.py`](../examples/quickstart.py) (체크형 1회 + 프록시형 1회), tool calling 버전은 [`../examples/agent_guarded.py`](../examples/agent_guarded.py) |

```
체크형  에이전트 ─① 판정─▶ NeMo /v1/guardrail/checks           (kbl-guardrail)
                ─② 추론─▶ 모델 /v1/chat/completions           (kbl-models, 에이전트가 직접)
                ─③ 판정─▶ NeMo /v1/guardrail/checks

프록시형 에이전트 ─────▶ NeMo /v1/chat/completions ─판정·추론·판정─▶ 모델 (NeMo 파드가 호출)
```

| | 체크형 | 프록시형 |
|---|---|---|
| 모델을 부르는 주체 | 에이전트 | NeMo 파드 |
| 모델 토큰 | 에이전트 자신의 토큰 | NeMo에 넣어 둔 토큰 (4장) |
| NeMo config의 `models` | 없어도 된다 (regex만 쓸 때) | 필요 |
| tool calling | 그대로 쓴다 | 보장되지 않는다. tool calling 에이전트는 체크형을 쓴다 |

---

## 1. 가드레일 config (ConfigMap)

config 하나에 ConfigMap 하나를 쓴다. ConfigMap을 여러 개 지정하면 operator가 같은 경로에 중복 마운트해서 Deployment가 실패한다.

```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: nemo-quickstart
  namespace: kbl-guardrail
data:
  config.yaml: |
    # 프록시형에서 원래 messages(system 포함)를 그대로 모델에 넘긴다
    passthrough: true

    # 프록시형에서 NeMo 가 호출할 모델 (체크형만 쓰면 이 블록은 없어도 된다)
    models:
      - type: main
        engine: openai
        model: qwen3-1-7b
        api_key_env_var: MAIN_MODEL_API_KEY            # CR env 이름과 같아야 한다 (3장)
        parameters:
          # 토큰 인증(enable-auth) 모델: kube-rbac-proxy 8443
          base_url: https://qwen3-1-7b-predictor.kbl-models.svc.cluster.local:8443/v1
          # 인증 없이 배포한 모델: oc get svc qwen3-1-7b-predictor -n kbl-models 로 포트를 확인해 http 로 쓴다
          # base_url: http://qwen3-1-7b-predictor.kbl-models.svc.cluster.local/v1

    rails:
      config:
        regex_detection:
          input:
            patterns: &rrn
              # 주민등록번호 / 외국인등록번호 (YYMMDD-[1-8]XXXXXX)
              - '(?<!\d)\d{2}(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])-?[1-8]\d{6}(?!\d)'
            case_insensitive: true
          output:
            patterns: *rrn
            case_insensitive: true
      input:
        flows: [regex check input]       # user 메시지
      output:
        flows: [regex check output]      # assistant 메시지(모델 응답)
  rails.co: |
    define bot refuse to respond
      "죄송합니다. 개인정보 보호 정책에 따라 해당 요청에는 답변드릴 수 없습니다."
```

`NemoGuardrails` CR에 이 config를 등록한다. 환경변수 `env`는 프록시형에서만 필요하다(3장).

```yaml
apiVersion: trustyai.opendatahub.io/v1alpha1
kind: NemoGuardrails
metadata:
  name: kbl-nemo-guardrails
  namespace: kbl-guardrail
  annotations:
    security.opendatahub.io/enable-auth: 'true'    # 호출자는 kbl-guardrail 서비스 view 권한이 있는 토큰 필요
spec:
  nemoConfigs:
    - name: quickstart                 # 요청의 guardrails.config_id
      default: true
      configMaps: [nemo-quickstart]
  env:
    - name: MAIN_MODEL_API_KEY         # 프록시형: NeMo 가 모델을 부를 때 쓰는 토큰 (4장)
      valueFrom:
        secretKeyRef: {name: model-api-token, key: token}
```

ConfigMap이나 CR을 바꾸면 operator가 NeMo 파드를 다시 띄운다. `oc get nemoguardrails -n kbl-guardrail`의 `PHASE`가 `Ready`인지 확인한다.

---

## 2. 체크형: 에이전트가 NeMo와 모델을 순서대로 호출

### 2.1 권한

| 호출 | 필요한 것 |
|---|---|
| 에이전트 → NeMo | 에이전트 SA에 **`kbl-guardrail` 네임스페이스의 `view`** 권한 (`enable-auth`, *Enabling AI safety with Guardrails* §1.2.1) |
| 에이전트 → 모델 | 에이전트 네임스페이스의 모델 호출자 등록: 라벨 `kblife.co.kr/model-consumer`와 `kbl-models` Role `model-caller`. 기존 `rhoai-serving-gitops/ops/agent/kai-agent.yaml`에 이미 있다 |

```yaml
# 에이전트 SA 가 kbl-guardrail 의 NeMo 를 호출할 수 있게 한다
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata:
  name: guardrail-caller-kai-agent
  namespace: kbl-guardrail
roleRef:
  apiGroup: rbac.authorization.k8s.io
  kind: ClusterRole
  name: view
subjects:
  - kind: ServiceAccount
    name: agent
    namespace: kai-agent
  # 워크벤치 파드는 노트북마다 SA 가 따로 생긴다. 워크벤치에서 실행하려면 네임스페이스의 모든 SA 에 준다
  - apiGroup: rbac.authorization.k8s.io
    kind: Group
    name: system:serviceaccounts:kai-agent
```

### 2.2 kai-agent 워크벤치에서 실행하기

`quickstart.py`는 환경변수 `TOKEN`이 없으면 파드에 마운트된 SA 토큰(`/var/run/secrets/kubernetes.io/serviceaccount/token`)을 쓴다. 워크벤치 터미널에서 다음과 같이 실행한다.

```bash
pip install httpx          # 이미지에 없을 때만 (폐쇄망이면 내부 PyPI 미러 사용)
python quickstart.py
```

| 경로 | 필요한 것 |
|---|---|
| 워크벤치 → NeMo Route | 위 RoleBinding의 그룹 `system:serviceaccounts:kai-agent`. 네임스페이스에 egress 제한이 있으면 router(ingress VIP)로 나가는 443도 연다 |
| 워크벤치 → 모델 8443 | `kai-agent.yaml`에 이미 있다. 라벨 `kblife.co.kr/model-consumer`와 `kbl-models` RoleBinding의 그룹 `system:serviceaccounts:kai-agent` |

권한은 워크벤치 SA 이름으로 확인한다. SA 이름은 `oc get pod <워크벤치 파드> -n kai-agent -o jsonpath='{.spec.serviceAccountName}'`으로 알 수 있다.

```bash
oc auth can-i get services -n kbl-guardrail --as=system:serviceaccount:kai-agent:<워크벤치 SA>        # yes (NeMo)
oc auth can-i get inferenceservices/qwen3-1-7b -n kbl-models --as=system:serviceaccount:kai-agent:<워크벤치 SA>  # yes (모델)
```

### 2.3 호출

```bash
GR=https://$(oc get route kbl-nemo-guardrails -n kbl-guardrail -o jsonpath='{.status.ingress[0].host}')

curl -sk $GR/v1/guardrail/checks -H "Authorization: Bearer $(oc whoami -t)" -H 'Content-Type: application/json' \
  -d '{"model":"qwen3-1-7b","guardrails":{"config_id":"quickstart"},
       "messages":[{"role":"user","content":"주민번호 900101-1234567 로 내 계약을 조회해줘"}]}' | jq .status
# "blocked"
```

- 결과 `status`가 `success`이면 통과, `blocked`이면 차단이다.
- 메시지 `role`에 따라 적용되는 rail이 다르다. `user`는 input rail, `assistant`는 output rail로 판정한다. [문서] §1.5
- **모델 응답 판정**은 `[user, assistant]` 메시지를 같은 API로 보낸다.

Python 코드는 [`../examples/quickstart.py`](../examples/quickstart.py)의 1) 부분이다.

```python
def check(messages):   # /v1/guardrail/checks: 판정만 한다
    r = http.post(f"{GUARDRAILS_URL}/v1/guardrail/checks",
                  json={"model": MODEL, "messages": messages, "guardrails": {"config_id": "quickstart"}})
    return r.json()["status"] == "success"

user = {"role": "user", "content": PROMPT}
if not check([user]):                                            # ① 입력 판정
    print("[체크형] 입력 차단")
else:
    answer = http.post(f"{MODEL_URL}/chat/completions",           # ② 모델 직접 호출
                       json={"model": MODEL, "messages": [user]}).json()["choices"][0]["message"]["content"]
    ok = check([user, {"role": "assistant", "content": answer}])  # ③ 응답 판정
    print("[체크형]", answer if ok else "응답 차단")
```

tool calling 에이전트는 tool 인자와 tool 결과도 같은 방법으로 판정한다. 가드레일 호출이 실패하면 차단한다. 예제는 [`../examples/agent_guarded.py`](../examples/agent_guarded.py)이고, 설명은 [01 가이드 6장](01-agent-guardrail-guide.md#6-step-5--tool-calling-에이전트-가드레일과-모델을-순서대로-호출하기)에 있다.

```bash
export GUARDRAILS_URL=$GR GUARDRAILS_CONFIG=quickstart TOKEN=$(oc whoami -t)
export MODEL_URL=https://qwen3-1-7b-predictor.kbl-models.svc.cluster.local:8443/v1 MODEL_NAME=qwen3-1-7b
python guardrails/examples/agent_guarded.py --scenario rrn-input
```

---

## 3. 프록시형: 에이전트는 NeMo만 호출

에이전트는 모델 대신 NeMo의 `/v1/chat/completions`를 OpenAI 형식으로 호출한다. body에 `guardrails`만 추가한다.
NeMo가 1장 config의 `models[type=main]`으로 모델을 부르므로 다음 두 가지를 준비한다.
- CR `env`의 **`MAIN_MODEL_API_KEY` → Secret `model-api-token`** (4장)
- `kbl-guardrail` → `kbl-models` 네트워크 허용 (4장 방법 B의 라벨)

```bash
curl -sk $GR/v1/chat/completions -H "Authorization: Bearer $(oc whoami -t)" -H 'Content-Type: application/json' \
  -d '{"model":"qwen3-1-7b","guardrails":{"config_id":"quickstart"},
       "messages":[{"role":"user","content":"주민번호 900101-1234567 로 내 계약을 조회해줘"}]}' \
  | jq -r '.choices[0].message.content'
# 죄송합니다. 개인정보 보호 정책에 따라 해당 요청에는 답변드릴 수 없습니다.
```

Python 코드는 [`../examples/quickstart.py`](../examples/quickstart.py)의 2) 부분이다.

```python
r = http.post(f"{GUARDRAILS_URL}/v1/chat/completions",
              json={"model": MODEL, "messages": [user], "guardrails": {"config_id": "quickstart"}})
print("[프록시형]", r.json()["choices"][0]["message"]["content"])   # 차단되면 rails.co 의 거절 문구
```

- **차단을 판별하는 방법**: 차단돼도 HTTP 200에 거절 문구가 담겨 온다. 어떤 rail이 막았는지 보려면 `"guardrails":{"config_id":"quickstart","options":{"log":{"activated_rails":true}}}`로 보내고 응답의 `guardrails_data.log.activated_rails`를 본다.
- **`passthrough: true`가 빠지면** NeMo가 대화를 자체 영어 프롬프트로 다시 만들면서 system 메시지를 뺀다.
- **모델 호출 주체가 NeMo라서** 모델 쪽에서는 모든 요청이 NeMo의 토큰 하나로 보인다. 에이전트별 호출 권한 구분이 사라진다.

---

## 4. 프록시형용 모델 토큰 준비 (`kbl-guardrail`)

NeMo는 모델 토큰을 **환경변수**로 받는다. *Enabling AI safety with Guardrails* §1.2.2 "Configure NeMo Guardrails authentication"에 따라, 토큰을 `kbl-guardrail`의 Secret `model-api-token`에 넣고 CR `env`가 그 Secret을 참조하게 한다.

### 방법 A. 모델 배포 때 만든 토큰을 그대로 쓴다

RHOAI 대시보드에서 모델을 배포할 때 **Require token authentication**을 켰다면, 모델 상세 화면에 토큰이 표시된다. 에이전트가 쓰던 그 토큰을 그대로 Secret에 넣는다. 문서의 "generic token" 방식(§1.2.2.2)이다.

```bash
oc create secret generic model-api-token -n kbl-guardrail --from-literal=token='<대시보드에 표시된 모델 토큰>'
```

- **인증 없이 배포한 모델**: 1장의 `base_url`을 http 주소로 바꾼다. OpenAI 클라이언트는 키 값이 비어 있으면 동작하지 않으므로 Secret에는 아무 값이나 넣는다(예: `none`).
  - KB Life `kbl-models`의 NetworkPolicy는 다른 네임스페이스에서 8443(토큰 인증 포트)만 받는다. 인증 없는 포트(8080)로는 `kbl-guardrail`에서 접근할 수 없다.
- 이 토큰은 모델 네임스페이스의 SA 토큰이다. 대시보드에서 토큰을 지우거나 다시 만들면 Secret도 바꿔야 한다.

### 방법 B. `kbl-guardrail` 자신의 SA 토큰을 쓴다 (KB Life 호출자 등록 방식)

에이전트 네임스페이스를 등록할 때와 같은 방식이다(`rhoai-serving-gitops/ops/agent/README.md`). Ops팀이 `rhoai-serving-gitops/ops/agent/kbl-guardrail.yaml`로 넣으면 Argo CD가 적용한다. 같은 내용이 [`../examples/quickstart.py`](../examples/quickstart.py) 상단 주석에도 있다.

```yaml
# (1) 네트워크: kbl-models 의 ingress NetworkPolicy 가 이 라벨이 있는 네임스페이스만 8443 으로 받는다
#     네임스페이스는 가드레일 쪽 소유 → 라벨만 소유하고, Argo CD 가 지우지 않게 annotation 을 단다
apiVersion: v1
kind: Namespace
metadata:
  name: kbl-guardrail
  annotations:
    argocd.argoproj.io/sync-options: Delete=false,Prune=false
  labels:
    kblife.co.kr/model-consumer: "true"
---
# (2) 권한: kbl-models 의 공용 Role model-caller(ISVC get) 를 kbl-guardrail 의 모든 SA 에 준다
#     kube-rbac-proxy 는 토큰 주체가 해당 ISVC 에 get 권한이 있는지만 확인한다
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata:
  name: caller-kbl-guardrail
  namespace: kbl-models
roleRef:
  apiGroup: rbac.authorization.k8s.io
  kind: Role
  name: model-caller
subjects:
  - apiGroup: rbac.authorization.k8s.io
    kind: Group
    name: system:serviceaccounts:kbl-guardrail
---
# (3) NeMo 가 환경변수로 받을 장기 토큰. SA default 의 토큰이 자동으로 채워진다 (만료 없음, 지우면 재발급)
apiVersion: v1
kind: Secret
metadata:
  name: model-api-token
  namespace: kbl-guardrail
  annotations:
    kubernetes.io/service-account.name: default
type: kubernetes.io/service-account-token
```

적용한 뒤 확인한다.

```bash
oc get ns kbl-guardrail -L kblife.co.kr/model-consumer                                   # true
oc auth can-i get inferenceservices/qwen3-1-7b -n kbl-models \
  --as=system:serviceaccount:kbl-guardrail:default                                      # yes
oc get secret model-api-token -n kbl-guardrail -o jsonpath='{.data.token}' | wc -c       # 0 이 아니면 발급됨
```

| 비교 | 방법 A (모델 토큰 재사용) | 방법 B (kbl-guardrail SA) |
|---|---|---|
| 준비 | Secret 하나 | Ops팀이 YAML 적용 (라벨, RoleBinding, Secret) |
| 호출 주체 구분 | 모델 쪽에서는 에이전트와 NeMo가 같은 토큰으로 보인다 | NeMo 호출이 `kbl-guardrail` SA로 따로 보인다 |
| 해지 | 모델 토큰을 바꾸면 에이전트도 함께 바꿔야 한다 | RoleBinding만 지우면 즉시 403이 된다 |

KB Life 운영에는 **방법 B**를 권장한다.

## 참고
- *Enabling AI safety with Guardrails* (RHOAI 3.5)
  - §1.2.1 Configuring NeMo Guardrails basic deployment
  - §1.2.2 Configure NeMo Guardrails authentication
  - §1.5 Checking content against guardrails without generating responses
- `rhoai-serving-gitops/ops/agent/README.md`: 모델 호출자 등록
- `rhoai-serving-gitops/ops/kbl-models/50-model-callers.yaml`: Role `model-caller`
