# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.94.0] - 2027-01-02

### Changed

- Media refresh shows which item is being indexed, the current operation, and measured bytes or frames when available. Completed-file counts advance within each batch. If progress stalls, Activity shows how long it has been waiting and clears the ETA.
- Media refresh uses run-local item numbers in Activity and copied diagnostics. Slow items, skips and failures can be traced without exposing media filenames or source folders.

## [0.93.0] - 2027-01-02

### Added

- Added **Copy search** to the Search Syntax dialog and its row menu. Copy an example query with its original quotes and operators while keeping your active search and results in place.

## [0.92.0] - 2027-01-02

### Added

- Added recent-search suggestions to Media Library. Restore a saved query by mouse or keyboard, set the history limit, or clear recent searches in Application Settings.
- Added **Follow** beside **Clear logs** in Activity. Scroll back to read earlier entries while new logs arrive, then enable Follow to catch up.

## [0.91.0] - 2027-01-02

### Added

- Added **Manage Source Folders** above **Remove Nested Sources**. Search and sort configured, historical, and indexed folders, inspect their Display, Scan, and Disk counts, and run bulk actions without loading those folders into the media grid.

### Changed

- Updated **Show all sources** to retain existing folder rows and their selections when counts refresh.

## [0.90.1] - 2027-01-02

### Fixed

- Fixed Casting showing individual face detections as separate identities when saved groups were missing or incomplete. Face distance now updates the groups and active Isolate results using stored detections.

## [0.90.0] - 2027-01-02

### Added

- Added independently clearable minimum and maximum video duration filters in Media Library. Both bounds include the time entered and use saved catalog durations.

### Changed

- Moved the result range and selected filename above pagination in Media Library and selection tabs. Long filenames keep the navigation controls in place.

## [0.89.0] - 2027-01-01

### Changed

- Enabled Pack to Folder during media refresh and detection. Transfers run on a separate worker while browsing and scanning continue.
- Added Pause, Stop and Clear to automatic sorts, including while waiting for the catalog. Running sorts can pause between processing steps.

## [0.88.0] - 2027-01-01

### Added

- Added Tiny (40%) and XL (200%) thumbnail sizes to filter tabs, Media Library and selection tabs. Medium remains the default.

## [0.87.0] - 2027-01-01

### Added

- Copy selected media into an existing selection tab or move it between selection tabs from the grid context menu. Each tab keeps one entry per file.
- Jump to the first or last page in Media Library and selection tabs.

### Changed

- View > Filters lists filters alphabetically while preserving tab order and visibility.

### Fixed

- Selection grids keep visible tiles in place when a page limit change adds or removes trailing items. Scrollbar width stays stable between pages.

## [0.86.0] - 2027-01-01

### Added

- Added Small, Medium and Large thumbnail sizes beside the Grid/Masonry selector. Resizing keeps the current page, selection and scroll position. Medium retains the original tile size.

## [0.85.0] - 2027-01-01

### Added

- Media search supports AND, OR, binary NOT, groups and quoted phrases across filenames, paths, people and saved labels. Open Help → Search Syntax… for examples.

### Changed

- Large catalogs use an incremental trigram index for substring searches of three or more characters. The first such search builds the index from saved catalog data. Shorter searches still work. On the 10-million-file benchmark the initial build took about 5½ minutes and increased database size by about 845 MiB.
- Source folders show Scan and Display as percentages of Disk by default. Select Counts in Application Settings for raw totals. Percentages are blank when Disk is unknown or zero.

### Removed

- Removed the unused dominant-color dropdown below the grid.

## [0.84.0] - 2027-01-01

### Added

- Drag selected media onto a selection tab to add it, or onto **+ New selection** to create a tab. **Remove from this tab** removes the selected references while keeping the files and their other tab memberships.
- Application Settings now lets you opt FootageFinder out of Windows execution-speed throttling. This defaults to enabled. Activity records the effective process policy at startup.

### Changed

- Application Settings stays accessible during media refresh and detection. Grid limit and page controls now sit below the media grid, including in selection tabs.

## [0.83.0] - 2027-01-01

### Changed

- Large saved catalogs now load one page of media cards at a time. Result counts and filter summaries cover the full selection while the grid stays responsive. Saved selection tabs and bulk detection, packing, and recycling use bounded batches.
- Default order uses the catalog path index. Sorting keeps equal values in a stable order across page boundaries.

## [0.82.0] - 2027-01-01

### Added

- Added page navigation and minimum folder depth above the media grid. Grid limit sets the number of cards per page for Grid, Masonry and saved selections. Select the current page or all matches.
- Catalog restore shows which saved detections are loading, records read and throughput. Activity logs each read and its elapsed time.

## [0.81.0] - 2027-01-01

### Changed

- Saved face hierarchies across restarts. Casting reuses existing assignments and distance changes use the saved hierarchy. Use **Regroup faces** to group new or changed detections.
- Cached visual cluster results separately for full-library and display sorts. Browsing can reuse valid assignments and adding media can reuse active neighbor data.

## [0.80.0] - 2027-01-01

### Added

- Added a remembered **Enable face detection** switch at the top of Casting, off by default. It controls manual and automatic face detection, including detection on selected files. Switching it off cancels pending face work and keeps other detectors running and saved identities available.

## [0.79.0] - 2027-01-01

### Added

- Added a remembered Enable clusters switch, off by default. Turning it off stops visual clustering and suspends cluster filters, borders and sorting while retaining their settings.

### Fixed

- Kept Default in catalog order when browsing the Clusters tab or using existing cluster membership. Switching to Default cancels superseded sorts and preserves the grid position and selection.

## [0.78.0] - 2027-01-01

### Added

- Open selected files in a separate tab beside Media Library. Tabs keep the selected files in grid order as library filters change. Rename tabs by double-clicking their titles, or close them individually. Open tabs return when you restart FootageFinder.

## [0.77.0] - 2027-01-01

### Changed

