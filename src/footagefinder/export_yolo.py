"""Run in the separate Ultralytics export environment on first use."""

import os
import sys
from pathlib import Path

if __name__ == "__main__":
    checkpoint = Path(sys.argv[1])
    config = checkpoint.parent / "export-config"
    config.mkdir(exist_ok=True)
    os.environ["YOLO_CONFIG_DIR"] = str(config)
    import torch
    from ultralytics import YOLO, settings

    settings.update({"weights_dir": str(checkpoint.parent)})
    YOLO(checkpoint).export(
        format="onnx",
        imgsz=640,
        opset=17,
        simplify=False,
        device="cpu" if torch.version.cuda is None else 0,
        end2end=False,
    )
