r"""harness — 把 Agent Harness 方法论迁移到视频生成流水线。

来源：D:\agentdemo\video（web-video-presentation Skill 的核心思想）
  - 四阶段 + 硬检查点（Checkpoint Plan / Audio 必须停）
  - 唯一真相源（narrations.ts 锁死 5 处一致性）
  - 独立 reviewer 自检（Agent Teams → subAgent → 严格自检三级降级）
  - 双源原则（script 定节拍，article 定画面密度）
  - 反 AI 味检查（禁紫粉渐变/圆角色边框/emoji）
  - 第 1 章强制 anchor（主线程做 + 验收）
  - provider-agnostic（不绑定后端）

本模块把这些变成可执行的门禁：
  1. Checkpoint 机制：阶段产物未过自检 → 拒绝进入下一阶段
  2. 唯一真相源校验：spec 的 scene 数 = 画面数 = 音频数 = 视频段数
  3. 独立 reviewer 接口：可插拔的检查器（本地规则 / 云端 LLM / subAgent）
  4. 双源校验：narration（节拍）与 visual（画面密度）都存在且对应
  5. 反 AI 味检查：prompt/画面描述中禁用的模式词
  6. 首帧 anchor 强制：第 1 幕必须主线程完成并验收

用法：
  import harness as H
  gate = H.StageGate("plan", reviewer=H.rule_reviewer)
  result = gate.check({"spec": spec, "narrations": [...], "frames": [...]})
  if not result.passed:
      gate.reinject(result.failures)   # 失败回灌，不进入下一阶段
"""
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STATE = ROOT / "state" / "harness"
STATE.mkdir(parents=True, exist_ok=True)

# ---- 反 AI 味禁用模式（来自 CHAPTER-CRAFT.md Part 5）----
ANTI_AI_PATTERNS = {
    "紫粉渐变": r"紫.*粉|purple.*pink|gradient.*purple",
    "圆角彩色边框": r"圆角.*彩色|rounded.*colorful|colorful.*border",
    "emoji滥用": r"[\U0001F300-\U0001FAFF]{3,}",
    "假插画": r"假插画|fake illustration",
    "无脑入场动画": r"无脑入场|generic entrance",
}

# ---- 阶段定义（四阶段 + 硬检查点）----
STAGES = {
    "plan": {"name": "内容编写", "checkpoint": True,
             "requires": ["spec", "narrations"], "reviewer": "rule_reviewer"},
    "visual": {"name": "画面开发", "checkpoint": True,  # 第1幕强制anchor
               "requires": ["spec", "frames"], "reviewer": "rule_reviewer"},
    "audio": {"name": "音频合成", "checkpoint": True,
              "requires": ["narrations", "audio"], "reviewer": "rule_reviewer"},
    "final": {"name": "录屏后期", "checkpoint": False,
              "requires": ["frames", "audio", "output"], "reviewer": "rule_reviewer"},
}


@dataclass
class CheckResult:
    stage: str
    passed: bool
    failures: list = field(default_factory=list)
    evidence: list = field(default_factory=list)
    reviewer: str = ""
    checked_at: str = ""

    def __post_init__(self):
        self.checked_at = datetime.now().isoformat(timespec="seconds")


# ============ Reviewer 实现（三级降级）============

def rule_reviewer(stage, artifacts):
    """Level 3 兜底：严格逐项规则自检。返回 CheckResult。"""
    failures, evidence = [], []
    req = STAGES[stage]["requires"]

    # 1. 必需产物存在性
    for key in req:
        val = artifacts.get(key)
        if not val:
            failures.append(f"缺少必需产物: {key}")
        else:
            evidence.append(f"{key}: 存在（{len(val) if hasattr(val,'__len__') else 'ok'}）")

    spec = artifacts.get("spec")
    narrations = artifacts.get("narrations") or []

    # 2. 唯一真相源校验：spec scene 数 = narrations 数 = audio/frames 数
    if spec:
        n_scenes = len(spec.get("scenes", []))
        evidence.append(f"spec 场景数: {n_scenes}")
        if narrations and len(narrations) != n_scenes:
            failures.append(f"唯一真相源破坏: spec {n_scenes} 幕 ≠ narrations {len(narrations)} 条")
        for key in ("audio", "frames"):
            vals = artifacts.get(key)
            if vals and len(vals) != n_scenes:
                failures.append(f"唯一真相源破坏: spec {n_scenes} 幕 ≠ {key} {len(vals)} 个")
        # 3. 双源原则：每幕必须有 narration（节拍）+ visual（画面密度）
        for i, sc in enumerate(spec.get("scenes", [])):
            if not sc.get("narration"):
                failures.append(f"场景{i+1} 缺少 narration（节拍源）")
            if not sc.get("visual"):
                failures.append(f"场景{i+1} 缺少 visual（画面密度源）")
        # 4. 反 AI 味检查（画面描述）
        for i, sc in enumerate(spec.get("scenes", [])):
            text = str(sc.get("visual", "")) + str(sc.get("narration", ""))
            for name, pattern in ANTI_AI_PATTERNS.items():
                if re.search(pattern, text):
                    failures.append(f"场景{i+1} 反AI味命中: {name}")
    return CheckResult(stage, not failures, failures, evidence, "rule_reviewer")