- Renamed visual Groups to Clusters and added a Reset name action. Saved names, filters and tab preferences carry over.
- Replaced the cluster radius spinbox with a four-decimal slider that updates the grid as you adjust it.
- Reorganized Clusters around thumbnail cards with independent, remembered size and sort settings.

## [0.76.0] - 2027-01-01

### Added

- Added an optional Cluster borders checkbox for both visual cluster sort modes. Its setting is remembered across restarts.
- Added a Cluster submenu to outlined grid items. Select, add, remove, include, exclude, copy or pack members of the clicked cluster within the filtered results.

## [0.75.0] - 2027-01-01

### Changed

- Moved Frames per video and Saved analysis frame quality to the Frame Analysis dock below Source folders. Existing frame preferences carry over.
- Placed the grid, search and selection controls in a permanent Media Library tab.

## [0.74.0] - 2027-01-01

### Added

- Added Detect (missing) below Detect (display) on detection tabs to retry displayed media without a match, including previously cached misses.

## [0.73.0] - 2026-12-31

### Added

- Select none shows the live count of selected grid items, including selections outside the visible area.

### Changed

- Confirming a Recycle Bin batch immediately hides its files from the grid and moves the preview to a remaining item. Stopping or clearing the queue, or a failed recycle operation, restores unrecycled files that match the current filters.

## [0.72.1] - 2026-12-31

### Fixed

- Media refresh reports videos with unavailable decoders by filename and continues indexing later files when an orientation filter is active.
- Activity shows the final file count when directory discovery finishes after the last indexing batch.

## [0.72.0] - 2026-12-31

### Changed

- Refresh Media indexes files while other folders are still being discovered. After an interruption, the next manual refresh reuses completed directory listings, checks file changes and gives unfinished batches priority.
- Activity shows source progress, folders visited, media found and reused directories during discovery. Overlapping recursive sources share one directory walk.

## [0.71.0] - 2026-12-31

### Changed

- Media refresh shows discovery, cache checks, dimension reads and indexing in Activity. Progress bars show throughput and time remaining, and detector rows show when they are waiting for work.
- Activity now shows phase changes, file failures and outcomes. Right-click Copy output and choose Copy diagnostics for detailed scan and queue logs.

## [0.70.1] - 2026-12-31

### Fixed

- Detect Hair Colors now honors changes to Frames per video for enabled folders, filtered results and selected clips. Repeating detection reuses completed timestamps.

## [0.70.0] - 2026-12-31

### Added

- Grid display limit in Settings controls how many thumbnail tiles the grid keeps ready while browsing.

### Changed

- Grid and masonry views load nearby thumbnails as you scroll and release off-screen tiles. Search, sorting and bulk actions still use the full result set.
- Large masonry views calculate positions in pages, reducing the time and memory needed to jump through a catalog.

## [0.69.2] - 2026-12-31

### Fixed

- Hair Color detection now skips completed image and video samples, including samples with no detected hair. The Samples total shows the remaining work.
- Catalog restore now reports loaded media, throughput and time remaining. Activity removes stopped jobs with zero completed work and preserves concurrent jobs.

## [0.69.1] - 2026-12-31

### Changed

- Renamed the source folder counts to Display and Scan. Narrow columns now show Rec, Sub, Img, Dsp, Scn or Dsk and restore their full names when widened.

## [0.69.0] - 2026-12-31

### Changed

- Made media discovery manual. Opening the app, changing source folders and running detectors now use the saved catalog. Refresh Media discovers changes across enabled sources, and Rescan checks selected folders.

## [0.68.0] - 2026-12-31

### Added

- Added Pause, Stop and Clear to the Samples row so each sampling queue can be controlled independently.

### Changed

- Replaced the progress bar for a single queued item with an inline count. Sample and sort phase progress remain visible.

## [0.67.1] - 2026-12-31

### Fixed

- Preserved selected files, the current file and the Shift-selection anchor when grid results are refreshed, reordered or filtered.

## [0.67.0] - 2026-12-31

### Added

- Added a display-scoped Detect button to all ten detector tabs. Each button queues eligible files from the filtered grid as it appeared when clicked, including off-screen results.

## [0.66.0] - 2026-12-31

### Added

- Added processing speed and estimated time remaining to the Hair Color Samples progress bar and removed its duplicate status message.

## [0.65.1] - 2026-12-31

### Fixed

- Kept **Update display** available on launch, after catalog restore and after each manual grid update. Clicking it displays available results without starting a scan.

## [0.65.0] - 2026-12-31

### Added

- Added Max depth beside grid search to filter by folder levels below any enabled source. Zero shows files directly in a source folder. The default of -1 shows all depths.

## [0.64.1] - 2026-12-31

### Changed

- Added the installed version to the main window title.

### Fixed

- Preserved the visible grid position when applying and clearing filters, including after a filter returns no results.
- Updated Clear logs to clear the Activity status and idle progress while keeping active jobs and their controls available.

## [0.64.0] - 2026-12-31

### Added

- Added Include and Exclude to the media grid’s right-click menu. Apply all detected values for one field across the selection, or pick an individual value. Hair and skin selections use the groups shown in their filter tabs.

### Changed

- Moved the six grid detection commands into a single Detect… submenu.

### Fixed

- Fixed a shutdown race that could close the catalog view while a grid update was still queued.

## [0.63.0] - 2026-12-31

### Added

- Added independent color distance controls to Hair Color and Skin Tones. Increase the distance to filter nearby shades together, or set it to zero to show individual shades. Group counts show distinct files and use saved detections.

## [0.62.0] - 2026-12-30

### Changed

- Replaced Auto-Update beside sorting with an Update display button. It becomes available when changes are pending and lets you refresh the grid during or after a scan.

## [0.61.1] - 2026-12-30

### Fixed

- Kept dimension reads moving across batches when a file was slow. Activity now reports files per second and estimated time remaining for this phase.

## [0.61.0] - 2026-12-30

### Added

- Added Visual cluster (display) sorting to cluster the media matching the current filters.

### Changed

- Updated Skin Tones to reuse saved frames and process samples in parallel with the configured thread count. Paused scans retain completed frames when resumed.
- Moved Manage Database to the bottom of the Help menu.

