"""
메인 Blender에서 동적 작업 큐(work-stealing) 기반 다중 백그라운드 워커를 관리하는 매니저.

- 모든 워커가 동일한 input.blend(읽기 전용)를 공유하고, 작업을 끝낸 워커가
  READY 신호를 보내면 메인 프로세스가 공유 큐에서 다음 파츠를 stdin으로 즉시 배정합니다.
- 큰 파츠부터 먼저 큐에서 꺼내는(LPT) 동적 분배로 워커 간 유휴 시간을 최소화합니다.
- bpy.app.timers로 비차단 폴링을 수행해 메인 Blender 응답없음을 방지합니다.
"""

from collections import deque
import json
import os
import queue
import shutil
import subprocess
import tempfile
import threading
import time

import bpy


_active_job = None
_last_status_message = ""


def build_dynamic_task_queue(parts_map) -> deque:
    """파츠 목록을 index_count 내림차순(LPT)으로 정렬한 동적 작업 큐를 생성합니다.

    큰 파츠를 먼저 시작하고 작은 파츠로 뒤쪽 빈틈을 채워 모든 워커가 거의 동시에 끝나도록 합니다.
    """
    tasks = []
    for idx, p in enumerate(parts_map):
        if isinstance(p, dict):
            item = {
                "type": "PART",
                "orig_idx": idx,
                "name": p.get("name") or "part",
                "start_index": int(p.get("start_index", 0)),
                "index_count": int(p.get("index_count", 0)),
            }
        else:
            item = {
                "type": "PART",
                "orig_idx": idx,
                "name": getattr(p, "name", None) or "part",
                "start_index": int(getattr(p, "start_index", 0) or 0),
                "index_count": int(getattr(p, "index_count", 0) or 0),
            }
        tasks.append(item)

    tasks.sort(key=lambda x: x["index_count"], reverse=True)
    tasks.append({"type": "REMAINING"})
    return deque(tasks)


def _redraw_ui():
    wm = getattr(bpy.context, "window_manager", None)
    if not wm:
        return
    for window in wm.windows:
        for area in window.screen.areas:
            if area.type in {"VIEW_3D", "OUTLINER"}:
                area.tag_redraw()
                for region in area.regions:
                    region.tag_redraw()


def _remove_object_and_data(obj, mats_to_check=None):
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

    if mats_to_check:
        for mname in mats_to_check:
            m = bpy.data.materials.get(mname)
            if m is not None and m.users == 0:
                bpy.data.materials.remove(m)


def _unique_object_name(base_name: str) -> str:
    if base_name not in bpy.data.objects:
        return base_name
    i = 1
    while f"{base_name}_{i}" in bpy.data.objects:
        i += 1
    return f"{base_name}_{i}"


def _copy_modifiers(src_obj, dst_obj):
    if src_obj is None or dst_obj is None:
        return
    for src_mod in src_obj.modifiers:
        try:
            dst_mod = dst_obj.modifiers.new(name=src_mod.name, type=src_mod.type)
        except Exception:
            continue
        for prop in src_mod.bl_rna.properties:
            ident = prop.identifier
            if ident in {"rna_type", "name", "type"} or prop.is_readonly:
                continue
            try:
                setattr(dst_mod, ident, getattr(src_mod, ident))
            except Exception:
                pass


class _BackgroundSplitJob:
    def __init__(
        self,
        procs,
        msg_queue,
        pending_tasks,
        temp_dir,
        orig_obj_name,
        orig_mat_names,
        orig_matrix_world,
        orig_parent_name,
        orig_matrix_parent_inverse,
        new_col_name,
        total_parts,
        worker_count,
    ):
        self.procs = procs
        self.msg_queue = msg_queue
        self.pending_tasks = pending_tasks
        self.temp_dir = temp_dir

        self.orig_obj_name = orig_obj_name
        self.orig_mat_names = orig_mat_names
        self.orig_matrix_world = orig_matrix_world
        self.orig_parent_name = orig_parent_name
        self.orig_matrix_parent_inverse = orig_matrix_parent_inverse
        self.new_col_name = new_col_name

        self.total_parts = total_parts
        self.worker_count = worker_count
        self.active_workers = worker_count
        self.workers = [
            {
                "id": wid,
                "state": "init",
                "current_name": "초기화 중...",
                "completed": 0,
            }
            for wid in range(worker_count)
        ]

        self.completed_steps = 0
        self.success_count = 0
        self.skipped_count = 0
        self.remaining_created = False

        self.cancelled = False
        self.done = False
        self.errors = []