def llm_reviewer(stage, artifacts):
    """Level 2：云端 LLM reviewer（有 API 时用）。失败降级 rule_reviewer。"""
    try:
        # updream_adapter 在 animefactory/worker 下，需显式加入路径
        sys.path.insert(0, str(ROOT.parent / "animefactory" / "worker"))
        import updream_adapter as UA
        spec = artifacts.get("spec", {})
        prompt = (
            f"你是严格质检员。检查视频制作的 {stage} 阶段产物是否符合交付标准：\n"
            f"场景数={len(spec.get('scenes', []))}，narrations={len(artifacts.get('narrations', []))}。\n"
            "逐项检查：1)每幕有narration和visual 2)不出现紫粉渐变/emoji滥用等AI味 "
            "3)台词≤30字。只输出JSON：{\"failures\":[\"...\"]}，没问题输出空数组。")
        out = ROOT / "state" / "llm_review.txt"
        ok, _ = UA.generate("text", prompt, out, wait=True, timeout=180)
        if ok:
            raw = out.read_text(encoding="utf-8").strip().strip("`").replace("json", "", 1).strip()
            data = json.loads(raw)
            fails = data.get("failures", [])
            return CheckResult(stage, not fails, fails, [f"LLM审查: {len(fails)}项"], "llm_reviewer")
    except Exception:
        pass
    return rule_reviewer(stage, artifacts)   # Level 2 失败 → Level 3 降级


def subagent_reviewer(stage, artifacts):
    """Level 1：独立 subAgent reviewer（有 Agent 能力时用）。
    本环境通过 workflow/subagent 工具注入，默认降级 llm_reviewer。"""
    return llm_reviewer(stage, artifacts)


REVIEWERS = {"rule_reviewer": rule_reviewer, "llm_reviewer": llm_reviewer,
             "subagent_reviewer": subagent_reviewer}


# ============ StageGate：硬检查点 ============

class StageGate:
    """阶段门禁：产物过自检才放行；失败回灌，不进入下一阶段。"""

    def __init__(self, stage, reviewer="rule_reviewer", max_retry=2):
        assert stage in STAGES, f"未知阶段 {stage}"
        self.stage = stage
        self.reviewer_name = reviewer
        self.reviewer = REVIEWERS[reviewer]
        self.max_retry = max_retry
        self.history = []

    def check(self, artifacts):
        result = self.reviewer(self.stage, artifacts)
        self.history.append(result)
        # 落盘审查记录（不可变日志）
        log = STATE / f"{self.stage}_reviews.jsonl"
        with open(log, "a", encoding="utf-8") as f:
            f.write(json.dumps({"stage": self.stage, "passed": result.passed,
                                "failures": result.failures, "evidence": result.evidence,
                                "reviewer": result.reviewer, "checked_at": result.checked_at},
                               ensure_ascii=False) + "\n")
        return result

    def reinject(self, result):
        """失败回灌：把 fail 项转成下一轮的修正指令。"""
        if result.passed:
            return None
        instruction = (f"[{self.stage} 阶段自检失败，必须先修复再推进]\n"
                       + "\n".join(f"  - {f}" for f in result.failures)
                       + "\n修复后重新提交本阶段产物，禁止带病进入下一阶段。")
        (STATE / f"{self.stage}_reinject.txt").write_text(instruction, encoding="utf-8")
        return instruction

    def gate(self, artifacts):
        """完整门禁：检查 → 失败回灌 → 返回是否放行。"""
        r = self.check(artifacts)
        if not r.passed:
            self.reinject(r)
            print(f"[Checkpoint {self.stage}] 拒绝放行：{len(r.failures)} 项失败")
            for f in r.failures[:5]:
                print(f"  - {f}")
        else:
            print(f"[Checkpoint {self.stage}] 放行（{len(r.evidence)} 项证据）")
        return r.passed


def anchor_check(spec, first_scene_output=None):
    """第 1 幕强制 anchor：第 1 幕必须完成且质量最高（主线程验收点）。
    对应 Skill 的'第 1 章 = 完整版本一次到位'。"""
    if not spec.get("scenes"):
        return CheckResult("anchor", False, ["无场景"])
    first = spec["scenes"][0]
    fails = []
    for k in ("visual", "narration", "shot_type", "lighting"):
        if not first.get(k):
            fails.append(f"第1幕缺少 {k}（anchor 必须完整）")
    if first.get("characters", 0) < 1:
        fails.append("第1幕缺少角色定义（anchor 必须含角色）")
    return CheckResult("anchor", not fails, fails,
                       [f"anchor场景: {first.get('id')}", f"景别: {first.get('shot_type')}"])


def status():
    """查看所有检查点状态。"""
    out = {"stages": list(STAGES.keys()), "reviews": {}}
    for s in STAGES:
        log = STATE / f"{s}_reviews.jsonl"
        if log.exists():
            rows = [json.loads(l) for l in log.read_text(encoding="utf-8").splitlines() if l]
            out["reviews"][s] = {"total": len(rows),
                                 "last_passed": rows[-1]["passed"] if rows else None,
                                 "last_failures": rows[-1]["failures"] if rows else []}
    return out


if __name__ == "__main__":
    import sys
    print(json.dumps(status(), ensure_ascii=False, indent=2))