### Fixed

- Manual detection now respects the selected media type and orientation. Skin Tone rescans preserve detections outside that scope.

## [0.60.0] - 2026-12-30

### Added

- Added database file, write-ahead log, and reusable space measurements to Help → Manage Database.
- Added Check Integrity, Optimize, and Compact actions for the active catalog.

### Changed

- Moved cache usage and individual Clear buttons from Application Settings to Manage Database. Clearing a cache now leaves freed pages available for reuse until compaction.

## [0.59.3] - 2026-12-30

### Changed

- Hair Color can run inference on two samples at once when multiple threads are selected.

### Fixed

- Casting, Labels, Skin Tones, and Hair Color each remember their thumbnail size and sort order after restart.
- Hair Color sample progress keeps its own Activity row while Visual clusters sorting starts and finishes.

## [0.59.2] - 2026-12-30

### Changed

- Activity logs now show filenames and available catalog media IDs for scan, pack, and Recycle Bin operations. Folder messages use the folder name.

### Fixed

- Media refresh can now sample BT.2020 constant-luminance video without stopping the scan during RGB conversion.

## [0.59.1] - 2026-12-30

### Changed

- Visual clusters reuses cached neighbor comparisons and ordering within unchanged groups when a rescan adds files. The cache lasts for the current app session.
- Media refresh progress now counts files that need work in the current run. Cached and skipped files stay out of the progress bar and time estimate.

## [0.59.0] - 2026-12-30

### Added

- Added Auto-Update beside Invert filters. Turn it off to defer grid updates and sorting during scans and detection. Results catch up when processing ends or Auto-Update is turned back on. The app remembers the setting.

## [0.58.0] - 2026-12-30

### Added

- Added Default grid sorting. New profiles and Reset use catalog order, and newly scanned files append to the grid. Existing profiles retain their saved sort.
- Media refresh Activity logs now include file size in bytes, extension, and dimensions when available from the scan.

### Changed

- Grid and Masonry paint only visible tiles and decode their thumbnails on dedicated workers. Large scan batches preserve selection while updating the grid.

### Fixed

- Detect Hair Colors now processes cataloged media with the Hair Color thread setting and uses saved video frames. Activity reports completed samples, slower samples leave other workers free, and Resume continues with the remaining samples.

## [0.57.1] - 2026-12-30

### Fixed

- Visual clusters refresh when rescanning changes a file’s visual features or thumbnail at the same sample times.
- Media type, orientation, folder and quality filters now skip excluded files before preparing detection details for the grid.
- Recycling files during a refresh removes each path directly from scan tracking and preserves the order of the remaining files.

## [0.57.0] - 2026-12-30

### Added

- Activity shows the current sort phase, item counts, and a phase time estimate for long sorts.
- The Recycle Bin queue tracks files across multiple selections in Activity, with Pause, Resume, Stop, and Clear controls.

### Fixed

- Discovery, indexing, and detection finish independently of grid queries and Activity delivery. Recycling files updates the existing catalog view incrementally.
- Changing only the sort order reuses filtered results for Name, Hue, Brightness, Newest, and Largest. Visual clustering calculates neighbors in blocks and reports progress while ordering groups.
- Scan threads are saved when changed and restored on the next launch.
- Media refresh measures files per second and time remaining from worker progress timestamps, so delays displaying Activity updates no longer distort either value.
- Media refresh logs one start per batch and retains individual file results and failures, reducing Activity updates on large scans.

## [0.56.5] - 2026-12-30

### Fixed

- Reduced discovery and scan planning time for large local folders and network shares. Video-only scans still count images on disk and retain their saved results.
- Scanning a copy of a video now reuses its saved encoding and keyframes once the file contents match.
- Media refresh now looks up previews and detections for each updated batch by path and frame, reducing delays in large catalogs.
- The grid displays completed searches during a scan even when more files arrive while visual clustering is running.

## [0.56.4] - 2026-12-30

### Fixed

- Refresh Media skips audio-only MP4 files, reports their paths in Activity, and continues indexing other media.
- Damaged image data and videos without usable sample timestamps are reported per file. Detection queues continue processing valid samples in the same batch.

## [0.56.3] - 2026-12-29

### Changed

- Source folders now show ✓ for enabled Recursive, Images, and Subdirs options and ☐ for disabled options.

## [0.56.2] - 2026-12-29

### Changed

- Source folders now display ☑ or ☐ for Recursive, Images, and Subdirs. Use the right-click menu to enable or disable each option for the selected folders. Use remains a clickable checkbox.

## [0.56.1] - 2026-12-29

### Added

- Added **Enable Images** and **Disable Images** to the right-click menu for selected source folders.
- Activity now shows the current folder and the number of folders and media files found during discovery.

### Fixed

- Made the entire Images cell clickable, including on history rows, and kept the source list's horizontal scrollbar accessible.
- Restored the last completed Disk counts when reopening a saved catalog.
- Reused the current catalog view during repeat refreshes. Stopping a refresh from Source folders also cancels a queued refresh from checkbox changes.

## [0.56.0] - 2026-12-29

### Added

- Source folders now show **Disk**, the number of media files found during folder discovery. The database count is labeled **Total**.
- Each source folder has an **Images** checkbox. Clear it to scan only videos from that source.
- Added an independent Casting device selector for Detect Faces and Auto Detect Faces. Auto uses CUDA when available and CPU otherwise.

### Changed

- Refresh Media applies the selected media type before opening files. Portrait and Landscape refreshes check dimensions before hashing, creating thumbnails, sampling frames, or running detectors. Unchanged files reuse saved dimensions.

## [0.55.0] - 2026-12-29

### Added

- Added Remove Nested Sources above Refresh Media to keep the highest configured parent folders and remove their descendants from the source list.
- Added Enable Recursive and Disable Recursive to the context menu for selected source folders.

### Changed

- Kept active scans running when Recursive changed and combined pending edits into one follow-up refresh.

## [0.54.0] - 2026-12-29

### Added

