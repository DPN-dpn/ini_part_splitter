"""
헤드리스 백그라운드 Blender 프로세스(--background --factory-startup)에서 실행되는
병렬 파츠 분리 워커 스크립트.

여러 워커가 동일한 input.blend(읽기 전용)를 공유하고, 각자 할당받은
assigned_parts 샤드만 병렬로 분리해 개별 임시 .blend로 내보냅니다.
"""

import json
import os
import sys

import bmesh
import bpy
import numpy as np


def _emit(msg: str):
    sys.stdout.write(f"INIPS|{msg}\n")
    sys.stdout.flush()


def _remove_obj_and_mesh(obj):
    if obj is None:
        return
    mesh = obj.data if getattr(obj, "type", None) == "MESH" else None
    obj_name = obj.name
    mesh_name = mesh.name if mesh is not None else None

    existing_obj = bpy.data.objects.get(obj_name)
    if existing_obj is not None:
        bpy.data.objects.remove(existing_obj, do_unlink=True)

    if mesh_name:
        existing_mesh = bpy.data.meshes.get(mesh_name)
        if existing_mesh is not None and existing_mesh.users == 0:
            bpy.data.meshes.remove(existing_mesh)


def _clear_default_scene():
    for obj in list(bpy.data.objects):
        _remove_obj_and_mesh(obj)


def _separate_poly_set(orig_obj, poly_indices, scene_col, view_layer):
    """원본 오브젝트의 복제본에서 지정된 폴리곤 인덱스 집합만 분리해 반환합니다."""
    dup_obj = orig_obj.copy()
    dup_obj.data = orig_obj.data.copy()
    dup_obj.matrix_world = orig_obj.matrix_world
    scene_col.objects.link(dup_obj)

    for o in list(bpy.context.selected_objects):
        o.select_set(False)
    dup_obj.select_set(True)
    view_layer.objects.active = dup_obj

    bpy.ops.object.mode_set(mode="EDIT")
    bpy.context.tool_settings.mesh_select_mode = (False, False, True)
    bpy.ops.mesh.select_all(action="DESELECT")

    bm = bmesh.from_edit_mesh(dup_obj.data)
    bm.faces.ensure_lookup_table()
    face_count = len(bm.faces)

    select_count = 0
    for idx in poly_indices:
        if 0 <= idx < face_count:
            bm.faces[idx].select = True
            select_count += 1

    if select_count == 0:
        bpy.ops.object.mode_set(mode="OBJECT")
        _remove_obj_and_mesh(dup_obj)
        return []

    bm.select_flush(True)
    bmesh.update_edit_mesh(dup_obj.data, loop_triangles=False, destructive=False)

    before_objs = set(bpy.data.objects)
    bpy.ops.mesh.separate(type="SELECTED")
    bpy.ops.object.mode_set(mode="OBJECT")

    separated = [
        o for o in bpy.data.objects if o not in before_objs and o.type == "MESH"
    ]

    _remove_obj_and_mesh(dup_obj)
    return separated


