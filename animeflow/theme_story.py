"""animeflow 主题化剧本生成模块：idea 命中主题关键词时，用定制剧情替代通用四幕模板。

当前主题：「夏日烟花少女海边」——6 幕治愈系小故事：
    黄昏海边 → 走向栈桥 → 烟花升空 → 盛放 → 回眸/许愿 → 落幕余韵

对外接口（供 step_script / 人设步骤调用，契约勿改）：
    THEME_KEYWORDS                 主题关键词元组
    get_scenes(idea)               命中返回 4~6 幕场景 dict 列表，未命中返回 None
    get_character_sheet_spec(idea) 命中返回人设规格 dict，未命中返回 None

设计约定：
- 只依赖标准库，可独立导入、独立测试（不 import config/draw，避免副作用）；
- 每次调用返回全新副本（含 visual.elements），调用方可放心修改；
- visual.elements/palette/camera 只取下方白名单词汇，供作画代理按词作画；
- visual.beat 即剧情节拍（1..N），作画代理用它决定烟花进度：
  beat 1~2 未燃放 → 3 升空 → 4 盛放 → 5 流连 → 6 余烬散尽。
"""
from __future__ import annotations

THEME_KEYWORDS = ("烟花", "海边", "海滩", "少女", "夏日", "夏天", "海", "浴衣")

# ---- 作画代理已实现的词汇白名单（scene["visual"] 的取值必须落在这些集合内）----
PALETTES = ("dusk_fireworks", "night_fireworks")
CAMERAS = ("slow_push_in", "slow_pull_out", "pan_left", "pan_right", "static")
ELEMENTS = (
    "dusk_sky", "night_sky", "sea", "sea_reflection", "fireworks",
    "fireworks_launch", "girl_twin_tails", "girl_back_view", "girl_smile",
    "pier", "beach", "sparklers", "sparkler_glow", "stars", "clouds",
    "waves", "silhouette",
)

# ---- 主题剧本数据：6 幕，情绪递进，总时长 22.5s（16~24s 区间内）----
_STORY = (
    {
        "id": "s01",
        "narration": "夏日的黄昏，海风带着咸味，轻轻掠过少女的发梢。",
        "subtitle": "夏日黄昏的海边",
        "duration": 4.0,
        "visual": {
            "location": "seaside",
            "palette": "dusk_fireworks",
            "elements": ("dusk_sky", "clouds", "sea", "waves", "beach",
                         "girl_twin_tails"),
            "camera": "slow_pull_out",   # 开场：由近及远交代环境
            "beat": 1,
        },
    },
    {
        "id": "s02",
        "narration": "她提着裙角，一步一步走向栈桥的尽头。",
        "subtitle": "走向栈桥尽头",
        "duration": 3.5,
        "visual": {
            "location": "seaside",
            "palette": "dusk_fireworks",
            "elements": ("dusk_sky", "sea", "waves", "pier", "girl_twin_tails",
                         "girl_back_view"),
            "camera": "pan_right",       # 横移跟拍走向栈桥
            "beat": 2,
        },
    },
    {
        "id": "s03",
        "narration": "夜幕落下，第一发烟花呼啸着冲上天空。",
        "subtitle": "烟花升空了",
        "duration": 3.5,
        "visual": {
            "location": "seaside",
            "palette": "dusk_fireworks",
            "elements": ("night_sky", "sea", "pier", "fireworks_launch",
                         "girl_back_view"),
            "camera": "slow_push_in",    # 随烟花上冲推进
            "beat": 3,
        },
    },
    {
        "id": "s04",
        "narration": "轰的一声，金色的花在夜空盛放，映亮了她的眼睛。",
        "subtitle": "盛放的瞬间",
        "duration": 4.0,
        "visual": {
            "location": "seaside",
            "palette": "night_fireworks",
            "elements": ("night_sky", "fireworks", "sea_reflection", "stars",
                         "girl_twin_tails", "girl_smile"),
            "camera": "static",          # 高潮定格，让烟花呼吸
            "beat": 4,
        },
    },
    {
        "id": "s05",
        "narration": "她合起双手，悄悄许下愿望，回眸时眼里有星光。",
        "subtitle": "回眸许愿",
        "duration": 4.0,
        "visual": {
            "location": "seaside",
            "palette": "night_fireworks",
            "elements": ("night_sky", "fireworks", "sparklers", "sparkler_glow",
                         "stars", "girl_twin_tails", "girl_smile"),
            "camera": "slow_push_in",    # 推向回眸的脸，情绪顶点
            "beat": 5,
        },
    },
    {
        "id": "s06",
        "narration": "烟花散尽，海浪声轻轻响起，这个夏天，会被记得很久。",
        "subtitle": "夏夜落幕之后",
        "duration": 3.5,
        "visual": {
            "location": "seaside",
            "palette": "night_fireworks",
            "elements": ("night_sky", "stars", "sea", "sea_reflection", "waves",
                         "silhouette", "girl_back_view"),
            "camera": "slow_pull_out",   # 收尾：渐远渐暗的余韵
            "beat": 6,
        },
    },
)

