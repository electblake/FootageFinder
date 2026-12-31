"""Local RGB inference with InsightFace buffalo_l and Ultralytics detectors."""

import os
import subprocess
import sys
from ast import literal_eval
from contextlib import nullcontext
from dataclasses import dataclass, replace
from functools import cache, cached_property
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from threading import Lock

import cv2
import numpy as np
import onnxruntime as ort
import win32event
from PIL import Image, ImageOps

from .skin_tones import SKIN_MODEL, Sampling, overlap, sample_faces

DEFAULT_FACE_CONFIDENCE = 0.55
FACE_MODELS = Path.home() / ".insightface/models/buffalo_l"
OBJECT_MODEL = "yolov8n-oiv7.onnx"
POSE_MODEL = "yolo11n-pose.onnx"
FAMILIES = ("YOLOv8", "YOLO11", "YOLO26")
MODEL_SETS = (
    (("YOLOv8",), "-oiv7", "Open Images V7", "detect"),
    (FAMILIES, "", "COCO", "detect"),
    (FAMILIES, "-cls", "ImageNet", "classify"),
    (FAMILIES, "-pose", "COCO Pose", "pose"),
)
BUILTINS = {
    f"{family.lower()}{size}{suffix}.onnx": (f"{family}{size} ({dataset})", task)
    for families, suffix, dataset, task in MODEL_SETS
    for family in families
    for size in "nsmlx"
}
DETECTORS = {name: title for name, (title, task) in BUILTINS.items()}
POSE_MODELS = {name for name, (title, task) in BUILTINS.items() if task == "pose"}
TEMPLATE = np.float32(
    [
        [38.2946, 51.6963],
        [73.5318, 51.5014],
        [56.0252, 71.7366],
        [41.5493, 92.3655],
        [70.7299, 92.2041],
    ]
)


@dataclass(frozen=True)
class YoloRun:
    model: str | None
    device: str
    threads: int
    pose_model: str | None = None


def cuda_libraries(data):
    return data / "model-runtime/Lib/site-packages/torch/lib"


def cuda_available(data):
    if os.name != "nt" or "CUDAExecutionProvider" not in ort.get_available_providers():
        return False
    import ctypes

    runtime = cuda_libraries(data) / "cudart64_13.dll"
    if not runtime.is_file():
        return False
    count = ctypes.c_int()
    cuda = ctypes.WinDLL(str(runtime))
    return cuda.cudaGetDeviceCount(ctypes.byref(count)) == 0 and count.value > 0


cuda_lock = Lock()


@cache
def preload_cuda(data):
    ort.preload_dlls(directory=str(cuda_libraries(data)))


def session(path, device="CPU", threads=4):
    options = ort.SessionOptions()
    options.intra_op_num_threads = threads
    return ort.InferenceSession(
        str(path), options, providers=[f"{device}ExecutionProvider"], enable_fallback=False
    )


def device_session(data, path, device, threads=4):
    if device == "CUDA":
        with cuda_lock:
            preload_cuda(data)
    return session(path, device, threads)


def infer(model, pixels):
    tensor = np.ascontiguousarray(pixels.transpose(2, 0, 1)[None])
    return model.run(None, {model.get_inputs()[0].name: tensor})