- Added Pause, Resume, Clear and Stop to the Sort and Face grouping queues in Activity.
- Added thumbnail size and sort selectors to Labels, Skin Tones and Casting. Matches lists the highest counts first.

### Changed

- Replaced Results in Source folders with Show for visible grid items and Tot for indexed items.
- Simplified Hair Color thumbnail sizes to Small, Medium and Large.

## [0.53.0] - 2026-12-29

### Added

- Added Rescan to the Source folders context menu. It refreshes the selected folders using their recursive settings and preserves the current grid scope.

### Fixed

- Fixed media refresh stopping on MKV files that store duration on the container. Video sampling now uses Matroska timestamps to seek to each segment.

## [0.52.0] - 2026-12-28

### Added

- Added four thumbnail sizes and a choice of shade chart order or match count in the Hair Color filter.
- Added a close button when hovering over a filter tab. Reopen hidden tabs from View > Filters.

### Changed

- Kept View > Filters open while clicking entries so several tabs can be shown or hidden at once.

### Fixed

- Applied the Hair Color CPU threads setting to color analysis across frames and saved each shade during scanning.

## [0.51.2] - 2026-12-28

### Fixed

- Reused scan results when switching between a recursive parent folder and its child folders, and visited overlapping folders only once per scan.
- Updated every visible copy of identical media when a detection completed for one copy.

## [0.51.1] - 2026-12-23

### Changed

- Matched Auto Detect checkbox visibility to the filter tabs selected in View. Hiding a tab preserves its scan preference.
- Fixed Refresh Media and Stop at the bottom of Source folders so both buttons stay accessible when the settings scroll.

## [0.51.0] - 2026-12-23

### Added

- Added CUDA support to Detect Depth and Auto Detect Depth. The Depth tab shares its Device and CPU threads settings with Labels and Poses.

## [0.50.0] - 2026-12-23

### Added

- Added the Depth filter for still images. Group photos by estimated distance and the layout of near and far surfaces, then adjust Depth distance to split or merge groups using saved profiles.
- Added Auto Detect Depth in Sources and a Depth checkbox under View > Filters.

## [0.49.0] - 2026-12-23

### Added

- Added case-insensitive path search above the source folders list, with bulk actions scoped to matching folders.

### Changed

- Moved the 20 optional overlay packs out of Windows Setup. Choose packs by name and size in Overlays to download and verify only the selected ZIPs. Local ZIP imports and previously imported packs work offline.
- Changed release packaging to publish only new or updated pack ZIPs. Each app version keeps the download locations and checksums for its complete pack list.

### Fixed

- Fixed the Activity progress bar staying at 0/1 or one item short after a detection queue completed.

## [0.48.0] - 2026-12-23

### Added

- Added a **Hair Color** filter with masked hair previews, measured color chips, nearest Neal & Wolf shades, and include/exclude selection for photos and sampled video frames.
- Added automatic hair detection in Sources, selected-file detection, a View menu toggle, and an inspector showing which hair pixels contributed to each measurement.

## [0.47.0] - 2026-12-23

### Added

- Added a draggable divider below the source folders list. The controls scroll when space is tight, and the divider position is saved between sessions.
- Added **Remove from database** to the source folder menu. After confirmation, it removes catalog entries and detection results for the selected folders and their subfolders. Media files stay on disk, and results shared with files elsewhere are preserved.

## [0.46.0] - 2026-12-23

### Added

- Added seven optional overlay detection packs: Blobmoji, EmojiOne 2, Google Noto 3D, Google Noto Legacy, Microsoft Fluent 3D, OpenMoji Color and Twemoji Legacy.
- Added **Remove pack…** to remove one imported overlay pack while keeping the other packs and their active filters.

## [0.45.1] - 2026-12-23

### Added

- Added Clear packs to Overlays to remove imported packs and clear their active filters. Original ZIP files can be imported again.

## [0.45.0] - 2026-12-23

### Added

- Refresh Media can automatically detect skin tones, segments, audio, overlays and censorships. Enable each detector in Source Folders to fill in missing results with its current settings.
- Show all sources lists previous source folders and indexed containing folders. Check Use to add one to the current sources.
- Labels has a confidence slider for the selected model. Results must exceed the selected percentage, which defaults to 35%. Run Detect Labels after lowering the threshold to find detections below an earlier scan’s cutoff.

## [0.44.1] - 2026-12-23

### Fixed

- Restored the Launch FootageFinder checkbox on the last page of Windows Setup. It opens the installed shortcut and remembers your choice.
- Included censorship matches at the exact minimum confidence. Filter thumbnails use the strongest available crop that meets the cutoff, including when other frames have scores only.
- Prevented thumbnail padding from displaying unrelated pixels for detections wholly outside the frame.

## [0.44.0] - 2026-12-23

### Added

- Added a minimum confidence slider to Censorships. It starts at 35% and updates label counts and media matches from saved scores.
- Censorship filter thumbnails now show the strongest detected region for each label, with 20% padding on each side. Run Detect Censorships once to add crops and lower-confidence scores to existing results.

## [0.43.3] - 2026-12-23

### Fixed

- Fixed CUDA initialization for censorship detectors stored in the censorship model library. These detectors now use the shared GPU runtime.

## [0.43.2] - 2026-12-23

### Fixed

- Removed the launch checkbox from Windows Setup. Opening FootageFinder from its shortcut after installation lets it scan mounted media folders under the user's normal desktop session.
- Activity now records the underlying error when a scan worker fails.

## [0.43.1] - 2026-12-23

### Fixed

- Fixed media refresh stopping at a corrupt video. Activity now shows the failed path and decoder error, counts the failure separately, and continues through the remaining files.

## [0.43.0] - 2026-12-22

### Changed

- Replaced the flat Skin Tones list with Category, Skin tone and Undertone sections. Each option shows a swatch and a file count. Selecting a chart alias filters its entire tone group.
- Added independent Clear buttons and saved selections for all three sections. The sections use existing detections immediately.

## [0.42.2] - 2026-12-22

### Fixed

