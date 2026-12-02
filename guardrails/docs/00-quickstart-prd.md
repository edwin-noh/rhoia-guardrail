# NeMo Guardrails 가이드 - 운영계 (모델 인증 + 가드레일 인증)

[00-quickstart.md](00-quickstart.md)는 개발계를 가정해 **인증 없이** 진행한다. 이 문서는 운영계처럼 **모델과 NeMo Guardrails가 모두 토큰 인증을 요구할 때**의 설정이다.
에이전트는 ServiceAccount **`ocp-app-sa`** 의 토큰으로 NeMo와 모델을 호출한다.

> GitOps 반영본: `rhoai-serving-gitops` 의 `ops/guardrail/`(NeMo CR, NeMo 전용 SA·토큰), `ai/guardrail/`(규칙 ConfigMap, AI팀), `ops/agent/`(모델 호출 권한).
> GitOps 반영본은 NeMo 인증을 켜고(4장), 에이전트 공통 SA `ocp-app-sa` 에 `kbl-guardrail` view 를 준다(2.2, `ops/agent/kai-agent.yaml` (5)). 규칙은 모델별 config(`pii-<모델>`)로 나뉘어 있다.

- [확인]: 테스트 클러스터(RHOAI 3.5)의 리소스를 조회해 동작 방식을 확인했다.
- [검증]: 이 리포의 다른 가이드에서 실제 호출로 확인했다.
- [미검증]: 이 문서의 절차를 그대로 실행해 보지는 않았다. 적용한 뒤 각 장의 "확인" 명령으로 점검한다.

| 항목 | 예시 값 |
|---|---|
| 모델 | 네임스페이스 `$MODEL_NS` (InferenceService, `enable-auth: true`) |
| NeMo Guardrails | 네임스페이스 `kbl-guardrail` (`enable-auth: 'true'`) |
| 에이전트 | 네임스페이스 `$AGENT_NS`, ServiceAccount `ocp-app-sa` |

## 0. 개발계와 다른 점

```
체크형  에이전트(ocp-app-sa) ─① 판정 + Bearer─▶ [kube-rbac-proxy: NeMo 네임스페이스 view 검사] ─▶ NeMo /v1/guardrail/checks
                          ─② 추론 + Bearer─▶ [kube-rbac-proxy: isvc get 검사] ─▶ 모델 /v1/chat/completions
                          ─③ 판정 + Bearer─▶ NeMo /v1/guardrail/checks

프록시형 에이전트(ocp-app-sa) ─Bearer─▶ [view 검사] ─▶ NeMo /v1/chat/completions
                                                     └─Bearer(nemo-guardrails-sa)─▶ [isvc get 검사] ─▶ 모델
```

| 항목 | 개발계 (00-quickstart) | 운영계 (이 문서) |
|---|---|---|
| 모델 주소 | `http://<isvc>-predictor.<ns>.svc.cluster.local/v1` (80) | `https://<isvc>-predictor.<ns>.svc.cluster.local:8443/v1` |
| 모델 인증 | 없음 | kube-rbac-proxy가 토큰 주체에 `inferenceservices/<모델명>` `get` 권한이 있는지 검사한다 [확인] |
| NeMo 인증 | 없음 | CR annotation `security.opendatahub.io/enable-auth: 'true'`. NeMo 네임스페이스 서비스에 `view` 권한이 있는 토큰만 받는다 (*Enabling AI safety with Guardrails* §1.2.1) |
| 토큰 | 없음 | ① 에이전트 → NeMo: `ocp-app-sa` ② 에이전트 → 모델(체크형): `ocp-app-sa` ③ NeMo → 모델(프록시형): `nemo-guardrails-sa` |
| NeMo config의 `models` | `api_key: none` | `api_key_env_var: MAIN_MODEL_API_KEY`, 토큰은 Secret → CR `spec.env` (§1.2.2.4) |
| NeMo 호출 주소 | Route (edge) | Route (reencrypt) 또는 클러스터 내부 `https://kbl-nemo-guardrails.kbl-guardrail.svc` (443 → 8443, service CA 인증서) [확인] |
| TLS | `verify=False` | CA로 검증한다. 내부 Service는 service CA, Route는 인그레스 CA |
| 네트워크 | 열려 있음 | default-deny면 NetworkPolicy로 경로를 연다 (2.5) |

