"""Runs inside Blender (`blender -b --python run_blender.py -- <folder>`): pictures of whatever was built,
in the parts' own colours, from three sides, so the engineer and the checker can look at it.

Reads `build.json` and the STL files beside it; writes look_1.png (front left), look_2.png (front right)
and look_3.png (from above): fast working pictures. Then show.png, the one picture meant for a person.
"""

import contextlib
import json
import math
import os
import sys
from typing import Any

import bpy
from mathutils import Vector

MM = 0.001
SIZE = (900, 700)
DIRECTIONS = ((-0.7, -1.0, 0.5), (0.9, -0.6, 0.35), (0.05, -0.2, 1.0))
SHOW_SIZE = (1400, 1400)
SHOW_LENS = 110.0
SHOW_DIRECTION = (-0.62, -1.0, 0.38)


def surface(name: str, rgb: list[float], roughness: float = 0.5) -> Any:
    material = bpy.data.materials.new(name[:60])
    material.use_nodes = True
    shader = material.node_tree.nodes["Principled BSDF"]
    shader.inputs["Base Color"].default_value = (*rgb, 1.0)
    shader.inputs["Roughness"].default_value = roughness
    return material


def main() -> None:
    folder = sys.argv[sys.argv.index("--") + 1]
    with open(os.path.join(folder, "build.json"), encoding="utf-8") as fh:
        build = json.load(fh)
    bpy.ops.wm.read_factory_settings(use_empty=True)
    objects = []
    for part in build["parts"]:
        bpy.ops.wm.stl_import(filepath=os.path.join(folder, part["stl"]), global_scale=MM)
        obj = bpy.context.selected_objects[0]
        obj.name = part["name"][:60]
        obj.data.materials.append(surface(part["name"], part["color"]))
        objects.append(obj)
    corners = [o.matrix_world @ Vector(c) for o in objects for c in o.bound_box]
    low = Vector([min(c[i] for c in corners) for i in range(3)])
    high = Vector([max(c[i] for c in corners) for i in range(3)])
    centre = (low + high) / 2
    radius = max((high - low).length / 2, 0.01)

    bpy.ops.mesh.primitive_plane_add(size=max(radius * 40, 10), location=(centre.x, centre.y, low.z))
    floor = bpy.context.object
    floor.data.materials.append(surface("floor", [0.62, 0.62, 0.62], 0.9))
    bpy.ops.object.light_add(type="SUN", rotation=(math.radians(50), 0, math.radians(-35)))
    bpy.context.object.data.energy = 2.2
    bpy.ops.object.light_add(type="SUN", rotation=(math.radians(60), 0, math.radians(130)))
    bpy.context.object.data.energy = 0.7
    world = bpy.data.worlds.new("world")
    world.use_nodes = True
    world.node_tree.nodes["Background"].inputs["Color"].default_value = (0.9, 0.92, 0.95, 1)
    world.node_tree.nodes["Background"].inputs["Strength"].default_value = 0.45
    scene = bpy.context.scene
    scene.world = world
    # Colours as given, not as a film would show them: an olive front must look olive to whoever checks it.
    scene.view_settings.view_transform = "Standard"
    camera = bpy.data.objects.new("camera", bpy.data.cameras.new("camera"))
    scene.collection.objects.link(camera)
    scene.camera = camera
    scene.render.resolution_x, scene.render.resolution_y = SIZE
    # The graphics card draws a working picture in a second; without one the processor does it, slower.
    scene.render.engine = "BLENDER_EEVEE" if os.path.exists("/dev/dri/renderD128") else "CYCLES"
    if scene.render.engine == "CYCLES":
        scene.cycles.samples = 24
    half = math.atan(camera.data.sensor_width / 2 / camera.data.lens)
    distance = radius / math.sin(min(half, math.atan(math.tan(half) * SIZE[1] / SIZE[0]))) * 1.1
    for index, direction in enumerate(DIRECTIONS, start=1):
        camera.location = centre + Vector(direction).normalized() * distance
        camera.rotation_euler = (centre - camera.location).to_track_quat("-Z", "Y").to_euler()
        camera.data.clip_end = distance * 10
        scene.render.filepath = os.path.join(folder, f"look_{index}.png")
        try:
            bpy.ops.render.render(write_still=True)
        except RuntimeError:
            if scene.render.engine != "CYCLES":  # the graphics card is busy: the processor takes over
                scene.render.engine = "CYCLES"
                scene.cycles.samples = 24
                bpy.ops.render.render(write_still=True)
    # One more picture, for a person and not for a checker: the piece alone on nothing, to be laid on a
    # white sheet, seen from far through a long lens so its upright edges stay upright.
    floor.hide_render = True
    scene.render.film_transparent = True
    scene.render.image_settings.color_mode = "RGBA"
    # The light stays as it was for the working pictures: brighter, and beige turns white on the sheet.
    scene.render.resolution_x, scene.render.resolution_y = SHOW_SIZE
    camera.data.lens = SHOW_LENS
    half = math.atan(camera.data.sensor_width / 2 / camera.data.lens)
    distance = radius / math.sin(half) * 1.05
    camera.location = centre + Vector(SHOW_DIRECTION).normalized() * distance
    camera.rotation_euler = (centre - camera.location).to_track_quat("-Z", "Y").to_euler()
    camera.data.clip_end = distance * 10
    scene.render.filepath = os.path.join(folder, "show.png")
    with contextlib.suppress(RuntimeError):  # without it the sheet goes out with no colour picture
        bpy.ops.render.render(write_still=True)


main()
