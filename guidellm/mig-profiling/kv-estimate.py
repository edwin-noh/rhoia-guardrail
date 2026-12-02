#!/usr/bin/env python3
"""MIG 프로파일별 KV 캐시 용량과 필요 복제본 수를 손으로 계산한다 (클러스터 불필요).

  python3 -I kv-estimate.py --config config.json            # 실제 모델 config.json
  python3 -I kv-estimate.py --preset dense                  # config 가 없을 때 가정값
  python3 -I kv-estimate.py --preset hybrid --kv-dtype bf16

계산식
  KV 공간 = 프로파일 메모리 × gpu_memory_utilization − 가중치 − 비KV 여유분(activation, CUDA graph)
  토큰당 KV = 2(K,V) × full-attention 층 수 × KV head 수 × head_dim × dtype 바이트
  동시 요청 상한 = KV 공간 / (토큰당 KV × 요청 길이)
  필요 동시 처리 = 초당 요청 × 요청 처리 시간 (Little's law)

이 값은 '상한'이다. 실제 수치는 vLLM 기동 로그의 'GPU KV cache size' 로 확인한다 (collect-kv.sh).
linear attention(hybrid) 층의 상태는 요청마다 고정 크기라 여기서는 빼고 계산한다.
"""
import argparse
import json
import math
import sys

GIB = 1024 ** 3
KIB = 1024

# B300 288GB: 메모리 8조각(약 33.5GiB), SM 7조각. 프로파일 이름의 숫자는 GiB 에 가깝다.
# 실제 값은 nvidia-smi mig -lgip 의 메모리로 바꾼다.
PROFILES = {
    "1g.34gb": {"mem": 33.5, "sm": 1 / 7},
    "1g.67gb": {"mem": 67.0, "sm": 1 / 7},
    "2g.67gb": {"mem": 67.0, "sm": 2 / 7},
    "full":    {"mem": 268.0, "sm": 7 / 7},
}

# config.json 이 없을 때 쓰는 가정값. 모델이 확정되면 --config 로 바꾼다.
PRESETS = {
    # Qwen3-32B 급 dense: 64층 전부 full attention, GQA KV head 8, head_dim 128
    "dense":  {"full_layers": 64, "kv_heads": 8, "head_dim": 128},
    # hybrid(linear 3 : full 1) 가정: full attention 16층, KV head 4, head_dim 256
    "hybrid": {"full_layers": 16, "kv_heads": 4, "head_dim": 256},
}

DTYPE_BYTES = {"fp8": 1, "bf16": 2, "fp16": 2}


