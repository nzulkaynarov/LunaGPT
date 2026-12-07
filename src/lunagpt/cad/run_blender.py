"""Runs inside Blender (`blender -b --python run_blender.py -- <folder>`): pictures of whatever was built,
in the parts' own colours, from three sides, so the engineer and the checker can look at it.

Reads `build.json` and the STL files beside it; writes look_1.png (front left), look_2.png (front right)
and look_3.png (from above): fast working pictures. Then model.glb and model.usdz, the piece in its colours
for a phone (AR on an iPhone, Android, a browser), and show.png and show_open.png, the pictures meant for
a person: the piece in a room with its surfaces finished, closed and in use.
"""

import json
import math
import os
import sys
import traceback
from typing import Any

import bpy
from mathutils import Matrix, Vector

MM = 0.001
SIZE = (900, 700)
DIRECTIONS = ((-0.7, -1.0, 0.5), (0.9, -0.6, 0.35), (0.05, -0.2, 1.0))
SHOW_SIZE = (1600, 1420)  # the shape of the frames on the passport's first sheet, so nothing is cut off
SHOW_MARGIN = 0.1  # how much further back than the tightest fit
EYE_HEIGHT_M, EYE_LIFT = 1.6, 0.6
SHOW_LENS = 70.0
SHOW_DIRECTION = (-0.62, -1.0, 0.3)  # a little to the left of the front, from about eye height
SHOW_OPEN_DIRECTION = (-0.12, -1.0, 0.2)  # from the front: what matters now is inside
SHOW_OTHER_DIRECTION = (0.7, -1.0, 0.35)


def surface(name: str, rgb: list[float], roughness: float = 0.5) -> Any:
    material = bpy.data.materials.new(name[:60])
    material.use_nodes = True
    shader = material.node_tree.nodes["Principled BSDF"]
    shader.inputs["Base Color"].default_value = (*rgb, 1.0)
    shader.inputs["Roughness"].default_value = roughness
    return material


WOODS = ("дуб", "орех", "ясен", "бук", "сосн", "дерев", "шпон", "фанер", "берез", "берёз", "wood", "oak")
METALS = ("металл", "сталь", "хром", "алюм", "латун", "metal", "steel")


def finish(obj: Any, name: str, rgb: list[float], material: str) -> None:
    """A surface a person recognises: wood shows its grain along the board, metal shines, paint is even.
    What it is comes from the material's name; nothing is guessed from the colour."""
    said = material.lower()
    made = surface(name, rgb, 0.5)
    shader = made.node_tree.nodes["Principled BSDF"]
    if any(word in said for word in METALS):
        shader.inputs["Metallic"].default_value = 1.0
        shader.inputs["Roughness"].default_value = 0.32
    elif any(word in said for word in WOODS):
        tree = made.node_tree
        # Where the surface is in the room, in metres. An imported part keeps its own millimetres, and
        # grain measured in those is a thousand times too fine to see.
        coords, mapping = tree.nodes.new("ShaderNodeNewGeometry"), tree.nodes.new("ShaderNodeMapping")
        noise, ramp = tree.nodes.new("ShaderNodeTexNoise"), tree.nodes.new("ShaderNodeValToRGB")
        along = max(range(3), key=lambda axis: obj.dimensions[axis])
        scale = [9.0, 9.0, 9.0]
        scale[along] = 0.5  # stretched along the board: streaks, not spots
        mapping.inputs["Scale"].default_value = scale
        noise.inputs["Scale"].default_value = 5.0
        noise.inputs["Detail"].default_value = 8.0
        ramp.color_ramp.elements[0].position, ramp.color_ramp.elements[1].position = 0.3, 0.72
        ramp.color_ramp.elements[0].color = (*[c * 0.68 for c in rgb], 1.0)
        ramp.color_ramp.elements[1].color = (*[min(1.0, c * 1.06) for c in rgb], 1.0)
        tree.links.new(coords.outputs["Position"], mapping.inputs["Vector"])
        tree.links.new(mapping.outputs["Vector"], noise.inputs["Vector"])
        tree.links.new(noise.outputs[0], ramp.inputs[0])
        tree.links.new(ramp.outputs["Color"], shader.inputs["Base Color"])
        shader.inputs["Roughness"].default_value = 0.45
    else:
        shader.inputs["Roughness"].default_value = 0.6
    obj.data.materials.clear()
    obj.data.materials.append(made)
    if max(obj.dimensions) < 6.0:  # not the room's floor
        edge = obj.modifiers.new("edge", "BEVEL")  # a real board's edge catches the light; a sharp one looks drawn
        edge.width, edge.segments, edge.limit_method = 0.0008, 2, "ANGLE"


def export(folder: str, objects: list[Any]) -> None:
    """The piece alone, in its plain colours and in metres, as files a phone opens. A failure costs these
    files, never the pictures or the model."""
    try:
        bpy.ops.object.select_all(action="DESELECT")
        for obj in objects:
            obj.select_set(True)
        bpy.ops.export_scene.gltf(filepath=os.path.join(folder, "model.glb"), export_format="GLB", use_selection=True)
        bpy.ops.wm.usd_export(
            filepath=os.path.join(folder, "model.usdz"),
            selected_objects_only=True,
            export_materials=True,
            convert_orientation=True,
            export_global_forward_selection="NEGATIVE_Z",
            export_global_up_selection="Y",
        )
    except Exception:
        with open(os.path.join(folder, "export_error.txt"), "w", encoding="utf-8") as fh:
            fh.write(traceback.format_exc())


