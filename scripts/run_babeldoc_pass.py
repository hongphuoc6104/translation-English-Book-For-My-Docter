#!/usr/bin/env python3
"""Run a BabelDOC pass (extract or replay) backed by local agent_bridge_server.py, cleaning up automatically."""
import argparse
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path("/Users/nguyennhatanh/Desktop/Translation-Book-to-My-Docter")
VENV_PY = ROOT / ".venv" / "bin" / "python"
BABELDOC = ROOT / ".venv" / "bin" / "babeldoc"
BRIDGE = ROOT / "scripts" / "agent_bridge_server.py"


def wait_for_server(port: int, timeout: float = 10.0):
    deadline = time.time() + timeout
    url = f"http://127.0.0.1:{port}/v1/models"
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1.0) as resp:
                if resp.status == 200:
                    return
        except Exception:
            time.sleep(0.15)
    raise RuntimeError(f"Bridge server did not start on port {port} within {timeout}s")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["extract", "replay"], required=True)
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--input-pdf", type=Path, required=True)
    ap.add_argument("--output-dir", type=Path, required=True)
    ap.add_argument("--metrics-out", type=Path, required=True)
    ap.add_argument("--log-out", type=Path, required=True)
    ap.add_argument("--extracted-out", type=Path, default=ROOT / "benchmark" / "segments_extracted.json")
    ap.add_argument("--translations", type=Path, default=ROOT / "benchmark" / "segments_translated_vi.json")
    ap.add_argument("--debug-log", type=Path, default=ROOT / "benchmark" / "bridge_debug.log")
    ap.add_argument("--stats-out", type=Path, default=ROOT / "benchmark" / "replay_stats.json")
    ap.add_argument("--glossary", type=Path, default=ROOT / "glossaries" / "gastro_vi_glossary.csv")
    ap.add_argument("--primary-font-family", default=None)
    ap.add_argument("--translate-table-text", action="store_true")
    ap.add_argument("--pool-max-workers", type=int, default=4)
    ap.add_argument("--qps", type=int, default=20)
    ap.add_argument("--min-text-length", type=int, default=None)
    args = ap.parse_args()

    args.output_dir.mkdir(parents=True, exist_ok=True)
    bridge_cmd = [
        str(VENV_PY),
        str(BRIDGE),
        "--mode", args.mode,
        "--port", str(args.port),
        "--stats", str(args.stats_out),
    ]
    if args.mode == "extract":
        bridge_cmd += ["--out", str(args.extracted_out), "--debug-log", str(args.debug_log)]
    else:
        bridge_cmd += ["--translations", str(args.translations)]

    bridge_proc = subprocess.Popen(bridge_cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        wait_for_server(args.port)
        print(f"[runner] Bridge ready on port {args.port} (mode={args.mode})", flush=True)

        prompt_text = (ROOT / "prompts" / "gastro_medical_vi.txt").read_text(encoding="utf-8")
        cmd = [
            str(BABELDOC),
            "--files", str(args.input_pdf),
            "--output", str(args.output_dir),
            "--lang-in", "en",
            "--lang-out", "vi",
            "--openai",
            "--openai-base-url", f"http://127.0.0.1:{args.port}/v1",
            "--openai-api-key", "local-agent",
            "--openai-model", "agent-gastro-vi",
            "--glossary-files", str(args.glossary),
            "--no-auto-extract-glossary",
            "--ignore-cache",
            "--skip-scanned-detection",
            "--disable-same-text-fallback",
            "--custom-system-prompt", prompt_text,
            "--qps", str(args.qps),
            "--pool-max-workers", str(args.pool_max_workers),
            "--report-interval", "2.0",
        ]
        if args.translate_table_text:
            cmd.append("--translate-table-text")
        if args.primary_font_family:
            cmd += ["--primary-font-family", args.primary_font_family]
        if args.min_text_length is not None:
            cmd += ["--min-text-length", str(args.min_text_length)]

        t0 = time.perf_counter()
        res = subprocess.run(cmd, text=True, capture_output=True)
        elapsed = time.perf_counter() - t0

        args.log_out.write_text(res.stdout + "\n=== STDERR ===\n" + res.stderr, encoding="utf-8")
        out_files = sorted(str(p) for p in args.output_dir.glob("*.pdf"))
        stats = json.loads(args.stats_out.read_text(encoding="utf-8")) if args.stats_out.exists() else {}
        metrics = {
            "mode": args.mode,
            "exit_code": res.returncode,
            "elapsed_seconds": round(elapsed, 2),
            "seconds_per_page": round(elapsed / 20.0, 2),
            "output_files": out_files,
            "bridge_stats": stats,
            "translate_table_text": args.translate_table_text,
            "primary_font_family": args.primary_font_family,
        }
        args.metrics_out.write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[runner] Done exit={res.returncode} elapsed={elapsed:.2f}s files={out_files}", flush=True)
        print(f"[runner] Bridge stats: {stats}", flush=True)
        if res.returncode != 0:
            print("=== STDOUT TAIL ===", flush=True)
            print(res.stdout[-2500:], flush=True)
            print("=== STDERR TAIL ===", flush=True)
            print(res.stderr[-2500:], flush=True)
    finally:
        bridge_proc.terminate()
        try:
            b_out, _ = bridge_proc.communicate(timeout=5)
            print(f"[runner] Bridge output: {b_out.strip()}", flush=True)
        except subprocess.TimeoutExpired:
            bridge_proc.kill()
            bridge_proc.wait()


if __name__ == "__main__":
    main()