def letterbox(rgb, centered):
    h, w = rgb.shape[:2]
    scale = 640 / max(w, h)
    width, height = round(w * scale), round(h * scale)
    x, y = ((640 - width) // 2, (640 - height) // 2) if centered else (0, 0)
    canvas = np.full((640, 640, 3), 114 if centered else 0, np.float32)
    canvas[y : y + height, x : x + width] = cv2.resize(rgb, (width, height))
    return canvas, scale, (x, y)


@cache
def anchors(stride):
    size = 640 // stride
    grid = np.indices((size, size))[::-1].transpose(1, 2, 0)
    return np.repeat(grid.reshape(-1, 2) * stride, 2, axis=0)


class ExportLock:
    """Serialize model exports and inspection across the UI and scan processes."""

    def __init__(self):
        self.mutex = win32event.CreateMutex(None, False, r"Local\FootageFinder.Export")

    def __enter__(self):
        win32event.WaitForSingleObject(self.mutex, win32event.INFINITE)

    def __exit__(self, *args):
        win32event.ReleaseMutex(self.mutex)


export_lock = ExportLock()


def export_detector(data, checkpoint):
    # The indexer and model manager share one export runtime.
    with export_lock:
        output = checkpoint.with_suffix(".onnx")
        if output.exists():
            return
        # A scan can be terminated during download or export. Publish only
        # completed files, on the same volume so each rename is atomic.
        with TemporaryDirectory(dir=checkpoint.parent) as folder:
            staged = Path(folder) / checkpoint.name
            existing = checkpoint.exists()
            if existing:
                copyfile(checkpoint, staged)
            run_export(data, staged)
            if not existing:
                staged.rename(checkpoint)
            staged.with_suffix(".onnx").rename(output)


def run_export(data, checkpoint):
    python = "Scripts/python.exe" if os.name == "nt" else "bin/python"
    runtime = data / "model-runtime"
    if not runtime.exists():
        subprocess.run(
            ["uv", "venv", "--python", sys.executable, runtime], check=True
        )
        subprocess.run(
            [
                "uv",
                "pip",
                "install",
                "--python",
                runtime / python,
                "--torch-backend",
                "cpu",
                "torch==2.11.0",
                "torchvision==0.26.0",
                "ultralytics==8.4.38",
                "onnx==1.21.0",
            ],
            check=True,
        )
    subprocess.run(
        [
            runtime / python,
            "-I",
            Path(__file__).with_name("export_yolo.py"),
            checkpoint.resolve(),
        ],
        cwd=checkpoint.parent,
        check=True,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )


def detector_names(model):
    return literal_eval(model.get_modelmeta().custom_metadata_map["names"])


class Models:
    def __init__(self, data):
        self.data = data
        self.label_threshold = 0.35
        self.active_model = None
        self.active_pose_model = None
        self.depth_session = None
        self.share_parsing = False
        self.previous_parse = None
        self.device = "CPU"
        self.face_device = "CPU"
        self.threads = 4

    def configure_yolo(self, run):
        if (run.device, run.threads) != (self.device, self.threads):
            self.device, self.threads = run.device, run.threads
            self.release_detector("objects")
            self.release_detector("poses")
            self.release_detector("depth")

    def release_detector(self, processor):
        if processor == "objects":
            self.active_model = self.yolo = None
        elif processor == "depth":
            self.depth_session = None
        else:
            self.active_pose_model = self.pose_yolo = None

    @cached_property
    def faces(self):
        return FaceModels(self.data, self.face_device).detect

    def configure_faces(self, device):
        if device != self.face_device:
            self.face_device = device
            self.__dict__.pop("faces", None)

    def open_detector(self, model):
        path = self.data / model
        export_detector(self.data, path.with_suffix(".pt"))
        detector = self.open_session(path)
        return detector, detector_names(detector)

    def open_session(self, path):
        return device_session(self.data, path, self.device, self.threads)

    def depth(self, rgb):
        from .depth import depth_model_path, infer_profile

        if self.depth_session is None:
            self.depth_session = self.open_session(depth_model_path(self.data))
        return infer_profile(self.depth_session, rgb)

    def load_detector(self, model):
        self.yolo, self.labels = self.open_detector(model)
        self.active_model = model

    def objects(self, rgb, model, threshold=None):
        if model != self.active_model:
            self.load_detector(model)
        if self.yolo.get_modelmeta().custom_metadata_map["task"] == "classify":
            _, _, height, width = self.yolo.get_inputs()[0].shape
            crop = ImageOps.fit(Image.fromarray(rgb), (width, height), method=Image.Resampling.BILINEAR)
            scores = infer(self.yolo, np.asarray(crop, dtype=np.float32) / 255)[0][0]
            index = int(scores.argmax())
            yield self.labels[index], float(scores[index]), None
            return
        cutoff = self.label_threshold if threshold is None else threshold
        for label, score, box, _ in self.detections(rgb, self.yolo, self.labels, cutoff):
            yield label, score, box

    def face_segments(self, rgb, model, sampling=Sampling(), lock=nullcontext()):
        segments, samples = self.measure_face_segments(rgb, sampling, model=model, lock=lock)
        phones = [box for label, _, box in segments if label == "Phone"]
        for i, sample in enumerate(samples):
            if sample.count >= sampling.minimum:
                continue
            # Resolve an undersampled face at the model's full input resolution.
            x, y, w, h = sample.box
            if any(px <= x + w / 2 <= px + pw and py <= y + h / 2 <= py + ph
                   for px, py, pw, ph in phones):
                continue
            left, top = max(0, x - w // 2), max(0, y - h // 2)
            crop = rgb[top:y + h + h // 2, left:x + w + w // 2]
            # A close crop can cut off the phone that obscured the original face.
            excluded = [(px - left, py - top, pw, ph) for px, py, pw, ph in phones]
            _, detailed = self.measure_face_segments(crop, sampling, excluded, model=model, lock=lock)
            local_box = (x - left, y - top, w, h)
            matched = max(detailed, key=lambda face: overlap(local_box, face.box), default=None)
            if matched is not None and overlap(local_box, matched.box) >= .5:
                cx, cy, cw, ch = matched.box
                samples[i] = replace(matched, box=(cx + left, cy + top, cw, ch), score=sample.score)
        return segments, samples

    def parsing_output(self, rgb):
        if self.share_parsing and self.previous_parse is not None and self.previous_parse[0] is rgb:
            return self.previous_parse[1]
        image, scale, offset = letterbox(rgb, True)
        rows, prototypes = infer(self.yolo, image / 255)
        output = rows[0].T, prototypes[0], scale, offset
        if self.share_parsing:
            self.previous_parse = rgb, output
        return output

    def parse_segments(self, rgb, model, lock):
        with lock:
            if model != self.active_model:
                self.load_detector(model)
            return (*self.parsing_output(rgb), self.labels)

    def hair_segments(self, rgb, model, lock=nullcontext()):
        from .hair import sample_hair

        rows, prototypes, scale, offset, names = self.parse_segments(rgb, model, lock)
        detections = self.decode(rows, names, scale, offset, .35)
        return list(sample_hair(rgb, detections, prototypes, scale, offset))

    def measure_face_segments(self, rgb, sampling, excluded=(), *, model=SKIN_MODEL, lock=nullcontext()):
        rows, prototypes, scale, offset, names = self.parse_segments(rgb, model, lock)
        detections = [
            detection for detection in self.decode(rows, names, scale, offset, sampling.confidence)
            if detection[0] == "Face" or detection[1] >= .35
        ]
        segments = [(label, score, box) for label, score, box, _ in detections]
        return segments, list(sample_faces(rgb, detections, prototypes, scale, offset, sampling, excluded))

    def poses(self, rgb, model):
        if model != self.active_pose_model:
            self.pose_yolo, self.pose_labels = self.open_detector(model)
            self.active_pose_model = model
        yield from self.pose_points(self.detections(rgb, self.pose_yolo, self.pose_labels))

    @staticmethod
    def pose_points(detections):
        for _, score, box, (raw, scale, offset) in detections:
            points = raw.reshape(17, 3).copy()
            points[:, :2] = (points[:, :2] - offset) / scale
            yield score, box, points

    def batch(self, images, model, poses):
        if poses:
            if model != self.active_pose_model:
                self.pose_yolo, self.pose_labels = self.open_detector(model)
                self.active_pose_model = model
            detector, names = self.pose_yolo, self.pose_labels
        else:
            if model != self.active_model:
                self.load_detector(model)
            detector, names = self.yolo, self.labels
        spec = detector.get_inputs()[0]
        if spec.shape[0] == 1 or detector.get_modelmeta().custom_metadata_map["task"] == "classify":
            detect = self.poses if poses else self.objects
            return [list(detect(image, model)) for image in images]

        prepared = [letterbox(image, True) for image in images]
        tensor = np.stack([image.transpose(2, 0, 1) for image, _, _ in prepared])
        outputs = detector.run(None, {spec.name: np.ascontiguousarray(tensor / 255)})[0]
        batches = []
        for rows, (_, scale, offset) in zip(outputs, prepared, strict=True):
            hits = self.decode(rows.T, names, scale, offset, 0.35 if poses else self.label_threshold)
            if poses:
                batches.append(list(self.pose_points(hits)))
            else:
                batches.append([(label, score, box) for label, score, box, _ in hits])
        return batches

    @staticmethod
    def detections(rgb, detector, names, threshold=0.35):
        image, scale, offset = letterbox(rgb, True)
        rows = infer(detector, image / 255)[0][0].T
        yield from Models.decode(rows, names, scale, offset, threshold)

    @staticmethod
    def decode(rows, names, scale, offset, threshold=0.35):
        end = 4 + len(names)
        rows = rows[rows[:, 4:end].max(axis=1) > threshold]
        labels = rows[:, 4:end].argmax(axis=1).tolist()
        scores = rows[:, 4:end].max(axis=1).tolist()
        rows[:, :2] -= rows[:, 2:4] / 2 + offset
        boxes = (rows[:, :4] / scale).tolist()
        for j in cv2.dnn.NMSBoxesBatched(boxes, scores, labels, threshold, 0.45):
            label = names[labels[j]]
            yield label[:1].upper() + label[1:], scores[j], boxes[j], (rows[j, end:], scale, offset)


def locate_faces(detector, rgb, threshold):
    image, scale, _ = letterbox(rgb, False)
    heads = infer(detector, (image - 127.5) / 128)
    boxes, scores, landmarks = [], [], []
    for i, stride in enumerate((8, 16, 32)):
        confidence = heads[i].ravel()
        keep = confidence > threshold
        center = anchors(stride)[keep]
        distances = heads[i + 3][keep] * stride
        xy = center - distances[:, :2]
        wh = distances[:, :2] + distances[:, 2:]
        boxes.extend((np.column_stack((xy, wh)) / scale).tolist())
        scores.extend(confidence[keep].tolist())
        points = heads[i + 6][keep].reshape(-1, 5, 2) * stride + center[:, None]
        landmarks.extend(points / scale)

    for j in cv2.dnn.NMSBoxes(boxes, scores, threshold, 0.4):
        yield boxes[j], scores[j], landmarks[j]


class FaceModels:
    def __init__(self, data, device):
        self.detector = device_session(data, FACE_MODELS / "det_10g.onnx", device)
        self.encoder = device_session(data, FACE_MODELS / "w600k_r50.onnx", device)

    def detect(self, rgb, threshold, previous):
        results = []
        for box, score, points in locate_faces(self.detector, rgb, threshold):
            # Higher scores still suppress overlapping boxes, but are already encoded.
            if previous is not None and score > np.float32(previous):
                continue
            transform, _ = cv2.estimateAffinePartial2D(
                np.float32(points), TEMPLATE, method=cv2.LMEDS
            )
            crop = cv2.warpAffine(rgb, transform, (112, 112))
            vector = infer(self.encoder, (crop.astype(np.float32) - 127.5) / 127.5)[0][
                0
            ]
            results.append((crop, vector / np.linalg.norm(vector), score, box))
        return results
