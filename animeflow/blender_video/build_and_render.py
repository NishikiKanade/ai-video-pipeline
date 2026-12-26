"""「夏日烟花少女海边」— Blender 4.5 无头三维场景生成与渲染器。

用法（宿主机直接跑，Blender 自带 Python）：
  blender -b -P animeflow/blender_video/build_and_render.py -- --preview
  blender -b -P animeflow/blender_video/build_and_render.py -- --benchmark
  blender -b -P animeflow/blender_video/build_and_render.py -- --render --engine cycles --out /tmp/blender_frames

设计要点：
- 剧本来源 animeflow/theme_story.get_scenes()（6 幕 22.5s，fps=12 → 270 帧）
- 确定性：全部随机来自固定种子/固定构建顺序，--benchmark 里做逐像素双渲染校验
- 引擎：WORKBENCH（草稿）与 CYCLES 低采样+OIDN 降噪（成片）；EEVEE 无头不可用，不用
- 每帧动态：海面 numpy 位移；其余（相机/灯光/粒子/天色）全部关键帧
"""
from __future__ import annotations

import argparse
import bmesh
import bpy
import hashlib
import math
import random
import sys
import time
from pathlib import Path

import numpy as np
from mathutils import Vector

_HERE = Path(__file__).resolve()
_ANIMEFLOW = _HERE.parent.parent
if str(_ANIMEFLOW) not in sys.path:
    sys.path.insert(0, str(_ANIMEFLOW))

import theme_story  # noqa: E402  剧本来源（分镜/节拍/运镜）

FPS = 12
PREVIEW_DIR = Path("/tmp/blender_preview")
BENCH_DIR = Path("/tmp/blender_bench")

# 线性空间颜色
GOLD, CRIMSON, PINK, AQUA = (1.0, 0.72, 0.30), (1.0, 0.30, 0.38), (0.92, 0.42, 0.86), (0.42, 0.78, 1.0)
COLORS = {"gold": GOLD, "crimson": CRIMSON, "pink": PINK, "aqua": AQUA}
# particle_size 对 OBJECT 实例是绝对尺度（米），不是几何倍率
CLS = {"big": dict(count=240, speed=4.6, size=0.28, life=44),
       "mid": dict(count=170, speed=4.0, size=0.22, life=38),
       "small": dict(count=120, speed=3.4, size=0.17, life=32),
       "small9": dict(count=120, speed=3.4, size=0.17, life=30)}
LIGHT_E = {"big": 14000.0, "mid": 9000.0, "small": 5500.0, "small9": 5500.0}

# (name, color, 发射点(x,y), 炸点(x,y,z), launch帧, rise帧数, size类)
SHELLS = [
    ("fw1", "gold", (-6, -42), (-6, -40, 17), 94, 12, "mid"),
    ("fw2", "crimson", (10, -44), (10, -42, 15), 112, 12, "small"),
    ("fw3", "gold", (0, -46), (-2, -44, 20), 131, 11, "big"),
    ("fw4", "crimson", (-14, -48), (-12, -46, 22), 143, 10, "mid"),
    ("fw5", "pink", (13, -47), (11, -45, 24), 154, 10, "big"),
    ("fw6", "aqua", (-3, -50), (-1, -48, 26), 166, 9, "mid"),
    ("fw7", "gold", (6, -52), (5, -50, 24), 186, 10, "small"),
    ("fw8", "pink", (-16, -54), (-14, -52, 28), 202, 10, "small"),
    ("fw9", "aqua", (15, -55), (13, -53, 30), 216, 9, "small9"),
]

CAM_PLAN = {
    "s01": dict(lens=28, cam=[(0, (3.6, 15.4, 1.30)), (47, (5.6, 18.6, 2.7))],
                tgt=[(0, (2, 13, 1.55)), (47, (2, 13, 1.62))]),
    "s02": dict(lens=32, cam=[(48, (-1.8, 16.8, 1.55)), (89, (4.4, 16.4, 1.55))],
                tgt=[(48, (2, 13.8, 1.5)), (70, (2, 8.4, 1.5)), (78, (2, 6.7, 1.5)), (89, (2, 5.4, 1.5))]),
    "s03": dict(lens=24, cam=[(90, (2.4, 9.0, 1.6)), (131, (2.3, 6.6, 2.0))],
                tgt=[(90, (2, 4.6, 1.5)), (98, (2, 4.6, 1.7)), (106, (-6, -40, 9)),
                     (118, (-6, -40, 14)), (131, (-6, -40, 17))]),
    "s04": dict(lens=24, cam=[(132, (1.8, 9.2, 2.6)), (179, (1.8, 9.2, 2.6))],
                tgt=[(132, (0, -44, 14)), (179, (0, -44, 14))]),
    "s05": dict(lens=34, cam=[(180, (5.8, 11.5, 1.7)), (227, (3.6, 8.6, 1.55))],
                tgt=[(180, (2, 4.6, 1.50)), (227, (2, 4.6, 1.50))]),
    "s06": dict(lens=28, cam=[(228, (3.0, 10.0, 2.4)), (269, (-1.5, 19.0, 5.2))],
                tgt=[(228, (2, 4.6, 1.4)), (269, (2, 4.6, 1.4))]),
}


# ---------------------------------------------------------------- 基础工具
def _sm(t):
    t = max(0.0, min(1.0, t))
    return t * t * (3.0 - 2.0 * t)


def link(nt, a, b):
    return nt.links.new(a, b)