def is_running() -> bool:
    return _active_job is not None and not _active_job.done


def get_job_status():
    """UI 패널 표시용 전체 진행률과 워커별 실시간 상태를 반환합니다."""
    job = _active_job
    if job is None:
        return None
    total = max(1, job.total_parts)
    factor = min(1.0, job.completed_steps / total)

    return {
        "running": not job.done,
        "completed": job.completed_steps,
        "total": job.total_parts,
        "factor": factor,
        "worker_count": job.worker_count,
        "active_workers": job.active_workers,
        "workers": [dict(w) for w in job.workers],
        "success_count": job.success_count,
        "skipped_count": job.skipped_count,
    }


def get_last_status_message() -> str:
    return _last_status_message


def _dispatch_next_task(job: _BackgroundSplitJob, worker_id: int):
    """대기 큐에서 다음 작업을 꺼내 해당 워커의 stdin으로 즉시 전송합니다."""
    if job.cancelled or worker_id < 0 or worker_id >= len(job.procs):
        return
    proc = job.procs[worker_id]
    if proc is None or proc.stdin is None or proc.poll() is not None:
        return
    try:
        if job.pending_tasks:
            task = job.pending_tasks.popleft()
            proc.stdin.write(json.dumps(task, ensure_ascii=False) + "\n")
            proc.stdin.flush()
        else:
            proc.stdin.write('{"type":"STOP"}\n')
            proc.stdin.flush()
            proc.stdin.close()
    except Exception:
        pass


def _reader_thread(worker_id: int, proc, msg_queue):
    try:
        for raw_line in proc.stdout:
            line = raw_line.rstrip("\r\n")
            if line.startswith("INIPS|"):
                msg_queue.put(("MSG", worker_id, line[6:]))
    except Exception as exc:
        msg_queue.put(("ERR", worker_id, str(exc)))
    finally:
        try:
            proc.wait(timeout=5)
        except Exception:
            pass
        msg_queue.put(("EOF", worker_id, proc.returncode))


def _import_part_blend(job: _BackgroundSplitJob, payload: dict, is_remaining: bool):
    blend_path = payload.get("blend")
    obj_names = payload.get("obj_names") or []
    part_name = payload.get("name") or ("part_remaining" if is_remaining else "part")

    if not blend_path or not os.path.isfile(blend_path):
        return 0

    loaded_objs = []
    try:
        with bpy.data.libraries.load(blend_path, link=False) as (data_from, data_to):
            wanted = [n for n in obj_names if n in data_from.objects]
            if not wanted:
                wanted = list(data_from.objects)
            data_to.objects = wanted
        loaded_objs = [o for o in data_to.objects if o is not None]
    finally:
        try:
            os.remove(blend_path)
        except Exception:
            pass

    if not loaded_objs:
        return 0

    target_col = bpy.data.collections.get(job.new_col_name)
    if target_col is None:
        target_col = bpy.context.scene.collection

    orig_obj = bpy.data.objects.get(job.orig_obj_name)
    parent_obj = (
        bpy.data.objects.get(job.orig_parent_name) if job.orig_parent_name else None
    )

    for idx, o in enumerate(loaded_objs, start=1):
        base_name = part_name if len(loaded_objs) == 1 else f"{part_name}_{idx}"
        o.name = _unique_object_name(base_name)

        if getattr(o, "data", None) is not None:
            mesh = o.data
            if job.orig_mat_names:
                if len(mesh.materials) == len(job.orig_mat_names):
                    for slot_i, mname in enumerate(job.orig_mat_names):
                        mesh.materials[slot_i] = (
                            bpy.data.materials.get(mname) if mname else None
                        )
                else:
                    mesh.materials.clear()
                    for mname in job.orig_mat_names:
                        mesh.materials.append(
                            bpy.data.materials.get(mname) if mname else None
                        )

        if parent_obj is not None:
            o.parent = parent_obj
            o.matrix_parent_inverse = job.orig_matrix_parent_inverse.copy()
        o.matrix_world = job.orig_matrix_world.copy()

        if orig_obj is not None:
            _copy_modifiers(orig_obj, o)

        if o.name not in target_col.objects:
            target_col.objects.link(o)

    return len(loaded_objs)


