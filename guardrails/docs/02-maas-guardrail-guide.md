# MaaS 모델에 가드레일 적용하기

[01-agent-guardrail-guide.md](01-agent-guardrail-guide.md)는 KServe RawDeployment(ISVC) 모델을 기준으로 썼다. 이 문서는 **Models-as-a-Service(MaaS)**로 배포한 모델에 가드레일을 적용할 때 **무엇이 달라지는지**만 다룬다.
가드레일 설정(Step 1)과 판정 확인 방법(Step 2)은 01과 같다.

근거 표기([문서]/[검증]/[미검증])는 01과 같다.

## 요약

| 방식 | 권장 | 내용 |
|---|---|---|
| **체크형** | **권장** | 에이전트가 `/v1/guardrail/checks`로 판정하고, MaaS는 **자기 API 키로 직접** 호출한다. MaaS의 사용자별 인증·한도·사용량 집계가 그대로 유지된다 |
| 프록시형 | 대안 | NeMo의 `main` 모델을 MaaS 게이트웨이로 지정한다. 모든 호출이 **NeMo의 API 키 하나**로 집계된다 |
| 게이트웨이 연동 | 참고만 | MaaS 게이트웨이 단에서 NeMo가 요청·응답을 검사하는 방식이다. **3.5 문서에 설정 절차가 없다 (3.5 미확인)** |

---

## 1. ISVC 와 달라지는 점

| 항목 | ISVC (RawDeployment) | MaaS |
|---|---|---|
| 주소 (`base_url`) | `https://<isvc>-predictor.<ns>.svc:8443/v1` (클러스터 내부) | `https://maas.<apps 도메인>/v1` (MaaS 게이트웨이) |
| 인증 | SA 토큰 (kube-rbac-proxy) | **MaaS API 키** (`Authorization: Bearer sk-oai-...`) |
| `model` 값 | ISVC 이름 | `GET /v1/models`가 돌려주는 `id`. KB Life 구성 예: `publishers/kbl-maas/models/qwen3-4b-instruct` |
| 한도·집계 | 없음 | 구독(subscription)·API 키 단위로 토큰 한도를 걸고 사용량을 집계한다 |
| TLS | OpenShift service CA | Ingress(Route) 인증서 |

- MaaS 호출 방법: [문서] *Govern LLM access with Models-as-a-Service* §2.2.5 Make API calls to models
  - body-based routing(`/v1/chat/completions` + `model` 필드)을 권장한다.
- KB Life 예시: `rhoai-serving-gitops/examples/README.md`

```bash
MAAS=https://maas.<apps 도메인>
curl -sk $MAAS/v1/models -H "Authorization: Bearer $MAAS_API_KEY" | jq -r '.data[].id'
```

---

## 2. 체크형 (권장)

가드레일 호출은 01 Step 5와 **완전히 같다**. 바뀌는 것은 모델 호출의 주소, 키, 모델 이름뿐이다.

```
에이전트 ─①─▶ NeMo /v1/guardrail/checks          (SA 토큰, NeMo ns view 권한)
        ─②─▶ MaaS 게이트웨이 /v1/chat/completions (MaaS API 키, tools 포함)
        ─③─▶ NeMo /v1/guardrail/checks           (tool 인자·결과, 최종 응답)
```

예제 [`../examples/agent_guarded.py`](../examples/agent_guarded.py)는 `TARGET=maas`로 바꾸면 된다.

```bash
export GUARDRAILS_URL=https://$(oc get route kbl-nemo-guardrails -n model-hub -o jsonpath='{.status.ingress[0].host}')
export GUARDRAILS_TOKEN=$(oc whoami -t)        # 가드레일 호출용 (파드에서는 SA 토큰)
export TARGET=maas
export MODEL_URL=https://maas.<apps 도메인>/v1
export MODEL_NAME=publishers/kbl-maas/models/qwen3-4b-instruct
export MAAS_API_KEY=sk-oai-...                 # 모델 호출용
python guardrails/examples/agent_guarded.py --scenario rrn-input
```

- **토큰이 두 개다.**
  - 가드레일(NeMo)은 OpenShift 토큰(SA 토큰)으로 인증한다.
  - MaaS는 MaaS API 키로 인증한다.
  - 에이전트 파드라면 가드레일에는 SA 토큰 파일을 쓰고, MaaS 키는 Secret을 환경 변수로 넣는다.
- 장점
  - MaaS의 사용자·앱별 인증, 토큰 한도, 사용량 집계가 그대로 유지된다.
  - ① 입력 판정에서 차단되면 MaaS를 호출하지 않으므로 **토큰을 쓰지 않는다**.
