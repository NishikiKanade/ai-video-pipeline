"""CLI：submit / submit-many / status / events / verify / cache / cleanup / dag / voices"""
import asyncio
import argparse
import json
import sys

from . import store, pipeline
from .config import ROOT, WORKSPACE, KEEP_TMP_DAYS, KEEP_ARTIFACT_DAYS, KEEP_FINAL_DAYS, KEEP_EVENT_DAYS
from .scheduler import parallel_layers


def cmd_submit(args):
    layers = pipeline.validate_pipeline()
    run_id = f"run-{__import__('uuid').uuid4().hex[:8]}"
    store.create_run(run_id, idea=args.idea or "向量数据库入门")
    print(f"run_id={run_id}  DAG层数={len(layers)}")
    out = asyncio.run(pipeline.run_one(run_id, script_path=args.script,
                                       wait_idle=args.wait_idle))
    print("OUTPUT:", out)


def cmd_submit_many(args):
    ideas = args.ideas or ["创意A：向量数据库", "创意B：搜索引擎", "创意C：推荐系统"]
    results = asyncio.run(pipeline.run_many(ideas, wait_idle=args.wait_idle))
    for idea, r in zip(ideas, results):
        print(f"{idea} -> {r}")


def cmd_status(args):
    rows = store.list_runs(args.limit)
    for r in rows:
        print(f"{r['run_id']:16} {r['status']:10} node={str(r['current_node']):14} "
              f"retry={r['retry_count']} out={r['output']}")


def cmd_events(args):
    for e in store.events(args.run_id, after_id=args.after, limit=args.limit):
        payload = e["payload"]
        try:
            payload = json.loads(payload)
        except Exception:
            pass
        print(f"#{e['id']:5} {e['node']:14} {e['type']:12} {payload}")


def cmd_verify(args):
    import subprocess
    from .config import FFPROBE
    run = store.get_run(args.run_id)
    if not run or not run["output"]:
        print("未找到成片"); return
    out = subprocess.run(
        [str(FFPROBE), "-v", "error", "-show_entries", "format=duration,size",
         "-show_entries", "stream=codec_name,codec_type,width,height,r_frame_rate",
         "-of", "default=noprint_wrappers=1", run["output"]],
        capture_output=True, text=True).stdout
    print(out)


def cmd_cache(args):
    rows = []
    import sqlite3
    from .config import DB_PATH
    c = sqlite3.connect(str(DB_PATH))
    for r in c.execute("SELECT type, COUNT(*) FROM events WHERE run_id=? GROUP BY type", (args.run_id,)):
        rows.append(r)
    hits = sum(n for t, n in rows if t == "cache_hit")
    misses = sum(n for t, n in rows if t == "cache_miss")
    rate = hits / (hits + misses) * 100 if hits + misses else 0
    print(f"缓存命中：{hits} / 未命中：{misses} / 命中率：{rate:.1f}%")


def cmd_cleanup(args):
    removed = store.cleanup({
        "tmp": KEEP_TMP_DAYS, "artifact": KEEP_ARTIFACT_DAYS,
        "final": KEEP_FINAL_DAYS, "event": KEEP_EVENT_DAYS,
    })
    print(f"清理了 {len(removed)} 个过期目录")
    for p in removed[:10]:
        print(" -", p)


def cmd_dag(args):
    layers = pipeline.validate_pipeline()
    for i, layer in enumerate(layers):
        print(f"第{i+1}层（可并行）: {', '.join(layer)}")
    print("DAG 无环 [OK]")


def cmd_voices(args):
    sys.path.insert(0, str(ROOT / "_deps"))
    import asyncio, edge_tts
    async def go():
        vs = await edge_tts.list_voices()
        for v in vs:
            if v["Locale"].startswith("zh-CN"):
                print(v["ShortName"], "-", v.get("Gender", ""))
    asyncio.run(go())


def main():
    p = argparse.ArgumentParser(prog="videoflow", description="Agent 视频流水线平台")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("submit"); s.add_argument("--idea"); s.add_argument("--script")
    s.add_argument("--wait-idle", action="store_true"); s.set_defaults(fn=cmd_submit)

    s = sub.add_parser("submit-many"); s.add_argument("--ideas", nargs="*")
    s.add_argument("--wait-idle", action="store_true"); s.set_defaults(fn=cmd_submit_many)

    s = sub.add_parser("status"); s.add_argument("--limit", type=int, default=20)
    s.set_defaults(fn=cmd_status)

    s = sub.add_parser("events"); s.add_argument("run_id")
    s.add_argument("--after", type=int, default=0); s.add_argument("--limit", type=int, default=200)
    s.set_defaults(fn=cmd_events)

    s = sub.add_parser("verify"); s.add_argument("run_id"); s.set_defaults(fn=cmd_verify)

    s = sub.add_parser("cache"); s.add_argument("run_id"); s.set_defaults(fn=cmd_cache)

    s = sub.add_parser("cleanup"); s.set_defaults(fn=cmd_cleanup)

    s = sub.add_parser("dag"); s.set_defaults(fn=cmd_dag)

    s = sub.add_parser("voices"); s.set_defaults(fn=cmd_voices)

    args = p.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
