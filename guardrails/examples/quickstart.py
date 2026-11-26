"""NeMo Guardrails 최소 예제: 체크형 1회 + 프록시형 1회
실행: kai-agent 워크벤치에서 `python quickstart.py` (SA 토큰 자동 사용) / 로컬 PC 에서 `TOKEN=$(oc whoami -t) python quickstart.py`
가이드: guardrails/docs/00-quickstart.md

토큰 하나로 두 곳을 호출한다. 워크벤치 파드는 노트북마다 SA 가 따로 생기므로, 권한은 그룹 system:serviceaccounts:kai-agent 에 준다.
  - NeMo (kbl-guardrail)  : 토큰 주체가 kbl-guardrail 네임스페이스 서비스에 view 권한이 있어야 한다 (enable-auth)
  - 모델 (kbl-models)     : 체크형에서 에이전트가 직접 호출. 토큰 주체가 ISVC 에 get 권한이 있어야 한다 (kube-rbac-proxy)
                            인증 없이 배포한 모델이면 Authorization 헤더는 무시된다

프록시형은 NeMo 파드가 모델을 호출하므로, NeMo 가 쓸 모델 토큰을 kbl-guardrail 에 준비해 둔다.
  방법 A) RHOAI 대시보드에서 모델 배포 시 만든 토큰을 그대로 Secret 으로 넣는다
          oc create secret generic model-api-token -n kbl-guardrail --from-literal=token=<대시보드에 표시된 토큰>
  방법 B) kbl-guardrail 네임스페이스 자신의 SA 토큰을 쓴다 (아래 YAML 을 Ops 가 적용)
    # (1) 네트워크: kbl-models 의 ingress NetworkPolicy 가 이 라벨이 있는 네임스페이스만 8443 으로 받는다
    apiVersion: v1
    kind: Namespace
    metadata:
      name: kbl-guardrail
      annotations:
        argocd.argoproj.io/sync-options: Delete=false,Prune=false   # Argo CD 로 관리할 때 네임스페이스를 지우지 않게
      labels:
        kblife.co.kr/model-consumer: "true"
    ---
    # (2) 권한: kbl-models 의 Role model-caller(ISVC get) 를 kbl-guardrail 의 모든 SA 에 준다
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
    # (3) NeMo 가 환경변수로 받을 장기 토큰 (SA default 의 토큰. 지우면 재발급된다)
    apiVersion: v1
    kind: Secret
    metadata:
      name: model-api-token
      namespace: kbl-guardrail
      annotations:
        kubernetes.io/service-account.name: default
    type: kubernetes.io/service-account-token
  두 방법 모두 NemoGuardrails CR 의 env MAIN_MODEL_API_KEY 가 Secret model-api-token 의 token 을 참조한다.
"""
import os
import httpx

GUARDRAILS_URL = "https://kbl-nemo-guardrails-kbl-guardrail.apps.rhoai-35.edwin.home"  # oc get route -n kbl-guardrail
MODEL_URL = "https://qwen3-1-7b-predictor.kbl-models.svc.cluster.local:8443/v1"        # ISVC predictor
MODEL = "qwen3-1-7b"
PROMPT = "주민번호 900101-1234567 로 내 계약을 조회해줘"

# 워크벤치·에이전트 파드: 마운트된 SA 토큰을 쓴다. 로컬 PC: TOKEN=$(oc whoami -t)
SA_TOKEN = "/var/run/secrets/kubernetes.io/serviceaccount/token"
TOKEN = os.environ.get("TOKEN") or open(SA_TOKEN).read().strip()

http = httpx.Client(verify=False, timeout=120,   # 실습용. 운영에서는 CA 파일 경로를 준다
                    headers={"Authorization": f"Bearer {TOKEN}"})
guard = {"config_id": "quickstart"}              # NemoGuardrails CR 의 nemoConfigs[].name


def check(messages):  # /v1/guardrail/checks: 판정만 한다
    r = http.post(f"{GUARDRAILS_URL}/v1/guardrail/checks",
                  json={"model": MODEL, "messages": messages, "guardrails": guard})
    return r.json()["status"] == "success"


# 1) 체크형: 입력 판정 -> 모델 직접 호출 -> 응답 판정
user = {"role": "user", "content": PROMPT}
if not check([user]):
    print("[체크형] 입력 차단")
else:
    answer = http.post(f"{MODEL_URL}/chat/completions", json={"model": MODEL, "messages": [user]}
                       ).json()["choices"][0]["message"]["content"]
    ok = check([user, {"role": "assistant", "content": answer}])
    print("[체크형]", answer if ok else "응답 차단")

# 2) 프록시형: NeMo 가 입력 판정 -> 모델 호출 -> 응답 판정을 한 번에 한다
#    차단돼도 HTTP 200 이다. 차단 여부는 거절 문구가 아니라 output_vars 로 받은 rail 이름으로 판별한다
r = http.post(f"{GUARDRAILS_URL}/v1/chat/completions",
              json={"model": MODEL, "messages": [user],
                    "guardrails": {**guard, "options": {
                        "output_vars": ["triggered_input_rail", "triggered_output_rail"]}}})
res = r.json()
out = res.get("guardrails", {}).get("output_data") or {}
rail = out.get("triggered_input_rail") or out.get("triggered_output_rail")
print("[프록시형]", f"차단({rail})" if rail else "통과", res["choices"][0]["message"]["content"])
