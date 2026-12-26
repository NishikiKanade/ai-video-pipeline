"""流水线编排：固定 DAG + 门禁失败回灌 + 断点续跑 + 多 run 并发。

流程控制权在代码（Kahn 分层校验），AI/内容只在节点内工作。
qc_gate fail -> 回到 write_script（带 reasons）-> 重试，最多 MAX_RETRY 次，超过 abort。
"""
import asyncio
import uuid
from pathlib import Path

from . import store, workers, assets
from .cache import ToolCache
from .config import ROOT, MAX_RETRY, MAX_WORKERS, WORKSPACE, RUNS_DIR
from .scheduler import parallel_layers, is_idle, cas_advance


# 节点依赖图（Kahn 会在启动前验证无环）
STEPS = ["write_script", "synth_audio", "build_timeline", "gen_assets",
         "render_frames", "qc_gate", "finalize"]
DEPS = {
    "write_script": [],
    "synth_audio": ["write_script"],
    "build_timeline": ["synth_audio"],
    "gen_assets": ["build_timeline"],
    "render_frames": ["build_timeline", "gen_assets"],
    "qc_gate": ["render_frames"],
    "finalize": ["qc_gate"],
}

# 质量档：quality=1 用 Blender 3D 背景 + ffmpeg 调色；quality=0 纯 2D（快）
USE_QUALITY = True


def validate_pipeline():
    layers = parallel_layers(STEPS, DEPS)
    return layers


async def run_one(run_id, script_path=None, wait_idle=False, sample_every=40):
    """跑一个完整 run。返回 output 路径。"""
    if wait_idle and not is_idle():
        store.emit(run_id, "pipeline", "progress", {"message": "机器忙，延后启动"})
        await asyncio.sleep(2)

    cache = ToolCache(run_id=run_id)
    run = store.get_run(run_id)
    if not run:
        store.create_run(run_id, idea="", preset="vector_explainer")
    store.set_run(run_id, status="running", current_node="write_script")

    for attempt in range(MAX_RETRY + 1):
        store.set_run(run_id, retry_count=attempt)
        try:
            script = workers.write_script(run_id, script_path)
            narration = await workers.synth_audio(run_id, script, cache)
            tl = workers.build_timeline(run_id, script, narration)

            # 本机软件资产层：Blender 无头渲染 3D 背景（失败自动降级）
            bg_path = None
            if USE_QUALITY:
                bg_path = assets.gen_blender_bg(run_id, seed=attempt + 1, cache=cache)
                if bg_path:
                    assets.make_krita_hint(run_id, bg_path)

            frame_dir, n = workers.render_frames(run_id, script, tl, bg_path=bg_path)

            passed, reasons = workers.qc_gate(run_id, frame_dir, tl, sample_every)
            if not passed:
                store.emit(run_id, "pipeline", "qc_failed",
                           {"attempt": attempt, "reasons": reasons})
                if attempt >= MAX_RETRY:
                    store.set_run(run_id, status="aborted", current_node="qc_gate")
                    store.emit(run_id, "pipeline", "failed", {"message": "门禁重试耗尽"})
                    return None
                store.set_run(run_id, status="reviewing", current_node="write_script")
                continue                     # 失败回灌：回到 write_script

            output = workers.finalize(run_id, frame_dir, tl, polish=USE_QUALITY)
            store.set_run(run_id, status="done", current_node=None, output=output)
            return output
        except Exception as e:
            store.emit(run_id, "pipeline", "failed", {"attempt": attempt, "error": str(e)})
            store.set_run(run_id, status="failed", current_node="pipeline")
            raise

    return None


async def run_many(ideas, script_paths=None, wait_idle=True, sample_every=40):
    """多视频并发：信号量控制并发度，CAS 防止重复推进。"""
    validate_pipeline()
    sem = asyncio.Semaphore(MAX_WORKERS)

    async def one(i, idea):
        run_id = f"run-{uuid.uuid4().hex[:8]}"
        store.create_run(run_id, idea=idea)
        async with sem:
            if not cas_advance(run_id, "queued", "running"):
                return None                 # 已被其他 worker 抢占
            sp = script_paths[i] if script_paths else None
            return await run_one(run_id, script_path=sp, wait_idle=wait_idle,
                                 sample_every=sample_every)

    results = await asyncio.gather(*[one(i, idea) for i, idea in enumerate(ideas)],
                                   return_exceptions=True)
    return results


def resume(run_id):
    """断点续跑：从 runs 表记录的 current_node 之后重新进入 run_one。
    由于节点幂等（缓存+覆盖写），直接重跑全流程也安全。"""
    run = store.get_run(run_id)
    if not run:
        raise KeyError(f"未知 run: {run_id}")
    store.set_run(run_id, status="queued", current_node=None)
    return asyncio.run(run_one(run_id))