- Confirmed file drags now cancel if the pointer moves to a different position in the same Explorer window before the drop completes.

## [0.42.1] - 2026-12-22

### Fixed

- Skin tone detection now measures an undersampled face in a closer crop and aligns the sampled pixels with the original photo or video frame.

## [0.42.0] - 2026-12-22

### Added

- Drag selected media into other applications or folders. Windows move requests offer Move files, Copy files, Create links and Cancel. A remembered choice can be cleared in Application Settings.
- Copy selected files with Ctrl+C or use Copy file paths from the grid context menu. Subdirs drops support moving, copying and creating shortcuts.

## [0.41.0] - 2026-12-22

### Changed

- Skin Tones uses the Segments layout and a minimum face confidence percentage. Select a tone to filter files or right-click the Skin tone property to include, exclude or isolate it.
- Detection samples the forehead and cheeks directly from face segments. Each file with a usable sample gets one closest chart color. Removed the color distance, near-tie and sampling controls.

### Fixed

- Starting detection clears previous measurements for the files being scanned. Counts reflect the other active filters and count each file once across video frames.
- Faces no longer disappear when a second detector misses their landmarks or the sampled color falls outside a distance limit.

## [0.40.1] - 2026-12-22

### Changed

- Simplified Skin Tones rows to the detected tone and matching file count. Moved sampling and matching controls under **Options**.

### Fixed

- Removed unmatched chart portraits and zero-count entries from Skin Tones. The list stays empty until files match.
- Fixed a timing issue that could let a new scan start before the last detector results reached the window.

## [0.40.0] - 2026-12-22

### Added

- Added **Inspect face samples** in Preview Details with exact frame times, facial regions, excluded pixels, median RGB and color distances.
- Added controls for maximum color distance, near ties, face mask confidence and minimum sample size.

### Changed

- Made **Detect Skin Tones** independent of Segments. Each scan replaced the previous samples for the files it analyzed, including empty results.
- Matched Skin Tones to the selected Casting identity on each sampled frame.

### Fixed

- Fixed a single sample producing multiple Skin tone rows in Properties. Each file now shows one current match at most.
- Corrected sampling drift by positioning the forehead and cheek regions from facial landmarks and excluding overlapping masks and extreme lighting.

## [0.39.0] - 2026-12-22

### Added

- Added **View → Filters** to hide and restore individual tabs while keeping their filters active and their positions saved.
- Added **Clear All Filters** to clear restrictions across visible and hidden tabs while keeping the current sort, sensitivity and media selection.
- Added **Reset** to clear filters, return to Name order and restore default filter thresholds and grouping settings.

### Changed

- Made filter tabs scroll when space is limited and kept the search field separate from the selection buttons.

## [0.38.0] - 2026-12-22

### Changed

- Sorted **Skin Tones** by matching file count and showed the sampled skin pixels from the highest-confidence face for each matched tone.

## [0.37.1] - 2026-12-22

### Changed

- Hid unmatched skin tones by default, added **Show unmatched skin tones**, and displayed wider portraits with their original proportions.

## [0.37.0] - 2026-12-22

### Added

- Added **Filters → Skin Tones** with 24 chart portraits, color values and file counts. Filter media by sampled skin color and inspect samples and chart matches in **Preview Details**.
- Added queued skin-tone analysis for photos and sampled video frames. **Skin Tones** and **Segments** share inference when they use the same **YOLO Human Parsing** model.

## [0.36.0] - 2026-12-22

### Added

- Added **Filters → Censorships** to find existing censor bars and pixelation in images and sampled video frames. Include or exclude each class independently and see how many files match.
- Choose Kitsumed YOLO11m, Lada Mosaic Detection v4 Fast or Accurate, or import a compatible YOLO model. Censorships has its own queue and processing controls, and saves results and filters separately for each model.

## [0.35.0] - 2026-12-22

### Added

- Added a live RAM and VRAM chart above the filter tabs with used and total GB and separate percentages.
- Added **Clear RAM** and **Clear VRAM** to release cached data and idle CUDA detectors without stopping jobs or removing saved results.

## [0.34.0] - 2026-12-22

### Added

- Added a sortable **Results** column to **Source folders**. It counts matching photos and videos before grid filters apply.

### Changed

- Started checking for new releases automatically when **Help → Check for updates…** opens. Downloads and installation still require a click.
- Reduced temporary memory use during scans by reusing a 64 KiB buffer for file hashing.

## [0.33.0] - 2026-12-20

### Added

- Added **Filters → Segments** to detect and search for segments such as hair in photos and videos. Each model remembers its own include and exclude filters.
- Added **Ignore background and empty segments**. Turning it on clears filters for hidden entries without rescanning.

### Changed

- Moved enabled YOLO segmentation models from **Labels** to **Segments**. Label and segment detections share a cache and clear together.

## [0.32.0] - 2026-12-20

### Added

- Added **File → Application Settings…** with a **Cache** section for frame count and saved frame quality. Saved changes also appear in **Source folders**.
- Added disk usage and individual **Clear** buttons for video frames, keyframes, quality measurements, five detection caches and update downloads. Sizes refresh after clearing.
- Protected detection results for frames containing named faces when clearing the face cache.

## [0.31.0] - 2026-12-20

### Added

- Added separate **Activity** rows for catalog restore, face grouping, regrouping and sorting.
- Added update checks, release downloads and GPU setup to **Activity** with progress synchronized to their dialogs.

### Changed

- Logged Recycle Bin results without replacing the current task status.

### Fixed

- Prevented outdated sorting and face grouping results from replacing newer results or changing another task's progress.

## [0.30.0] - 2026-12-20

### Added

- Added a **Pack to Folder** queue that keeps each batch's destination and copy or move choice. **Activity** shows the current transfer and overall file count.
- Added a queue for YOLO downloads and local imports with shared progress and controls in **Manage YOLO** and **Activity**.
- Added **Pause**, **Resume**, **Clear** and **Stop** to both queues.

### Changed

- Kept the grid available for selecting the next batch during transfers.
- Checked imported models before making them available in the model list.

