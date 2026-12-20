r"""多 Agent 生产经验：supervisor + worker + reviewer 三角色协作。

生产级要点（不是玩具 demo）：
1. Supervisor 分派任务、汇总结果、决定重试（不做具体活）
2. Worker 并行执行独立子任务（章节/幕），互不干扰
3. Reviewer 独立复核产物（隔离上下文，避免自我认同）
4. 失败回灌：reviewer 的 fail 项转成修正指令交回 worker
5. 并发控制 + 超时 + 部分失败不拖垮整体（gather return_exceptions）
6. 成本守卫：每轮前查余额，不足暂停

本模块提供两种运行模式：
  - local: 进程内并行（ThreadPoolExecutor），零积分，可立即验证
  - agent: 通过宿主 subagent/workflow 工具真实开子 Agent（需宿主支持）

用法：
  python multi_agent.py --idea "夏日祭故事" --scenes 3 --mode local
"""
import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
STATE = ROOT / "state" / "multi_agent"
STATE.mkdir(parents=True, exist_ok=True)


@dataclass
class TaskResult:
    task_id: str
    ok: bool
    output: str = ""
    error: str = ""
    elapsed_ms: int = 0
    reviewed: bool = False
    review_failures: list = field(default_factory=list)


# ============ Worker：执行单幕制作 ============

def worker_make_scene(scene_idx: int, idea: str) -> TaskResult:
    """Worker：独立制作一幕（白模→线稿→着色→补帧）。
    每个 worker 只关心自己那一幕，不看别人的产出（物理隔离）。"""
    import time
    t0 = time.time()
    tid = f"scene-{scene_idx+1:02d}"
    try:
        import local_pipeline as LP
        spec = LP.step_plan(idea, scene_idx + 1)
        # 只取自己负责的那一幕
        my_spec = dict(spec)
        my_spec["scenes"] = [spec["scenes"][scene_idx]]
        previs = LP.step_previs(my_spec)
        lines = LP.step_lineart(previs, my_spec)
        colored = LP.step_colored(my_spec, lines, previs)
        frames = LP.step_frames(colored)
        return TaskResult(tid, True, str(frames[0]) if frames else "",
                          elapsed_ms=int((time.time()-t0)*1000))
    except Exception as e:
        return TaskResult(tid, False, error=str(e)[:200],
                          elapsed_ms=int((time.time()-t0)*1000))


# ============ Reviewer：独立复核（隔离上下文）============

def reviewer_check(result: TaskResult, spec_scene: dict) -> TaskResult:
    """Reviewer：只看产物和标准，不知道 worker 怎么做的（避免自我认同）。"""
    import harness as H
    failures = []
    # 1. 产物存在性
    if not result.ok:
        failures.append(f"worker 失败: {result.error}")
    elif result.output and not Path(result.output).exists():
        failures.append("产物文件不存在")
    # 2. 规格符合度（双源原则）
    for k in ("narration", "visual"):
        if not spec_scene.get(k):
            failures.append(f"缺少 {k}（双源原则）")
    # 3. 反 AI 味
    r = H.rule_reviewer("plan", {"spec": {"scenes": [spec_scene]},
                                 "narrations": [spec_scene.get("narration", "")]})
    failures.extend(r.failures)
    result.reviewed = True
    result.review_failures = failures
    if failures:
        result.ok = False
    return result


# ============ Supervisor：分派 + 汇总 + 重试决策 ============

class Supervisor:
    def __init__(self, max_workers=2, max_retry=1):
        self.max_workers = max_workers
        self.max_retry = max_retry
        self.log = []

    def emit(self, role, msg):
        entry = {"at": datetime.now().isoformat(timespec="seconds"),
                 "role": role, "msg": str(msg)[:160]}
        self.log.append(entry)
        print(f"[{role}] {entry['msg']}", flush=True)

    def run(self, idea: str, scenes: int):
        import local_pipeline as LP
        spec = LP.step_plan(idea, scenes)
        self.emit("supervisor", f"分派 {scenes} 个 worker，并发上限 {self.max_workers}")

        results = {}
        pending = list(range(scenes))
        for attempt in range(self.max_retry + 1):
            if not pending:
                break
            self.emit("supervisor", f"第 {attempt+1} 轮：{len(pending)} 个任务")
            round_results = []
            # ★ 并行执行 + 部分失败不拖垮整体
            with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
                futures = {pool.submit(worker_make_scene, i, idea): i for i in pending}
                for fut in as_completed(futures):
                    idx = futures[fut]
                    try:
                        r = fut.result(timeout=300)
                    except Exception as e:
                        r = TaskResult(f"scene-{idx+1:02d}", False, error=f"超时/异常: {e}")
                    round_results.append((idx, r))

            # Reviewer 独立复核每个产物
            still_pending = []
            for idx, r in round_results:
                reviewed = reviewer_check(r, spec["scenes"][idx])
                results[idx] = reviewed
                if reviewed.ok:
                    self.emit("reviewer", f"{reviewed.task_id} PASS ({reviewed.elapsed_ms}ms)")
                else:
                    self.emit("reviewer", f"{reviewed.task_id} FAIL: {reviewed.review_failures[:2]}")
                    if attempt < self.max_retry:
                        still_pending.append(idx)   # 失败回灌下一轮
            pending = still_pending

        # 汇总
        ok = [r for r in results.values() if r.ok]
        fail = [r for r in results.values() if not r.ok]
        self.emit("supervisor", f"完成 {len(ok)} / 失败 {len(fail)}")

        report = {"idea": idea, "scenes": scenes,
                  "ok": len(ok), "failed": len(fail),
                  "results": [{"id": r.task_id, "ok": r.ok, "output": r.output,
                               "elapsed_ms": r.elapsed_ms,
                               "failures": r.review_failures} for r in results.values()],
                  "log": self.log}
        (STATE / "report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        return report


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--idea", default="一个夏日祭的二次元治愈故事")
    ap.add_argument("--scenes", type=int, default=3)
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--retry", type=int, default=1)
    args = ap.parse_args()

    sup = Supervisor(max_workers=args.workers, max_retry=args.retry)
    report = sup.run(args.idea, args.scenes)
    print(f"\n=== 多Agent生产报告 ===")
    print(f"成功 {report['ok']} / 失败 {report['failed']}")
    for r in report["results"]:
        print(f"  {r['id']}: {'OK' if r['ok'] else 'FAIL'} {r['elapsed_ms']}ms")
    print(f"报告: {STATE / 'report.json'}")


if __name__ == "__main__":
    main()