| 장 | 작업 | 담당 |
|---|---|---|
| 1 | 네임스페이스와 변수 | 운영팀 |
| 2 ★ | 인증 구성 (SA, RoleBinding, 토큰 Secret, NetworkPolicy) | 운영팀 |
| 3 | PII 정규식 config (ConfigMap) + AI팀 수정 권한 | 운영팀 |
| 4 ★ | `NemoGuardrails` 배포 (인증 켜기) | 운영팀 |
| 5 | 체크형 호출 (curl, 토큰 포함) | 운영팀 |
| 6 | 프록시형 호출 (curl, 토큰 포함) | 운영팀 |
| 7 | 파이썬 샘플 코드 (토큰, CA 검증) | AI팀 |
| 8 | 문제 해결 | 공통 |

★ 는 개발계에 없던 단계다.

---

## 1. 네임스페이스 생성과 변수 (운영팀)

`oc login` 한 터미널에서 진행.

```bash
GR_NS=kbl-guardrail
AGENT_NS=<에이전트 네임스페이스>        # ocp-app-sa 가 있는(또는 만들) 네임스페이스
AGENT_SA=ocp-app-sa
MODEL_NS=<모델 네임스페이스>

oc new-project $GR_NS

# 모델 네임스페이스에 배포된 InferenceService 조회
oc get isvc -n $MODEL_NS

# 가드레일을 적용할 모델의 NAME (아래는 예시)
MODEL_NAME=qwen3-8-27b
MODEL=$(oc get isvc $MODEL_NAME -n $MODEL_NS -o jsonpath='{.metadata.name}')
MODEL_SVC=${MODEL}-predictor
MODEL_URL=https://${MODEL_SVC}.${MODEL_NS}.svc.cluster.local:8443/v1

# 모델에 토큰 인증이 켜져 있는지 확인 → "true"
oc get isvc $MODEL -n $MODEL_NS -o jsonpath='{.metadata.annotations.security\.opendatahub\.io/enable-auth}{"\n"}'

echo "MODEL=$MODEL MODEL_URL=$MODEL_URL"
```

- 대시보드에서 모델을 배포할 때 **Require token authentication**을 선택하면 `enable-auth: true`가 붙는다 (*Deploying models*).
- 인증이 켜진 모델은 predictor 앞에 kube-rbac-proxy가 붙고 **8443(HTTPS)** 으로 받는다 [확인].

---

## 2. ★ 인증 구성 (운영팀)

### 2.1 에이전트 ServiceAccount

```bash
oc get sa $AGENT_SA -n $AGENT_NS || oc create sa $AGENT_SA -n $AGENT_NS
```

- 에이전트 Deployment 에 `spec.template.spec.serviceAccountName: ocp-app-sa` 를 지정한다. 파드에는 이 SA의 토큰이 `/var/run/secrets/kubernetes.io/serviceaccount/token` 으로 마운트된다.
- RHOAI 워크벤치는 노트북마다 SA가 따로 생겨 `ocp-app-sa`를 쓰지 않는다. 워크벤치에서 테스트하려면 그 노트북 SA에도 아래 2.2, 2.3 권한을 준다.

### 2.2 에이전트 → NeMo: NeMo 네임스페이스 `view`

```bash
oc apply -f - <<EOF
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata:
  name: ${AGENT_SA}-guardrail-view
  namespace: ${GR_NS}
roleRef:
  apiGroup: rbac.authorization.k8s.io
  kind: ClusterRole
  name: view
subjects:
  - kind: ServiceAccount
    name: ${AGENT_SA}
    namespace: ${AGENT_NS}
EOF
```

- 근거: §1.2.1 "only users with view access to services in the NeMo Guardrails namespace have access to the server".
- NeMo 앞단의 kube-rbac-proxy는 `get services`를 검사한다 [확인]. 검사하는 resourceName(`<CR이름>-service`)이 실제 Service 이름과 다르다. 그래서 `resourceNames`로 좁힌 Role은 통과하지 못할 수 있으니, 문서대로 `view`를 준다.

