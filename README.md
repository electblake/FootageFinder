# FootageFinder

A local PySide6 browser for finding images and video by appearance, detected objects and faces. Indexing reads the originals. Naming a person only changes the local catalog.

## Windows installation

Download **FootageFinder-Windows-x64-Setup-0.3.0.exe** from [GitHub Releases](https://github.com/electblake/FootageFinder/releases/latest). Setup is an online, per-user installer. Desktop and Start Menu shortcuts are both checked by default. Clear either checkbox to skip that shortcut. It downloads a private Python 3.12 runtime, locked application and export dependencies, and the two InsightFace models. Leave the installer running while pip installs the packages. No system Python or uv installation is needed.

CPU is the default for PyTorch model export. Setup marks detected CUDA 11.8, 12.6, 12.8 or 13.0 toolkits using `CUDA_HOME`, `CUDA_PATH` and version-specific paths such as `CUDA_PATH_V11_8`. The CUDA 11.8 option uses PyTorch 2.7.1 and Torchvision 0.22.1. Choose a CUDA build only with a compatible NVIDIA driver. It consumes several GB. Image, face and video analysis runs locally on CPU using ONNX Runtime. PyAV supplies FFmpeg decoding.

The first use of a detector downloads its Ultralytics checkpoint and exports ONNX in the background. Checkpoints, ONNX models and export settings live under `%LOCALAPPDATA%\FootageFinder` on Windows. Setup owns the `venv` and `model-runtime` subdirectories. Close the app before updating or uninstalling. Uninstall preserves the catalog, settings, models and your media.

Review [InsightFace's model terms](https://github.com/deepinsight/insightface#license) (non-commercial research), [Ultralytics licensing](https://www.ultralytics.com/license), [PySide6 source and licensing](https://www.qt.io/qt-for-python) and the [feature extractor license](src/footagefinder/features/LICENSE).

## Run from source

Use Python 3.12 and [uv](https://docs.astral.sh/uv/). For face analysis, extract `det_10g.onnx` and `w600k_r50.onnx` from the [InsightFace buffalo_l pack](https://github.com/deepinsight/insightface/releases/download/v0.7/buffalo_l.zip) into `~/.insightface/models/buffalo_l/`. The first uncached detector export provisions its own CPU environment with uv.

```powershell
uv run footagefinder
uv run footagefinder "D:\Photos" "D:\Clips"
```

## Build the Windows installer

Install Inno Setup 6 with native download and archive extraction support. The build uses the per-user compiler at `%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe` or accepts `--iscc "C:\path\to\ISCC.exe"`.

```powershell
uv run --locked python packaging/build.py
```

The wheel, application requirements exported from `uv.lock` and bootstrap are staged under `build/installer`. The installer uses the export environment locks under `packaging` and writes the versioned setup executable and SHA-256 file to `dist`. Pass `--test` to build a separate installer identity for silent lifecycle testing. The test installer uses isolated install and environment paths. Run the production build for distribution.

## Browse and organize

- Choose **View → Theme…** to change the Qt theme. FootageFinder saves your choice and uses FileVoyager's default `github_light` on first launch.
- **View → Preview Details** loads the original image or opens the video paused at its midpoint. Use Play/Pause and the position slider to review the video. Drag the divider to resize the preview above the properties, face crops, labels and colors. Each label shows the detection count and highest confidence. Video results include timestamps.
- In the media grid, Shift+click selects a range across rows, Ctrl+click toggles individual files, and Ctrl+A selects all filtered results. Drag any selected thumbnail into an app that accepts file drops to send the original files in grid order. The originals stay in place.
- Right-click a selection and choose **Delete Files** to move it to the Recycle Bin after confirmation. Right-clicking an unselected file targets only that file.
- In **Casting**, click identities to include media featuring any of them. **Ctrl+click** identities to exclude every file containing them, even when an included person also appears. Exclusions appear in red. Repeat either gesture to undo it. **Invert filters** swaps only active includes and excludes. **Clear filters** clears Casting without changing Labels.
- **Include all identities** shows files with at least one detected face. **Exclude all identities** shows files without detected faces. Both apply to incoming scan results. **Invert filters** switches between them, and **Clear filters** shows both kinds of files. Click individual identities to customize the selection.
- Right-click a Casting thumbnail and choose **Isolate to Identity** to include that identity and exclude all others. A video is excluded if any sampled frame contains another detected identity. **Clear filters** exits isolation without changing Labels.
- Use **Add folder** for each source, then **Index folders**. The scan includes subfolders. Removing a source and indexing again changes the view and keeps previous analysis. Double-click a tile to open the original.
- After discovery, cached results appear first. Browse, search and filter while newly indexed files appear in batches. Casting refreshes as face groups are computed. **Stop scan** keeps completed files. **Restart scan** starts a new pass with the current folders and settings. The progress text counts updated and reused files.
- Set **Frames per video** under **Source folders**, then click **Index folders**. The default is 1. FootageFinder remembers the count for the next launch. Select a video to see its analyzed frame count and duration, then hover over the details to see the timestamps.
- Search across paths, names and object labels.
- **Orientation** filters images and videos by their indexed dimensions. Portrait means taller than wide. Landscape includes square files. All removes the orientation filter.
- **Invert filters** beside the media type swaps included and excluded identities, labels, colors and groups together. Neutral items, search text and the media type stay unchanged. A file with both an included and an excluded match can remain hidden in either direction.
- **Colors** lists each distinct color from the Preview Details palettes with a swatch, hex code and matching file count. Search by hex code or switch to **Selected media** or **Active filters**. Click to include files matching any selected color exactly. Ctrl+click excludes files containing that color, even if another color matches. The tab's **Invert filters** and **Clear filters** affect only colors.
- **Labels** lets you choose one detector at a time. The five sizes (n, s, m, l, x) are available for [YOLOv8 Open Images V7](https://docs.ultralytics.com/datasets/detect/open-images-v7/) and COCO [YOLOv8](https://docs.ultralytics.com/models/yolov8/), [YOLO11](https://docs.ultralytics.com/models/yolo11/) and [YOLO26](https://docs.ultralytics.com/models/yolo26/). The choice applies to **Label selected media** and the next scan, including a scan on reopening. Changing it leaves the current scan running with its original model.
- Choose **Label selected media** to analyze the selected image or its saved video samples. **Index folders** applies the chosen detector across the library. Each model processes each image or sampled timestamp once, including runs with no detections. Previous models' labels remain searchable. Preview Details lists the models used. Matching labels share one entry with the highest confidence and the largest detection count per frame across models, summed across frames.
- Click labels to include any match. Ctrl+click excludes files containing that label, even when another label matches. Repeat a gesture to undo it. **Invert filters** swaps active includes and excludes. **Clear filters** clears only Labels. Switch to **Selected media** for confidence scores or **Active filters** to review your choices.
- In **Casting**, move **Face distance** right to combine more faces or left to separate them. The default is 0.65. The slider cuts an average-linkage tree built from cosine distances between the current folders' cached ArcFace embeddings. The selected identity follows its reference face. The slider position persists across launches.
- Include a single identity to use **Name ID** or **Find similar faces**. Naming applies to every face in that group. Regrouping preserves names and shows them together when groups merge. **All faces** lists each detection. **Selected media** isolates the faces of the current tile. Increase minimum cosine to narrow similar-face searches.
- **Groups** lists visual clusters across all indexed files in the current folders. Click to include a group or Ctrl+click to exclude it. Other filters narrow the results without changing membership. **Cluster and sort** shows group names on grid tiles and puts **Ungrouped** last.
- **Radius** sets how different two files can be and still count as neighbors. **Min. neighbors** includes the file itself. DBSCAN builds groups around files with enough neighbors and includes nearby files. Everything else is **Ungrouped**. Increasing Radius or lowering Min. neighbors can reduce that count and may also merge groups. The six **Visual similarity** weights affect grouping and **Find similar to selected**. Leave at least one nonzero.
- Right-click a group and choose **Rename Group** to set a display name. Leave it blank to reset. Each name follows the member with the lowest catalog media ID at naming time. When groups split, the part containing that member keeps the name. Merged groups show their names together. A name stays saved while its member is absent or ungrouped. The **Ungrouped** category has its own display name. Renaming leaves files untouched.
- The color dropdown under the grid shows up to five dominant colors for the selected file. Hue uses the most frequent color. Brightness uses mean gray level.

## Local storage and matching

On normal close, FootageFinder saves the session in the user configuration file. Reopening the same folders restores the search, media type, Casting, Labels and Colors filters, similarity reference, selected file and scroll positions. Opening different folders from the command line starts a fresh search with your saved layout and preferences. Restore uses each selected face's database ID so changes to group numbering do not change the reference face.

The indexer owns the SQLite connection and commits each file independently. Search and face clustering run on separate worker threads. The SQLite WAL database `library.sqlite3` is in the platformdirs user data directory. QSettings stores folders, geometry, sorting, weights and thresholds in `settings.ini` in the user config directory. Both directories resolve to `%LOCALAPPDATA%\FootageFinder` on Windows. The database contains paths, thumbnails, saved video frames, aligned face crops and face embeddings in plain form. Removing a folder from the view retains those records.

An unchanged path, size and nanosecond modification time reuse the existing record when the requested frame count and model match. New or changed paths use SHA-256 to find identical bytes. A file changed in place with size and timestamp preserved will appear unchanged. Stop takes effect at a file or video frame boundary. An interrupted video is processed again on the next scan.

Each video is divided into equal time segments. FootageFinder takes the frame displayed at the center of each segment. One frame samples 50%, two sample 25% and 75%, and three sample 16.7%, 50% and 83.3%. The video stream must have a start time and duration. If multiple segments land on the same decoded frame, they share its analysis.

All samples belong to one video. Casting and Labels use detections from any active sample, with the highest confidence shown per label. Visual similarity averages the sample features. The thumbnail and palette use the middle sample, or the later of the two central samples for even counts. SQLite caches frames as JPEGs up to 960 pixels on the long edge. Changing the count reuses matching timestamps and keeps unused samples out of search results.

Object and face detections include timestamps, scores and boxes in source pixel coordinates (left, top, width, height). Group IDs use the lowest face ID in each current group. Review matches before naming a group. One person may have several IDs and different people can share one ID.

The SCRFD and ArcFace pipeline follows the [VisoMaster Fusion detector](https://github.com/VisoMasterFusion/VisoMaster-Fusion/blob/f2d6f5ebe190b631ee5c8972332083cf7f8a3e72/app/processors/face_detectors.py) and [112-pixel alignment template](https://github.com/VisoMasterFusion/VisoMaster-Fusion/blob/f2d6f5ebe190b631ee5c8972332083cf7f8a3e72/app/processors/utils/faceutil.py) using the buffalo_l weights. Visual features come from FileVoyager's Spectra-derived [extractors](src/footagefinder/features/) under their [MIT license](src/footagefinder/features/LICENSE).

## Test

Run `uv run python -m unittest discover -s tests -v` with the models installed. Tests cover sampling, indexing, reuse, filtering, preview details, clustering and SQLite integrity.