def main():
    argv = sys.argv
    if "--" not in argv:
        _emit("ERROR|Missing arguments separator '--'")
        return 1

    args_path = argv[argv.index("--") + 1]
    with open(args_path, "r", encoding="utf-8") as f:
        cfg = json.load(f)

    input_blend = cfg["input_blend"]
    temp_dir = cfg["temp_dir"]
    export_obj_name = cfg["export_obj_name"]
    assigned_parts = cfg["assigned_parts"]
    total_parts = int(cfg["total_parts"])
    compute_remaining = bool(cfg.get("compute_remaining", False))
    all_parts_ranges = cfg.get("all_parts_ranges") or []

    _clear_default_scene()

    # 입력 .blend에서 대상 오브젝트 로드 (읽기 전용 공유)
    with bpy.data.libraries.load(input_blend, link=False) as (data_from, data_to):
        if export_obj_name in data_from.objects:
            data_to.objects = [export_obj_name]
        elif data_from.objects:
            data_to.objects = [data_from.objects[0]]

    if not data_to.objects:
        _emit("ERROR|입력 블렌드 파일에서 오브젝트를 로드하지 못했습니다.")
        return 1

    orig_obj = data_to.objects[0]
    scene_col = bpy.context.scene.collection
    view_layer = bpy.context.view_layer
    scene_col.objects.link(orig_obj)
    orig_obj.hide_viewport = False
    orig_obj.hide_set(False)

    # loop_triangles 단 1회만 계산 + C 레벨 foreach_get 추출
    orig_mesh = orig_obj.data
    poly_count = len(orig_mesh.polygons)
    orig_mesh.calc_loop_triangles()
    tris = orig_mesh.loop_triangles
    tri_count = len(tris)
    total_indices = tri_count * 3

    tri_poly_indices = np.empty(tri_count, dtype=np.int32)
    if tri_count > 0:
        tris.foreach_get("polygon_index", tri_poly_indices)

    # 이 워커에 할당된 파츠 샤드 처리
    for part in assigned_parts:
        orig_idx = int(part["orig_idx"])
        name = part.get("name") or "part"
        start = int(part.get("start_index", 0))
        count = int(part.get("index_count", 0))

        _emit(f"START|{orig_idx}|{total_parts}|{name}")

        if count <= 0:
            _emit(f"SKIP|{orig_idx}|{total_parts}|{name}|empty_count")
            continue

        if start < 0 or start + count > total_indices:
            _emit(
                f"WARN|Invalid drawIndexed range for part {name}: {start},{count} (0~{total_indices})"
            )
            _emit(f"SKIP|{orig_idx}|{total_parts}|{name}|invalid_range")
            continue

        first_tri = start // 3
        last_tri = (start + count - 1) // 3
        poly_arr = np.unique(tri_poly_indices[first_tri : last_tri + 1])
        if poly_arr.size == 0:
            _emit(f"SKIP|{orig_idx}|{total_parts}|{name}|no_polys")
            continue

        separated = _separate_poly_set(
            orig_obj, poly_arr.tolist(), scene_col, view_layer
        )
        if not separated:
            _emit(f"SKIP|{orig_idx}|{total_parts}|{name}|no_faces")
            continue

        out_blend = os.path.join(temp_dir, f"part_{orig_idx:05d}.blend")
        obj_names = []
        for s_idx, o in enumerate(separated):
            o.name = f"__inips_p_{orig_idx}_{s_idx}"
            obj_names.append(o.name)

        bpy.data.libraries.write(out_blend, set(separated), compress=False)

        # 워커 메모리 즉시 회수
        for o in separated:
            _remove_obj_and_mesh(o)

        payload = json.dumps(
            {
                "index": orig_idx,
                "total": total_parts,
                "name": name,
                "blend": out_blend,
                "obj_names": obj_names,
            },
            ensure_ascii=False,
        )
        _emit(f"PART|{payload}")

    # 담당 워커 1개만 잔여 파츠(part_remaining) 생성
    if compute_remaining and all_parts_ranges:
        all_used_mask = np.zeros(poly_count, dtype=np.bool_)
        for start, count in all_parts_ranges:
            if count <= 0 or start < 0 or start + count > total_indices:
                continue
            first_tri = start // 3
            last_tri = (start + count - 1) // 3
            all_used_mask[tri_poly_indices[first_tri : last_tri + 1]] = True

        if np.any(all_used_mask):
            remaining_indices = np.flatnonzero(~all_used_mask)
            if remaining_indices.size > 0:
                _emit(f"START|{total_parts}|{total_parts}|part_remaining")
                separated = _separate_poly_set(
                    orig_obj, remaining_indices.tolist(), scene_col, view_layer
                )
                if separated:
                    out_blend = os.path.join(temp_dir, "part_remaining.blend")
                    obj_names = []
                    for s_idx, o in enumerate(separated):
                        o.name = f"__inips_rem_{s_idx}"
                        obj_names.append(o.name)

                    bpy.data.libraries.write(out_blend, set(separated), compress=False)
                    for o in separated:
                        _remove_obj_and_mesh(o)

                    payload = json.dumps(
                        {
                            "name": "part_remaining",
                            "blend": out_blend,
                            "obj_names": obj_names,
                        },
                        ensure_ascii=False,
                    )
                    _emit(f"REMAINING|{payload}")

    del tri_poly_indices
    _remove_obj_and_mesh(orig_obj)
    _emit("DONE|ok")
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except Exception as exc:
        _emit(f"ERROR|{exc}")
        code = 1
    sys.exit(code)