## [0.29.0] - 2026-12-20

### Added

- Added separate progress bars, elapsed times and Pause, Resume, Clear and Stop controls for media refresh and detector queues in **Activity**.
- Added **Detect Labels** and **Detect Poses** to the grid's right-click menu for selected files.
- Added scan timings to the Activity log.

### Changed

- Queued manual face, label, pose, audio and overlay requests with their original settings so starting another detector keeps the current run intact.
- Allowed automatic face, label and pose detection to run concurrently during refresh.
- Saved video keyframe positions during indexing for reuse when the sample count changes.
- Shared decoded images across detectors and batched up to four images on CUDA for compatible YOLO models.

## [0.28.0] - 2026-12-18

### Added

- Added **Saved analysis frame quality** in **Source folders** with five presets from **Best** to **Fastest**. FootageFinder remembers the selection between sessions.

### Changed

- Lowered the default JPEG quality for newly saved video frames from 92 to 85. The **High** preset keeps the 960 px limit on the longest edge. Previously saved frames remain unchanged.

## [0.27.0] - 2026-12-18

### Added

- Added **Overlays** to import sticker packs, search for stickers and detect them in photos and sampled video frames. Adjusting **Sensitivity** updates matches without rescanning.
- Included Google Noto, Microsoft Fluent Flat and Twemoji packs in Windows Setup. The preview shows the best match score and the sample time for videos.

## [0.26.0] - 2026-12-18

### Added

- Added **Isolate**, **Include** and **Exclude** actions when you right-click an identity, label, pose or color in the preview. Highlighted rows show which filters are active.
- Split the video preview’s frame count into **Active samples** for the current scan and **Saved frames** for all distinct frames saved across scans.

## [0.25.0] - 2026-12-18

### Added

- Added **Help → Install GPU support…** to switch from CPU to CUDA after installation. The dialog shows the same runtime choices as Windows Setup and tracks download and installation progress.

## [0.24.0] - 2026-12-18

### Added

- Added a **Grid** and **Masonry** dropdown to the media results. FootageFinder starts in **Grid** and remembers your choice between sessions.

### Changed

- Removed filenames and captions from media tiles. Hover over a thumbnail to see its path.
- Replaced the separate orientation label and **All** option with **Any Orientation**.
- Simplified loading progress to show the rate and time remaining once enough files have loaded to estimate them.

## [0.23.0] - 2026-12-18

### Added

- Added **No Identity** to the **Casting** grid. Isolate it to show photos and videos with no detected faces, or exclude it to hide them.

## [0.22.0] - 2026-12-18

### Added

- Added single-instance support. Launching FootageFinder again restores the existing window from the tray and adds any folders opened from File Explorer or the command line to the current sources.
- Added drag and drop from the media grid onto **Subdirs** to open **Pack to Folder** with the folder name filled in.

### Changed

- Replaced the symbols in **Subdirs** with folder icons. Background colors show which folders are included or excluded.

## [0.21.0] - 2026-12-18

### Added

- Added **View → Minimize to Tray**. It starts checked and remembers your choice between sessions.

## [0.20.0] - 2026-12-18

### Added

- Added automatic minimize to the system tray on supported desktops. Scans continue in the background. Click the tray icon or choose **Show FootageFinder** to restore the window.

## [0.19.1] - 2026-12-18

### Changed

- Opened the saved catalog without scanning on startup. Use **Refresh Media** to scan for changes.
- Added the file currently being processed to the Activity log.

### Fixed

- Fixed video sampling when seeking to the midpoint skipped past the requested frame.
- Restored scan controls when a worker exited so **Stop** no longer stayed stuck on “Stopping”.
- Fixed **Stop** reporting completion before child processes finished exiting.

## [0.19.0] - 2026-12-18

### Added

- Added an **Audio** tab to find or exclude videos with Talking, Music, Laughter and Applause.
- Added **Manage Audio Model** to create, edit and delete labels and their CLAP prompts.
- Saved audio scores so you can adjust **Minimum score** or rename labels without scanning again.
- Added the CLAP model and tokenizer to Windows Setup for offline audio detection.

## [0.18.2] - 2026-12-18

### Fixed

- Fixed detection keeping models in GPU memory after a scan finished, failed or stopped.
- Fixed **Stop** and app exit leaving scan workers and model export processes running.
- Prevented interrupted YOLO downloads and exports from appearing as installed models.

## [0.18.1] - 2026-12-18

### Removed

- Removed the view dropdowns from **Casting**, **Colors** and **Groups**. Casting now always shows identities.

### Fixed

- Fixed **Poses** showing groups, previews and file counts from media hidden by subdirectory, identity and other grid filters.
- Fixed **Stop** waiting for blocked file reads, video decoding and detection to finish before you could start another scan.

## [0.18.0] - 2026-12-17

### Added

- Added **Auto Detect Poses** to **Source folders**. It starts off, remembers your choice and skips previously processed photos and sampled video frames, even when no poses were found.
- Added support for running pose, label and face detection together during a media scan. Labels and Poses each use their selected model.

## [0.17.0] - 2026-12-17

### Removed

- Removed **Label selected media** and **Detect poses in selected media**. **Detect Labels** and **Detect Poses** process all enabled source folders.

## [0.16.0] - 2026-12-17

### Added

- Added shared **Device** and **CPU threads** controls to **Labels** and **Poses**. FootageFinder remembers both settings and applies them to the next YOLO run.
- Added GPU acceleration for YOLO inference on Windows x64. **Auto** selects CUDA with the CUDA 13.0 setup option and a compatible NVIDIA GPU, and CPU otherwise.

### Changed

- Renamed the **Enabled** column in **Source folders** to **Use**.
- Updated Windows Setup to distinguish CUDA builds that accelerate model export only from the build that also accelerates inference.

## [0.15.0] - 2026-12-17

### Added

