"""context — 上下文工程：把用户想法编译成受约束的制作规格书（spec.json）。

核心思想（来自 AI 动态漫工程化实践）：
1. 角色设定是"共用前缀"，每次生成必须完整复制，不得简写 → 解决人物漂移
2. 画风前缀统一 → 解决画风不一致
3. 分镜表结构化（景别/动作/运镜/光影）→ 文字叙事才能转成画面叙事
4. 先定音频时长，再定镜头时长 → 解决音画不同步
5. 质量检查前置 → 生成阶段就拦截废片，不拖到剪辑

spec.json 是唯一真相源：每一步的 prompt、校验规则、交付标准都从它读取。
"""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SPEC = ROOT / "workspace" / "script" / "spec.json"
SPEC.parent.mkdir(parents=True, exist_ok=True)

# ---- 风格锚：所有画面生成都必须带的前缀（不可省略）----
STYLE_ANCHORS = {
    "治愈": "日系治愈动画风格，干净线条，柔和上色，温暖光晕，高细节背景，吉卜力质感",
    "热血": "日系热血动画风格，鲜明线条，高饱和配色，强烈光影对比，电影感构图",
    "悬疑": "日系悬疑动画风格，冷色调，低饱和，硬边阴影，电影感暗角",
}
DEFAULT_ANCHOR = STYLE_ANCHORS["治愈"]

# ---- 负向提示词：所有图片/视频生成共用 ----
NEGATIVE = ("低画质，模糊，变形，多余手指，多余肢体，五官错位，文字水印，"
            "画面抖动，角色换脸，服装漂移")

# ---- 景别与运镜词表（约束模型按镜头语言产出）----
SHOT_TYPES = ["远景", "全景", "中景", "近景", "特写"]
CAMERA_MOVES = ["固定", "缓慢推近", "缓慢拉远", "水平平移", "跟随"]

# ---- 音频规范 ----
AUDIO_RULES = {
    "语速": "中文约 240 字/分钟，单句不超过 30 字",
    "生成方式": "逐句生成，不一次生成整段长文",
    "混音": ["对白轨 0dB", "环境轨 -18dB", "音乐轨 -20dB", "音效轨 -12dB"],
    "对齐": "分镜画面起始时间 = 对应配音开始前 0.2~0.5 秒",
    "检查": ["字幕无错别字", "语音与字幕同步", "音量均衡", "音乐不盖过对白"],
}

# ---- 交付检查清单（每一步产物必須通过）----
DELIVERY_CHECKS = {
    "script": ["每幕有 narration/subtitle/visual/景别/运镜/光影",
               "单句台词≤30字", "visual 含角色外观+场景+光线+构图"],
    "character": ["角色卡含完整外貌/服装/配饰/气质描述",
                  "人设图含正面脸/完整发型/典型服装/可辨识配饰"],
    "storyboard": ["每张分镜使用统一风格锚前缀",
                   "景别与运镜在词表内", "角色描述与角色卡逐字一致"],
    "video": ["使用分镜图作首帧（图生视频）",
              "prompt 只描述运镜动作，画面内容由首帧决定"],
    "audio": ["逐句生成", "时长与镜头对齐", "混音符合音量规范"],
    "final": ["字幕烧录无乱码", "音频不忽大忽小", "转场平滑", "分辨率统一"],
}


def build_spec(idea, style="治愈", scenes=None, char=None):
    """把用户想法编译成制作规格书。"""
    anchor = STYLE_ANCHORS.get(style, DEFAULT_ANCHOR)
    spec = {
        "idea": idea,
        "style": style,
        "style_anchor": anchor,          # 所有画面共用前缀，不可省略
        "negative": NEGATIVE,
        "shot_types": SHOT_TYPES,
        "camera_moves": CAMERA_MOVES,
        "audio_rules": AUDIO_RULES,
        "delivery_checks": DELIVERY_CHECKS,
        "character": char or {
            "name": "原创少女",
            # ★ 稳定标记：任何分镜生成时，此描述必须完整复制，不得简写
            "stable_token": ("原创少女，黑色中长发微卷，琥珀色瞳孔，肤色偏白。"
                             "穿浅蓝色浴衣配白色腰带，左手腕系红色细绳。"
                             "气质温柔，眼神清澈"),
            "note": "所有分镜 prompt 必须完整复制 stable_token，不得缩写或改写",
        },
        "scenes": scenes or [],
    }
    return spec


def image_prompt(spec, scene):
    """按 spec 构建分镜图 prompt（角色描述逐字复制 + 风格锚 + 分镜要素）。"""
    parts = [
        spec["style_anchor"],
        spec["character"]["stable_token"],     # ★ 完整复制，不简写
        f"画面：{scene.get('visual', scene.get('narration', ''))}",
        f"景别：{scene.get('shot_type', '中景')}",
        f"光影：{scene.get('lighting', '柔和自然光')}",
        "无文字无字幕，竖屏构图",
    ]
    return "，".join(parts)


def video_prompt(spec, scene):
    """视频 prompt：只描述运镜/动作，画面由首帧决定。"""
    move = scene.get("camera_move", "缓慢推近")
    return (f"以首帧画面为基础自然动起来：{move}，人物轻微动作，"
            f"保持首帧的角色外观、服装、色调和构图完全不变，"
            f"无文字无字幕。{scene.get('motion', '')}")


def validate_scene(spec, scene):
    """校验单幕是否符合交付标准。返回缺失项列表。"""
    missing = []
    for k in ("id", "narration", "subtitle", "visual"):
        if not scene.get(k):
            missing.append(f"缺少 {k}")
    if len(scene.get("narration", "")) > 30:
        missing.append("台词超过30字")
    if scene.get("shot_type") and scene["shot_type"] not in SHOT_TYPES:
        missing.append(f"景别非法: {scene['shot_type']}")
    if scene.get("camera_move") and scene["camera_move"] not in CAMERA_MOVES:
        missing.append(f"运镜非法: {scene['camera_move']}")
    if not scene.get("lighting"):
        missing.append("缺少光影描述")
    return missing


def validate_spec(spec):
    """校验整份规格书。"""
    errors = []
    if not spec.get("style_anchor"):
        errors.append("缺少风格锚")
    if not spec.get("character", {}).get("stable_token"):
        errors.append("缺少角色稳定标记")
    if not spec.get("scenes"):
        errors.append("没有场景")
    for i, sc in enumerate(spec.get("scenes", [])):
        for m in validate_scene(spec, sc):
            errors.append(f"场景{i+1}: {m}")
    return errors


def save(spec):
    SPEC.write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")
    return SPEC


def load():
    if SPEC.exists():
        return json.loads(SPEC.read_text(encoding="utf-8"))
    return None


if __name__ == "__main__":
    demo = build_spec("一个夏日祭的二次元治愈故事", "治愈", [
        {"id": "s01", "narration": "夏夜的祭典灯火通明。", "subtitle": "夏夜祭典",
         "visual": "浴衣少女站在灯笼下，金鱼摊前", "shot_type": "全景",
         "camera_move": "缓慢推近", "lighting": "暖色灯笼光", "motion": "衣角随风轻摆"},
    ])
    print(json.dumps({"style_anchor": demo["style_anchor"],
                      "stable_token": demo["character"]["stable_token"],
                      "errors": validate_spec(demo)},
                     ensure_ascii=False, indent=2))
