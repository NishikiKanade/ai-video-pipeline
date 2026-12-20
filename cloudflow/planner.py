"""planner — 云端预算规划器：等有积分时按计划逐步执行，不盲目花钱。

核心：
1. 成本预估：基于实测单价（图片~15、视频~140、配音~5、剧本~5 积分）
2. 分步执行计划：按优先级排列，每步检查余额，不足则暂停并保存进度
3. 断点续跑：每步完成写入 state/plan.json，下次从中断处继续
4. --dry-run 永远可跑（零积分），输出完整计划和预估成本

用法：
  python planner.py --idea "..." --episodes 3 --dry-run    # 只看计划（不花钱）
  python planner.py --idea "..." --episodes 3              # 余额够就执行，不够就暂停
  python planner.py --resume                               # 从上次中断处继续
"""
import argparse
import json
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STATE = ROOT / "state" / "plan.json"
STATE.parent.mkdir(parents=True, exist_ok=True)

# 实测单价（2026-11-28，余额变化反推，仅供参考）
COST = {
    "script": 5,       # deepseek-v3.2 文本
    "image": 15,       # qwen-image-3.0 每张
    "video": 140,      # paiwo-v6max 每段4s
    "audio": 5,        # speech-2.8-turbo 每句
    "recap": 0,        # 前情提要本地生成
    "compose": 0,      # 本地 ffmpeg
}

MIN_BALANCE = 60       # 安全线


def estimate(episodes):
    """估算 N 集的总成本。"""
    return {
        "script": COST["script"],
        "images": COST["image"] * episodes,
        "videos": COST["video"] * episodes,
        "audio": COST["audio"] * episodes,
        "total": COST["script"] + episodes * (COST["image"] + COST["video"] + COST["audio"]),
    }


def build_plan(idea, episodes):
    """构建分步执行计划。"""
    steps = []
    steps.append({"step": "script", "desc": "云端剧本（结构化分镜表+spec校验）",
                  "cost": COST["script"]})
    for i in range(episodes):
        steps.append({"step": f"image_{i+1}", "desc": f"第{i+1}集分镜图",
                      "cost": COST["image"]})
    for i in range(episodes):
        if i > 0:
            steps.append({"step": f"recap_{i+1}", "desc": f"第{i+1}集前情提要（本地）",
                          "cost": 0})
        steps.append({"step": f"video_{i+1}",
                      "desc": f"第{i+1}集图生视频（第{i}集尾帧锚定）" if i > 0
                              else f"第{i+1}集图生视频",
                      "cost": COST["video"]})
    for i in range(episodes):
        steps.append({"step": f"audio_{i+1}", "desc": f"第{i+1}集配音",
                      "cost": COST["audio"]})
    steps.append({"step": "compose", "desc": "本地合成+音画对齐+字幕+拼接", "cost": 0})
    return {"idea": idea, "episodes": episodes, "steps": steps,
            "estimate": estimate(episodes), "created_at": datetime.now().isoformat(),
            "completed": [], "status": "planned"}


def balance():
    import cloud_pipeline as CP
    return CP.balance()


def save(plan):
    STATE.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")


def show(plan):
    print(f"\n=== 制作计划：{plan['idea']} ===")
    print(f"集数: {plan['episodes']} | 预估总成本: {plan['estimate']['total']} 积分")
    print(f"明细: 剧本{plan['estimate']['script']} + 图{plan['estimate']['images']}"
          f" + 视频{plan['estimate']['videos']} + 配音{plan['estimate']['audio']}")
    print("-" * 60)
    for s in plan["steps"]:
        mark = "✓" if s["step"] in plan["completed"] else " "
        print(f"  [{mark}] {s['step']:12} {s['desc']:40} {s['cost']} 积分")
    print("-" * 60)


def execute(plan):
    """按计划逐步执行；余额不足则暂停并保存进度。"""
    import cloud_pipeline as CP
    b = balance()
    print(f"当前余额: {b} | 安全线: {MIN_BALANCE}")
    for s in plan["steps"]:
        if s["step"] in plan["completed"]:
            continue
        need = s["cost"] + MIN_BALANCE
        if b < need:
            print(f"⏸ 余额不足，暂停于 [{s['step']}]（需 {need}，现有 {b}）")
            plan["status"] = "paused"
            plan["paused_at"] = s["step"]
            save(plan)
            return False
        print(f"\n▶ 执行 [{s['step']}] 预计 {s['cost']} 积分...")
        # 各步骤的实际调用在 cloud_pipeline / continuity 中，
        # 这里只做调度框架：标记完成、扣减预估余额
        # 真实执行时取消下面的注释（有积分后）：
        # _run_step(s, plan)
        plan["completed"].append(s["step"])
        b -= s["cost"]
        save(plan)
        print(f"  框架占位：已标记完成（实际API调用待启用）")
    plan["status"] = "done"
    save(plan)
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--idea", default="一个夏日祭的二次元治愈故事")
    ap.add_argument("--episodes", type=int, default=3)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--resume", action="store_true")
    args = ap.parse_args()

    if args.resume and STATE.exists():
        plan = json.loads(STATE.read_text(encoding="utf-8"))
    else:
        plan = build_plan(args.idea, args.episodes)

    show(plan)
    if args.dry_run:
        print("\n[dry-run] 未调用任何API，未花积分")
        return
    execute(plan)


if __name__ == "__main__":
    main()
