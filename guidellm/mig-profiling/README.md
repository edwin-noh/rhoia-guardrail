# B300 MIG 프로파일 비교 측정 키트 (Qwen27B)

같은 Qwen27B(NVFP4)를 `1g.67gb`, `2g.67gb`, 통 GPU 에 하나씩 띄우고, 입력 8k–80k 토큰으로 부하를 줘서
**TTFT·ITL·처리량**을 비교한다. 결과로 "MIG GPU 1장(2g×3 + 1g.67×1) vs 통 GPU 1장"의 처리량을 직접 비교한다.
검토 배경과 권고안: [`rhoai-serving-gitops/DGX_B300_MIG_검토_권고안.md`](../../../rhoai-serving-gitops/DGX_B300_MIG_검토_권고안.md)

> EvalHub·MLflow 없이 GuideLLM CLI 만 쓴다(상위 `guidellm/` 예제와 별개). 고객 DGX B300 에서 실행하는 것을 전제로 한다.
> MIG 동작은 NVIDIA GPU Operator 기준이며 RHOAI 3.5 문서로는 확인되지 않았다(**3.5 미확인**).

## 구성

| 파일 | 하는 일 | 클러스터 |
|---|---|---|
| `kv-estimate.py` | config.json 으로 프로파일별 KV 용량, 동시 요청 상한, Little's law 필요 복제본 수 계산 | 불필요 |
| `manifests/10-qwen27b-bench.yaml` | 측정용 네임스페이스 `kbl-mig-bench` + ISVC 3개 (같은 이미지·인자, GPU 리소스만 다름) | 생성 |
| `collect-kv.sh` | vLLM 기동 로그에서 `GPU KV cache size`, `Maximum concurrency` 추출 (0단계) | 조회 |
| `manifests/20-bench-pod.yaml` | GuideLLM 파드. 대상 × 입력 길이 × 부하를 차례로 실행 | 생성 |
| `compare.py` | 결과 → 비교 표 (Markdown) | 불필요 |

## 절차

**0. 계산 (지금 바로)**
```bash
python3 -I kv-estimate.py --config <qwen27b>/config.json --kv-dtype fp8   # modelcar 이미지의 /models/config.json
```

**1. 준비** — 유지보수 창을 잡는다. 통 GPU 측정에는 MIG 가 꺼진 GPU(6·7) 하나가 비어 있어야 한다.
- `manifests/*.yaml` 의 `<...>` 를 채운다: modelcar digest(운영과 같게), ServingRuntime 이름, guidellm 이미지(폐쇄망이면 사내 레지스트리)
- vLLM 인자를 운영 값과 맞춘다(`--kv-cache-dtype`, `--max-num-batched-tokens` 등). 세 ISVC 에 똑같이 적는다
- 노드에 taint 가 있으면 hardware profile 에 toleration 이 있는지 확인한다(`ops/mig/B300적용점검.md` 1.2 #6)

**2. 모델 기동 + KV 비교 (부하 없음)**
```bash
oc apply -f manifests/10-qwen27b-bench.yaml          # 클러스터 변경
oc get isvc -n kbl-mig-bench -w                      # 3개 Ready 까지
./collect-kv.sh kbl-mig-bench | tee kv.md            # 프로파일별 KV 토큰 수 = 동시 수용 상한
```
이 표만으로도 "2g.67gb 하나에 80k 요청이 몇 건 들어가는가"가 확정된다. 운영 ISVC 에도 쓸 수 있다: `./collect-kv.sh <운영 ns>`

**3. 부하 측정** (기본값 기준 대상 3 × 길이 4 × 부하 4단계, 약 2–3시간)
```bash
oc apply -f manifests/20-bench-pod.yaml
oc logs -f mig-bench -n kbl-mig-bench                # '=== 완료' 가 나오면 끝
oc cp kbl-mig-bench/mig-bench:/results ./results
```
- 단계: 입력 길이마다 `synchronous`(단건 `SYNC_REQUESTS`=8) → `concurrent` `STREAMS`="4 8 16"(각 `MAX_SECONDS`=180초)
- 시간을 줄이려면 파드 env 로 `LENGTHS="50000 80000"`, `STREAMS="4 8"`, `MAX_SECONDS=120` 처럼 줄인다
- 대상은 한 번에 하나만 부하를 받는다(MIG 는 격리되지만 CPU·네트워크 간섭을 피한다)

**4. 비교 표**
```bash
python3 -I compare.py results/ --ttft-slo-s 10 > report.md
```

**5. 정리** (클러스터 변경): `oc delete -f manifests/20-bench-pod.yaml -f manifests/10-qwen27b-bench.yaml`

## 결과 읽는 법

| 보는 값 | 의미 | 예상 경향 |
|---|---|---|
| `sync` 의 TTFT | 요청 1건의 prefill 시간 = 프로파일 연산 크기 차이 | 대략 SM 비례: 통 GPU 1 : 2g 3.5 : 1g 7 (긴 입력일수록 뚜렷) |
| `sync` 의 ITL | 디코드 1토큰 시간 = 메모리 대역폭 | 1g.67·2g.67 는 메모리 조각이 같아 비슷 |
| `collect-kv.sh` 의 KV 토큰 | 동시에 붙잡을 수 있는 컨텍스트 총량 | 통 GPU 1장 > MIG 4개 합 (가중치 4벌) |
| 표 2 의 "통 GPU / MIG" | 같은 GPU 1장으로 SLO 를 지키며 처리하는 req/s 비율 | 1보다 크면 통 GPU 가 유리 |
| 오류·incomplete | KV 부족으로 선점(preemption)되거나 시간 초과 | 80k 에서 MIG 가 먼저 나타날 수 있다 |

## 한계
- 합성 데이터(무작위 프롬프트)라 prefix cache 효과가 없다(최악 조건). 실제 프롬프트로 재려면 `--data kind=json_file,path=...` 로 바꾼다(상위 `guidellm/prepare-prompts.py` 로 비식별 처리).
- 출력은 512 토큰 고정이다. 실제 출력 길이가 정해지면 `OUTPUT_TOKENS` 를 바꾼다.
- GuideLLM CLI 문법은 v0.7.x README 기준이다(`guidellm run --backend kind=...`). 이미지 태그를 바꾸면 `guidellm run --help` 로 확인한다. 실패하면 `results/<대상>/in<길이>/<부하>/stdout.log` 를 본다.
- 이 키트는 테스트 클러스터에서 실행해 보지 않았다(테스트 GPU 가 MIG 를 지원하지 않는다). YAML 파싱, 셸 문법, `compare.py`(합성 결과 파일)까지만 확인했다.
