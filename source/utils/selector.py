import bpy
import bmesh
import numpy as np


def select_indices_from_drawindexed(mesh, start, count):
    """
    drawIndexed 인덱스 버퍼의 [start:start+count) 구간에 해당하는 face들을 선택합니다.

    Args:
        mesh (bpy.types.Mesh): 보통 `obj.data`
        start (int), count (int)

    Returns:
        (select_count, set(), set())
    Raises:
        ValueError: 범위가 유효하지 않을 때
    """

    if count <= 0:
        return 0, set(), set()

    # loop triangles 기준으로 삼각형 범위 계산 (C 레벨 foreach_get 활용)
    mesh.calc_loop_triangles()
    tris = mesh.loop_triangles
    tri_count = len(tris)
    total_indices = tri_count * 3
    if start < 0 or start + count > total_indices:
        raise ValueError(f"Invalid drawIndexed range (0~{total_indices}).")

    first_tri = start // 3
    last_tri = (start + count - 1) // 3

    tri_poly_indices = np.empty(tri_count, dtype=np.int32)
    tris.foreach_get("polygon_index", tri_poly_indices)
    selected_poly_indices = set(tri_poly_indices[first_tri : last_tri + 1].tolist())
    del tri_poly_indices

    # 편집 모드로 전환
    obj = bpy.context.active_object
    prev_mode = obj.mode if obj else None
    if prev_mode != "EDIT":
        bpy.ops.object.mode_set(mode="EDIT")

    bpy.ops.mesh.select_all(action="DESELECT")

    bm = bmesh.from_edit_mesh(mesh)
    bm.faces.ensure_lookup_table()
    face_count = len(bm.faces)

    select_count = 0
    for idx in selected_poly_indices:
        if 0 <= idx < face_count:
            bm.faces[idx].select = True
            select_count += 1

    bm.select_flush(True)
    bmesh.update_edit_mesh(mesh, loop_triangles=False, destructive=False)

    return select_count, set(), set()
