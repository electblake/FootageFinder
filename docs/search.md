# Media search

Search matches case-insensitive substrings in filenames, paths, people and eligible saved labels. Terms can match different fields on the same file. Separate terms with spaces for implicit AND. Use AND, OR and binary NOT in any letter case. Implicit AND binds first, followed by NOT, explicit AND and OR. Use parentheses to group an expression and double quotes for a literal phrase or operator. Double a quotation mark inside a quoted phrase to search for it.

| Search | Includes | Excludes |
| --- | --- | --- |
| `brunette or brown` | brunette.jpg, brown.jpg, brunette-brown.jpg | blonde.jpg |
| `brown AND portrait` | portrait-brown.jpg | brown.jpg, portrait.jpg |
| `brown portrait` | brown-studio-portrait.jpg | studio-portrait.jpg |
| `"dark brown"` | dark brown.jpg | dark warm brown.jpg |
| `(brunette OR brown) AND portrait` | brunette-portrait.jpg, brown-portrait.jpg | brunette.jpg, portrait.jpg |
| `brown NOT blonde` | brown.jpg | brown-blonde.jpg |
| `brown NOT "light brown"` | dark brown.jpg | light brown.jpg |
| `(brown OR blonde) NOT studio` | blonde-outdoors.jpg | brown-studio.jpg |
| `"or"` | red or blue.jpg | red and blue.jpg |
| `brown` | Brownstone/clip.mp4 | Beach/clip.mp4 |
| `alex AND beach` | Person Alex, label beach | Person Alex, label studio |

## Index measurements

The Windows installer runtime (CPython 3.12.10, SQLite 3.49.1) successfully queried an FTS5 trigram table. A separate GUI benchmark used the development runtime (SQLite 3.47.1), a 384-card page and 10,000,000 indexed file paths across 250,000 media records. Saved labels matched 160,000 files for the first term and 130,000 for the second, including 40,000 files in both sets.

| Measurement | Result |
| --- | ---: |
| First build, resumable between batches | 334 s |
| Database size increase, including benchmark labels | 845 MiB |
| Previous separate substring searches, combined | 14.91 s |
| Indexed Boolean search, first usable page | 0.55 s |
| Indexed Boolean search, exact count | 1.85 s |
| Peak application working set through count | 220 MiB |
| Longest Qt heartbeat interval during search | 38 ms |

The query was `brunette or brown`. A file-ID comparison verified all 250,000 indexed matches against the union of the previous searches. SQLite's query plan used the FTS5 MATCH index on paths, saved labels and effective person titles, followed by primary-key lookups and the covering files-by-media index. One- and two-character terms use direct substring comparisons. Existing data is indexed on the first catalog search that needs trigrams. Subsequent searches incorporate changed rows without decoding media.
