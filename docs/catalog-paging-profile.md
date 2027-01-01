# Catalog paging profile

Measured on Windows using the Qt application with the offscreen platform and a populated SQLite catalog. The fixture had 10,000,000 file paths for 250,000 distinct media records. A folder-name substring matched 250,000 paths. The page size was 384. These are warm, indexed catalog measurements. Creating the fixture took about 383 seconds and preparing its path index took about 20 seconds before the measurements. No media files were decoded during browsing.

| Operation | Elapsed | Largest Qt heartbeat interval |
| --- | ---: | ---: |
| Start application and display first 384 cards | 0.42 s | 352 ms |
| Finish count of all files, from startup | 1.34 s | 15 ms after first page |
| Change search and finish counting 250,000 matches | 49.53 s | 63 ms |
| Jump among pages 100, 200, 400, 652 and 1, five times | 9–63 ms per jump | 36 ms |
| Clear filters and finish counting all files | 1.03 s | 19 ms |

The process used 207.7 MiB when the first page appeared, peaked at 217.1 MiB and settled at 214.2 MiB. Memory stayed at 214.2 MiB across the final four navigation cycles. The last page contained the expected 16 items. A 10 ms Qt timer measured UI responsiveness. Timings include concurrent local test activity and are measurements of this fixture, not a hardware-independent target. Arbitrary substring searches still examine the scoped paths to produce an exact count.
