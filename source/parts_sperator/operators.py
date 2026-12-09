import bpy
from bpy.types import Operator
from bpy_extras.io_utils import ImportHelper
import os
from ..utils.ini_parser import parse_ini_sections
from .functions import (
    defunctionalize,
    create_resource_enum,
    build_parts_map,
    bg_manager,
)


def _force_ui_redraw():
    """모든 윈도우/영역을 강제로 다시 그려 UI(패널)를 갱신합니다."""
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            area.tag_redraw()
            for region in area.regions:
                region.tag_redraw()


class INIPS_OT_SelectIniFile(Operator, ImportHelper):
    bl_idname = "inips.select_ini_file_panel"
    bl_label = "INI 파일 선택"
    bl_description = "INI 파일을 선택하고 리소스를 불러옵니다"
    filename_ext = ".ini"
    filter_glob: bpy.props.StringProperty(
        default="*.ini",
        options={"HIDDEN"},
    )

    def execute(self, context):
        scene = context.scene

        path = getattr(self, "filepath", None)
        if not path or not os.path.isfile(path):
            self.report({"ERROR"}, "유효한 INI 파일을 선택하세요.")
            return {"CANCELLED"}
        scene.inips_ini_path = path

        text = None
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
        if text is None:
            self.report({"ERROR"}, f"파일을 읽을 수 없습니다: {os.path.basename(path)}")
            return {"CANCELLED"}

        # ini 파싱
        sections = parse_ini_sections(text)

        # CommandList 함수화 해제
        sections = defunctionalize.defunctionalize_sections(sections)

        # INI 섹션 데이터를 Scene의 CollectionProperty에 저장
        ini_sections = scene.inips_ini_sections
        ini_sections.clear()
        for name, lines in sections.items():
            item = ini_sections.add()
            item.section_name = name
            item.lines = "\n".join(lines)

        self.report({"INFO"}, f"INI 파싱 완료: {len(sections)} 섹션")

        # IB 리소스 Enum 생성
        create_resource_enum.create_resource_enum(self, scene, sections)

        # UI 강제 갱신
        _force_ui_redraw()

        return {"FINISHED"}


class INIPS_OT_SeparatePartsFromIniModal(Operator):
    bl_idname = "inips.separate_parts_from_ini_modal"
    bl_label = "파츠 분리"
    bl_description = "선택된 INI와 IB를 기반으로 백그라운드 프로세스에서 파츠를 분리합니다"
    bl_options = {"REGISTER"}

    def execute(self, context):
        scene = context.scene

        if bg_manager.is_running():
            self.report({"WARNING"}, "이미 백그라운드에서 파츠 분리 작업이 진행 중입니다.")
            return {"CANCELLED"}

        # 기본 검증
        ini_path = getattr(scene, "inips_ini_path", None)
        resource = getattr(scene, "inips_resource", None)
        if not ini_path or not resource:
            self.report({"ERROR"}, "INI 파일과 Resource를 선택하세요.")
            return {"CANCELLED"}

        # 선택된 오브젝트 캡처
        target_obj = context.active_object
        if not target_obj or target_obj.type != "MESH":
            self.report({"ERROR"}, "분리 대상 메시 오브젝트를 선택하세요.")
            return {"CANCELLED"}

        # INI 섹션 데이터 가져오기
        ini_sections = getattr(scene, "inips_ini_sections", None)
        sections = {}
        if ini_sections:
            for item in ini_sections:
                sections[item.section_name] = item.lines.splitlines()

        # 파츠 맵 생성
        parts_map = build_parts_map.build_parts_map(sections, resource)
        if not parts_map:
            self.report({"INFO"}, "파츠가 없습니다. 분리 작업을 건너뜁니다.")
            return {"CANCELLED"}

        # 새 컬렉션 생성 (원본 오브젝트는 이동하지 않음)
        original_collections = list(target_obj.users_collection)
        scene_collection = context.scene.collection

        base_name = target_obj.name
        new_col_name = base_name
        if bpy.data.collections.get(new_col_name):
            i = 1
            while bpy.data.collections.get(f"{new_col_name}_{i}"):
                i += 1
            new_col_name = f"{new_col_name}_{i}"
        new_collection = bpy.data.collections.new(new_col_name)

        if original_collections:
            for col in original_collections:
                if new_collection.name not in col.children:
                    col.children.link(new_collection)
        else:
            scene_collection.children.link(new_collection)

        # 백그라운드 헤드리스 워커 병렬 시작 (즉시 반환 → 메인 Blender 자유 조작 가능)
        worker_count = getattr(scene, "inips_worker_count", None)
        ok, msg = bg_manager.start_job(
            context, target_obj, parts_map, new_collection, worker_count=worker_count
        )
        if not ok:
            if len(new_collection.objects) == 0:
                bpy.data.collections.remove(new_collection)
            self.report({"ERROR"}, msg)
            return {"CANCELLED"}

        self.report({"INFO"}, msg)
        return {"FINISHED"}


class INIPS_OT_CancelSeparateParts(Operator):
    bl_idname = "inips.cancel_separate_parts"
    bl_label = "작업 취소"
    bl_description = "진행 중인 백그라운드 파츠 분리 작업을 중단합니다"

    def execute(self, context):
        if bg_manager.cancel_job():
            self.report({"INFO"}, "백그라운드 파츠 분리 작업을 취소했습니다.")
        else:
            self.report({"INFO"}, "진행 중인 작업이 없습니다.")
        return {"FINISHED"}


classes = (
    INIPS_OT_SelectIniFile,
    INIPS_OT_SeparatePartsFromIniModal,
    INIPS_OT_CancelSeparateParts,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    bg_manager.cancel_job()
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
