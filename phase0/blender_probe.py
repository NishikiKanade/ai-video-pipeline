import os
import bpy
import sys

engine = os.environ.get('RENDER_ENGINE', 'BLENDER_WORKBENCH')
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.mesh.primitive_cube_add(location=(0, 0, 0))
bpy.ops.object.camera_add(location=(4, -4, 3))
cam = bpy.context.object
cam.rotation_euler = (-cam.location).to_track_quat('-Z', 'Y').to_euler()
bpy.context.scene.camera = cam
bpy.ops.object.light_add(type='SUN', location=(2, 2, 5))
bpy.context.scene.render.engine = engine
if engine == 'CYCLES':
    bpy.context.scene.cycles.device = 'CPU'
    bpy.context.scene.cycles.samples = 4
bpy.context.scene.render.resolution_x = 320
bpy.context.scene.render.resolution_y = 180
bpy.context.scene.render.image_settings.file_format = 'PNG'
bpy.context.scene.render.filepath = f'/tmp/blender-probe/{engine}.png'
bpy.ops.render.render(write_still=True)
