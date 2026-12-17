<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/FootageFinder%20Green%20Film%20Chair%20Logo.png">
  <img src="assets/FootageFinder%20Green%20Chair%20Logo.png" alt="FootageFinder" width="480">
</picture>

# FootageFinder

Find photos and videos in your local library by face, object, color or visual similarity.

[Download FootageFinder-Windows-x64-Setup-0.5.1.exe](https://github.com/electblake/FootageFinder/releases/download/v0.5.1/FootageFinder-Windows-x64-Setup-0.5.1.exe) (online installer)

<p align="center">
  <a href="assets/screenshots/main.png"><img src="assets/screenshots/main.png" alt="FootageFinder media library with a cat selected and preview details open" width="60%"></a>
  <a href="assets/screenshots/casting.png"><img src="assets/screenshots/casting.png" alt="Casting filters" width="12.6%"></a>
  <a href="assets/screenshots/labels.png"><img src="assets/screenshots/labels.png" alt="Labels filters" width="12.6%"></a>
  <a href="assets/screenshots/colors.png"><img src="assets/screenshots/colors.png" alt="Colors filters" width="12.6%"></a>
</p>

## Open folders from File Explorer

Select **Install in File Explorer** during Windows setup or choose **Help → Install in File Explorer** later. Right-click a folder, a drive or the background of an open folder and choose **Open in FootageFinder** to index that location. On Windows 11, look under **Show more options**. The option is off by default, stays enabled across upgrades and is removed on uninstall.

## Group similar colors

Use **Color distance** in the Colors tab to merge nearby shades. Start at **12**, increase it for fewer swatches, or set it to **0** for exact colors. FootageFinder remembers the setting. Each swatch represents a common shade and counts each matching file once. Hex search finds any shade in the group.

The distance is measured in CIELAB from the displayed shade. Include and exclude filters apply to the whole group. Changing the distance follows the displayed shade into its new group. If included and excluded shades merge, exclusion wins.

## Pack to Folder

After indexing, select files in the library and choose **Pack to Folder…** from the toolbar, File menu or right-click menu. Enter one name and review the destination paths and file counts. Choose **Copy mode** to keep the originals.

| Destination | Where the named folder is created |
| --- | --- |
| Deepest common parent per source (default) | In the closest folder shared by the selected files within each source |
| Each file’s parent folder | In every folder containing selected files |
| Source media folder root | Directly inside each selected file’s indexed source root |

For overlapping sources, the most specific root wins. FootageFinder remembers the last confirmed destination option and recent folder names. Use **File → Pack to Folder Settings…** to adjust suggestions. Existing folders prompt for a merge, and matching filenames prompt for Replace, Skip or Cancel. Cancel stops the remaining transfers and leaves completed transfers in place.
