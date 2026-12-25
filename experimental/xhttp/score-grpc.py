"""Score matching gRPC samples in both CPU assignments. Python 3.10+."""
import csv
from collections import defaultdict
from pathlib import Path
import math
import sys

def compare(path):
    groups = defaultdict(dict)
    with path.open(encoding="utf-8", newline="") as stream:
        for row in csv.DictReader(stream):
            role = row["role"]
            order = row["cores_5_6"]
            if order not in ("SC", "CS", "NS", "SN") or row["core"] not in ("5", "6") or order[int(row["core"]) - 5] != role:
                raise ValueError(f"bad assignment {order} {role}")
            key = row["series"], order
            if role in groups[key]:
                raise ValueError(f"duplicate {key} {role}")
            groups[key][role] = row
    if not groups:
        raise ValueError("empty input")

    for (series, order), rows in groups.items():
        if set(rows) != set(order) or (series, order[::-1]) not in groups:
            raise ValueError(f"missing comparison or reverse order for {series} {order}")
        reverse = groups[series, order[::-1]]
        if set(reverse) != set(order) or any(rows[k]["xray_gc"] != reverse[k]["xray_gc"] for k in order):
            raise ValueError(f"inconsistent Xray settings or missing role for {series} {order}")
        se, ref = rows["S"], rows[order.replace("S", "")]
        for row in (se, ref):
            if (int(row["requests"]), int(row["bytes"]), int(row["throttled_us"])) != (2880, 720 << 20, 0):
                raise ValueError(f"mismatched or throttled sample {series} {order}")

        def ratio(field):
            a, b = float(se[field]), float(ref[field])
            if not (math.isfinite(a) and math.isfinite(b) and a > 0 and b > 0):
                raise ValueError(f"invalid {field}")
            return a / b

        if abs(1 - ratio("mbps")) >= 0.005:
            raise ValueError(f"traffic mismatch {series} {order}")
        cpu, peak, pss = map(ratio, ("stack_cpu_us", "stack_peak_bytes", "max_sample_pss_kib"))
        total, headers, body = map(ratio, ("total_p99_us", "headers_p99_us", "body_p99_us"))
        passed = max(cpu, peak) <= 0.8 and max(total, headers, body) <= 1
        gc = f'{se["xray_gc"]}/{ref["xray_gc"]}'
        yield series, order, gc, cpu, peak, pss, total, max(total, headers, body), passed

if __name__ == "__main__":
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).with_name("grpc-pairs.csv")
    print("series    5/6  Xray GC      CPU       peak      PSS       p99     worst p99  gate")
    for series, order, gc, *values, ok in compare(path):
        delta = " ".join(f"{r-1:+9.1%}" for r in values)
        print(f"{series:9} {order} {gc:11}{delta}  {'PASS' if ok else 'MISS'}")