def make_mat(name, base, rough=0.5, metal=0.0, wb=(0.7, 0.7, 0.7, 1.0)):
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    nt = m.node_tree
    bsdf = nt.nodes.get("Principled BSDF")
    bsdf.name = "BSDF"
    bsdf.inputs["Base Color"].default_value = (*base, 1.0)
    bsdf.inputs["Roughness"].default_value = rough
    bsdf.inputs["Metallic"].default_value = metal
    for key in ("Specular IOR Level", "Specular"):
        if key in bsdf.inputs:
            bsdf.inputs[key].default_value = 0.4
            break
    m.diffuse_color = wb
    return m


def make_emit(name, color, strength, wb=(1.0, 1.0, 1.0, 1.0)):
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    nt = m.node_tree
    nt.nodes.clear()
    em = nt.nodes.new("ShaderNodeEmission")
    em.name = "Emit"
    em.inputs["Color"].default_value = (*color, 1.0)
    em.inputs["Strength"].default_value = strength
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    link(nt, em.outputs[0], out.inputs[0])
    m.diffuse_color = wb
    return m


def make_grid(scene, name, mat, cx, cy, cz, sx, sy, nx, ny):
    """显式构建网格：返回 (obj, xs, ys)。顶点行主序，逐帧位移用。"""
    mesh = bpy.data.meshes.new(name)
    xs = np.linspace(cx - sx / 2, cx + sx / 2, nx + 1)
    ys = np.linspace(cy - sy / 2, cy + sy / 2, ny + 1)
    verts, faces = [], []
    for j, y in enumerate(ys):
        for i, x in enumerate(xs):
            verts.append((float(x), float(y), cz))
    for j in range(ny):
        for i in range(nx):
            a = j * (nx + 1) + i
            faces.append((a, a + 1, a + (nx + 1) + 1, a + (nx + 1)))
    mesh.from_pydata(verts, [], faces)
    mesh.update()
    for p in mesh.polygons:
        p.use_smooth = True
    ob = bpy.data.objects.new(name, mesh)
    scene.collection.objects.link(ob)
    if mat:
        ob.data.materials.append(mat)
    return ob, xs, ys


def prim_sphere(scene, name, mat, r, loc, scale=(1, 1, 1), seg=16, ring=10):
    bm = bmesh.new()
    bmesh.ops.create_uvsphere(bm, u_segments=seg, v_segments=ring, radius=r)
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    ob = bpy.data.objects.new(name, me)
    scene.collection.objects.link(ob)
    ob.location = loc
    ob.scale = scale
    if mat:
        me.materials.append(mat)
    for p in me.polygons:
        p.use_smooth = True
    return ob


def prim_cone(scene, name, mat, r1, r2, depth, loc, rot=(0, 0, 0), seg=18):
    bm = bmesh.new()
    bmesh.ops.create_cone(bm, radius1=r1, radius2=r2, depth=depth, segments=seg, cap_ends=True)
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    ob = bpy.data.objects.new(name, me)
    scene.collection.objects.link(ob)
    ob.location = loc
    ob.rotation_euler = rot
    if mat:
        me.materials.append(mat)
    return ob


def prim_cyl(scene, name, mat, r, depth, loc, rot=(0, 0, 0), seg=14):
    return prim_cone(scene, name, mat, r, r, depth, loc, rot, seg)


def prim_box(scene, name, mat, size, loc, rot=(0, 0, 0)):
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1.0)
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    ob = bpy.data.objects.new(name, me)
    scene.collection.objects.link(ob)
    ob.location = loc
    ob.scale = size
    ob.rotation_euler = rot
    if mat:
        me.materials.append(mat)
    return ob


def kf(db, path, frame):
    return db.keyframe_insert(data_path=path, frame=frame)


def all_linear():
    for act in bpy.data.actions:
        for fc in act.fcurves:
            for kp in fc.keyframe_points:
                kp.interpolation = "LINEAR"