def from_config(path: str) -> dict:
    with open(path) as f:
        cfg = json.load(f)
    c = cfg.get("text_config") or cfg  # VL 모델은 text_config 아래에 있다
    layers = c["num_hidden_layers"]
    heads = c["num_attention_heads"]
    kv_heads = c.get("num_key_value_heads", heads)
    head_dim = c.get("head_dim") or c["hidden_size"] // heads
    full = layers
    if isinstance(c.get("layer_types"), list):
        full = sum(1 for t in c["layer_types"] if "full" in str(t) or t == "attention")
    elif c.get("full_attention_interval"):
        full = layers // int(c["full_attention_interval"])
    return {"full_layers": full, "kv_heads": kv_heads, "head_dim": head_dim,
            "_note": f"{path}: layers={layers}, full_attention={full}, kv_heads={kv_heads}, head_dim={head_dim}"}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--config", help="모델 config.json 경로")
    src.add_argument("--preset", choices=PRESETS, help="config 가 없을 때 가정값")
    ap.add_argument("--kv-dtype", choices=DTYPE_BYTES, default="fp8", help="vLLM --kv-cache-dtype (기본 fp8)")
    ap.add_argument("--weights-gib", type=float, default=18.0,
                    help="인스턴스당 가중치 GiB. NVFP4 27B ≈ 15 + bf16 임베딩·lm_head·vision ≈ 18 (기동 로그 'Model loading took' 로 바꾼다)")
    ap.add_argument("--overhead-gib", type=float, default=4.0,
                    help="인스턴스당 비KV 여유분(activation, CUDA graph). 통 GPU 는 x1.5 로 본다")
    ap.add_argument("--util", type=float, default=0.90, help="vLLM --gpu-memory-utilization")
    ap.add_argument("--lengths", default="8000,32000,50000,80000", help="요청당 입력+출력 토큰")
    # Little's law (고객 10/29 가정 기본값)
    ap.add_argument("--monthly", type=float, default=2_260_000, help="월 요청 수")
    ap.add_argument("--days", type=float, default=22, help="월 영업일")
    ap.add_argument("--hours", type=float, default=8, help="일 운영 시간(요청이 몰리는 시간)")
    ap.add_argument("--peak", type=float, default=1.0, help="운영 시간 평균 대비 피크 배수")
    ap.add_argument("--latency-s", type=float, default=120, help="요청당 처리 시간(초). 2분은 고객 가정값(실측 아님)")
    ap.add_argument("--avg-input", type=float, default=50000, help="평균 입력 토큰 (prefill 수요 계산용)")
    a = ap.parse_args()

    m = from_config(a.config) if a.config else dict(PRESETS[a.preset], _note=f"preset={a.preset} (가정값)")
    per_tok = 2 * m["full_layers"] * m["kv_heads"] * m["head_dim"] * DTYPE_BYTES[a.kv_dtype]
    lengths = [int(x) for x in a.lengths.split(",")]

    print(f"# 모델: {m['_note']}")
    print(f"# 토큰당 KV: {per_tok / KIB:.0f} KiB ({a.kv_dtype}), 가중치 {a.weights_gib} GiB, util {a.util}\n")
    hdr = ["프로파일", "SM", "KV 공간(GiB)", "KV 토큰"] + [f"동시@{n // 1000}k" for n in lengths]
    print("| " + " | ".join(hdr) + " |")
    print("|" + "---|" * len(hdr))
    kv = {}
    for name, p in PROFILES.items():
        ovh = a.overhead_gib * (1.5 if name == "full" else 1.0)
        space = p["mem"] * a.util - a.weights_gib - ovh
        kv[name] = max(space, 0)
        toks = kv[name] * GIB / per_tok
        row = [name, f"{p['sm'] * 7:.0f}/7", f"{kv[name]:.1f}", f"{toks / 1e3:,.0f}k"]
        row += [f"{toks / n:.1f}" for n in lengths]
        print("| " + " | ".join(row) + " |")

    # GPU 1장 기준 비교: 현재 GPU2-5 한 장 = 2g.67gb x3 + 1g.67gb x1
    mig_gpu = 3 * kv["2g.67gb"] + kv["1g.67gb"]
    print(f"\n# GPU 1장 KV 합계: MIG(2g.67gb x3 + 1g.67gb x1) {mig_gpu:.0f} GiB vs 통 GPU {kv['full']:.0f} GiB "
          f"→ MIG 가 {(1 - mig_gpu / kv['full']) * 100:.0f}% 적다 (가중치 4벌 + 여유분 4배)")

    # Little's law
    secs = a.days * a.hours * 3600
    rps = a.monthly / secs * a.peak
    conc = rps * a.latency_s
    print(f"\n# Little's law: 월 {a.monthly:,.0f}건 / ({a.days:g}일 x {a.hours:g}h) x 피크 {a.peak:g}"
          f" = {rps:.2f} req/s, 처리 {a.latency_s:g}s → 동시 {conc:.0f}건")
    print(f"#   prefill 수요 ≈ {rps * a.avg_input / 1e3:,.0f}k 입력 토큰/s (평균 입력 {a.avg_input:,.0f})")
    for n in lengths:
        cap = {k: kv[k] * GIB / per_tok / n for k in ("2g.67gb", "full")}
        print(f"#   요청 {n // 1000}k 토큰: 필요 복제본 2g.67gb {math.ceil(conc / cap['2g.67gb']) if cap['2g.67gb'] else '-'}개"
              f" / 통 GPU {math.ceil(conc / cap['full']) if cap['full'] else '-'}개 (KV 상한만 본 값, 연산 한계는 실측)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