- Added the **Poses** tab to detect and group similar body positions in photos and sampled video frames. Each group shows a representative skeleton and a file count.
- Added **Pose distance** to split or merge groups without rerunning detection. Click a group to include its files or Ctrl+click to exclude them.
- Added image classification to **Labels**. The highest-scoring class for each photo or sampled frame becomes a searchable label.
- Added a **Task** column and on-demand downloads for YOLOv8, YOLO11 and YOLO26 pose and classification models in **Manage YOLO**.
- Added drag-and-drop reordering for **Filters** tabs. FootageFinder remembers the tab order between sessions.

## [0.14.0] - 2026-12-17

### Added

- Added **Enabled** checkboxes and **Enable All** and **Disable All** actions to **Source folders**. Disabled folders stay in the list and are skipped during scans.
- Added **Subdirs** to each source. Matching subfolder names share a filter below search. Click to include or Ctrl+click to exclude. The grid wraps to three rows before scrolling.
- Added a busy cursor and progress bar while sorting media. **Activity** logs sort times and keeps scan progress visible during a scan.
- Added the media loading rate and estimated time remaining to **Activity**.
- Added download progress for Hugging Face models in **Manage YOLO**.

### Changed

- Made **Source folders** columns sortable, resizable and draggable. Saved the column layout, source choices and subfolder filters between sessions.
- Moved the guidance below the **Face distance** slider into its tooltip.
- Kept **Manage YOLO** available during scans, detection and packing. Downloads continue when you close the manager.
- Saved included and excluded labels separately for each YOLO model across source changes and restarts.

### Removed

- Removed the **Path filters** dock and its history of **Pack to Folder** destinations.

### Fixed

- Stopped treating mask coefficients from YOLO segmentation models as label scores.

## [0.13.0] - 2026-12-17

### Added

- Added **Auto Detect Faces** and **Auto Detect Labels** to **Source folders**. Each option skips photos and video frames already processed by that detector, even when it found no matches.
- Saved both choices between sessions. Both options start off.

## [0.12.0] - 2026-12-17

### Added

- Added **Copy path** and multi-select **Remove** to **Source folders** and **Path filters**. Added **Reveal in File Explorer** for filters that point to a single folder.
- Added **Stop** below **Refresh Media** and a saved **Scan threads** setting in **Source folders**. Scans default to one thread.
- Added **Manage YOLO** to **Labels** to choose which models appear in the dropdown and view installed file sizes and label counts.
- Added one-click model downloads, downloads by Ultralytics name or Hugging Face file path, and local `.pt` and `.onnx` imports.

### Changed

- Made **Path filters** start with all folders checked. Unchecking a name hides files in matching folders and, with **Recursive** enabled, their subfolders.

### Removed

- Removed the **All labels**, **Selected media** and **Active filters** dropdown from **Labels**. The search field now sits beside the label count.

### Fixed

- Kept loaded media visible and searchable during refresh, face detection and label detection. Updated existing grid entries in place as processing finished.
- Cleared exclusions and recursive settings when removing the last source for a filter name. Kept paths from other sources and packed folder history.
- Prevented a pending source refresh from reading the catalog after shutdown.

## [0.11.0] - 2026-12-17

### Added

- Added a **Path filters** dock that remembers packed folders and can list source folders and their immediate subfolders. Matching folder names share one filter with optional recursive matching.
- Added drag and drop from File Explorer to **Source folders**.
- Added **Face detection threads** to **Casting** to process multiple images or sampled video frames in parallel. The setting defaults to one thread and is saved between sessions.

### Changed

- Moved the matching file count to the left edge of the status row below the media grid.
- Shortened grid captions and quality filter labels while preserving saved filter selections.
- Updated Windows Setup to remember each user's install folder, CPU or CUDA build, shortcuts, File Explorer integration and launch preference across upgrades and reinstalls. First-time installs keep the same defaults.
- Moved **Source folders** into its own dock with **Refresh Media** at the bottom. Right-click the list to manage folders or use **File > Add folder**.
- Moved **Stop** to **Activity** and kept **Detect Faces** and **Detect Labels** at the bottom of their respective **Casting** and **Labels** tabs.
- Expanded **Activity** logs with operation IDs, millisecond timestamps, elapsed times and per-file results. **Copy output** includes scan settings, cache counts, **Pack to Folder** searches and conflict decisions, Recycle Bin actions and File Explorer registration details.

### Fixed

- Kept the current row and scroll position in **Path filters** when **Refresh Media** found the same folders.

## [0.10.0] - 2026-12-17

### Added

- Added a **Quality** tab with **Quality Presets**, **Resolution** and **Video Bitrate** filters. Combine presets with common frame sizes or a custom bitrate range to find heavily compressed clips, including HD and 4K footage.
- Added estimated quality, resolution group, codec, frame rate and average video bitrate to the preview details.
- Saved quality filters with the session and included them in **Invert filters**.

### Changed

- Measured video bitrate separately from audio on the first scan of each unique clip, including previously indexed videos. Subsequent scans reuse the measurements.

## [0.9.0] - 2026-12-17

### Added

- Added immediate access to cached media when opening FootageFinder or adding a source folder. You can browse and search while discovery runs in the background.

### Changed

- Removed missing files from the grid and saved path list after discovery finishes. FootageFinder keeps the analysis for files that move or return.
- Kept the cached grid and current selection when you press **Stop** during discovery.

## [0.8.0] - 2026-12-17

### Added

- Added a **Recursive** checkbox for each source folder. **Add folder** starts with subfolders unchecked. Existing sources keep their recursive behavior, and FootageFinder remembers each choice.

### Changed

- Updated the grid automatically when adding or removing sources or changing **Recursive**. Previously analyzed media stays cached for reuse.

### Fixed

- Prevented results from earlier scans and files packed outside the current sources from reappearing in the grid.
- Fixed **Stop** waiting for a slow directory read during discovery. Stopping now shows saved media for the current sources and keeps completed work for the next scan.
- Made large file hashing and face and label detection respond to **Stop** between chunks or samples.

## [0.7.1] - 2026-12-17

### Changed

- Renamed the YOLO action to **Detect Labels** in **Sources** and **Labels**. Search and Activity now use the same terminology.
- Capitalized **Refresh Media** and **Detect Faces** consistently in Sources and Casting.

