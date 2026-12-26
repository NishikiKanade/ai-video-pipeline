"""统一产物交付：把三个项目的最终产物归集到 D:\\TIAOCAO\\视频产物\\。

设计：不改各项目内部产物路径（避免破坏缓存/DAG/断点续跑），
只在"交付"环节把产物复制到统一目录，并生成 manifest.json 清单。

用法：
  python deliver.py                    # 归集所有项目的最新产物
  python deliver.py --run <run_id>     # 归集指定 animefactory run
  python deliver.py --list             # 列出已归集产物
"""

import sys as _sys
from pathlib import Path as _Path
_ROOT = _Path(__file__).resolve()
for _p in (_ROOT, *_ROOT.parents):
    if (_p / "paths.py").exists():
        if str(_p) not in _sys.path:
            _sys.path.insert(0, str(_p))
        break
import paths as _paths

import argparse
import hashlib
import json
import shutil
from datetime import datetime
from pathlib import Path

DELIVER = _paths.DELIVER
ROOT = _paths.WORKSPACE
MANIFEST = DELIVER / "报告" / "manifest.json"

CATEGORIES = ["剧本", "人设", "分镜", "关键帧", "补帧", "渲染帧", "音频"]


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def copy_item(src, dst):
    if not src.exists():
        return None
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    return {"source": str(src), "delivered": str(dst), "bytes": dst.stat().st_size,
            "sha256_16": sha256(dst)}


def collect_animefactory(run_id=None):
    """归集 animefactory 产物。run_id 为空则取最新成片。"""
    out = ROOT / "animefactory" / "workspace" / "out"
    jobs = ROOT / "animefactory" / "workspace" / "jobs"
    if run_id is None:
        videos = sorted(out.glob("*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True)
        if not videos:
            return []
        run_id = videos[0].stem
    items = []
    v = copy_item(out / f"{run_id}.mp4", DELIVER / "成片" / "animefactory" / f"{run_id}.mp4")
    if v:
        items.append({"type": "成片", **v})
    cover = jobs / run_id / "final" / "cover.png"
    c = copy_item(cover, DELIVER / "封面" / f"{run_id}_cover.png")
    if c:
        items.append({"type": "封面", **c})
    script = jobs / run_id / "script" / "script.json"
    s = copy_item(script, DELIVER / "中间素材" / "剧本" / f"{run_id}_script.json")
    if s:
        items.append({"type": "剧本", **s})
    # 人设/分镜/关键帧各取代表图
    for cat, sub, pattern in [("人设", "character", "sheet.png"),
                              ("分镜", "storyboard", "sb_s01.png"),
                              ("关键帧", "keyframe", "kf_s01_0.png")]:
        f = copy_item(jobs / run_id / sub / pattern,
                      DELIVER / "中间素材" / cat / f"{run_id}_{pattern}")
        if f:
            items.append({"type": cat, **f})
    audio = jobs / run_id / "audio" / "narration.mp3"
    a = copy_item(audio, DELIVER / "中间素材" / "音频" / f"{run_id}_narration.mp3")
    if a:
        items.append({"type": "音频", **a})
    return items


def collect_animeflow():
    """归集 animeflow 的 4 个代表成片。"""
    out = ROOT / "animeflow" / "_workspace" / "08_final"
    items = []
    targets = [
        ("anime.mp4", "animeflow_通用.mp4"),
        ("context_overflow.mp4", "animeflow_上下文已满.mp4"),
        ("sakura_promise/video.mp4", "animeflow_樱花下的约定.mp4"),
        ("mecha_last_battle/video.mp4", "animeflow_机甲少女.mp4"),
        ("rainy_detective/video.mp4", "animeflow_雨夜侦探.mp4"),
    ]
    for src, name in targets:
        f = copy_item(out / src, DELIVER / "成片" / "animeflow" / name)
        if f:
            items.append({"type": "成片", "project": "animeflow", **f})
    for cover in out.glob("*_cover.png"):
        f = copy_item(cover, DELIVER / "封面" / f"animeflow_{cover.name}")
        if f:
            items.append({"type": "封面", "project": "animeflow", **f})
    return items


def collect_videodemo():
    """归集 videodemo 平台成片（最新 1 个）。"""
    out = ROOT / "videodemo" / "_workspace" / "out"
    videos = sorted(out.glob("*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True)
    items = []
    if videos:
        f = copy_item(videos[0], DELIVER / "成片" / "videodemo" / videos[0].name)
        if f:
            items.append({"type": "成片", "project": "videodemo", **f})
    return items


def collect_cloudflow():
    """cloudflow 产物已直接写入统一目录，这里只把它们纳入 manifest。"""
    items = []
    for f in (DELIVER / "成片" / "cloudflow").glob("*.mp4"):
        items.append({"type": "成片", "project": "cloudflow",
                      "source": str(f), "delivered": str(f),
                      "bytes": f.stat().st_size, "sha256_16": sha256(f)})
    return items


def update_manifest(entries):
    data = {"updated_at": datetime.now().isoformat(timespec="seconds"),
            "deliver_root": str(DELIVER), "items": []}
    if MANIFEST.exists():
        try:
            old = json.loads(MANIFEST.read_text(encoding="utf-8"))
            data["items"] = old.get("items", [])
        except Exception:
            pass
    # 按 delivered 路径去重（新条目覆盖旧条目）
    seen = {i["delivered"]: n for n, i in enumerate(data["items"])}
    for e in entries:
        if e["delivered"] in seen:
            data["items"][seen[e["delivered"]]] = e
        else:
            data["items"].append(e)
    MANIFEST.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return data


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", help="指定 animefactory run_id")
    ap.add_argument("--list", action="store_true", help="列出已归集产物")
    args = ap.parse_args()

    if args.list:
        if MANIFEST.exists():
            d = json.loads(MANIFEST.read_text(encoding="utf-8"))
            print(f"更新于 {d['updated_at']}，共 {len(d['items'])} 项：")
            for i in d["items"]:
                print(f"  [{i.get('type')}] {i['delivered']} ({i['bytes']} bytes)")
        else:
            print("尚无归集产物")
        return

    entries = []
    if args.run:
        # 指定 run：只归集该次产物，避免每次交付重复扫描其他项目
        entries += collect_animefactory(args.run)
    else:
        # 无参数：全量归集（三个项目的代表产物）
        entries += collect_animefactory(None)
        entries += collect_animeflow()
        entries += collect_videodemo()
        entries += collect_cloudflow()
    data = update_manifest(entries)
    print(f"归集完成，共 {len(entries)} 项产物 -> {DELIVER}")
    for e in entries:
        print(f"  [{e.get('type')}] {Path(e['delivered']).name}")
    print(f"清单: {MANIFEST}（总计 {len(data['items'])} 项）")


if __name__ == "__main__":
    main()