def show(folder: str, build: dict[str, Any], objects: list[Any], low: Any, high: Any, floor: Any) -> None:
    """The pictures for a person: the piece in a room, as it stands and as it is used. show.png is the
    piece closed; show_open.png has every posed part moved (doors swung open), or, when nothing is
    posed, the piece from its other side. A failure here costs the pictures, never the model."""
    try:
        _show(folder, build, objects, low, high, floor)
    except Exception:
        with open(os.path.join(folder, "show_error.txt"), "w", encoding="utf-8") as fh:
            fh.write(traceback.format_exc())


def _show(folder: str, build: dict[str, Any], objects: list[Any], low: Any, high: Any, floor: Any) -> None:
    scene = bpy.context.scene
    camera = scene.camera
    for obj, part in zip(objects, build["parts"], strict=True):
        finish(obj, part["name"], part["color"], part.get("material", ""))
    floor.data.materials.clear()
    finish(floor, "room floor", [0.5, 0.41, 0.33], "wood")  # a darker floor: the piece stands on something
    size = high - low
    centre = (low + high) / 2
    reach = max(size.length, 0.3)
    bpy.ops.mesh.primitive_plane_add(size=reach * 30, location=(centre.x, high.y + 0.002, low.z))
    wall = bpy.context.object
    wall.rotation_euler = (math.radians(90), 0, 0)
    wall.data.materials.append(surface("room wall", [0.84, 0.83, 0.81], 0.9))
    for light in [o for o in scene.objects if o.type == "LIGHT"]:
        bpy.data.objects.remove(light)
    # The window's light and what the room returns. Stronger than this and beige turns white, olive mint.
    for turn, tilt, energy in ((-38, 52, 1.9), (48, 62, 0.5)):
        bpy.ops.object.light_add(type="SUN", rotation=(math.radians(tilt), 0, math.radians(turn)))
        bpy.context.object.data.energy = energy
        bpy.context.object.data.angle = math.radians(18)  # a wide source: soft shadows
    scene.world.node_tree.nodes["Background"].inputs["Color"].default_value = (1, 1, 1, 1)
    scene.world.node_tree.nodes["Background"].inputs["Strength"].default_value = 0.45
    for name, value in (("use_gtao", True), ("use_soft_shadows", True), ("use_raytracing", True)):
        if hasattr(scene.eevee, name):
            setattr(scene.eevee, name, value)
    if hasattr(scene.eevee, "taa_render_samples"):
        scene.eevee.taa_render_samples = 48
    if scene.render.engine == "CYCLES":
        scene.cycles.samples = 48
    scene.render.resolution_x, scene.render.resolution_y = SHOW_SIZE
    camera.data.lens = SHOW_LENS

    def shoot(direction: tuple[float, float, float], name: str) -> None:
        """Look from this side at everything there is now, open doors included, with a margin round it:
        Blender works out how far back the camera must stand for every corner to be in the frame."""
        corners = [o.matrix_world @ Vector(c) for o in objects for c in o.bound_box]
        middle = (
            Vector([min(c[i] for c in corners) for i in range(3)])
            + Vector([max(c[i] for c in corners) for i in range(3)])
        ) / 2
        # A low piece is seen from a standing person's eyes, from above: into the pulled-out drawer.
        look = (Vector(direction) + Vector((0, 0, EYE_LIFT * max(0.0, 1 - high.z / EYE_HEIGHT_M)))).normalized()
        camera.rotation_euler = (-look).to_track_quat("-Z", "Y").to_euler()
        camera.location = middle + look * reach * 3
        bpy.context.view_layer.update()
        fitted, _ = camera.camera_fit_coords(bpy.context.evaluated_depsgraph_get(), [v for c in corners for v in c])
        camera.location = fitted + look * (fitted - middle).length * SHOW_MARGIN
        camera.data.clip_end = (camera.location - middle).length * 10
        scene.render.filepath = os.path.join(folder, name)
        bpy.ops.render.render(write_still=True)

    shoot(SHOW_DIRECTION, "show.png")
    by_name: dict[str, list[Any]] = {}
    for obj, part in zip(objects, build["parts"], strict=True):
        by_name.setdefault(part["name"], []).append(obj)
    moved = False
    for pose in build.get("poses") or []:
        point = Vector(pose["point"]) * MM
        turn = Matrix.Rotation(math.radians(pose["degrees"]), 4, Vector(pose["axis"]).normalized())
        for obj in by_name.get(pose["name"], []):
            shift = Matrix.Translation(Vector(pose.get("shift") or (0, 0, 0)) * MM)
            obj.matrix_world = shift @ Matrix.Translation(point) @ turn @ Matrix.Translation(-point) @ obj.matrix_world
            moved = True
    shoot(SHOW_OPEN_DIRECTION if moved else SHOW_OTHER_DIRECTION, "show_open.png")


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
    export(folder, objects)  # before the floor and the lights join the scene
    corners = [o.matrix_world @ Vector(c) for o in objects for c in o.bound_box]
    low = Vector([min(c[i] for c in corners) for i in range(3)])
    high = Vector([max(c[i] for c in corners) for i in range(3)])
    centre = (low + high) / 2
    radius = max((high - low).length / 2, 0.01)

    # The floor is where the model says it is, z=0: a shelf hung at 1.4 m is shown on the wall, not lying
    # on the floor, as it was when the floor went under the model's lowest point.
    bpy.ops.mesh.primitive_plane_add(size=max(radius * 40, 10), location=(centre.x, centre.y, min(low.z, 0.0)))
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
    show(folder, build, objects, low, high, floor)


main()
