"""Local RGB inference with InsightFace buffalo_l and Open Images V7."""

from ast import literal_eval
from pathlib import Path

import cv2
import numpy as np
import onnxruntime as ort

FACE_MODELS = Path.home() / ".insightface/models/buffalo_l"
OBJECT_MODEL = "yolov8n-oiv7.onnx"
TEMPLATE = np.float32(
    [
        [38.2946, 51.6963],
        [73.5318, 51.5014],
        [56.0252, 71.7366],
        [41.5493, 92.3655],
        [70.7299, 92.2041],
    ]
)


def session(path):
    options = ort.SessionOptions()
    options.intra_op_num_threads = 4
    return ort.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])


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


def anchors(stride):
    size = 640 // stride
    grid = np.indices((size, size))[::-1].transpose(1, 2, 0)
    return np.repeat(grid.reshape(-1, 2) * stride, 2, axis=0)


class Models:
    def __init__(self, data):
        self.detector = session(FACE_MODELS / "det_10g.onnx")
        self.encoder = session(FACE_MODELS / "w600k_r50.onnx")
        self.yolo = session(data / OBJECT_MODEL)
        self.labels = literal_eval(
            self.yolo.get_modelmeta().custom_metadata_map["names"]
        )
        self.centers = [anchors(s) for s in (8, 16, 32)]

    def faces(self, rgb):
        image, scale, _ = letterbox(rgb, False)
        heads = infer(self.detector, (image - 127.5) / 128)
        boxes, scores, landmarks = [], [], []
        for i, stride in enumerate((8, 16, 32)):
            confidence = heads[i].ravel()
            keep = confidence > 0.55
            center = self.centers[i][keep]
            distances = heads[i + 3][keep] * stride
            xy = center - distances[:, :2]
            wh = distances[:, :2] + distances[:, 2:]
            boxes.extend((np.column_stack((xy, wh)) / scale).tolist())
            scores.extend(confidence[keep].tolist())
            points = heads[i + 6][keep].reshape(-1, 5, 2) * stride + center[:, None]
            landmarks.extend(points / scale)

        for j in cv2.dnn.NMSBoxes(boxes, scores, 0.55, 0.4):
            transform, _ = cv2.estimateAffinePartial2D(
                np.float32(landmarks[j]), TEMPLATE, method=cv2.LMEDS
            )
            crop = cv2.warpAffine(rgb, transform, (112, 112))
            vector = infer(self.encoder, (crop.astype(np.float32) - 127.5) / 127.5)[0][
                0
            ]
            yield crop, vector / np.linalg.norm(vector), scores[j], boxes[j]

    def objects(self, rgb):
        image, scale, offset = letterbox(rgb, True)
        rows = infer(self.yolo, image / 255)[0][0].T
        rows = rows[rows[:, 4:].max(axis=1) > 0.35]
        labels = rows[:, 4:].argmax(axis=1).tolist()
        scores = rows[:, 4:].max(axis=1).tolist()
        rows[:, :2] -= rows[:, 2:4] / 2 + offset
        boxes = (rows[:, :4] / scale).tolist()
        for j in cv2.dnn.NMSBoxesBatched(boxes, scores, labels, 0.35, 0.45):
            yield self.labels[labels[j]], scores[j], boxes[j]