def _cleanup_job(job: _BackgroundSplitJob, delete_original: bool):
    global _active_job

    if delete_original and job.orig_obj_name:
        orig_obj = bpy.data.objects.get(job.orig_obj_name)
        if orig_obj is not None:
            mats_to_check = [m for m in job.orig_mat_names if m]
            _remove_object_and_data(orig_obj, mats_to_check)

    if job.temp_dir and os.path.isdir(job.temp_dir):
        shutil.rmtree(job.temp_dir, ignore_errors=True)

    job.done = True
    if _active_job is job:
        _active_job = None
    _redraw_ui()


def _poll_timer():
    global _last_status_message
    job = _active_job
    if job is None or job.done:
        return None

    if job.cancelled:
        _cleanup_job(job, delete_original=False)
        return None

    tick_start = time.perf_counter()
    changed = False

    while True:
        try:
            kind, worker_id, data = job.msg_queue.get_nowait()
        except queue.Empty:
            break

        w_info = (
            job.workers[worker_id]
            if 0 <= worker_id < len(job.workers)
            else None
        )

        if kind == "MSG":
            parts = data.split("|", 1)
            tag = parts[0]
            rest = parts[1] if len(parts) > 1 else ""

            if tag == "READY":
                _dispatch_next_task(job, worker_id)

            elif tag == "START":
                fields = rest.split("|", 2)
                if len(fields) == 3 and w_info is not None:
                    w_info["state"] = "working"
                    w_info["current_name"] = fields[2]
                    changed = True

            elif tag == "SKIP":
                job.skipped_count += 1
                job.completed_steps += 1
                if w_info is not None:
                    w_info["completed"] += 1
                changed = True

            elif tag == "WARN":
                print(f"[INIPS W{worker_id} Warning] {rest}")

            elif tag == "PART":
                payload = json.loads(rest)
                created = _import_part_blend(job, payload, is_remaining=False)
                if created:
                    job.success_count += created
                else:
                    job.skipped_count += 1
                job.completed_steps += 1
                if w_info is not None:
                    w_info["completed"] += 1
                changed = True

            elif tag == "REMAINING":
                payload = json.loads(rest)
                created = _import_part_blend(job, payload, is_remaining=True)
                if created:
                    job.success_count += created
                    job.remaining_created = True
                if w_info is not None:
                    w_info["completed"] += 1
                changed = True

            elif tag == "ERROR":
                job.errors.append(f"W{worker_id}: {rest}")
                if w_info is not None:
                    w_info["state"] = "error"
                    w_info["current_name"] = "오류 발생"
                print(f"[INIPS W{worker_id} Error] {rest}")

            elif tag == "DONE":
                if w_info is not None and w_info["state"] != "error":
                    w_info["state"] = "done"
                    w_info["current_name"] = "완료"
                changed = True

        elif kind == "ERR":
            job.errors.append(f"W{worker_id}: {data}")
            if w_info is not None:
                w_info["state"] = "error"
                w_info["current_name"] = "오류 발생"
            print(f"[INIPS W{worker_id} Reader Error] {data}")

        elif kind == "EOF":
            if w_info is not None and w_info["state"] not in {"done", "error"}:
                w_info["state"] = "done"
                w_info["current_name"] = "완료"
            job.active_workers = max(0, job.active_workers - 1)
            changed = True

            if job.active_workers == 0 and not job.done:
                if job.errors and job.success_count == 0:
                    _last_status_message = f"파츠 분리 오류: {job.errors[0]}"
                else:
                    attempts = job.total_parts + (1 if job.remaining_created else 0)
                    _last_status_message = (
                        f"파츠 분리 완료: 시도 {attempts}개, 생성 {job.success_count}개, "
                        f"건너뜀 {job.skipped_count}개"
                    )
                print(f"[INIPS] {_last_status_message}")
                _cleanup_job(
                    job,
                    delete_original=(not job.errors and job.success_count > 0),
                )
                return None

        # 메인 스레드 프레임 드랍 방지를 위해 틱당 최대 30ms만 처리
        if (time.perf_counter() - tick_start) >= 0.03:
            break

    if changed:
        _redraw_ui()

    return 0.05


