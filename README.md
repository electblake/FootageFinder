<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/FootageFinder%20Green%20Film%20Chair%20Logo.png">
  <img src="assets/FootageFinder%20Green%20Chair%20Logo.png" alt="FootageFinder" width="480">
</picture>

# FootageFinder

Find photos and videos in your local library by face, label, segment, skin tone, censorship effect, audio, color, video quality or visual similarity.

[Download FootageFinder-Windows-x64-Setup-0.85.0.exe](https://github.com/electblake/FootageFinder/releases/download/v0.85.0/FootageFinder-Windows-x64-Setup-0.85.0.exe) (online installer). Select **Launch FootageFinder** on the last page to open the app when you finish Setup.

Open **Help → Check for updates…**. Starting with 0.34.0, the dialog checks GitHub automatically. Click **Check for new releases** to check again or start a check in versions 0.7.0 through 0.33.0. If a newer release is available, choose **Download update**. Once the installer’s SHA-256 matches GitHub’s release digest, choose **Quit and install**. FootageFinder saves your session and closes before Windows Setup opens.

<p align="center">
  <a href="assets/screenshots/main.png"><img src="assets/screenshots/main.png" alt="FootageFinder media library with a cat selected and preview details open" width="60%"></a>
  <a href="assets/screenshots/casting.png"><img src="assets/screenshots/casting.png" alt="Casting filters" width="12.6%"></a>
  <a href="assets/screenshots/labels.png"><img src="assets/screenshots/labels.png" alt="Labels filters" width="12.6%"></a>
  <a href="assets/screenshots/colors.png"><img src="assets/screenshots/colors.png" alt="Colors filters" width="12.6%"></a>
</p>

## Filter controls

Use **View → Filters** to hide or show any filter tab. Hidden filters still affect results. Drag tabs to reorder them. FootageFinder remembers the order and visibility.

- **Clear filters** on a tab clears its choices, including entries hidden by a list search. Other tabs keep their filters.
- **Clear All Filters** clears the grid search, media type, orientation, subdirectories, inversion and active filters across all tabs. It keeps sorting, sensitivity and selected files.
- **Reset** also returns to Default order and restores filter thresholds and grouping defaults. Sources, analyses, models and layout stay in place. Default displays items in catalog order and appends newly scanned files.

## Minimize to the system tray

FootageFinder runs one instance per user. Launching it again restores the existing window, including when it’s in the tray. Folders opened from File Explorer or the command line are added to the current sources.

To use normal window minimization, uncheck **View → Minimize to Tray**. FootageFinder remembers your choice between sessions.

On desktops with a system tray, minimizing FootageFinder moves it to the tray by default. Scans keep running. Click the tray icon or choose **Show FootageFinder** from its menu to restore the window. To exit, choose **Quit** from the tray menu or close the main window.

## Open folders from File Explorer

Select **Install in File Explorer** during Windows setup or choose **Help → Install in File Explorer** later. Right-click a folder, a drive or the background of an open folder and choose **Open in FootageFinder** to load media from that location. On Windows 11, look under **Show more options**. The option is off by default, stays enabled across upgrades and is removed on uninstall.

## Monitor memory

The chart above the filter tabs refreshes once a second while visible. **RAM** shows physical memory in use across Windows. **VRAM** shows dedicated memory in use on the GPU Windows prefers for high performance. Hover over VRAM for the adapter name. Each percentage uses that resource’s own capacity.

- **Clear RAM** releases cached thumbnails, decoded frames and unused catalog pages in memory.
- **Clear VRAM** unloads idle CUDA detectors. A model in use stays loaded. If a later batch needs an unloaded model, it loads again.

Both buttons act only on FootageFinder. Active jobs, grid results and on-disk caches stay intact. The readings include other applications, so they may change little after clearing. The chart uses Windows DXGI and GPU Adapter Memory performance counters.

## Manage database and caches

Open **Help → Manage Database…** when scanning and packing are idle. It shows the active catalog path, database file size, write-ahead log size, and space available for reuse inside the database. **Refresh** measures them again.

Each row shows the current disk usage. Hover over a size for the exact byte count. Catalog sizes include the pages and indexes used by populated tables. They exclude shared database overhead. **Update downloads** counts FootageFinder installers and partial downloads in the application cache.

Choose **Clear** beside a cache and confirm to remove that data across all folders, including disabled folders. The measurements refresh after each operation. **Check Integrity** displays SQLite’s findings. **Optimize** updates query planner statistics as needed. **Compact** reclaims reusable space on disk and requires temporary free disk space.

**File → Application Settings…** retains **Frames per video** and **Saved analysis frame quality**. Save applies the preferences to the **Frame Analysis** dock. Cancel discards edits.

- **Video analysis frames** removes saved samples. Choose **Refresh Media** to rebuild them and display retained video detections again.
- **Video keyframe positions** and **Video quality measurements** can be cleared separately. Scans rebuild these when needed.
- **Face detections** keeps the entire detection run for each frame containing a named face. Its size can remain above zero. The button is disabled when only protected runs remain.
- **Label and segment detections** clears both types together. **Skin tone samples**, **Pose**, **Audio** and **Overlay** detections each have their own cache. Run the corresponding detector to regenerate results.
- Clearing leaves source files, catalog previews, named identities, installed models and preferences intact.

## Process source folders

Open **View > Source folders** to show the dock. Drag one or more folders from File Explorer or another app onto the list. Right-click a folder to reveal it in File Explorer or copy its full path. Select one or more folders and choose **Remove** to take them out of the source list.

New folders start enabled. Uncheck **Use** to hide a source from the grid and skip it during scans. Check it again to bring it back. Right-click anywhere in the list and choose **Enable All** or **Disable All** to change every source at once. FootageFinder remembers your choices between sessions.

**File > Add folder** adds a source. By default, a manual refresh scans only files directly in that folder. Check **Recursive** to include all its subfolders. To include just a few subfolders, leave **Recursive** unchecked on the parent and add those subfolders as separate rows. A disabled subfolder still appears if an enabled parent includes it recursively.

**Display** counts the current grid results for each folder. **Scan** counts files indexed in the catalog, and **Disk** shows media files found during discovery. Each video counts once, regardless of how many frames you sample. A file in overlapping sources counts once in each matching row and appears once in the grid.

Click a column heading to sort, drag its edge to resize it, or drag the heading to move the column. FootageFinder saves the layout.

Check **Subdirs** on an enabled source to show its immediate subfolder names below the search box. Matching names across participating sources share one filter. Hover over a name to see its paths. **Subdirs** leaves scanning unchanged, so check **Recursive** to load media inside those folders.

The **Subdirs** grid wraps to three rows, then scrolls vertically. Click a folder to include it or Ctrl+click to exclude it. The background color shows the filter state. Repeat the same action to turn it off, or use **Clear** to reset the grid. Files can match any included folder or its descendants. Exclusions take priority. **Invert filters** swaps included and excluded folders along with the other filters.

Drag selected media onto a folder to open **Pack to Folder** with its name filled in. Review the preview before confirming. The destination setting still determines where each folder goes. Turn off **Select** first if dragging is set to select files.

Opening FootageFinder, adding folders and changing source settings show media already in the catalog. Click **Refresh Media** to discover changes in enabled folders, or right-click selected sources and choose **Rescan** to refresh those folders. Explicit Detect commands process cataloged media. Auto Detect preferences apply during a manual refresh.

Choose **Grid** for uniform tiles or **Masonry** for tiles that follow each image’s proportions. FootageFinder remembers the layout between sessions. Set **Grid limit** below the grid to choose a page size from 64 to 8,192 cards (default 384). Use **Previous**, **Page** and **Next** to move through results. Search and sorting cover all matches. **Select page** selects the visible page and **Select all matches** includes every page. Hover over a thumbnail to see its file path. For Boolean queries, quoted phrases and substring examples, see [Search syntax](docs/search.md) or open **Help → Search Syntax…**.

Use **Stop** in **Source folders** or the main **Stop** button in **Activity** to terminate the scan, including active video decoding and CPU or GPU detection. Completed results stay in the catalog. Use **Refresh Media** to resume. FootageFinder keeps completed directory listings and checks their files for changes. Indexing can start while discovery continues in other sources.

**Activity** gives catalog restore, face grouping, face distance changes and sorting their own progress rows. Update checks, release downloads and GPU setup also appear here while their dialogs are open. The progress bar shows activity until a total is available. Only queues that support pausing or cancellation show controls. Recycle Bin results appear in the log.

During a refresh, **Activity** shows file progress first, followed by a row for each enabled detector. Queue totals grow as indexing finds missing work. Faces, labels and poses can run at the same time. Each row counts completed samples, or clips for audio.

- **Pause** holds waiting items. **Resume** starts dispatching them again.
- **Clear** drops waiting work and lets the active batch finish.
- **Stop** on a detector row requests cancellation and discards its unfinished results. Other queues keep running. A native inference call already in progress can finish before it releases resources.
- **Clear logs** leaves all jobs running.

You can request another detector while a run is active. Manual requests wait for the catalog worker and keep the settings you chose when you queued them. Right-click selected files in the grid and choose **Detect Labels** or **Detect Poses** to process just those files. Requests for the same detector share a progress bar. A folder request counts as one unit and a selection counts each file. The step bar shows progress within the current request.

Changing the enabled sources replaces the current scan and drops requests for the old source folders. Pausing a manual detector lets its active work finish before another detector starts. Resuming checks the catalog for remaining work.

Look for `stages` in the Activity log for cumulative milliseconds and call counts, updated during scanning and at completion. `demux` includes packet reads, `hash` measures SHA-256 work and remaining reads, and `next_samples` measures video seeking, decoding and JPEG preparation. Detector totals include model startup. Multiple stages and face workers overlap, so their times can add up to more than the elapsed time. Use **Copy output** to compare runs.

FootageFinder loads models as needed in a separate process for each run. When the run finishes, fails, or stops, the process exits and releases its GPU memory. Closing the app also ends active scan processes. Each new run includes model startup time.

**Saved analysis frame quality** in **Frame Analysis** applies to newly saved video frames. Scans reuse existing frames at their original quality. Smaller presets save space but can make small faces and overlays harder to detect.

| Preset | Maximum long edge | JPEG quality |
| --- | ---: | ---: |
| Best | 960 px | 92 |
| High (default) | 960 px | 85 |
| Medium | 800 px | 80 |
| Low | 640 px | 75 |
| Fastest | 480 px | 70 |

**Scan threads** sets how many files can be hashed, sampled or prepared for previews in parallel. Video scans collect keyframe positions while measuring bitrate and reuse them when the sample count changes. It defaults to one and takes effect on the next scan. Higher values can increase memory and disk usage.

Launching FootageFinder without a folder opens the saved catalog without scanning. Click **Refresh Media** to pick up changes or continue an interrupted scan.

Opening folders or clicking **Refresh Media** loads photos, video samples, previews, colors and visual similarity data. Saved faces, labels, segments, poses and audio results appear automatically. In **Source folders**, enable any combination of **Auto Detect Faces**, **Auto Detect Labels** and **Auto Detect Poses**. All three start off and are saved between sessions. Each detector skips photos and sampled frames it has already processed, even when it found nothing. To try a lower face confidence or a different label or pose model on previously processed media, use the corresponding tab.

- **Detect Faces** uses the confidence set in **Casting**.
- **Detect Labels** uses the model selected in **Labels**.
- **Detect Censorships** checks images and sampled video frames for existing censorship effects. Right-click selected files to scan just those files.
- **Detect Segments** uses the model selected in **Segments**. To process only selected files, right-click them and choose **Detect Segments**.
- **Detect Poses** uses the model selected in **Poses**.
- **Detect Audio** in **Audio** classifies the first audio track of videos in enabled folders. It skips images and videos without audio.

In **Audio → Manage Audio Model**, add or delete rows and double-click a label or prompt to edit it. The defaults are Talking, Music, Laughter and Applause. Use a short description like “people cheering”. CLAP compares all prompts with environmental sounds and silence in 10-second windows and saves each prompt’s highest score. After changing the prompt set, run **Detect Audio** again. Renaming labels or changing **Minimum score** (default 0.50) reuses saved scores. Click a label to include matches or Ctrl-click to exclude them.

Audio detection uses the same Xenova CLAP HTSAT unfused FP16 model as FastVideoAssembly’s CPU mode. Windows Setup downloads and verifies the CLAP model and tokenizer (about 314 MB total). Audio detection runs offline. Audio stays on your computer.

The detection buttons include new files in enabled source folders and reuse completed work.

## Manage YOLO models

**Device** and **CPU threads** are shared by **Labels**, **Segments**, **Poses** and **Depth**. Changes apply to the next run, including automatic label, pose and depth detection. **Auto** selects CUDA on a compatible NVIDIA GPU with the Windows CUDA 13.0 runtime installed, and CPU otherwise. Choose **CPU** to force CPU inference. The CUDA 11.8 and 12.x setup options accelerate model export only.

If you installed the Windows CPU build, finish any active scan and open **Help → Install GPU support…**. Choose **CUDA 13.0 (export and inference)** for Labels, Segments, Poses and Depth, click **Install**, then restart FootageFinder when installation finishes. CUDA requires a compatible NVIDIA driver and several GB of disk space.

CUDA can process up to four images together for dynamic-batch YOLO detection and pose models. Existing fixed-size models keep their original input shape. **CPU threads** controls parallel work inside each YOLO inference. It starts at four. Set it to **Auto** to let ONNX Runtime choose. Scan and face detection threads are independent.

Open **Manage YOLO** from **Labels**, **Segments** or **Poses**, check the models you want and click **Save**. The **Task** column identifies the model type. Detection and classification models appear in **Labels**. Segmentation models appear in **Segments**. Pose models appear in **Poses**. The built-in list includes YOLOv8, YOLO11 and YOLO26 models in sizes n, s, m, l and x. Weights download only when you click the download icon or first run a model.

You can manage models while scanning, detecting labels or faces, or packing files. A running detection keeps its original model. Downloads continue when you close the manager. Reopen it to check progress or enable the installed model.

In **Filters → Censorships**, click **Detect Censorships** to run [Kitsumed YOLO11m Censorship Detection](https://huggingface.co/kitsumed/yolov11m_seg-2d-censorship-detection). Click **Censor Bar** or **Pixelation** to include matching files, or Ctrl-click to exclude them. Each matching video counts once, even when several frames match. Effects between sampled frames can be missed.

Choose [Lada Mosaic Detection v4 Fast or Accurate](https://huggingface.co/ladaapp/lada) for `mosaic_nsfw` and `mosaic_sfw_head`. Use **Manage YOLO** in this tab to import compatible detection or segmentation models. **Blur** appears only if the model detects that class. Models download on first use and inference runs locally. Censorships has its own queue, device and CPU thread settings. Each model keeps its own results and filter choices.

In **Filters → Segments**, select an enabled segmentation model and click **Detect Segments**. Search the results and click a segment such as **Hair** to include matching footage, or Ctrl-click to exclude it. Counts show how many files match the selected model. **Invert filters** swaps included and excluded segments. **Clear filters** resets the current model’s choices.

**Ignore background and empty segments** starts checked. Uncheck it to see blank entries and classes named Background or Empty. Checking it again removes those filters immediately without another scan. Class 0 stays visible when it has a name such as Hair.

### Hair Color

Install **YOLO Human Parsing** in **Manage YOLO** and select **Detect Hair Colors** for enabled folders or selected files. **Auto Detect Hair Color** in Sources processes new images and sampled video frames on refresh. Show or hide the tab under **View → Filters → Hair Color**.

Each card shows an observed hair crop, its measured color, and the nearest eligible [Neal & Wolf chart shade](assets/charts/Neal-Wolf-Hair-Shades.html). Click to include that shade or Ctrl-click to exclude it. A file can match several shades across people or frames. In Preview, **Inspect hair samples** shows the outline and pixels used for the median RGB. Lighting and highlights affect these measurements.

### Skin Tones

Download **YOLO Human Parsing** in **Manage YOLO**. Use **Detect Skin Tones** on the tab for enabled folders or from the grid context menu for selected files. Detection clears previous samples for those files before scanning. The filter uses saved samples immediately.

When a detected face has too few usable pixels at full-frame scale, the sampler measures a closer crop of that face. Each file contributes at most one tone.

In the filter, choose any Category, Skin tone or Undertone. Choices within a section combine with OR, and choices across sections must match the same tone. Each section’s Clear button removes only its selections. **Clear filters** resets all three. Active choices stay visible at a count of zero.

FootageFinder samples the forehead and cheeks inside each face segment and uses the closest chart color for the highest-confidence usable face. Selecting a Casting identity restricts samples to that person.

**Minimum confidence** filters the stored face detections immediately. The percentage measures face detection confidence. Open **Inspect face samples** to check the measured pixels. Right-click **Skin tone** in Preview Details to include, exclude or isolate its chart tone group.

Lighting, makeup, occlusion and camera processing affect the measured color. See the [24-portrait check](SKIN_TONES.md) for measured differences and remaining mismatches.

Each label model remembers its included and excluded labels across scans, source changes and restarts. Switching models applies that model’s filters to all saved detections. Selected labels with no matches stay visible with a count of zero. **Clear filters** clears the current model’s choices.

You can queue more downloads and local imports while a model is being prepared. **Manage YOLO** and **Activity** share the model count, current step and queue controls. **Pause** waits for the current model to finish. **Clear** removes waiting models and keeps the active installation running. **Stop** also requests cancellation of the current installation. An export already in progress must return before cancellation takes effect.

Click a download icon to install a model. Once installed, **Download** shows the ONNX file size and **Labels** shows the number of trained classes. You can also enter an Ultralytics name such as `yolo11n.pt`, paste a public Hugging Face file URL or `owner/repo/path/model.pt`, or browse for a local file.

Use trusted Ultralytics checkpoints (`.pt`) or ONNX exports with embedded task and class names. Detection, segmentation and pose models use raw 640 × 640 predictions. Segment filters use detected class labels. **YOLO Human Parsing** also uses the masks to sample skin tones. FootageFinder exports checkpoints to ONNX and keeps the files in its user data folder. **Cancel** discards checkbox changes and keeps downloaded or imported files.

## Classify images and video frames

In **Labels**, select a classification model such as **YOLO11n (ImageNet)**. Use **Detect Labels** for all enabled sources. The classifier scores a center crop of each photo or sampled frame. The highest-scoring class becomes a searchable label. A video can have several labels from different frames. Classification applies to the image as a whole and does not locate individual objects.

## Filter from the preview

Right-click an identity, label, pose, overlay or color in the preview to isolate, include or exclude it. Highlighted rows show active filters.

## Find overlays

In **Overlays**, choose **Import packs…**, check the packs you want and select **Download**. The list shows each download size. Choose **Import local ZIPs…** to use your own packs. Imported packs work offline. Search by sticker name or filename. Different drawings of the same emoji share one result.

Choose **Remove pack…** to remove one imported pack, or **Clear packs** to remove all imported packs. The original ZIPs remain available for import.

Click a sticker to include it or Ctrl+click to exclude it. Choose **Detect Overlays** to scan enabled sources for the selected stickers. Each additional drawing takes more time. Previously scanned photos and frames reuse their scores. Increase **Sensitivity** to include weaker matches or decrease it to reduce false positives. The preview shows the best match score and, for videos, its sample time.

Detection compares upright artwork at several sizes in images up to 960 pixels on the longest side. Small, rotated or translucent stickers may be missed. Increase **Frames per video** and run detection again to look for short appearances.

## Filter by pose

In **Poses**, choose a COCO model with 17 human joints. Use **Detect Poses** for all enabled sources. Each group shows a representative skeleton and the number of matching files. Multiple people or sampled frames in the same group count once per file. One file can appear in several groups.

Drag **Pose distance** left to split groups or right to merge them. The slider cuts a cached hierarchy without running detection again. FootageFinder compares the directions of 12 arm, leg and torso segments, so moving or resizing the person in the image preserves the pose. It keeps left and right distinct. A segment needs both joints at 50% confidence or higher. Poses with fewer than three usable segments remain in preview details only.

Click a group to include its files or Ctrl+click to exclude them. Files can match any included group. Exclusion wins when groups overlap. Selections follow their original representative as groups merge and split. **Clear filters** removes the pose selections.

## Detect more or fewer faces

In **Casting**, turn on **Enable face detection**, adjust **Face confidence** and click **Detect Faces**. Face detection starts off. Switching it off cancels queued face work and keeps saved identities available for browsing. **Auto Detect Faces** also requires this switch. Start at **0.55**. Lower values can pick up missed faces and more false positives. Higher values hide weaker detections. FootageFinder remembers the setting and only runs face detection again on frames that need a lower cutoff.

Use **Regroup faces** in Casting to build a hierarchy from saved face detections. Changing face distance reuses that hierarchy. New faces remain individually available until you regroup.

Casting’s **Device** applies to face detection and recognition on the next manual or automatic scan. **Auto** uses CUDA when supported and CPU otherwise. Choose **GPU (CUDA)** or **CPU** to select a provider explicitly.

**Face detection threads** sets how many images or sampled video frames can run at once. It defaults to **1** and takes effect on the next detection run. Each ONNX session also uses four internal CPU threads. Higher worker counts use more memory.

**Face distance** controls which faces form an identity. **Min. cosine** controls how closely results must match a selected face.

## Visual clusters

Visual cluster results are cached separately for the full library and the filtered display. Choose a visual sort to build clusters for a changed scope.

In the **Clusters** tab, turn on **Enable clusters** and choose **Sort by cluster** to group visually similar media. Adjust **Radius** to regroup them. Turning clustering off suspends its filters, borders and sort. **Default** uses catalog order and can filter by an existing cluster without computing neighbors. **Thumbnail Size** and **Sort** change the cluster cards. **Sort by cluster** changes the media grid order.

## Group similar colors

Use **Color distance** in the Colors tab to merge nearby shades. Start at **12**, increase it for fewer swatches, or set it to **0** for exact colors. FootageFinder remembers the setting. Each swatch represents a common shade and counts each matching file once. Hex search finds any shade in the group.

The distance is measured in CIELAB from the displayed shade. Include and exclude filters apply to the whole group. Changing the distance follows the displayed shade into its new group. If included and excluded shades merge, exclusion wins.

## Filter video quality

In **Quality**, click a row to include it or Ctrl+click to exclude it. A clip can match any included row within a section and must match every active section. For example, include **1080p** and both **Low** and **Very Low** to review heavily compressed HD clips. Use **Video** in the media selector to hide photos when using exclusions alone.

- **Quality Presets** estimate compression from video bits per pixel per frame. The thresholds for Low, Standard and High are 0.01, 0.04 and 0.12. Lower values are Very Low. The estimate multiplies the rate by 1.5 for HEVC and VP9 or 1.8 for AV1. Static scenes can look good at low rates, and high rates cannot reveal blur or upscaling.
- **Resolution** groups landscape and portrait clips together. It uses the shorter side and also recognizes wide crops with at least 75% of the usual height.
- **Video Bitrate** measures the average video payload without audio. Bands start at 2, 8, 20 and 50 Mbps. Custom minimum and maximum values are inclusive. Set either to zero for **Any**.

The first scan reads the video packets once per unique clip, including previously indexed clips. Later scans reuse the saved measurements.

## Pack to Folder

Use **Open selected in new tab** beside **Invert selection** to keep a set of files while you change library filters. Double-click a tab title to rename it. Open tabs and their files are remembered between sessions.

Select files in the grid and press **Ctrl+C** to copy them into File Explorer. The grid context menu also provides **Copy file paths**. Dragging files into a folder prompts before moving originals.

After loading media, select files in the library and choose **Pack to Folder…** from the toolbar, File menu or right-click menu. Enter one name and review the destination paths and file counts. Choose **Copy mode** to keep the originals.

While a transfer runs, select more files and use the toolbar or right-click menu to queue another batch. Each batch keeps its destination and copy or move choice. Files reserved for a move cannot be queued twice. **Activity** shows the current transfer and counts files across batches.

**Pause** takes effect between files. **Resume** continues in order. **Clear** drops waiting files and **Stop** ends the queue at the next safe file boundary. A copy already in progress finishes before either action takes effect. Completed changes remain in the catalog and appear in the grid when the batch finishes or pauses.

| Destination | Where the named folder is created |
| --- | --- |
| Deepest common parent per source (default) | In the closest folder shared by the selected files within each source |
| Each file’s parent folder | In every folder containing selected files |
| Source media folder root | Directly inside each selected file’s source folder |

For overlapping sources, the most specific root wins. FootageFinder remembers the last confirmed destination option and recent folder names. Use **File → Pack to Folder Settings…** to adjust suggestions. Existing folders prompt for a merge, and matching filenames prompt for Replace, Skip or Cancel. Cancel stops the remaining transfers and leaves completed transfers in place.