# ---- 人设基础规格（命中主题时返回；浴衣主题时换装）----
_SHEET = {
    "name": "夏铃",
    "outfit": "白色水手服夏装+蓝色短裙",
    "hair": "深蓝双马尾+发绳",
    "props": ["仙女棒"],
    "mood": "期待",
}


def _hit(idea) -> bool:
    """idea 是否命中主题关键词（None/空串一律未命中）。"""
    return bool(idea) and any(k in idea for k in THEME_KEYWORDS)


def get_scenes(idea) -> list[dict] | None:
    """idea 命中 THEME_KEYWORDS 时返回 4~6 幕场景 dict 列表；未命中返回 None（调用方走原模板）。

    每幕结构：
    {
      "id": "s01",
      "narration": "第一人称/第三人称短旁白，≤28 个汉字",
      "subtitle": "画面字幕，≤12 个汉字",
      "duration": 4.0,   # 秒，总时长控制在 16~24s
      "visual": {
        "location": "seaside",
        "palette": "dusk_fireworks",
        "elements": [...],          # 只取 ELEMENTS 白名单词汇
        "camera": "slow_push_in",   # CAMERAS 之一
        "beat": 1,                  # 剧情节拍 1..N，作画代理用它决定烟花进度等
      },
    }
    """
    if not _hit(idea):
        return None
    scenes = []
    for s in _STORY:
        v = s["visual"]
        scenes.append({
            "id": s["id"],
            "narration": s["narration"],
            "subtitle": s["subtitle"],
            "duration": s["duration"],
            "visual": {
                "location": v["location"],
                "palette": v["palette"],
                "elements": list(v["elements"]),
                "camera": v["camera"],
                "beat": v["beat"],
            },
        })
    return scenes


def get_character_sheet_spec(idea) -> dict | None:
    """命中主题时返回人设规格 dict（未命中 None）。

    默认：{"name": "夏铃", "outfit": "白色水手服夏装+蓝色短裙",
           "hair": "深蓝双马尾+发绳", "props": ["仙女棒"], "mood": "期待"}
    例外：idea 含「浴衣」时 outfit 换为藏青色金鱼图案浴衣（其余字段不变）。
    """
    if not _hit(idea):
        return None
    spec = {k: list(v) if isinstance(v, list) else v for k, v in _SHEET.items()}
    if "浴衣" in idea:
        spec["outfit"] = "藏青色金鱼图案浴衣+木屐"
    return spec


if __name__ == "__main__":  # 手动自检：python theme_story.py "夏日烟花少女海边"
    import sys
    demo = sys.argv[1] if len(sys.argv) > 1 else "夏日烟花少女海边"
    ss = get_scenes(demo)
    print(f"idea={demo!r} → {'未命中' if ss is None else f'{len(ss)} 幕'}")
    for sc in ss or []:
        print(f"{sc['id']} [{sc['duration']}s] beat{sc['visual']['beat']} "
              f"{sc['visual']['camera']} | {sc['subtitle']} | {sc['narration']}")
        print(f"      elements={sc['visual']['elements']}")
    print(f"人设: {get_character_sheet_spec(demo)}")