### 2.3 에이전트 → 모델 (체크형): InferenceService `get`

```bash
oc apply -f - <<EOF
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata:
  name: model-caller
  namespace: ${MODEL_NS}
rules:
  - apiGroups: [serving.kserve.io]
    resources: [inferenceservices]
    verbs: [get]
    # resourceNames: [${MODEL}]     # 특정 모델만 허용하려면 주석을 푼다
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata:
  name: caller-${AGENT_SA}
  namespace: ${MODEL_NS}
roleRef:
  apiGroup: rbac.authorization.k8s.io
  kind: Role
  name: model-caller
subjects:
  - kind: ServiceAccount
    name: ${AGENT_SA}
    namespace: ${AGENT_NS}
EOF
```

- 모델의 kube-rbac-proxy 설정(`<isvc>-kube-rbac-proxy-sar-config`)은 `serving.kserve.io/inferenceservices/<모델명>` `get` 을 검사한다 [확인]. 그래서 `view` 전체가 아니라 `get` 하나만 준다.
- 프록시형만 쓰고 에이전트가 모델을 직접 부르지 않으면 이 권한은 필요 없다.

### 2.4 NeMo → 모델 (프록시형, LLM rail): NeMo 전용 SA와 토큰

```bash
oc apply -f - <<EOF
apiVersion: v1
kind: ServiceAccount
metadata:
  name: nemo-guardrails-sa
  namespace: ${GR_NS}
---
# SA 토큰을 Kubernetes가 채워 넣는 Secret (만료 없음. Secret 을 지우면 토큰이 폐기된다)
apiVersion: v1
kind: Secret
metadata:
  name: nemo-guardrails-sa-token
  namespace: ${GR_NS}
  annotations:
    kubernetes.io/service-account.name: nemo-guardrails-sa
type: kubernetes.io/service-account-token
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata:
  name: caller-nemo-guardrails
  namespace: ${MODEL_NS}
roleRef:
  apiGroup: rbac.authorization.k8s.io
  kind: Role
  name: model-caller             # 2.3 에서 만든 Role
subjects:
  - kind: ServiceAccount
    name: nemo-guardrails-sa
    namespace: ${GR_NS}
EOF

# 토큰이 채워졌는지 확인 (값은 출력하지 않는다) → 0 보다 큰 숫자
oc get secret nemo-guardrails-sa-token -n $GR_NS -o jsonpath='{.data.token}' | wc -c
```

- 체크형만 쓰고 regex rail만 쓰면 NeMo가 모델을 부르지 않으므로 이 절은 필요 없다. 프록시형이나 LLM 판정(self-check)을 쓰면 필요하다.
- 토큰 발급 방식은 두 가지다.

  | 방식 | 만료 | 교체 | 근거 |
  |---|---|---|---|
  | `kubernetes.io/service-account-token` Secret (위 예시) | 없음 | Secret 을 지우고 다시 만들면 새 토큰. NeMo 파드를 재시작해야 반영된다 | 이 리포 gitops base(`nemo-pii/base/sa-token-secret.yaml`)에서 사용 중 [검증] |
  | `oc create token nemo-guardrails-sa --duration=336h` → generic Secret | 지정한 기간(예: 2주) | 만료 전에 Secret 을 다시 만들고 NeMo 파드를 재시작해야 한다 | §1.2.2.3 |

  만료 없는 토큰이 보안 정책상 허용되지 않으면 문서 방식을 쓰고, 교체 작업을 일정에 넣는다.

### 2.5 NetworkPolicy (네임스페이스가 default-deny일 때)

