"""Blender 白模预演脚本（本地无头运行，零积分）。

根据剧本规格搭"白模框架"：角色胶囊体 + 场景几何 + 机位 + 打光，
输出灰度框架图，用于确认构图/空间关系/镜头语言，再进入正式绘制。

这对应视频里"先搭白模场景、确认镜头走位，再生成正式画面"的思路。

用法：
  blender -b -P blender_previs.py -- <scene.json> <output.png>

scene.json 格式：
  {"id":"s01","visual":"...","shot_type":"全景","camera_move":"缓慢推近",
   "lighting":"暖色灯笼光","characters":1}
"""
import bpy
import sys
import json
import math
from mathutils import Vector

argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
spec_path = argv[0] if argv else None
out = argv[1] if len(argv) > 1 else "previs.png"

scene_spec = {}
if spec_path:
    try:
        scene_spec = json.loads(open(spec_path, encoding="utf-8-sig").read())
    except Exception as e:
        print("SPEC_READ_FAIL:", e)

shot = scene_spec.get("shot_type", "全景")
nchars = scene_spec.get("characters", 1)
lighting = scene_spec.get("lighting", "柔和自然光")

# ---- 清空场景 ----
bpy.ops.object.select_all(action="SELECT")
bpy.ops.object.delete(use_global=False)

scene = bpy.context.scene
scene.render.engine = "BLENDER_WORKBENCH"
scene.display.shading.light = "STUDIO"
scene.display.shading.color_type = "SINGLE"
scene.display.shading.single_color = (0.72, 0.74, 0.78)   # 白模灰
scene.display.shading.show_cavity = True
scene.display.shading.cavity_type = "BOTH"
scene.render.resolution_x = 540
scene.render.resolution_y = 960
scene.render.resolution_percentage = 100
scene.render.film_transparent = False
scene.world.color = (0.12, 0.13, 0.16)

# ---- 地面 ----
bpy.ops.mesh.primitive_plane_add(size=20, location=(0, 0, -1.2))
ground = bpy.context.object
ground.name = "GROUND"

# ---- 场景几何：根据 visual 关键词搭建简单体块 ----
visual = scene_spec.get("visual", "")
if any(k in visual for k in ("祭典", "灯笼", "街", "店", "摊")):
    # 街道/摊位：几个立方体当建筑，球体当灯笼
    for i in range(6):
        x = -4 + i * 1.6
        bpy.ops.mesh.primitive_cube_add(size=1.5, location=(x, 1.5 + (i % 2), 0))
        bpy.context.object.name = f"BUILDING_{i}"
    for i in range(8):
        ang = i / 8 * math.pi * 2
        bpy.ops.mesh.primitive_uv_sphere_add(radius=0.28,
            location=(3.2 * math.cos(ang), 0.5 * math.sin(ang), 1.8 + (i % 3) * 0.4))
        bpy.context.object.name = f"LANTERN_{i}"
elif any(k in visual for k in ("校园", "走廊", "教室", "学校")):
    for i in range(4):
        bpy.ops.mesh.primitive_cube_add(size=2, location=(-3 + i * 2, 3, 0))
        bpy.context.object.name = f"WALL_{i}"
else:
    # 通用：漂浮几何体做空间参照
    for i in range(10):
        ang = i / 10 * math.pi * 2
        bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=1, radius=0.4,
            location=(2.5 * math.cos(ang), 2.5 * math.sin(ang), 0.5))
        bpy.context.object.name = f"REF_{i}"

# ---- 角色白模：胶囊体（头+身），按景别决定站位 ----
for i in range(nchars):
    x = (i - (nchars - 1) / 2) * 1.6
    # 身体（圆柱代替胶囊，Blender 5.2 无 capsule 算子）
    bpy.ops.mesh.primitive_cylinder_add(radius=0.35, depth=1.2, location=(x, 0, 0.1))
    bpy.context.object.name = f"CHAR_{i}_BODY"
    # 头
    bpy.ops.mesh.primitive_uv_sphere_add(radius=0.32, location=(x, 0, 1.05))
    bpy.context.object.name = f"CHAR_{i}_HEAD"

# ---- 机位：按景别决定距离和高度 ----
cam_dist = {"远景": 12, "全景": 9, "中景": 6, "近景": 4, "特写": 2.4}.get(shot, 8)
cam_h = {"远景": 5, "全景": 3.5, "中景": 2.2, "近景": 1.6, "特写": 1.4}.get(shot, 2.5)
bpy.ops.object.camera_add(location=(cam_dist * 0.3, -cam_dist, cam_h))
cam = bpy.context.object
target = Vector((0, 0, 0.4))
cam.rotation_euler = (target - cam.location).to_track_quat("-Z", "Y").to_euler()
cam.data.lens = 50
scene.camera = cam

# ---- 打光指示（Workbench 下用空对象表示光源位置）----
if "暖" in lighting:
    light_color = (0.9, 0.7, 0.4)
    lx, ly, lz = 2, -2, 4
else:
    light_color = (0.5, 0.6, 0.9)
    lx, ly, lz = -2, -2, 5
bpy.ops.object.empty_add(type="SPHERE", location=(lx, ly, lz))
bpy.context.object.name = "LIGHT_MARKER"

scene.render.filepath = out
bpy.ops.render.render(write_still=True)
print("PREVIS_OK:", out, "| shot:", shot, "| chars:", nchars)
