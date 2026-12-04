"""Runs inside Blender (`blender -b --python in_blender.py -- <folder>`): turns the built parts into
pictures and into 3D files a phone or a browser opens.

Only the standard library, numpy and Blender's own modules: this file is executed by Blender's Python.
It reads `scene.json` from the folder and writes `render.json` there. Lengths arrive in millimetres and
leave in metres, so AR on a phone shows the furniture at its real size.
"""

import json
import math
import os
import sys
import time
from typing import Any

import bmesh
import bpy
import numpy as np
from mathutils import Vector

MM = 0.001
TEXTURE_PX = 1024
TEXTURE_SPAN_M = 1.2  # one repeat of the wood texture covers this much board
BACK_RGB = (0.80, 0.76, 0.68)  # the plain side of an HDF back panel
FLOOR_RGB = (0.72, 0.72, 0.72)
# Realistic pictures: from the front left, from the front right, and from the front a little above.
VIEW_DIRECTIONS = ((-0.62, -1.0, 0.38), (0.75, -1.0, 0.55), (0.0, -1.0, 0.22))
PHOTO_SIZE = (1600, 1200)
CYCLES_SAMPLES = 128
# The sketch: three flat views side by side, each a square of this many pixels.
SKETCH_PX = 900
SKETCH_VIEWS = (  # title, where the camera stands, which two sides it shows (index into x, y, z)
    ("Спереди", (0.0, -1.0, 0.0), (0, 2)),
    ("Сбоку", (-1.0, 0.0, 0.0), (1, 2)),
    ("Сверху", (0.0, 0.0, 1.0), (0, 1)),
)
INK = (0.08, 0.08, 0.08)