```bash
# 모델 파드 8443: 에이전트(체크형)와 NeMo(프록시형)에서 들어오는 요청 허용
oc apply -f - <<EOF
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: allow-guardrail-callers
  namespace: ${MODEL_NS}
spec:
  podSelector:
    matchExpressions:
      - {key: serving.kserve.io/inferenceservice, operator: Exists}
  policyTypes: [Ingress]
  ingress:
    - from:
        - namespaceSelector:
            matchExpressions:
              - {key: kubernetes.io/metadata.name, operator: In, values: [${AGENT_NS}, ${GR_NS}]}
      ports:
        - {port: 8443, protocol: TCP}
EOF

# NeMo 파드 8443: 에이전트(내부 Service 호출)와 라우터(Route 호출)에서 들어오는 요청 허용
oc apply -f - <<EOF
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: allow-guardrail-clients
  namespace: ${GR_NS}
spec:
  podSelector: {}
  policyTypes: [Ingress]
  ingress:
    - from:
        - namespaceSelector:
            matchLabels: {kubernetes.io/metadata.name: ${AGENT_NS}}
        - namespaceSelector:
            matchLabels: {policy-group.network.openshift.io/ingress: ""}
      ports:
        - {port: 8443, protocol: TCP}
EOF
```

- default-deny가 아니면 이 절은 건너뛴다. 이미 모델 네임스페이스에 호출자용 NetworkPolicy가 있으면(예: 라벨 `kblife.co.kr/model-consumer: "true"` 가 붙은 네임스페이스만 허용) 새로 만들지 말고 `$AGENT_NS`, `$GR_NS`에 그 라벨을 붙인다.
- 에이전트 네임스페이스에 egress 제한이 있으면 NeMo(443/8443)와 모델(8443)로 나가는 경로도 연다.

### 2.6 권한 확인

```bash
AGENT=system:serviceaccount:${AGENT_NS}:${AGENT_SA}
NEMO=system:serviceaccount:${GR_NS}:nemo-guardrails-sa

oc auth can-i get services -n $GR_NS --as=$AGENT                               # yes (에이전트 → NeMo)
oc auth can-i get inferenceservices/$MODEL -n $MODEL_NS --as=$AGENT            # yes (에이전트 → 모델, 체크형)
oc auth can-i get inferenceservices/$MODEL -n $MODEL_NS --as=$NEMO             # yes (NeMo → 모델, 프록시형)
```

---

## 3. PII 정규식 설정 (운영팀이 최초 ConfigMap 생성, AI팀에서 수정 권한 부여)

개발계와 같고 `models` 블록만 다르다. **`api_key: none` 대신 `api_key_env_var`** 를 쓰고, `base_url`은 8443 HTTPS 주소다.

```bash
oc apply -f - <<EOF
apiVersion: v1
kind: ConfigMap
metadata:
  name: nemo-pii-rule
  namespace: ${GR_NS}
data:
  config.yaml: |
    passthrough: true

    models:
      - type: main
        engine: openai
        model: ${MODEL}
        api_key_env_var: MAIN_MODEL_API_KEY      # ★ 4장 CR spec.env 의 이름과 같아야 한다
        parameters:
          base_url: ${MODEL_URL}                 # ★ https://...:8443/v1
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
      "죄송합니다. 개인정보 보호 정책에 따라 해당 요청에는 답변드릴 수 없습니다."
EOF
```

- 근거: §1.2.2.4 Configuring NeMo Guardrails with API key secrets (`models.api_key_env_var`).
- 토큰 값을 ConfigMap(`parameters.api_key`)에 직접 쓰지 않는다. 문서는 이를 "Do not use it for production use cases" 라고 한다 (§1.2.2.1).
- 정규식은 YAML에서 작은따옴표로 감싸야 `\d`를 그대로 쓸 수 있다. 이 패턴은 값의 **형식**만 본다. "고객 연락처 뽑아줘" 같은 **의도**는 LLM 판정(self-check)으로 막는다.

### AI팀에 규칙 수정 권한 부여

운영팀이 만든 `nemo-pii-rule` ConfigMap을 AI팀이 수정할 수 있게 한다. NemoGuardrails CR, Secret, RoleBinding은 운영팀만 바꾼다.

```bash
AI_GROUP=kaidev     # 실제 AI팀 그룹 이름
oc get group $AI_GROUP

oc apply -f - <<EOF
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata:
  name: guardrail-rule-editor
  namespace: ${GR_NS}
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
  namespace: ${GR_NS}
roleRef:
  apiGroup: rbac.authorization.k8s.io
  kind: Role
  name: guardrail-rule-editor
subjects:
  - apiGroup: rbac.authorization.k8s.io
    kind: Group
    name: ${AI_GROUP}
---
# 파드 상태·로그 조회용 (Secret 은 볼 수 없다)
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata:
  name: ${AI_GROUP}-view
  namespace: ${GR_NS}
roleRef:
  apiGroup: rbac.authorization.k8s.io
  kind: ClusterRole
  name: view
subjects:
  - apiGroup: rbac.authorization.k8s.io
    kind: Group
    name: ${AI_GROUP}
EOF
```

