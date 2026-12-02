#!/usr/bin/env python3
"""bench 결과(results/<대상>/in<길이>/<부하>/benchmarks.json) → 프로파일 비교 표 (Markdown).

  python3 -I compare.py results/ [--ttft-slo-s 10] > report.md

표 1: 대상·입력 길이·부하별 TTFT p50/p95, ITL 평균, E2E p95, req/s, 출력 tok/s, 오류
표 2: 'TTFT p95 ≤ SLO' 를 지킨 가장 높은 부하의 req/s 와 GPU 1장 기준 환산
      GPU2-5 한 장 = 2g.67gb x3 + 1g.67gb x1  vs  통 GPU x1
지표 이름은 GuideLLM benchmarks.json 의 metrics.<이름>.successful 을 읽는다 (../report.py 의 dist()/pct() 와 같은 방식).
"""
import argparse
import json
import re
import sys
from pathlib import Path

# GPU 1장에 들어가는 인스턴스 수 (현재 GPU2-5 구성)
PER_GPU = {"mig-2g67": 3, "mig-1g67": 1, "full": 1}


def dist(metrics: dict, name: str) -> dict:
    return (metrics.get(name) or {}).get("successful") or {}


def pct(d: dict, p: str):
    return (d.get("percentiles") or {}).get(p)


def extract(b: dict) -> dict:
    m = b.get("metrics") or {}
    ttft, itl, e2e = dist(m, "time_to_first_token_ms"), dist(m, "inter_token_latency_ms"), dist(m, "request_latency")
    tot = m.get("request_totals") or {}
    ok, err = tot.get("successful") or 0, tot.get("errored") or 0
    return {
        "ttft_p50": pct(ttft, "p50"), "ttft_p95": pct(ttft, "p95"),
        "itl_mean": itl.get("mean"), "e2e_p95": pct(e2e, "p95"),
        "rps": dist(m, "requests_per_second").get("mean"),
        "otps": dist(m, "output_tokens_per_second").get("mean"),
        "conc": dist(m, "request_concurrency").get("mean"),
        "ok": ok, "err": err,
    }


def f(v, d=0):
    return "-" if v is None else f"{v:,.{d}f}"


def load(root: Path) -> list[dict]:
    rows = []
    for p in sorted(root.glob("*/in*/*/benchmarks.json")):
        target, length, prof = p.parts[-4], int(p.parts[-3][2:]), p.parts[-2]
        bms = json.loads(p.read_text()).get("benchmarks") or []
        if not bms:
            continue
        r = extract(bms[-1])  # 단일 profile 이므로 benchmark 는 하나
        r.update(target=target, length=length, prof=prof,
                 streams=1 if prof == "sync" else int(re.sub(r"\D", "", prof) or 0))
        rows.append(r)
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("root", type=Path)
    ap.add_argument("--ttft-slo-s", type=float, default=10.0, help="표 2 의 TTFT p95 기준(초). 고객 SLO 가 정해지면 바꾼다")
    a = ap.parse_args()
    rows = load(a.root)
    if not rows:
        print(f"{a.root} 아래에 */in*/*/benchmarks.json 이 없다", file=sys.stderr)
        return 1
    rows.sort(key=lambda r: (r["length"], r["target"], r["streams"]))

    print("## 1. 측정값\n")
    print("| 입력 | 대상 | 부하 | 평균 동시 | TTFT p50/p95 (s) | ITL 평균 (ms) | E2E p95 (s) | req/s | 출력 tok/s | 성공/오류 |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    for r in rows:
        t50 = r["ttft_p50"] / 1000 if r["ttft_p50"] is not None else None
        t95 = r["ttft_p95"] / 1000 if r["ttft_p95"] is not None else None
        print(f"| {r['length'] // 1000}k | {r['target']} | {r['prof']} | {f(r['conc'], 1)} | {f(t50, 2)}/{f(t95, 2)} "
              f"| {f(r['itl_mean'], 1)} | {f(r['e2e_p95'], 1)} | {f(r['rps'], 3)} | {f(r['otps'], 0)} | {r['ok']}/{r['err']} |")

    print(f"\n## 2. TTFT p95 ≤ {a.ttft_slo_s:g}s 를 지킨 최대 처리량 (GPU 1장 기준 환산)\n")
    print("| 입력 | mig-2g67 req/s (x3) | mig-1g67 req/s (x1) | MIG GPU 1장 합계 | 통 GPU 1장 | 통 GPU / MIG |")
    print("|---|---|---|---|---|---|")
    for length in sorted({r["length"] for r in rows}):
        best = {}
        for t in PER_GPU:
            ok = [r["rps"] for r in rows if r["target"] == t and r["length"] == length and r["rps"]
                  and r["ttft_p95"] is not None and r["ttft_p95"] <= a.ttft_slo_s * 1000 and r["err"] == 0]
            best[t] = max(ok) if ok else None
        mig = None
        if best["mig-2g67"] is not None or best["mig-1g67"] is not None:
            mig = (best["mig-2g67"] or 0) * PER_GPU["mig-2g67"] + (best["mig-1g67"] or 0) * PER_GPU["mig-1g67"]
        ratio = best["full"] / mig if best["full"] and mig else None
        print(f"| {length // 1000}k | {f(best['mig-2g67'], 3)} | {f(best['mig-1g67'], 3)} | {f(mig, 3)} "
              f"| {f(best['full'], 3)} | {f(ratio, 2)} |")
    print("\n- '-' 는 측정한 부하 중 SLO 를 지킨 단계가 없다는 뜻이다 (단건부터 SLO 초과이거나 오류 발생).")
    print("- 측정한 부하 단계(STREAMS) 사이의 값이므로 상한의 근사치다. 더 정확히 보려면 STREAMS 를 촘촘하게 한다.")
    print("- 합성 데이터(무작위 프롬프트)라 prefix cache 효과가 없다. 실제 업무에서 공통 프롬프트가 길면 결과가 더 좋아진다.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