def wood_pixels(rgb: tuple[float, float, float], grain: float) -> Any:
    """A tileable wood-grain image as RGBA floats: long streaks along U, slightly wavy, with fine noise.
    Whole-number frequencies make the left edge meet the right one and the top meet the bottom."""
    rng = np.random.default_rng(7)
    u = np.linspace(0.0, 1.0, TEXTURE_PX, endpoint=False)[None, :]
    v = np.linspace(0.0, 1.0, TEXTURE_PX, endpoint=False)[:, None]
    tone = np.zeros((TEXTURE_PX, TEXTURE_PX))
    for frequency, weight in ((7, 0.5), (19, 0.3), (43, 0.2), (97, 0.12)):
        wobble = 0.012 * np.sin(2 * math.pi * (rng.integers(1, 4) * u + rng.random()))
        tone += weight * np.sin(2 * math.pi * (frequency * (v + wobble) + rng.random()))
    fine = rng.normal(0.0, 1.0, (TEXTURE_PX, TEXTURE_PX // 64))
    tone += 0.25 * np.repeat(fine, 64, axis=1)
    tone = tone / np.abs(tone).max()
    shade = 1.0 + grain * 0.30 * tone
    pixels = np.ones((TEXTURE_PX, TEXTURE_PX, 4), dtype=np.float32)
    for channel in range(3):
        pixels[:, :, channel] = np.clip(rgb[channel] * shade, 0.0, 1.0)
    return pixels


def surface(name: str, rgb: tuple[float, float, float], roughness: float, texture: Any = None) -> Any:
    material = bpy.data.materials.new(name)
    material.use_nodes = True
    shader = material.node_tree.nodes["Principled BSDF"]
    shader.inputs["Base Color"].default_value = (*rgb, 1.0)
    shader.inputs["Roughness"].default_value = roughness
    material.diffuse_color = (*rgb, 1.0)  # what the flat sketch shows
    if texture is not None:
        node = material.node_tree.nodes.new("ShaderNodeTexImage")
        node.image = texture
        material.node_tree.links.new(node.outputs["Color"], shader.inputs["Base Color"])
    return material


def box_uv(obj: Any) -> None:
    """Texture coordinates in real size, the grain running along the part's longest side."""
    mesh = obj.data
    corners = [Vector(c) for c in obj.bound_box]
    extent = [max(c[i] for c in corners) - min(c[i] for c in corners) for i in range(3)]
    grain_axis = extent.index(max(extent))
    bm = bmesh.new()
    bm.from_mesh(mesh)
    layer = bm.loops.layers.uv.verify()
    for face in bm.faces:
        normal_axis = max(range(3), key=lambda i: abs(face.normal[i]))
        in_plane = [i for i in range(3) if i != normal_axis]
        u_axis = grain_axis if grain_axis in in_plane else in_plane[0]
        v_axis = next(i for i in in_plane if i != u_axis)
        for loop in face.loops:
            loop[layer].uv = (loop.vert.co[u_axis] / TEXTURE_SPAN_M, loop.vert.co[v_axis] / TEXTURE_SPAN_M)
    bm.to_mesh(mesh)
    bm.free()


def aim_camera(
    camera: Any, centre: Vector, radius: float, direction: tuple[float, float, float], aspect: float
) -> None:
    """Stand far enough along `direction` for the whole model to fit, with a small margin."""
    half_h = math.atan(camera.data.sensor_width / 2 / camera.data.lens)
    half_v = math.atan(math.tan(half_h) / aspect)
    distance = radius / math.sin(min(half_h, half_v)) * 1.08
    camera.location = centre + Vector(direction).normalized() * distance
    camera.rotation_euler = (centre - camera.location).to_track_quat("-Z", "Y").to_euler()
    camera.data.clip_end = distance * 10


def label(text: str, location: Vector, camera: Any, size: float, turn: float = 0.0) -> Any:
    """A caption lying in the picture plane of `camera`, centred on `location`."""
    curve = bpy.data.curves.new("label", "FONT")
    curve.body = text
    curve.size = size
    curve.align_x = "CENTER"
    curve.align_y = "CENTER"
    obj = bpy.data.objects.new("label", curve)
    bpy.context.scene.collection.objects.link(obj)
    obj.location = location
    obj.rotation_euler = camera.rotation_euler
    obj.rotation_euler.rotate_axis("Z", turn)
    obj.data.materials.append(INK_MATERIAL[0])
    return obj


INK_MATERIAL: list[Any] = []


def sketch(folder: str, name: str, parts: list[Any], low: Vector, high: Vector) -> None:
    """One sheet with the front, the side and the top, drawn flat at one scale and signed with the
    overall sizes in millimetres. Cheap to draw: it is what the person approves before the real pictures."""
    scene = bpy.context.scene
    centre = (low + high) / 2
    size = high - low
    span = max(size) * 1.45
    scene.render.engine = "BLENDER_WORKBENCH"
    scene.display.shading.light = "STUDIO"
    scene.display.shading.color_type = "TEXTURE"
    scene.display.shading.show_object_outline = True
    scene.display.shading.show_cavity = True
    scene.render.film_transparent = True
    scene.view_settings.view_transform = "Standard"
    scene.render.resolution_x = scene.render.resolution_y = SKETCH_PX
    ink = bpy.data.materials.new("ink")
    ink.diffuse_color = (*INK, 1.0)
    INK_MATERIAL[:] = [ink]
    camera = bpy.data.objects.new("sketch_camera", bpy.data.cameras.new("sketch_camera"))
    scene.collection.objects.link(camera)
    scene.camera = camera
    camera.data.type = "ORTHO"
    camera.data.ortho_scale = span
    camera.data.clip_end = span * 20
    text = span * 0.042
    tiles = []
    for index, (title, direction, (across, up)) in enumerate(SKETCH_VIEWS):
        camera.location = centre + Vector(direction) * span * 3
        turn = (centre - camera.location).to_track_quat("-Z", "Y")
        camera.rotation_euler = turn.to_euler()
        right, upward = turn @ Vector((1, 0, 0)), turn @ Vector((0, 1, 0))  # the picture's own axes
        near = centre + Vector(direction) * span  # in front of the furniture, so nothing hides a caption
        half_w, half_h = size[across] / 2, size[up] / 2
        labels = [
            label(title, near + upward * (span * 0.46), camera, text * 1.15),
            label(f"{size[across] / MM:.0f}", near - upward * (half_h + text * 1.2), camera, text),
            label(f"{size[up] / MM:.0f}", near - right * (half_w + text * 1.2), camera, text, math.pi / 2),
        ]
        tile = os.path.join(folder, f"sketch_{index}.png")
        scene.render.filepath = tile
        bpy.ops.render.render(write_still=True)
        tiles.append(tile)
        for obj in labels:
            bpy.data.objects.remove(obj, do_unlink=True)
    sheet = np.ones((SKETCH_PX, SKETCH_PX * len(tiles), 4), dtype=np.float32)
    for index, tile in enumerate(tiles):
        image = bpy.data.images.load(tile)
        pixels = np.empty(SKETCH_PX * SKETCH_PX * 4, dtype=np.float32)
        image.pixels.foreach_get(pixels)
        pixels = pixels.reshape((SKETCH_PX, SKETCH_PX, 4))
        alpha = pixels[:, :, 3:4]
        sheet[:, index * SKETCH_PX : (index + 1) * SKETCH_PX, :3] = pixels[:, :, :3] * alpha + (1.0 - alpha)
        bpy.data.images.remove(image)
        os.remove(tile)
    out = bpy.data.images.new("sheet", SKETCH_PX * len(tiles), SKETCH_PX)
    out.pixels.foreach_set(sheet.ravel())
    out.filepath_raw = os.path.join(folder, name)
    out.file_format = "PNG"
    out.save()


def photos(folder: str, files: dict[str, Any], parts: list[Any], centre: Vector, radius: float, low: Vector) -> None:
    """The 3D files for a phone and a browser, then the realistic pictures from several sides."""
    scene = bpy.context.scene
    bpy.ops.object.select_all(action="DESELECT")
    for obj in parts:
        obj.select_set(True)
    bpy.ops.export_scene.gltf(filepath=os.path.join(folder, files["glb"]), export_format="GLB", use_selection=True)
    bpy.ops.wm.usd_export(
        filepath=os.path.join(folder, files["usdz"]),
        selected_objects_only=True,
        export_materials=True,
        convert_orientation=True,
        export_global_forward_selection="NEGATIVE_Z",
        export_global_up_selection="Y",
    )

    bpy.ops.mesh.primitive_plane_add(size=max(radius * 40, 20), location=(centre.x, centre.y, low.z))
    bpy.context.object.data.materials.append(surface("floor", FLOOR_RGB, 0.9))
    bpy.ops.object.light_add(type="SUN", rotation=(math.radians(52), 0, math.radians(-38)))
    bpy.context.object.data.energy = 2.6
    bpy.context.object.data.angle = math.radians(12)
    bpy.ops.object.light_add(type="SUN", rotation=(math.radians(65), 0, math.radians(120)))
    bpy.context.object.data.energy = 0.8
    world = bpy.data.worlds.new("world")
    world.use_nodes = True
    world.node_tree.nodes["Background"].inputs["Color"].default_value = (0.88, 0.90, 0.93, 1)
    world.node_tree.nodes["Background"].inputs["Strength"].default_value = 0.75
    scene.world = world
    camera = bpy.data.objects.new("camera", bpy.data.cameras.new("camera"))
    scene.collection.objects.link(camera)
    scene.camera = camera
    camera.data.lens = 50
    scene.render.resolution_x, scene.render.resolution_y = PHOTO_SIZE
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = CYCLES_SAMPLES
    scene.cycles.use_denoising = True
    for name, direction in zip(files["views"], VIEW_DIRECTIONS, strict=False):
        aim_camera(camera, centre, radius, direction, PHOTO_SIZE[0] / PHOTO_SIZE[1])
        scene.render.filepath = os.path.join(folder, name)
        bpy.ops.render.render(write_still=True)


def main() -> None:
    folder = sys.argv[sys.argv.index("--") + 1]
    with open(os.path.join(folder, "scene.json"), encoding="utf-8") as fh:
        scene_in = json.load(fh)
    started = time.time()
    bpy.ops.wm.read_factory_settings(use_empty=True)
    decor = scene_in["decor"]
    rgb = tuple(decor["rgb"])
    texture = None
    texture_path = os.path.join(folder, "decor.png")
    if decor["grain"] > 0:
        texture = bpy.data.images.new("decor", TEXTURE_PX, TEXTURE_PX)
        texture.pixels.foreach_set(wood_pixels(rgb, decor["grain"]).ravel())
        texture.filepath_raw = texture_path
        texture.file_format = "PNG"
        texture.save()
    board = surface("decor", rgb, 0.42, texture)
    back = surface("back", BACK_RGB, 0.7)

    parts = []
    for item in scene_in["parts"]:
        bpy.ops.wm.stl_import(filepath=os.path.join(folder, item["stl"]), global_scale=MM)
        obj = bpy.context.selected_objects[0]
        obj.name = item["code"]
        obj.data.name = item["code"]
        bpy.context.view_layer.objects.active = obj
        bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
        obj.data.materials.append(board if item["decorated"] else back)
        box_uv(obj)
        parts.append(obj)

    corners = [o.matrix_world @ Vector(c) for o in parts for c in o.bound_box]
    low = Vector([min(c[i] for c in corners) for i in range(3)])
    high = Vector([max(c[i] for c in corners) for i in range(3)])
    centre = (low + high) / 2
    radius = (high - low).length / 2

    files = scene_in["files"]
    renderer = "workbench"
    if scene_in["quality"] == "sketch":
        sketch(folder, files["sheet"], parts, low, high)
    else:
        renderer = "cycles"
        photos(folder, files, parts, centre, radius, low)

    if os.path.exists(texture_path):
        os.remove(texture_path)  # it lives inside the GLB and the USDZ now
    with open(os.path.join(folder, "render.json"), "w", encoding="utf-8") as fh:
        json.dump(
            {"renderer": renderer, "seconds": round(time.time() - started, 1), "blender": bpy.app.version_string}, fh
        )


main()
