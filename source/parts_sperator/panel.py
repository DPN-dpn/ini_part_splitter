import bpy
from bpy.types import Panel
from .functions import bg_manager


class INIPS_PT_PartsSeperatorPanel(Panel):
    bl_label = "INI 파츠 분리"
    bl_idname = "INIPS_PT_parts_seperator_panel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "파츠 분리"

    def draw(self, context):
        layout = self.layout
        ini_path = context.scene.inips_ini_path
        resource = context.scene.inips_resource

        # INI 파일 열기 버튼
        layout.operator("inips.select_ini_file_panel", text="INI 파일 열기")

        # INI 파일 경로와 리소스 선택 표시
        if ini_path:
            layout.label(text=f"INI: {ini_path.split('/')[-1]}")
            layout.prop(context.scene, "inips_resource")
            layout.prop(context.scene, "inips_worker_count")

        status = bg_manager.get_job_status()
        is_running = bool(status and status["running"])

        # 파츠 분리 버튼 활성화 조건
        obj = context.active_object
        enable_button = (
            not is_running
            and obj is not None
            and obj.type == "MESH"
            and bool(ini_path.strip())
            and bool(resource.strip())
        )

        # 파츠 분리 버튼
        row = layout.row()
        row.enabled = enable_button
        row.operator("inips.separate_parts_from_ini_modal", text="파츠 분리")

        # 백그라운드 작업 진행률 및 워커별 상태 UI
        if is_running:
            box = layout.box()
            done = status["completed"]
            total = status["total"]
            factor = status["factor"]
            pct = int(factor * 100)

            # 1) 전체 진행바
            box.label(text=f"전체 진행률 ({done} / {total})")
            if hasattr(box, "progress"):
                box.progress(
                    factor=factor,
                    type="BAR",
                    text=f"{done} / {total} ({pct}%)",
                )
            else:
                box.label(text=f"진행 중: {done} / {total} ({pct}%)")

            # 2) 워커별 개별 진행바 및 현재 작업 파츠 표시
            workers = status.get("workers") or []
            if workers:
                w_col = box.column(align=True)
                has_progress = hasattr(w_col, "progress")
                for w in workers:
                    wid = w["id"] + 1
                    w_done = w["completed"]
                    w_total = max(1, w["total"])
                    w_factor = min(1.0, w_done / w_total)
                    w_name = w["current_name"]
                    w_state = w["state"]

                    if w_state == "done":
                        w_factor = 1.0
                        w_text = f"W{wid} ({w_done}/{w['total']}) 완료"
                        icon = "CHECKMARK"
                    elif w_state == "error":
                        w_text = f"W{wid} 오류"
                        icon = "ERROR"
                    elif w_state == "init":
                        w_text = f"W{wid} 초기화 중..."
                        icon = "TIME"
                    else:
                        w_text = f"W{wid} ({w_done}/{w['total']}) {w_name}"
                        icon = "PLAY"

                    if has_progress:
                        w_col.progress(
                            factor=w_factor,
                            type="BAR",
                            text=w_text,
                        )
                    else:
                        w_col.label(text=w_text, icon=icon)

            box.operator("inips.cancel_separate_parts", text="작업 취소", icon="CANCEL")
        else:
            last_msg = bg_manager.get_last_status_message()
            if last_msg:
                layout.label(text=last_msg)


classes = (INIPS_PT_PartsSeperatorPanel,)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