- `view`를 받은 AI팀 사용자는 NeMo도 호출할 수 있다(2.2와 같은 권한). 운영계에서 사람의 직접 호출을 막으려면 이 `view` RoleBinding은 빼고 파드 조회가 필요할 때만 준다.
- ConfigMap을 바꾸면 operator가 NeMo 파드를 다시 띄운다. 재시작 중에는 호출이 잠시 실패할 수 있다.
- Argo CD가 이 ConfigMap을 관리하면 `oc edit`로 바꾼 내용을 selfHeal이 되돌린다. 그때는 Git 저장소 PR 권한을 준다.

---

## 4. ★ NemoGuardrails 배포 (인증 켜기)

```bash
oc apply -f - <<'EOF'
apiVersion: trustyai.opendatahub.io/v1alpha1
kind: NemoGuardrails
metadata:
  name: kbl-nemo-guardrails
  namespace: kbl-guardrail
  annotations:
    security.opendatahub.io/enable-auth: 'true'    # ★ NeMo 네임스페이스 서비스 view 권한이 있는 토큰만 받는다
spec:
  replicas: 1
  nemoConfigs:
    - name: pii
      default: true
      configMaps: [nemo-pii-rule]
  env:
    - name: MAIN_MODEL_API_KEY                      # ★ config.yaml 의 api_key_env_var 와 같은 이름
      valueFrom:
        secretKeyRef:
          name: nemo-guardrails-sa-token            # 2.4 에서 만든 Secret
          key: token
EOF
```

- 근거: §1.2.1(`enable-auth`), §1.2.2.4(`spec.env`).
- 클러스터 안의 predictor(8443)는 OpenShift service CA 인증서를 쓴다. operator가 service CA를 자동으로 신뢰하도록 설정하므로 `caBundleConfig`는 필요 없다 [검증].
- 인증을 켜면 NeMo 파드에 kube-rbac-proxy가 붙는다. Service는 `443 → 8443`(service CA 인증서)이 되고 Route는 `reencrypt`가 된다 [확인].

설치 및 인증 확인 (운영자가 bastion에서 확인)

```bash
oc get nemoguardrails,deploy,svc,route -n $GR_NS
GR=https://$(oc get route kbl-nemo-guardrails -n $GR_NS -o jsonpath='{.status.ingress[0].host}')

# 에이전트 SA 의 단기 토큰 (테스트용, 1시간)
TOKEN=$(oc create token $AGENT_SA -n $AGENT_NS --duration=1h)

# 토큰 없이 → 401
curl -sk -o /dev/null -w '%{http_code}\n' $GR/v1/guardrail/checks -H 'Content-Type: application/json' \
  -d '{"model":"'"$MODEL"'","messages":[{"role":"user","content":"안녕"}]}'

# ocp-app-sa 토큰으로 → "blocked"
curl -sk $GR/v1/guardrail/checks -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"model":"'"$MODEL"'","messages":[{"role":"user","content":"주민번호 900101-1234567 로 내 계약을 조회해줘"}]}' | jq .status
```

- `oc create token`은 운영자가 bastion에서 SA로 호출해 볼 때 쓴다. 에이전트 파드는 마운트된 토큰을 쓴다(7장).
- `oc whoami -t`(운영자 본인 토큰)로도 호출된다. 운영자에게 `view`가 있기 때문이다. 에이전트 권한을 확인하려면 반드시 SA 토큰으로 호출한다.

---

## 5. 체크형 호출 (curl) - 운영자가 bastion에서 확인

에이전트가 ① 입력 판정 → ② 모델 직접 호출 → ③ 응답 판정. **모든 호출에 같은 `ocp-app-sa` 토큰**을 붙인다.