## [0.7.0] - 2026-12-17

### Added

- Added **Help → Check for updates…** to find and download the latest Windows installer from GitHub. After verification, choose **Quit and install** to save your session, close FootageFinder and start Setup.

## [0.6.0] - 2026-12-17

### Added

- Added **Pack to Folder** to move or copy selected files into a named folder under each source’s deepest common parent, each file’s parent or each source root. The dialog previews destinations and remembers recent names and the last destination option.
- Added **Pack to Folder Settings** to manage folder suggestions and **Replace**, **Skip** and **Cancel** options for filename conflicts.
- Added a **Select** checkbox for toggling files with a click, plus **Select all**, **Select none** and **Invert selection** beside the search field.
- Added a **Color distance** slider to group similar shades. The default is 12. Set it to 0 to see exact colors.
- Added a dockable **Activity** panel with timestamped logs for media refreshes, face and object detection, and **Pack to Folder**. Use **Copy output** or **Clear logs** to manage the session log.
- Added an **Open Folder** button to **Source folders** and **Reveal in File Explorer** to the right-click menus for source folders and media files.
- Added **Install in File Explorer** to Windows Setup and the **Help** menu. Right-click a folder, folder background or drive and choose **Open in FootageFinder** to load media from that location.
- Added **Face confidence** to **Casting**. Lower the default of 0.55 to detect more faces or raise it to hide weaker detections.
- Added buttons in **Casting** and **Labels** to run face or object detection across all source folders.

### Changed

- Updated color filters and **Isolate to Color** to match every shade in a group. Each swatch counts a matching file once.
- Simplified the file count, aligned the Orientation label with its dropdown and moved the sort menu into the top row.
- Moved the progress bar and status messages from **Source folders** to **Activity**, which also tracks files moved, copied or skipped during packing.
- Replaced **Index folders** with **Refresh media**, **Detect faces** and **Detect objects**. Opening or refreshing folders now reuses saved results without running either detector.

## [0.5.1] - 2026-12-15

### Changed

- Changed the default theme from GitHub Light to GitHub Dark with green secondary accents. Saved theme preferences still take precedence.
- Updated the README with linked screenshots of the media library and the Casting, Labels and Colors filters.

## [0.5.0] - 2026-12-15

### Added

- Added **Isolate to Identity** to face rows in Preview Details. Right-click a face to show files with that identity and exclude files containing other recognized identities.
- Added **Isolate to Color** to preview swatches. It replaces the current color filters and shows files whose palettes contain the exact hex color.

### Changed

- Sorted neutral swatches from black to white, then grouped colors by hue and ordered each group from dark to light across all three Colors views.
- Moved visual similarity controls into Groups. Expand **Similarity weights** to adjust both grouping and **Find similar to selected**. Radius and minimum neighbors affect grouping alone.

### Fixed

- Fixed the Windows installer showing a full progress bar while installing dependencies. Setup now shows download progress, the current package, completed package counts and elapsed time.

## [0.4.0] - 2026-12-15

### Added

- Added `--no-profile` for demos and tests with default settings and an in-memory catalog.

### Changed

- Simplified the README to show the FootageFinder logo, a short description and an application screenshot.

## [0.3.0] - 2026-12-15

### Added

- Added separate Desktop and Start Menu shortcut checkboxes to Windows Setup. Both are checked by default.

### Fixed

- Replaced generic icons with the light FootageFinder icon on the app window, Windows taskbar, shortcuts, installer and Installed Apps entry.

## [0.2.0] - 2026-12-15

### Added

- Added a CUDA 11.8 option for YOLO export in Windows Setup using PyTorch 2.7.1 and Torchvision 0.22.1.
- Added detection of side-by-side CUDA toolkits through version-specific environment variables such as `CUDA_PATH_V11_8`.

## [0.1.0] - 2026-12-15

### Added

- Added a Windows x64 online installer with private Python environments and CPU or CUDA PyTorch selection.
- Added automatic downloads and ONNX export for selected YOLO models in the user data directory.
- Added a versioned installer build script and SHA-256 checksums.
- Added recursive image and video indexing with a shared SQLite catalog and duplicate detection.
- Added Casting with ArcFace identity groups, adjustable face distance and similar-face search.
- Added multi-select filters to Casting and Labels with Ctrl+click exclusions and separate Invert filters and Clear filters buttons.
- Added Open Images V7 labels for images, video thumbnails and sampled frames.
- Added color palettes, visual similarity sorting and DBSCAN clustering.
- Added Qt themes and session restoration for filters, selections and layout.
- Added live grid updates, Stop scan and Restart scan while keeping browsing and filtering available.
- Added Include all identities and Exclude all identities buttons to Casting for filtering media by face presence.
- Added Isolate to Identity to the Casting context menu to hide media containing other identities.
- Added a resizable Preview Details dock with file properties, face crops, label confidence scores and color swatches.
- Added full-resolution image previews and video playback with a seek slider and play/pause control.
- Added Ctrl+A for filtered media and a right-click action to move selected files to the Recycle Bin.
- Added drag and drop from the media grid into other apps for single files and multi-file selections.
- Added a Colors tab with searchable palette swatches, matching file counts and saved include and exclude filters.
- Added a Groups tab with visual cluster filters, adjustable radius and minimum neighbors, and persistent display names.
- Added a saved YOLO detector choice in Labels. New models add to previous results, with shared labels counted once per file and completed runs cached per model and sampled frame.
- Added an Invert filters checkbox beside the media type to swap Casting, Labels, Colors and Groups filters together.
- Added a persistent Orientation filter for images and videos, with square media included in Landscape.

### Changed

- Computed visual groups across the indexed folders so filtering no longer changes cluster membership or numbering.
- Added a persistent Frames per video setting that samples the midpoint of each equal segment, defaulting to one frame.
- Combined face and label matches across active samples and averaged their visual features per video.
- Displayed the analyzed frame count, timestamps and video duration in the selection details.
- Loaded cached files before running new analyses and retained completed results across interrupted scans.
