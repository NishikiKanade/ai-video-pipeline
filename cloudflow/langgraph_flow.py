
import sys as _sys
from pathlib import Path as _Path
_ROOT = _Path(__file__).resolve()
for _p in (_ROOT, *_ROOT.parents):
    if (_p / "paths.py").exists():
        if str(_p) not in _sys.path:
            _sys.path.insert(0, str(_p))
        break
import paths as _paths

r"""LangGraph 实战：把视频流水线改造成有状态的图（StateGraph）。

真正的 LangGraph 用法：
  1. TypedDict 状态 + Annotated reducer（事件累积）
  2. StateGraph 节点/边/条件边
  3. 条件边实现门禁失败回灌（qc fail → 回到 write_script）
  4. Checkpointer（MemorySaver / SqliteSaver）实现断点续跑
  5. stream 模式观测每个节点（生产可观测性）

用法：
  python langgraph_flow.py --idea "一个夏日祭故事" --scenes 1
  python langgraph_flow.py --resume <thread_id>     # 断点续跑
"""
import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Annotated, TypedDict
from operator import add

# langgraph 在 videodemo/_deps
sys.path.insert(0, str(_paths.EDGE_DEPS))
from langgraph.graph import StateGraph, END
from langgraph.checkpoint.memory import MemorySaver

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import context as CTX
import harness as H
import local_pipeline as LP


# ============ 1. 状态定义（TypedDict + reducer）============

class VideoState(TypedDict):
    idea: str
    scenes: int
    spec: dict
    stage: str
    events: Annotated[list, add]        # reducer：事件累积不覆盖
    retry: int
    route: str                          # pass / retry / abort
    output: str


def ev(stage, etype, msg=""):
    return [{"at": datetime.now().isoformat(timespec="seconds"),
             "stage": stage, "type": etype, "msg": str(msg)[:120]}]


# ============ 2. 节点实现 ============

def plan_node(state: VideoState):
    """规划节点：生成 spec + Harness 门禁 + anchor。"""
    spec = LP.step_plan(state["idea"], state["scenes"])
    gate = H.StageGate("plan")
    r = gate.check({"spec": spec, "narrations": [s["narration"] for s in spec["scenes"]]})
    anchor = H.anchor_check(spec)
    passed = r.passed and anchor.passed
    gate.reinject(r)   # fail 回灌（若失败）
    return {"spec": spec, "stage": "plan", "retry": state["retry"],
            "events": ev("plan", "GATE_" + ("PASS" if passed else "FAIL"),
                         f"anchor={anchor.passed}"),
            "route": "pass" if passed else "retry"}


def previs_node(state: VideoState):
    """白模预演节点：Blender 搭框架。"""
    frames = LP.step_previs(state["spec"])
    return {"stage": "previs", "events": ev("previs", "COMPLETED", f"{len(frames)} 张框架图")}


def lineart_node(state: VideoState):
    """线稿节点：Krita 真实绘画（适配器已做降级）。"""
    previs = sorted((LP.STAGES["previs"]).glob("*_previs.png"))
    outs = LP.step_lineart(previs, state["spec"])
    return {"stage": "lineart", "events": ev("lineart", "COMPLETED", f"{len(outs)} 张")}


def colored_node(state: VideoState):
    """着色节点：白模结构引导 + 风格锚。"""
    lines = sorted(LP.STAGES["lineart"].glob("*_line.png"))
    previs = sorted(LP.STAGES["previs"].glob("*_previs.png"))
    LP.step_colored(state["spec"], lines, previs)
    return {"stage": "colored", "events": ev("colored", "COMPLETED")}


def render_node(state: VideoState):
    """补帧+合成节点。"""
    colored = sorted(LP.STAGES["colored"].glob("*_colored.png"))
    frames = LP.step_frames(colored)
    out = LP.step_compose(frames, state["spec"])
    return {"stage": "final", "output": str(out),
            "events": ev("final", "DONE", str(out))}


def gate_node(state: VideoState):
    """门禁节点：检查产物存在性，决定回灌/放行（条件边的判据）。"""
    frames = list(LP.STAGES["frames"].glob("*.mp4"))
    ok = len(frames) > 0 and state.get("output")
    retry = state["retry"] + (0 if ok else 1)
    return {"stage": "gate", "retry": retry,
            "route": "pass" if ok else ("abort" if retry >= 3 else "retry"),
            "events": ev("gate", "QC_PASS" if ok else "QC_FAIL", f"retry={retry}")}


# ============ 3. 条件路由 ============

def route_plan(state):
    return "retry" if state["route"] == "retry" else "previs"


def route_gate(state):
    return {"pass": END, "retry": "plan_node", "abort": END}[state["route"]]


# ============ 4. 构建图 ============

def build_graph(checkpointer=None):
    g = StateGraph(VideoState)
    g.add_node("plan_node", plan_node)
    g.add_node("previs_node", previs_node)
    g.add_node("lineart_node", lineart_node)
    g.add_node("colored_node", colored_node)
    g.add_node("render_node", render_node)
    g.add_node("gate_node", gate_node)

    g.set_entry_point("plan_node")
    g.add_conditional_edges("plan_node", route_plan,
                            {"retry": "plan_node", "previs": "previs_node"})
    g.add_edge("previs_node", "lineart_node")
    g.add_edge("lineart_node", "colored_node")
    g.add_edge("colored_node", "render_node")
    g.add_edge("render_node", "gate_node")
    g.add_conditional_edges("gate_node", route_gate)

    return g.compile(checkpointer=checkpointer or MemorySaver())


def run(idea, scenes, thread_id=None, resume=False):
    """带 stream 观测的运行（生产级可观测性）。"""
    thread = thread_id or "lg-" + datetime.now().strftime("%H%M%S")
    app = build_graph()
    config = {"configurable": {"thread_id": thread}}

    if resume:
        print(f"[LangGraph] 从 checkpoint 恢复 thread={thread}")
        app.invoke(None, config)
    else:
        initial = {"idea": idea, "scenes": scenes, "spec": {}, "stage": "",
                   "events": [], "retry": 0, "route": "", "output": ""}
        print(f"[LangGraph] 启动 thread={thread} | idea={idea}")
        # stream 模式：逐节点观测（生产可观测）
        for state in app.stream(initial, config):
            for node, updates in state.items():
                if node == "__metadata__":
                    continue
                print(f"  → 节点[{node}] {updates.get('stage','')} "
                      f"{updates.get('events',[{}])[-1].get('msg','') if updates.get('events') else ''}")

    # 读最终状态（checkpoint）
    final = app.get_state(config)
    print(f"\n[完成] output={final.values.get('output')} | 事件数={len(final.values.get('events',[]))}")
    print(f"[断点是恢复] 再运行: python langgraph_flow.py --resume {thread}")
    return thread


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--idea", default="一个夏日祭的二次元治愈故事")
    ap.add_argument("--scenes", type=int, default=1)
    ap.add_argument("--resume", help="从指定 thread_id 的 checkpoint 恢复")
    args = ap.parse_args()
    run(args.idea, args.scenes, args.resume, bool(args.resume))