- MaaS 게이트웨이는 OpenAI Chat Completions 형식으로 `tools` / `tool_calls`를 그대로 주고받는다. tool calling을 쓰려면 모델 쪽 vLLM에 `--enable-auto-tool-choice --tool-call-parser=<파서>`가 있어야 한다.
  - 예: `rhoai-serving-gitops/ai/maas/qwen3-4b-instruct.yaml`

---

## 3. 프록시형 (대안)

NeMo의 `main` 모델을 MaaS 게이트웨이로 지정한다. 에이전트는 NeMo `/v1/chat/completions`만 호출한다. 01의 4.1과 같은 제약이 있다(tool calling 미보장).

```yaml
# models.yaml (overlay)
models:
  - type: main
    engine: openai
    model: publishers/kbl-maas/models/qwen3-4b-instruct     # /v1/models 의 id
    api_key_env_var: MAAS_API_KEY
    parameters:
      base_url: https://maas.<apps 도메인>/v1                # 반드시 /v1 로 끝난다
```

```yaml
# NemoGuardrails CR (발췌)
spec:
  env:
    - name: MAAS_API_KEY
      valueFrom:
        secretKeyRef:
          name: nemo-guardrails-maas-key     # NeMo 전용 MaaS API 키 (sealed-secrets 로 관리)
          key: token
```

`api_key_env_var`로 키를 넘기는 방법 자체는 [문서] §1.2.2.4 Configuring NeMo Guardrails with API key secrets에 있다. MaaS 게이트웨이와 연결한 구성은 [미검증]이다.

단점과 추가 작업은 다음과 같다.

| 항목 | 내용 |
|---|---|
| 사용량 집계 | MaaS는 NeMo의 키 **하나**만 본다. 사용자·에이전트별 토큰 한도와 사용량 집계가 의미를 잃는다. 한도도 NeMo 키 하나에 함께 걸린다 |
| 키 관리 | NeMo 전용 MaaS API 키를 발급·교체하고 Secret으로 관리해야 한다 |
| 네트워크 | NeMo 파드에서 MaaS 게이트웨이(Ingress)로 나가는 egress를 열어야 한다 |
| TLS | NeMo가 Ingress 인증서를 신뢰해야 한다. operator가 자동으로 넣는 CA는 OpenShift service CA와 ODH trusted CA bundle이다. Ingress CA가 그 bundle에 없으면 `caBundleConfig`(`configMapNamespace` 필수)로 추가한다 [미검증] |
| 지연 | 에이전트 → NeMo → Ingress → 게이트웨이 → 모델 순으로 홉이 늘어난다 |

tool이 없는 단순 Q&A 앱이고, 사용자별 집계가 필요 없을 때만 고려한다.

---

## 4. 게이트웨이 연동 (참고, 3.5 미확인)

3.5 MaaS 문서에는 NeMo Guardrails를 **MaaS 게이트웨이에 선택적으로 연동**하는 경우의 제약이 한 줄 나온다. 설정 절차는 없다.

> If you optionally integrate NeMo Guardrails, response guards do not inspect responses in non-OpenAI formats. … use the `openai-chat` apiFormat with translation instead of passthrough.
> — [문서] *Govern LLM access with Models-as-a-Service* §1.21.3.8 Limitations

- 이 방식은 게이트웨이(Envoy)의 외부 처리 플러그인이 요청·응답을 NeMo로 보내 검사하는 구조로 보인다. *Enabling AI safety with Guardrails* §1.3의 IPP `nemo-request-guard` / `nemo-response-guard`가 그 플러그인이다.
  - 다만 **MaaS 게이트웨이에 적용하는 절차, 지원 수준, 차단 응답 형식은 3.5 문서에서 확인되지 않는다.** 그래서 이 가이드에서는 권장하지 않는다.
  - 위 문장에 따르면 response guard는 OpenAI Chat Completions의 `choices`만 검사한다. Anthropic Messages나 OpenAI Responses 형식의 응답은 검사 없이 통과한다.
- 헷갈리기 쉬운 기능으로 **NeMo Guardrails + MCP Gateway** 연동(*Enabling AI safety with Guardrails* §1.3~1.4)이 있다.
  - 이것은 모델 호출이 아니라 **에이전트의 MCP tool 호출**을 게이트웨이에서 검사하는 기능이다.
  - 지원 수준은 **Technology Preview**다.
  - 전제 조건: MCP gateway Operator, Service Mesh `EnvoyFilter`, BBR 플러그인

## 참고
- *Govern LLM access with Models-as-a-Service* (RHOAI 3.5)
  - §2.2.5 Make API calls to models
  - §1.21.3.8 Limitations
- *Enabling AI safety with Guardrails* (RHOAI 3.5)
  - §1.2.2.4 Configuring NeMo Guardrails with API key secrets
  - §1.3~1.4 MCP Gateway (TP)
  - §1.5 Checking content against guardrails without generating responses
- `rhoai-serving-gitops/examples/README.md`: ISVC·MaaS 호출 예