# ---------------------------------------------------------------- 场景构建
def build_scene(idea="夏日烟花少女海边", fps=FPS):
    # 注意：不能用 bpy.ops.wm.read_factory_settings(use_empty=True)——4.5 无头模式下
    # 它会让后续所有节点 socket 的 keyframe_insert 静默失效（返回 True 但不落盘）。
    # 改为手动清空默认对象。
    for ob in list(bpy.data.objects):
        bpy.data.objects.remove(ob, do_unlink=True)
    scene = bpy.context.scene
    scene.render.fps = fps
    story = theme_story.get_scenes(idea)
    if not story:
        raise SystemExit(f"theme_story 未命中主题: {idea}")
    ranges, f = [], 0
    for i, sc in enumerate(story):
        n = round(float(sc["duration"]) * fps)
        ranges.append(dict(i=i, id=sc["id"], f0=f, f1=f + n - 1, sc=sc))
        f += n
    total = f
    scene.frame_start = 0
    scene.frame_end = total - 1

    # ---------- 材质 ----------
    sea_mat = make_mat("Sea", (0.10, 0.15, 0.20), rough=0.14, metal=0.10, wb=(0.06, 0.13, 0.22, 1))
    sand_mat = make_mat("Sand", (0.30, 0.23, 0.17), rough=0.85, wb=(0.42, 0.35, 0.28, 1))
    wood_mat = make_mat("Wood", (0.055, 0.04, 0.032), rough=0.8, wb=(0.18, 0.14, 0.11, 1))
    girl_mat = make_mat("Girl", (0.035, 0.04, 0.075), rough=0.5, wb=(0.07, 0.09, 0.16, 1))
    cloud_mat = make_mat("Cloud", (0.05, 0.065, 0.11), rough=1.0, wb=(0.10, 0.12, 0.18, 1))
    dune_mat = make_mat("Dune", (0.015, 0.02, 0.035), rough=1.0, wb=(0.05, 0.06, 0.10, 1))
    moon_mat = make_emit("Moon", (0.92, 0.95, 1.0), 0.7)
    spark_mat = make_emit("Sparkler", (1.0, 0.80, 0.45), 18.0, wb=(1.0, 0.8, 0.45, 1))
    launch_mat = make_emit("LaunchOrb", (1.0, 0.85, 0.55), 30.0, wb=(1.0, 0.85, 0.55, 1))

    # ---------- 世界（渐变夜空 + 星星）----------
    w = bpy.data.worlds.new("SummerNightSky")
    scene.world = w
    w.use_nodes = True
    wnt = w.node_tree
    wnt.nodes.clear()
    wout = wnt.nodes.new("ShaderNodeOutputWorld")
    bg = wnt.nodes.new("ShaderNodeBackground")
    bg.name = "BG"
    bg.inputs["Strength"].default_value = 1.0
    add = wnt.nodes.new("ShaderNodeAddShader")
    tex = wnt.nodes.new("ShaderNodeTexCoord")
    tex.name = "TC"
    sep = wnt.nodes.new("ShaderNodeSeparateXYZ")
    mr = wnt.nodes.new("ShaderNodeMapRange")
    mr.name = "ZRange"
    mr.inputs["From Min"].default_value = -0.05
    mr.inputs["From Max"].default_value = 0.62
    mr.clamp = True
    ramp = wnt.nodes.new("ShaderNodeValToRGB")
    ramp.name = "SkyRamp"
    noise = wnt.nodes.new("ShaderNodeTexNoise")
    noise.name = "StarNoise"
    noise.inputs["Scale"].default_value = 260.0
    noise.inputs["Detail"].default_value = 1.2
    cut = wnt.nodes.new("ShaderNodeValToRGB")
    cut.name = "StarCut"
    cut.color_ramp.elements[0].position = 0.74
    cut.color_ramp.elements[0].color = (0, 0, 0, 1)
    e1 = cut.color_ramp.elements[1]
    e1.position = 0.79
    e1.color = (1, 1, 1, 1)
    smask = wnt.nodes.new("ShaderNodeMapRange")
    smask.name = "StarMask"
    smask.inputs["From Min"].default_value = 0.10
    smask.inputs["From Max"].default_value = 0.34
    smask.clamp = True
    samt = wnt.nodes.new("ShaderNodeMath")
    samt.name = "StarAmt"
    samt.operation = "MULTIPLY"
    samt.inputs[1].default_value = 0.25
    star_em = wnt.nodes.new("ShaderNodeEmission")
    star_em.inputs["Color"].default_value = (0.85, 0.90, 1.0, 1.0)
    link(wnt, tex.outputs["Generated"], sep.inputs[0])
    link(wnt, sep.outputs["Z"], mr.inputs[0])
    link(wnt, mr.outputs[0], ramp.inputs[0])
    link(wnt, tex.outputs["Generated"], noise.inputs[0])
    link(wnt, noise.outputs["Fac"], cut.inputs[0])
    link(wnt, sep.outputs["Z"], smask.inputs[0])
    link(wnt, cut.outputs["Color"], samt.inputs[0])
    link(wnt, smask.outputs[0], samt.inputs[1])
    link(wnt, samt.outputs[0], star_em.inputs["Strength"])
    link(wnt, ramp.outputs["Color"], bg.inputs["Color"])
    link(wnt, bg.outputs[0], add.inputs[0])
    link(wnt, star_em.outputs[0], add.inputs[1])
    link(wnt, add.outputs[0], wout.inputs[0])
    ramp.color_ramp.elements[0].position = 0.0
    ramp.color_ramp.elements[0].color = (0.016, 0.02, 0.04, 1)
    while len(ramp.color_ramp.elements) < 6:
        ramp.color_ramp.elements.new(0.5)
    sky_stops = [
        (0.00, (0.016, 0.02, 0.04), (0.003, 0.004, 0.010)),
        (0.10, (1.00, 0.40, 0.14), (0.030, 0.060, 0.120)),
        (0.20, (0.62, 0.22, 0.20), (0.022, 0.045, 0.100)),
        (0.34, (0.26, 0.17, 0.34), (0.014, 0.030, 0.075)),
        (0.58, (0.08, 0.095, 0.22), (0.006, 0.014, 0.045)),
        (1.00, (0.028, 0.04, 0.11), (0.0015, 0.003, 0.012)),
    ]
    night_at, dusk_at = 132, 86
    for i, (pos, dusk, night) in enumerate(sky_stops):
        el = ramp.color_ramp.elements[i]
        el.position = pos
        el.color = (*dusk, 1)
        el.keyframe_insert("color", frame=0)
        el.keyframe_insert("color", frame=dusk_at)
        el.color = (*night, 1)
        el.keyframe_insert("color", frame=night_at)
        el.keyframe_insert("color", frame=total)
    star_keys = [(0, 0.25), (dusk_at, 0.30), (night_at, 1.0), (total, 1.0)]
    for fr, v in star_keys:
        samt.outputs[0].default_value = v
        samt.outputs[0].keyframe_insert("default_value", frame=fr)

    # ---------- 海面 ----------
    sea_ob, sea_xs, sea_ys = make_grid(scene, "Sea", sea_mat, 0, -60, 0, 240, 240, 96, 96)
    sea_me = sea_ob.data
    sea_n = len(sea_me.vertices)
    sea_vx = np.repeat(sea_xs, len(sea_ys))
    sea_vy = np.tile(sea_ys, len(sea_xs))
    # 微波材质（随帧流动）
    tc = wnt.nodes  # noqa（占位避免误用）
    mnt = sea_mat.node_tree
    mapn = mnt.nodes.new("ShaderNodeMapping")
    mapn.name = "SeaMap"
    nz = mnt.nodes.new("ShaderNodeTexNoise")
    nz.name = "SeaNoise"
    nz.inputs["Scale"].default_value = 1.6
    nz.inputs["Detail"].default_value = 3.0
    nz.inputs["Roughness"].default_value = 0.55
    bmp = mnt.nodes.new("ShaderNodeBump")
    bmp.name = "SeaBump"
    bmp.inputs["Strength"].default_value = 0.22
    bmp.inputs["Distance"].default_value = 0.08
    tc2 = mnt.nodes.new("ShaderNodeTexCoord")
    link(mnt, tc2.outputs["Object"], mapn.inputs[0])
    link(mnt, mapn.outputs[0], nz.inputs[0])
    link(mnt, nz.outputs["Fac"], bmp.inputs[0])
    link(mnt, bmp.outputs[0], mnt.nodes["BSDF"].inputs["Normal"])
    mapn.inputs[1].default_value = (0, 0, 0)
    mapn.inputs[1].keyframe_insert("default_value", frame=0)
    mapn.inputs[1].default_value = (44, 30, 0)
    mapn.inputs[1].keyframe_insert("default_value", frame=total)

    # ---------- 沙滩与远景 ----------
    make_grid(scene, "Sand", sand_mat, 0, 20.5, 0.04, 28, 28, 8, 8)
    for name, loc, sc in (("DuneA", (-6, 30, 0.0), (9, 2.2, 1.3)),
                          ("DuneB", (11, 31, 0.0), (7, 2.0, 1.1))):
        ob = prim_sphere(scene, name, dune_mat, 1.0, loc, sc, seg=12, ring=8)
        ob.rotation_euler = (0, 0, 0.3 if name == "DuneA" else -0.2)
    # 云（碟形剪影观感差，移除；夜空由星星/月亮承担）
    sand_bsdf = sand_mat.node_tree.nodes["BSDF"]
    for fr, col in ((0, (0.30, 0.23, 0.17, 1)), (dusk_at, (0.30, 0.23, 0.17, 1)),
                    (night_at, (0.02, 0.024, 0.038, 1)), (total, (0.02, 0.024, 0.038, 1))):
        sand_bsdf.inputs[0].default_value = col
        sand_bsdf.inputs[0].keyframe_insert("default_value", frame=fr)

    # ---------- 月亮 + 月光 ----------
    moon_mat_node = moon_mat.node_tree.nodes["Emit"]
    for fr, v in ((0, 0.7), (dusk_at, 0.9), (night_at, 1.6), (total, 1.6)):
        moon_mat_node.inputs["Strength"].default_value = v
        moon_mat_node.inputs[1].keyframe_insert("default_value", frame=fr)
    bm = bmesh.new()
    bmesh.ops.create_circle(bm, radius=5.0, cap_ends=True, segments=48)
    me = bpy.data.meshes.new("Moon")
    bm.to_mesh(me)
    bm.free()
    moon = bpy.data.objects.new("Moon", me)
    scene.collection.objects.link(moon)
    moon.location = (-34, -110, 48)
    moon.rotation_euler = (math.radians(-90), 0, 0)
    me.materials.append(moon_mat)
    sun_data = bpy.data.lights.new("MoonLight", "SUN")
    sun_data.energy = 0.12
    sun_data.color = (0.75, 0.82, 1.0)
    sun = bpy.data.objects.new("MoonLight", sun_data)
    scene.collection.objects.link(sun)
    d = Vector((-34, -110, 48)).normalized()
    sun.rotation_euler = d.to_track_quat("-Z", "Y").to_euler()
    for fr, v in ((0, 0.12), (dusk_at, 0.14), (night_at, 0.42), (total, 0.42)):
        sun_data.energy = v
        kf(sun_data, "energy", fr)

    # ---------- 栈桥 ----------
    y = 15.5
    while y >= 4.0:
        prim_box(scene, f"Plank{y:.1f}", wood_mat, (1.7, 0.90, 0.09), (2, y, 0.55))
        y -= 0.94
    for py in (15.2, 12.6, 10.0, 7.4, 4.8):
        for sx in (-0.72, 0.72):
            prim_cyl(scene, f"Pier{py:.1f}{sx:+.2f}", wood_mat, 0.10, 1.9,
                     (2 + sx, py, -0.35), seg=10)

    # ---------- 少女（剪影）----------
    root = bpy.data.objects.new("GirlRoot", None)
    scene.collection.objects.link(root)
    head = bpy.data.objects.new("GirlHead", None)
    scene.collection.objects.link(head)
    head.parent = root
    head.location = (0, 0, 0.93)
    prim_cone(scene, "GirlSkirt", girl_mat, 0.34, 0.13, 0.42, (0, 0, 0.30), seg=20)
    prim_cyl(scene, "GirlTorso", girl_mat, 0.125, 0.30, (0, 0, 0.60), seg=16)
    hd = prim_sphere(scene, "GirlFace", girl_mat, 0.135, (0, 0, 0), seg=20, ring=14)
    hd.parent = head
    for sx in (-0.105, 0.105):
        b = prim_sphere(scene, f"Bow{sx:+.3f}", girl_mat, 0.042, (sx, 0.01, 0.10), seg=10, ring=8)
        b.parent = head
    for sx in (-0.145, 0.145):
        arm = prim_cyl(scene, f"Arm{sx:+.3f}", girl_mat, 0.036, 0.30,
                       (sx, -0.03, 0.58), rot=(0.10, 0, sx * 0.30), seg=10)
        arm.parent = root
    for side in (-1, 1):
        cu = bpy.data.curves.new(f"Tail{side}", "CURVE")
        cu.dimensions = "3D"
        cu.bevel_depth = 0.042
        cu.bevel_resolution = 3
        cu.resolution_u = 8
        sp = cu.splines.new("BEZIER")
        sp.bezier_points.add(3)
        pts = [(0.105, 0.02, 0.02), (0.225, 0.03, -0.18), (0.30, 0.05, -0.40), (0.21, 0.02, -0.55)]
        for i, (px, py2, pz) in enumerate(pts):
            bp = sp.bezier_points[i]
            bp.co = (side * px, py2, pz)
            bp.handle_left_type = bp.handle_right_type = "AUTO"
        ob = bpy.data.objects.new(f"Tail{side}", cu)
        scene.collection.objects.link(ob)
        ob.parent = head
        cu.materials.append(girl_mat)

    # 少女逐帧位姿（走位/摇摆/回眸）
    walk = [(48, 13.0), (70, 7.6), (78, 5.9), (89, 4.6)]
    for fr in range(total):
        t = fr / fps
        sway = 0.035 * math.sin(2 * math.pi * t / 3.4)
        turn = 0.0
        if 184 <= fr <= 192:
            turn = 0.55 * _sm((fr - 184) / 8)
        elif 192 < fr <= 228:
            turn = 0.55
        elif 228 < fr <= 238:
            turn = 0.55 * (1 - _sm((fr - 228) / 10))
        y, z = 13.0, 0.46
        if 48 <= fr <= 89:
            for (f0, y0), (f1, y1) in zip(walk, walk[1:]):
                if f0 <= fr <= f1:
                    y = y0 + (y1 - y0) * (fr - f0) / (f1 - f0)
                    break
            z = 0.46 + 0.016 * abs(math.sin(math.pi * (fr - 48) / 3.5))
        elif fr > 89:
            y, z = 4.6, 0.46
        root.location = (2.0, y, z)
        root.rotation_euler = (0.02 * math.sin(2 * math.pi * t / 3.7), 0, sway + turn)
        kf(root, "location", fr)
        kf(root, "rotation_euler", fr)

    # ---------- 仙女棒 ----------
    sroot = bpy.data.objects.new("SparkRoot", None)
    scene.collection.objects.link(sroot)
    sroot.parent = root
    sroot.location = (0.15, -0.14, 0.50)
    spark_light = bpy.data.lights.new("SparkLight", "POINT")
    spark_light.color = (1.0, 0.72, 0.35)
    spark_light.shadow_soft_size = 0.03
    spark_lamp = bpy.data.objects.new("SparkLight", spark_light)
    scene.collection.objects.link(spark_lamp)
    spark_lamp.parent = sroot
    rngs = random.Random(20260704)
    for i in range(5):
        off = (rngs.uniform(-0.04, 0.04), rngs.uniform(-0.04, 0.04), rngs.uniform(-0.04, 0.04))
        ob = prim_sphere(scene, f"Spark{i}", spark_mat, 0.011, off, seg=6, ring=4)
        ob.parent = sroot
    snt = spark_mat.node_tree
    flick = snt.nodes.new("ShaderNodeValue")
    flick.name = "Flick"
    mul = snt.nodes.new("ShaderNodeMath")
    mul.operation = "MULTIPLY"
    mul.inputs[1].default_value = 4.0
    link(snt, flick.outputs[0], mul.inputs[0])
    link(snt, mul.outputs[0], snt.nodes["Emit"].inputs["Strength"])
    for fr in range(0, total):
        if fr < 182:
            v = 0.0
        else:
            t = fr / fps
            v = 5.0 + 2.6 * math.sin(16 * t) + 1.5 * random.Random(fr * 7 + 3).random()
        flick.outputs[0].default_value = v
        flick.outputs[0].keyframe_insert("default_value", frame=fr)
        spark_light.energy = v * 0.42
        kf(spark_light, "energy", fr)

    # ---------- 烟花 ----------
    orb_proto = {}
    for name, cname, site, apex, launch, rise, cls in SHELLS:
        burst = launch + rise
        col = COLORS[cname]
        orb = prim_sphere(scene, f"{name}Orb", None, 0.10, (0, 0, 0), seg=10, ring=6)
        orb.hide_render = True
        # 发射器必须可见：hide_render=True 会连带整个粒子系统不渲染（4.5 无头实测）
        em_ob = prim_sphere(scene, f"{name}Emit", None, 0.05, apex, seg=8, ring=6)
        m = make_emit(f"{name}Mat", col, 8.0, wb=(*col, 1))
        snt2 = m.node_tree
        pi = snt2.nodes.new("ShaderNodeParticleInfo")
        dv = snt2.nodes.new("ShaderNodeMath")
        dv.operation = "DIVIDE"
        iv = snt2.nodes.new("ShaderNodeMath")
        iv.operation = "SUBTRACT"
        iv.inputs[0].default_value = 1.0
        pw = snt2.nodes.new("ShaderNodeMath")
        pw.operation = "POWER"
        pw.inputs[1].default_value = 1.6
        ml = snt2.nodes.new("ShaderNodeMath")
        ml.operation = "MULTIPLY"
        ml.inputs[1].default_value = 12.0
        link(snt2, pi.outputs["Age"], dv.inputs[0])
        link(snt2, pi.outputs["Lifetime"], dv.inputs[1])
        link(snt2, dv.outputs[0], iv.inputs[1])
        link(snt2, iv.outputs[0], pw.inputs[0])
        link(snt2, pw.outputs[0], ml.inputs[0])
        link(snt2, ml.outputs[0], snt2.nodes["Emit"].inputs["Strength"])
        # 独立的可见实例球：发射器 hide_render=True 时其粒子实例不会渲染，
        # 必须用一个可见对象做 instance（同时充当炸点核心闪光）
        inst = prim_sphere(scene, f"{name}Inst", m, 0.05, apex, seg=6, ring=4)
        em_ob.data.materials.append(m)
        em_ob.modifiers.new(name, "PARTICLE_SYSTEM")   # 挂在炸点发射器上（此前误挂到沙丘对象）
        psys = em_ob.particle_systems[-1]
        ps = bpy.data.particles.new(name)
        psys.settings = ps
        cfg = CLS[cls]
        ps.count = cfg["count"]
        ps.frame_start = burst
        ps.frame_end = burst
        ps.lifetime = cfg["life"]
        ps.lifetime_random = 0.35
        ps.emit_from = "FACE"
        ps.normal_factor = cfg["speed"]
        ps.factor_random = 0.18
        ps.damping = 0.50
        ps.effector_weights.gravity = 0.046  # 0.046×9.81≈0.45 m/s²（烟花火星缓降）
        ps.render_type = "OBJECT"
        ps.instance_object = inst
        ps.particle_size = cfg["size"]
        ps.size_random = 0.5
        # 发射光点 + 尾迹
        lo = prim_sphere(scene, f"{name}Launch", launch_mat, 0.09, site + (0.8,), seg=8, ring=6)
        lo.scale = (1, 1, 3.2)
        rise_f = max(1, rise)
        for rr in (0.0, 0.5, 0.85, 1.0):
            ff = launch + rr * rise_f
            lo.location = (site[0] + (apex[0] - site[0]) * rr,
                           site[1] + (apex[1] - site[1]) * rr,
                           0.8 + (apex[2] - 0.8) * (1 - (1 - rr) ** 1.7))
            kf(lo, "location", ff)
        lo.scale = (0.004, 0.004, 0.004)
        kf(lo, "scale", burst)
        # 爆炸光
        ld = bpy.data.lights.new(f"{name}Light", "POINT")
        ld.color = tuple(min(1.0, c * 0.7 + 0.3) for c in col)
        ld.shadow_soft_size = 0.5
        lo_l = bpy.data.objects.new(f"{name}Light", ld)
        scene.collection.objects.link(lo_l)
        E = LIGHT_E[cls]
        keys = [(launch, 14.0), (burst - 2, 40.0), (burst, E), (burst + 1, E * 0.55),
                (burst + 3, E * 0.30), (burst + 8, E * 0.15), (burst + 16, E * 0.06),
                (burst + 30, E * 0.02), (burst + 44, 0.0)]
        for fr, v in keys:
            if fr > total:
                break
            ld.energy = max(0.0, v)
            kf(ld, "energy", fr)
        lo_l.location = (site[0], site[1], 1.0)
        kf(lo_l, "location", launch)
        lo_l.location = (apex[0] * 0.5, apex[1] * 0.5 + 10, apex[2] * 0.5)
        kf(lo_l, "location", launch + rise_f // 2)
        lo_l.location = apex
        kf(lo_l, "location", burst)
        orb_proto[name] = orb

    # ---------- 黄昏暖色主光（keyframe：夜晚熄灭）----------
    dusk_data = bpy.data.lights.new("DuskSun", "SUN")
    dusk_data.color = (1.0, 0.55, 0.28)
    dusk_sun = bpy.data.objects.new("DuskSun", dusk_data)
    scene.collection.objects.link(dusk_sun)
    dd = Vector((0.55, 0.80, -0.18)).normalized()
    dusk_sun.rotation_euler = dd.to_track_quat("-Z", "Y").to_euler()
    for fr, v in ((0, 1.5), (dusk_at, 1.2), (night_at, 0.0), (total, 0.0)):
        dusk_data.energy = v
        kf(dusk_data, "energy", fr)
    sea_bsdf = sea_mat.node_tree.nodes["BSDF"]
    for fr, col in ((0, (0.10, 0.15, 0.20, 1)), (dusk_at, (0.10, 0.15, 0.20, 1)),
                    (night_at, (0.028, 0.086, 0.15, 1)), (total, (0.028, 0.086, 0.15, 1))):
        sea_bsdf.inputs[0].default_value = col
        sea_bsdf.inputs[0].keyframe_insert("default_value", frame=fr)

    # ---------- 相机 ----------
    tgt = bpy.data.objects.new("CamTarget", None)
    scene.collection.objects.link(tgt)
    cam_data = bpy.data.cameras.new("Cam")
    cam_data.clip_start = 0.1
    cam_data.clip_end = 500
    cam = bpy.data.objects.new("Cam", cam_data)
    scene.collection.objects.link(cam)
    scene.camera = cam
    tr = cam.constraints.new("TRACK_TO")
    tr.target = tgt
    tr.track_axis = "TRACK_NEGATIVE_Z"
    tr.up_axis = "UP_Z"
    for sid, plan in CAM_PLAN.items():
        keys = list(zip(plan["cam"], plan["tgt"]))
        for (fa, ca), (_, ta) in keys:
            cam.location = ca
            rot = (Vector(ta) - Vector(ca)).to_track_quat("-Z", "Y").to_euler()
            cam.rotation_euler = rot
            kf(cam, "location", fa)
            kf(cam, "rotation_euler", fa)
        for fr, loc in plan["tgt"]:
            tgt.location = loc
            kf(tgt, "location", fr)
        cam_data.lens = plan["lens"]
        kf(cam_data, "lens", plan["cam"][0][0])

    # ---------- 合成器（辉光 + 暗角）----------
    scene.use_nodes = True
    cnt = scene.node_tree
    cnt.nodes.clear()
    rl = cnt.nodes.new("CompositorNodeRLayers")
    gl = cnt.nodes.new("CompositorNodeGlare")
    gl.glare_type = "BLOOM"
    gl.quality = "HIGH"
    for attr, val in (("threshold", 0.85), ("size", 7), ("mix", 0.0)):
        if hasattr(gl, attr):
            try:
                setattr(gl, attr, val)
            except Exception:
                pass
    hs = cnt.nodes.new("CompositorNodeHueSat")
    hs.inputs["Saturation"].default_value = 1.06
    ellipse = cnt.nodes.new("CompositorNodeEllipseMask")
    ellipse.width = 0.94
    ellipse.height = 0.94
    blur = cnt.nodes.new("CompositorNodeBlur")
    blur.size_x = 130
    blur.size_y = 130
    comp = cnt.nodes.new("CompositorNodeComposite")
    link(cnt, rl.outputs["Image"], gl.inputs[0])
    link(cnt, gl.outputs[0], hs.inputs["Image"])
    # 暗角：MixRGB MULTIPLY（Math 节点是标量运算，彩色图喂进去会变灰）
    try:
        mix = cnt.nodes.new("CompositorNodeMixRGB")
        mix.blend_type = "MULTIPLY"
        mix.inputs["Fac"].default_value = 1.0
        mix.name = "Vignette"
        link(cnt, hs.outputs["Image"], mix.inputs[1])
        link(cnt, ellipse.outputs[0], blur.inputs[0])
        link(cnt, blur.outputs[0], inv.inputs[0])
        link(cnt, inv.outputs[0], mix.inputs[2])
        link(cnt, mix.outputs[0], comp.inputs[0])
    except Exception:
        comp2 = cnt.nodes["Composite"]
        link(cnt, hs.outputs["Image"], comp2.inputs[0])

    # ---------- 色彩管理 ----------
    vs = scene.view_settings
    try:
        vs.view_transform = "AgX"
        vs.look = "AgX - Punchy"
        vs.exposure = 0.5
    except Exception:
        vs.view_transform = "Filmic"

    all_linear()
    return dict(scene=scene, story=story, ranges=ranges, total=total, fps=fps,
                sea_ob=sea_ob, sea_xs=sea_xs, sea_ys=sea_ys, sea_n=sea_n,
                sea_me=sea_me, camera=cam, target=tgt, girl_root=root)


# ---------------------------------------------------------------- 每帧动态（海面）
def update_dynamic(ctx, f):
    t = f / ctx["fps"]
    sea_me, xs, ys, n = ctx["sea_me"], ctx["sea_xs"], ctx["sea_ys"], ctx["sea_n"]
    vx = np.repeat(xs, len(ys))
    vy = np.tile(ys, len(xs))
    z = 0.085 * np.sin(0.57 * vx + 0.08 * vy + 1.35 * t)
    z += 0.045 * np.sin(-0.62 * vx + 0.92 * vy - 0.9 * t + 1.7)
    z += 0.02 * np.sin(1.70 * vx - 0.50 * vy + 2.1 * t + 4.0)
    z *= np.clip((12.0 - vy) * 0.14, 0.12, 1.0)   # 近岸变浅
    co = np.empty(n * 3, dtype=np.float32)
    co[0::3] = vx
    co[1::3] = vy
    co[2::3] = z
    sea_me.vertices.foreach_set("co", co)
    sea_me.update()


def render_frame(ctx, f, filepath):
    scene = ctx["scene"]
    scene.frame_set(f)
    update_dynamic(ctx, f)
    scene.render.filepath = str(filepath)
    t0 = time.time()
    bpy.ops.render.render(write_still=True)
    return time.time() - t0


def apply_engine(scene, engine, res, samples=None):
    r = scene.render
    r.resolution_x, r.resolution_y = res
    r.resolution_percentage = 100
    r.image_settings.file_format = "PNG"
    r.image_settings.color_mode = "RGB"
    r.image_settings.compression = 15
    r.use_persistent_data = True
    if engine == "workbench":
        r.engine = "BLENDER_WORKBENCH"
        scene.display.render_aa = "FXAA"
        sh = scene.display.shading
        sh.light = "STUDIO"
        sh.color_type = "MATERIAL"
        sh.background_type = "VIEWPORT"
        sh.show_shadows = True
        sh.shadow_intensity = 0.25
        sh.show_specular_highlight = False
        sh.show_cavity = False
    else:
        r.engine = "CYCLES"
        scene.cycles.device = "CPU"
        scene.cycles.samples = samples or 24
        scene.cycles.use_adaptive_sampling = False
        scene.cycles.use_denoising = True
        try:
            scene.cycles.denoiser = "OPENIMAGEDENOISE"
        except Exception:
            pass
        cp = scene.cycles
        cp.max_bounces = 6
        cp.diffuse_bounces = 2
        cp.glossy_bounces = 2
        cp.transmission_bounces = 0
        cp.transparent_max_bounces = 4
        cp.volume_bounces = 0
        cp.sample_clamp_indirect = 10.0
        cp.use_light_tree = True


# ---------------------------------------------------------------- CLI 动作
def action_preview(idea, res=(270, 480)):
    ctx = build_scene(idea)
    apply_engine(ctx["scene"], "workbench", res)
    PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
    out = []
    for r in ctx["ranges"]:
        f = (r["f0"] + r["f1"]) // 2
        path = PREVIEW_DIR / f"beat_{r['i'] + 1}_{r['id']}.png"
        dt = render_frame(ctx, f, path)
        out.append((r["i"] + 1, r["id"], f, dt))
        print(f"[preview] beat{r['i'] + 1} {r['id']} f={f} -> {path} ({dt:.2f}s)", flush=True)
    print("[preview] done:", out)


def action_benchmark(idea, res=(540, 960), samples=24):
    ctx = build_scene(idea)
    BENCH_DIR.mkdir(parents=True, exist_ok=True)
    f = 168  # 三组烟花同时活跃的最重帧
    apply_engine(ctx["scene"], "workbench", res)
    t_wb = render_frame(ctx, f, BENCH_DIR / "bench_wb.png")
    apply_engine(ctx["scene"], "cycles", res, samples)
    t_cy = render_frame(ctx, f, BENCH_DIR / "bench_cy.png")
    render_frame(ctx, f, BENCH_DIR / "bench_cy_repeat.png")
    a = _pixel_md5(BENCH_DIR / "bench_cy.png")
    b = _pixel_md5(BENCH_DIR / "bench_cy_repeat.png")
    print(f"[benchmark] WORKBENCH f={f} @540x960: {t_wb:.2f}s")
    print(f"[benchmark] CYCLES(samples={samples}, OIDN) f={f}: {t_cy:.2f}s")
    print(f"[benchmark] determinism: {'PASS' if a == b else 'FAIL'} ({a[:12]})")


def _pixel_md5(path):
    im = bpy.data.images.load(str(path))
    px = np.empty(len(im.pixels), dtype=np.float32)
    im.pixels.foreach_get(px)
    h = hashlib.md5(px.tobytes()).hexdigest()
    bpy.data.images.remove(im)
    return h


def action_render(idea, engine, out_dir, res=(540, 960), samples=24, f0=None, f1=None):
    ctx = build_scene(idea)
    apply_engine(ctx["scene"], engine, res, samples)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    f0 = ctx["ranges"][0]["f0"] if f0 is None else f0
    f1 = ctx["ranges"][-1]["f1"] if f1 is None else f1
    times = []
    for f in range(f0, f1 + 1):
        dt = render_frame(ctx, f, out / f"{f:04d}")
        times.append(dt)
        print(f"[render:{engine}] f={f:03d}/{f1}  {dt:5.2f}s", flush=True)
    print(f"[render] done {len(times)} frames  total={sum(times):.1f}s  "
          f"avg={sum(times)/len(times):.2f}s  max={max(times):.2f}s")


def main():
    argv = sys.argv
    argv = argv[argv.index("--") + 1:] if "--" in argv else []
    ap = argparse.ArgumentParser()
    ap.add_argument("--idea", default="夏日烟花少女海边")
    ap.add_argument("--preview", action="store_true")
    ap.add_argument("--benchmark", action="store_true")
    ap.add_argument("--render", action="store_true")
    ap.add_argument("--build-only", action="store_true")
    ap.add_argument("--engine", default="cycles", choices=["cycles", "workbench"])
    ap.add_argument("--out", default="/tmp/blender_frames")
    ap.add_argument("--res", default=None)
    ap.add_argument("--samples", type=int, default=None)
    ap.add_argument("--start", type=int, default=None)
    ap.add_argument("--end", type=int, default=None)
    args = ap.parse_args(argv)
    res = tuple(int(x) for x in args.res.split("x")) if args.res else (540, 960)
    if args.build_only:
        ctx = build_scene(args.idea)
        n_parts = sum(p.count for p in bpy.data.particles)
        n_keys = sum(len(fc.keyframe_points) for act in bpy.data.actions for fc in act.fcurves)
        print(f"[build-only] objects={len(bpy.data.objects)} particles={n_parts} "
              f"keys={n_keys} frames={ctx['total']} fps={ctx['fps']}")
        return
    if args.preview:
        action_preview(args.idea)
    elif args.benchmark:
        action_benchmark(args.idea, res=res, samples=args.samples or 24)
    elif args.render:
        action_render(args.idea, args.engine, args.out, res=res,
                      samples=args.samples or 24, f0=args.start, f1=args.end)
    else:
        print("用法: --preview | --benchmark | --render [--engine cycles|workbench] "
              "[--out DIR] [--res WxH] [--samples N] [--start N --end M] | --build-only")


main()