def start_job(context, target_obj, parts_map, new_collection, worker_count=None):
    """동적 작업 큐 기반 다중 백그라운드 워커로 파츠 분리를 시작합니다."""
    global _active_job, _last_status_message

    if is_running():
        return False, "이미 백그라운드에서 파츠 분리 작업이 진행 중입니다."

    if target_obj is None or target_obj.type != "MESH" or target_obj.data is None:
        return False, "분리 대상 메시 오브젝트를 선택하세요."

    if worker_count is None:
        cpu_cnt = os.cpu_count() or 2
        worker_count = min(4, max(1, cpu_cnt // 2))

    pending_tasks = build_dynamic_task_queue(parts_map)
    actual_workers = max(1, min(int(worker_count), len(parts_map)))

    temp_dir = tempfile.mkdtemp(prefix="inips_bg_")
    input_blend = os.path.join(temp_dir, "input.blend")
    args_json = os.path.join(temp_dir, "args.json")
    worker_script = os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "bg_worker.py"
    )

    # 원본 머티리얼/트랜스폼/부모 정보 캡처
    orig_mats = list(target_obj.data.materials)
    orig_mat_names = [m.name if m is not None else None for m in orig_mats]
    orig_matrix_world = target_obj.matrix_world.copy()
    orig_parent_name = target_obj.parent.name if target_obj.parent else None
    orig_matrix_parent_inverse = target_obj.matrix_parent_inverse.copy()

    # 순수 메시만 담은 경량 export 복사본 생성
    export_obj = target_obj.copy()
    export_mesh = target_obj.data.copy()
    export_obj.data = export_mesh
    export_obj.parent = None
    export_obj.matrix_world = orig_matrix_world
    export_obj.modifiers.clear()

    for slot_i in range(len(export_mesh.materials)):
        export_mesh.materials[slot_i] = None

    export_obj_name = export_obj.name

    try:
        bpy.data.libraries.write(input_blend, {export_obj}, compress=False)
    finally:
        _remove_object_and_data(export_obj)

    all_parts_ranges = [
        [
            int(p.get("start_index", 0) if isinstance(p, dict) else getattr(p, "start_index", 0) or 0),
            int(p.get("index_count", 0) if isinstance(p, dict) else getattr(p, "index_count", 0) or 0),
        ]
        for p in parts_map
    ]

    # 모든 워커가 공유하는 단일 설정 파일
    cfg = {
        "input_blend": input_blend,
        "temp_dir": temp_dir,
        "export_obj_name": export_obj_name,
        "total_parts": len(parts_map),
        "all_parts_ranges": all_parts_ranges,
    }
    with open(args_json, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False)

    cmd = [
        bpy.app.binary_path,
        "--background",
        "--factory-startup",
        "--python",
        worker_script,
        "--",
        args_json,
    ]

    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    procs = []
    msg_queue = queue.Queue()

    try:
        for _ in range(actual_workers):
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=creationflags,
            )
            procs.append(proc)
    except Exception as exc:
        for p in procs:
            try:
                if p.stdin:
                    p.stdin.close()
                p.terminate()
            except Exception:
                pass
        shutil.rmtree(temp_dir, ignore_errors=True)
        return False, f"백그라운드 Blender 실행 실패: {exc}"

    job = _BackgroundSplitJob(
        procs=procs,
        msg_queue=msg_queue,
        pending_tasks=pending_tasks,
        temp_dir=temp_dir,
        orig_obj_name=target_obj.name,
        orig_mat_names=orig_mat_names,
        orig_matrix_world=orig_matrix_world,
        orig_parent_name=orig_parent_name,
        orig_matrix_parent_inverse=orig_matrix_parent_inverse,
        new_col_name=new_collection.name,
        total_parts=len(parts_map),
        worker_count=actual_workers,
    )
    _active_job = job
    _last_status_message = ""

    for wid, proc in enumerate(procs):
        t = threading.Thread(
            target=_reader_thread, args=(wid, proc, msg_queue), daemon=True
        )
        t.start()

    bpy.app.timers.register(_poll_timer, first_interval=0.05)
    _redraw_ui()
    return True, f"백그라운드 병렬 분리 시작 ({len(parts_map)}개 파츠 / 워커 {actual_workers}개)"


def cancel_job():
    """진행 중인 모든 백그라운드 워커를 즉시 중단하고 임시 파일을 정리합니다."""
    global _active_job, _last_status_message
    job = _active_job
    if job is None:
        return False

    job.cancelled = True
    for proc in job.procs:
        try:
            if proc and proc.stdin:
                proc.stdin.close()
        except Exception:
            pass
        try:
            if proc and proc.poll() is None:
                proc.terminate()
        except Exception:
            pass
    for proc in job.procs:
        try:
            if proc and proc.poll() is None:
                proc.wait(timeout=2)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    _last_status_message = "파츠 분리 취소됨"
    _cleanup_job(job, delete_original=False)
    return True