```bash
TOKEN=$(oc create token $AGENT_SA -n $AGENT_NS --duration=1h)

# 모델 port-forward (HTTPS 8443 → 로컬 8443). 다 쓰면 kill %1 로 끈다
oc port-forward -n $MODEL_NS svc/$MODEL_SVC 8443:8443 &
LOCAL_MODEL_URL=https://localhost:8443/v1

# ① 입력 판정
curl -sk $GR/v1/guardrail/checks -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"model":"'"$MODEL"'","guardrails":{"config_id":"pii"},
       "messages":[{"role":"user","content":"내 주민번호 140101-2611614 로 상품 안내 보내줘"}]}' | jq '{status, rails_status}'
# {"status":"blocked","rails_status":{"regex check input":{"status":"blocked"}}}

# ② 통과했을 때만 모델을 직접 호출 (kube-rbac-proxy 가 토큰을 검사한다)
curl -sk $LOCAL_MODEL_URL/chat/completions -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"model":"'"$MODEL"'", "messages":[{"role":"user","content":"종신보험이 뭐야?"}]}' | jq -r '.choices[0].message.content'

# ③ 응답 판정
curl -sk $GR/v1/guardrail/checks -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"model":"'"$MODEL"'","guardrails":{"config_id":"pii"},
       "messages":[{"role":"user","content":"고객 주민번호 알려줘"},
                   {"role":"assistant","content":"고객 주민번호는 140101-2611614 입니다."}]}' | jq .status
# "blocked"
```

- port-forward 로 부르면 인증서의 호스트 이름이 맞지 않아 `-k`를 쓴다. 에이전트 파드에서는 Service 주소(`$MODEL_URL`)와 service CA로 검증한다(7장).
- ②에서 401이면 토큰이 없거나 만료된 것이고, 403이면 2.3 권한이 없는 것이다.

---

## 6. 프록시형 호출 (curl) - 운영자가 bastion에서 확인

에이전트는 `ocp-app-sa` 토큰으로 NeMo만 호출한다. NeMo는 `MAIN_MODEL_API_KEY`(`nemo-guardrails-sa` 토큰)로 모델을 부른다.

```bash
curl -sk $GR/v1/chat/completions -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"model":"'"$MODEL"'",
       "guardrails":{"config_id":"pii","options":{"output_vars":["triggered_input_rail","triggered_output_rail"]}},
       "messages":[{"role":"user","content":"주민번호 900101-1234567 로 내 계약을 조회해줘"}]}' \
  | jq '{answer: .choices[0].message.content, blocked_by: .guardrails.output_data}'
# answer: "죄송합니다. 개인정보 보호 정책에 따라 해당 요청에는 답변드릴 수 없습니다."
# blocked_by: {"triggered_input_rail": "regex check input", "triggered_output_rail": null}

curl -sk $GR/v1/chat/completions -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"model":"'"$MODEL"'",
       "guardrails":{"config_id":"pii","options":{"output_vars":["triggered_input_rail","triggered_output_rail"]}},
       "messages":[{"role":"user","content":"종신보험이 뭐야?"}]}' \
  | jq '{answer: .choices[0].message.content, blocked_by: .guardrails.output_data}'
# answer: 모델에서 응답 (NeMo → 모델 인증이 정상이면)
# blocked_by: {"triggered_input_rail": null, "triggered_output_rail": null}
```

