"""给 RapidOCR 的检测和识别注入使用同一组模型的 DirectML 会话。"""
from __future__ import annotations

import logging
from pathlib import Path


def create():
    import onnxruntime as ort
    from omegaconf import flag_override
    from rapidocr import RapidOCR
    from rapidocr.inference_engine.base import FileInfo, InferSession
    from rapidocr.utils.download_file import DownloadFile, DownloadFileInput

    provider = "DmlExecutionProvider"
    if provider not in ort.get_available_providers():
        raise RuntimeError("此 ONNX Runtime 没有 DirectML 执行后端")

    engine = RapidOCR()
    model_dir = Path(engine.cfg.Global.model_root_dir)
    for task in (engine.cfg.Det, engine.cfg.Rec):
        if task.model_path:
            path = Path(task.model_path)
        else:
            info = InferSession.get_model_url(FileInfo(
                engine_type=task.engine_type, ocr_version=task.ocr_version, task_type=task.task_type,
                lang_type=task.lang_type, model_type=task.model_type))
            path = model_dir / Path(info["model_dir"]).name
            DownloadFile.run(DownloadFileInput(file_url=info["model_dir"], sha256=info["SHA256"], save_path=path,
                                               logger=logging.getLogger(__name__)))
        options = ort.SessionOptions()
        options.enable_mem_pattern = False
        options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        session = ort.InferenceSession(str(path), sess_options=options, providers=[provider, "CPUExecutionProvider"])
        if session.get_providers()[0] != provider:
            raise RuntimeError(f"{path.name} 未创建 DirectML 会话")
        with flag_override(task, "allow_objects", True):
            task.session = session
    return engine
