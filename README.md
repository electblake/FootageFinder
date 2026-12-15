# FootageFinder

A local PySide6 browser for finding images and video by appearance, detected objects and faces. Indexing reads the originals. Naming a person and marking favorites only change the local catalog.

## Run

Use Python 3.12 and uv. From the project root, run `uv sync --locked` and then `uv run footagefinder`. You can also pass one or more folders on the command line.

```powershell
uv run footagefinder "D:\Photos" "D:\Clips"
```

### Model files on a fresh machine

Inference runs locally on the CPU with ONNX Runtime. PyAV supplies FFmpeg decoding. Only the one-time export uses PyTorch.

1. Place the files `det_10g.onnx` and `w600k_r50.onnx` from the [InsightFace buffalo_l pack](https://github.com/deepinsight/insightface/releases/download/v0.7/buffalo_l.zip) directly under `~/.insightface/models/buffalo_l/`.
2. Export Ultralytics' [YOLOv8n Open Images V7 model](https://docs.ultralytics.com/datasets/detect/open-images-v7/) with 601 labels into the application data directory. Run these commands from the project root in PowerShell on Windows.

```powershell
$data = uv run python -c "from platformdirs import user_data_path; print(user_data_path('FootageFinder', appauthor=False, ensure_exists=True))"
Invoke-WebRequest 'https://github.com/ultralytics/assets/releases/download/v8.3.0/yolov8n-oiv7.pt' -OutFile "$data/yolov8n-oiv7.pt"
Get-FileHash "$data/yolov8n-oiv7.pt"
uv venv --python 3.12 "$data/export-env"
$python = "$data/export-env/Scripts/python.exe"
uv pip install --python $python --torch-backend cu130 torch==2.11.0+cu130 torchvision==0.26.0+cu130 ultralytics==8.4.38 onnx==1.21.0
& $python -c "import os,sys; os.environ['YOLO_CONFIG_DIR']=sys.argv[1]+'/export-config'; from ultralytics import YOLO; YOLO(sys.argv[1]+'/yolov8n-oiv7.pt').export(format='onnx',imgsz=640,opset=17,simplify=False,device='cpu')" $data
```

The tested PyTorch checkpoint has SHA-256 `3851DFBF39ED2A076B1F39215CC22DBA64EB5646F282BF964703785B0BED6A41`. The app reads `yolov8n-oiv7.onnx`. Model weights are separate from this repository. Review the providers' model terms before redistribution or commercial use.

## Browse and organize

- Choose **View → Theme…** to change the Qt theme. FootageFinder saves your choice and uses FileVoyager's default `github_light` on first launch.
- In **Casting**, click identities to include media featuring any of them. **Ctrl+click** identities to exclude every file containing them, even when an included person also appears. Exclusions appear in red. Repeat either gesture to undo it. **Invert filters** swaps only active includes and excludes. **Clear filters** clears Casting without changing Labels.
- Use **Add folder** for each source, then **Index folders**. The scan includes subfolders. Removing a source and indexing again changes the view and keeps previous analysis. Double-click a tile to open the original.
- Search across paths, names and object labels. Favorites apply to every copy of the same content.
- **Labels** lists Open Images V7 detections with an example thumbnail and matching file count. Click to include one or more labels. Files must match at least one included label. Ctrl+click excludes any file with that label, even if another label matches. Repeat a gesture to undo it. **Invert filters** swaps only active includes and excludes. **Clear filters** leaves Casting filters in place.
- Switch to **Selected media** for confidence scores or **Active filters** to review your choices. Indexing labels images and video thumbnails automatically. **Label selected media** reruns YOLO on the original image or saved video thumbnail. **Include later video frames** adds the other sampled detections and shows the highest score per label.
- In **Casting**, move **Face distance** right to combine more faces or left to separate them. The default is 0.65. The slider cuts an average-linkage tree built from cosine distances between the current folders' cached ArcFace embeddings. The selected identity follows its reference face. The slider position persists across launches.
- Include a single identity to use **Name ID** or **Find similar faces**. Naming applies to every face in that group. Regrouping preserves names and shows them together when groups merge. **All faces** lists each detection. **Selected media** isolates the faces of the current tile. Increase minimum cosine to narrow similar-face searches.
- Use **Find similar to selected** for visual distance or **Cluster and sort** for DBSCAN. Tune the six weights before running either operation. Leave at least one nonzero. Smaller radii require closer neighbors. Minimum neighbors includes the item itself. Groups follow nearest centroids and nearby members, with ungrouped items last. **Restore name order** clears visual ranking.
- The color dropdown under the grid shows up to five dominant colors for the selected file. Hue uses the most frequent color. Brightness uses mean gray level. Videos use a first-frame thumbnail and palette, with visual features averaged over sampled frames.

## Local storage and matching

On normal close, FootageFinder saves the session in the user configuration file. Reopening the same folders restores the search, media type, favorites filter, Casting and Labels filters, similarity reference, selected file and scroll positions. Opening different folders from the command line starts a fresh search with your saved layout and preferences. Restore uses each selected face's database ID so changes to group numbering do not change the reference face.

A single worker owns the SQLite connection, indexing, model inference and searches. The SQLite WAL database `library.sqlite3` is in the platformdirs user data directory. QSettings stores folders, geometry, sorting, weights and thresholds in `settings.ini` in the user config directory. Both directories resolve to `%LOCALAPPDATA%\FootageFinder` on Windows. The database contains paths, thumbnails, aligned face crops and face embeddings in plain form. Removing a folder from the view retains those records.

An unchanged path, size and nanosecond modification time reuse the existing record. New or changed paths use SHA-256 to find identical bytes. A file changed in place with size and timestamp preserved will appear unchanged. Each analyzed file commits independently. Stop cancels indexing and keeps completed files.

Still images use the first frame. Video sampling starts at zero and takes the first frame at or after each five-second interval. Short appearances can be missed. Object and face detections include timestamps, scores and boxes in source pixel coordinates (left, top, width, height). Group IDs use the lowest face ID in each current group. Review matches before naming a group. One person may have several IDs and different people can share one ID.

The SCRFD and ArcFace pipeline follows the [VisoMaster Fusion detector](https://github.com/VisoMasterFusion/VisoMaster-Fusion/blob/f2d6f5ebe190b631ee5c8972332083cf7f8a3e72/app/processors/face_detectors.py) and [112-pixel alignment template](https://github.com/VisoMasterFusion/VisoMaster-Fusion/blob/f2d6f5ebe190b631ee5c8972332083cf7f8a3e72/app/processors/utils/faceutil.py) using the buffalo_l weights. Visual features come from FileVoyager's Spectra-derived [extractors](src/footagefinder/features/) under their [MIT license](src/footagefinder/features/LICENSE).

## Test

Run `uv run python -m unittest discover -s tests -v` with the models installed. The test writes temporary images and a seven-second video and checks sampling, indexing, reuse, favorites, filtering, clustering and SQLite integrity.