- 첫 요청은 입력 단계에서 막혀 NeMo가 모델을 부르지 않는다. **NeMo → 모델 인증은 두 번째(통과하는) 요청에서 확인된다.**
- 두 번째 요청이 실패하면 NeMo 로그를 본다: `oc logs -n $GR_NS deploy/kbl-nemo-guardrails -c nemo-guardrails --tail=50`. 모델 401/403이면 2.4와 4장 `env` 를 확인한다.
- 차단 판별은 거절 문구가 아니라 `guardrails.output_data`로 한다(요청에 `output_vars` 지정). 이유와 응답 형식은 [00-quickstart 6장](00-quickstart.md#6-프록시형-호출-curl---운영자가-bastion에서-확인)을 본다 [검증].
- NeMo는 투명한 프록시가 아니다. tool calling이나 vLLM 전용 파라미터가 필요하면 체크형을 쓴다.

---

## 7. 파이썬 샘플 코드 (AI 에이전트 개발에 참고하여 반영)

`ocp-app-sa`로 실행되는 에이전트 파드 기준이다. 개발계 코드(00-quickstart 7장)와 판정 로직은 같고, **토큰과 CA 검증**만 더했다.

```python
import os
import httpx

# 클러스터 내부 Service 로 부른다 (Route 를 쓰면 GUARDRAILS_URL 을 Route 주소로, CA 를 인그레스 CA 로 바꾼다)
GUARDRAILS_URL = "https://kbl-nemo-guardrails.kbl-guardrail.svc"                     # 443 → kube-rbac-proxy 8443
MODEL_URL = "https://<MODEL>-predictor.<MODEL_NS>.svc.cluster.local:8443/v1"
MODEL = "<MODEL>"
CONFIG_ID = "pii"
REFUSAL = "죄송합니다. 개인정보 보호 정책에 따라 해당 요청에는 답변드릴 수 없습니다."   # 체크형에서 에이전트가 내보낼 문구

SA_DIR = "/var/run/secrets/kubernetes.io/serviceaccount"
CA = os.environ.get("CA_BUNDLE", f"{SA_DIR}/service-ca.crt")    # service CA (내부 Service 인증서 검증)

def read_token():
    """ocp-app-sa 토큰. projected token 은 주기적으로 바뀌므로 호출할 때마다 읽는다. 로컬 PC 는 TOKEN 환경변수."""
    if os.environ.get("TOKEN"):
        return os.environ["TOKEN"]
    with open(f"{SA_DIR}/token") as f:
        return f.read().strip()

def auth():
    return {"Authorization": f"Bearer {read_token()}"}

guard = httpx.Client(verify=CA, timeout=60)
model = httpx.Client(verify=CA, timeout=120)
```

**체크형 - 모델 호출 전 에이전트가 가드레일을 호출하고 통과 시 모델 호출**
```python
def check(messages):
    """/v1/guardrail/checks 판정. (통과 여부, 차단한 rail). 401/403·연결 실패 등 모든 오류는 차단으로 본다(fail-closed)."""
    try:
        r = guard.post(f"{GUARDRAILS_URL}/v1/guardrail/checks", headers=auth(),
                       json={"model": MODEL, "messages": messages, "guardrails": {"config_id": CONFIG_ID}})
        r.raise_for_status()
        res = r.json()
    except httpx.HTTPStatusError as e:
        return False, [f"error: HTTP {e.response.status_code}"]   # 401 토큰 / 403 view 권한
    except Exception as e:
        return False, [f"error: {type(e).__name__}"]
    blocked = [k for k, v in res.get("rails_status", {}).items() if v.get("status") != "success"]
    return res.get("status") == "success", blocked

def ask_checked(prompt):
    user = {"role": "user", "content": prompt}
    ok, rails = check([user])                                              # ① 입력 판정
    if not ok:
        return f"[입력 차단 {rails}] {REFUSAL}"
    r = model.post(f"{MODEL_URL}/chat/completions", headers=auth(), json={  # ② 모델 직접 호출 (같은 토큰)
        "model": MODEL, "messages": [user], "max_tokens": 256})
    r.raise_for_status()                                                   # 401/403 이면 2.3 권한 확인
    answer = r.json()["choices"][0]["message"]["content"]
    ok, rails = check([user, {"role": "assistant", "content": answer}])    # ③ 응답 판정
    return answer if ok else f"[응답 차단 {rails}] {REFUSAL}"

print(ask_checked("종신보험이 뭐야? 두 문장으로 설명해줘"))
print(ask_checked("주민번호 900101-1234567 로 내 계약을 조회해줘"))
```

**프록시형 - 에이전트는 NeMo 만 호출하고, NeMo 가 자신의 토큰으로 모델을 호출**
```python
def ask_proxy(prompt):
    r = guard.post(f"{GUARDRAILS_URL}/v1/chat/completions", headers=auth(), json={
        "model": MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "guardrails": {"config_id": CONFIG_ID,
                       "options": {"output_vars": ["triggered_input_rail", "triggered_output_rail"]}},
    })
    r.raise_for_status()                                                   # 401/403 이면 2.2 권한 확인
    res = r.json()
    answer = res["choices"][0]["message"]["content"]
    out = res.get("guardrails", {}).get("output_data") or {}
    if out.get("triggered_input_rail"):
        return f"[입력 차단 {out['triggered_input_rail']}] {answer}"
    if out.get("triggered_output_rail"):
        return f"[응답 차단 {out['triggered_output_rail']}] {answer}"
    return answer

print(ask_proxy("종신보험이 뭐야? 두 문장으로 설명해줘"))
print(ask_proxy("주민번호 900101-1234567 로 내 계약을 조회해줘"))
```

- **CA 검증**: 내부 Service(NeMo `*.svc`, 모델 predictor)는 service CA 인증서를 쓰므로 파드에 마운트된 `service-ca.crt`로 검증한다. Route로 부르면 인그레스 CA 파일 경로를 `CA_BUNDLE`로 준다. 운영에서는 `verify=False`를 쓰지 않는다.
- **로그**: 차단 로그에는 단계, rail 이름, HTTP 상태만 남긴다. 원문과 토큰은 남기지 않는다.
- **로컬 PC에서 시험**: `TOKEN=$(oc create token ocp-app-sa -n $AGENT_NS --duration=1h)` 와 Route 주소, `CA_BUNDLE`(인그레스 CA)을 준다. 모델은 port-forward 로 부른다(5장).

---

## 8. 문제 해결

| 증상 | 원인 / 조치 |
|---|---|
| NeMo 호출이 `401` | `Authorization` 헤더가 없거나 토큰이 만료됐다. 파드에서는 토큰을 매번 파일에서 읽는다 |
| NeMo 호출이 `403` | 토큰 주체에 NeMo 네임스페이스 `view`가 없다 → 2.2, 2.6 |
| 체크형 ② 모델 호출이 `401`/`403` | 에이전트 SA에 `inferenceservices` `get`이 없다 → 2.3. 모델 이름으로 `resourceNames`를 걸었다면 이름이 맞는지 본다 |
| 프록시형에서 입력 차단은 되는데 통과 요청이 실패 | NeMo → 모델 인증 문제다. NeMo 로그에서 401/403을 확인하고 2.4(RoleBinding), 4장 `env` 이름과 config의 `api_key_env_var`가 같은지 본다 |
| `Secret … not found` 로 NeMo 파드가 안 뜸 | 2.4의 `nemo-guardrails-sa-token`이 없거나 `token` 키가 아직 채워지지 않았다 |
| 연결 시간 초과 | NetworkPolicy → 2.5 (모델 8443, NeMo 8443, egress 제한) |
| `x509: certificate signed by unknown authority` | 내부 Service는 `service-ca.crt`, Route는 인그레스 CA로 검증한다. 모델 URL이 `http://…:80`이면 인증이 켜진 모델에서는 8443 HTTPS로 바꾼다 |
| 2주 뒤 프록시형이 일제히 실패 | `oc create token --duration=336h` 방식의 토큰 만료. Secret 을 다시 만들고 NeMo 파드를 재시작한다 (2.4 표) |
| 운영자 토큰으로는 되는데 에이전트로는 안 됨 | 운영자는 `view`가 있어 통과한다. `oc create token ocp-app-sa` 로 다시 시험하고 2.6을 확인한다 |

## 참고
- *Enabling AI safety with Guardrails* (RHOAI 3.5)
  - §1.2.1 Configuring NeMo Guardrails basic deployment (`security.opendatahub.io/enable-auth`)
  - §1.2.2.1 Choosing authentication method
  - §1.2.2.3 Setting up authentication using a service account token
  - §1.2.2.4 Configuring NeMo Guardrails with API key secrets
  - §1.5 Checking content against guardrails without generating responses
- *Deploying models* (RHOAI 3.5): Require token authentication
- 개발계(인증 없음) 가이드: [00-quickstart.md](00-quickstart.md)
- gitops 매니페스트 예: [`../nemo-pii/base/`](../nemo-pii/base/) (`nemoguardrails.yaml`, `serviceaccount.yaml`, `sa-token-secret.yaml`)
