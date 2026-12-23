# Skin Tones measurement check

CPU test with YOLO Human Parsing. Each row uses six 176-pixel-high portrait crops with widths of 115, 118, 130 and 139 pixels by row. Original RGB comes from the full-resolution chart.

The previous measurements used five-point facial landmarks. The current detector samples the forehead and cheeks directly inside each face segment, excludes overlapping masks and trims shadows and highlights. The nearest chart color is computed from the median RGB. The table reports its distance in CIELAB.

The previous detector matched 20 of 24 chart labels. The current detector matched 22 of 24. Fair Neutral landed on Fair Cool and Light Warm landed on Light Neutral. These portraits informed the sampling regions. The results measure agreement on this chart only.

| Portrait | Original RGB | Previous RGB | Previous nearest | ΔE76 | Current RGB | Current nearest | ΔE76 |
|---|---|---|---|---:|---|---|---:|
| Fair Cool | 218,183,182 | 218,182,181 | Fair Cool | 1.11 | 218,182,181 | Fair Cool | 1.11 |
| Fair Neutral | 216,183,178 | 217,182,178 | Fair Cool | 0.52 | 217,182,177 | Fair Cool | 1.05 |
| Fair Warm | 220,182,168 | 220,183,169 | Fair Warm | 0.98 | 220,182,168 | Fair Warm | 0.67 |
| Light Cool | 215,172,166 | 216,172,168 | Light Cool | 1.80 | 215,171,165 | Light Cool | 0.67 |
| Light Neutral | 213,173,162 | 214,174,164 | Light Neutral | 1.61 | 213,172,161 | Light Neutral | 0.67 |
| Light Warm | 212,173,159 | 214,174,162 | Light Neutral | 1.11 | 212,171,157 | Light Neutral | 1.05 |
| Medium-Light Warm | 214,165,145 | 216,165,146 | Medium-Light Warm | 1.68 | 215,165,143 | Medium-Light Warm | 0.36 |
| Medium-Light Neutral | 212,170,155 | 213,170,155 | Medium-Light Neutral | 0.67 | 213,170,153 | Medium-Light Neutral | 0.62 |
| Medium-Light Olive | 208,170,151 | 209,171,152 | Medium-Light Olive | 0.67 | 209,171,152 | Medium-Light Olive | 0.67 |
| Light-Medium Warm | 210,162,142 | 212,165,146 | Light-Medium Neutral | 1.11 | 211,164,144 | Light-Medium Warm | 0.79 |
| Light-Medium Neutral | 209,164,145 | 211,165,147 | Light-Medium Neutral | 1.30 | 210,163,144 | Light-Medium Neutral | 0.37 |
| Light-Medium Olive | 205,167,146 | 206,169,150 | Medium-Light Olive | 0.81 | 205,168,148 | Light-Medium Olive | 0.67 |
| Medium Warm | 213,163,140 | 211,161,138 | Medium Warm | 0.53 | 212,162,139 | Medium Warm | 0.68 |
| Medium Neutral | 205,162,145 | 205,161,144 | Medium Neutral | 0.55 | 204,159,141 | Medium Neutral | 0.79 |
| Medium Olive | 200,161,142 | 198,157,136 | Medium Olive | 1.75 | 196,156,135 | Medium Olive | 1.97 |
| Tan Warm | 199,143,121 | 199,141,119 | Tan Warm | 0.90 | 197,141,119 | Tan Warm | 1.06 |
| Tan Golden | 195,143,118 | 196,142,118 | Tan Golden | 0.68 | 193,139,114 | Tan Golden | 1.51 |
| Tan Olive | 187,145,123 | 188,145,124 | Tan Olive | 0.65 | 183,140,118 | Tan Olive | 1.87 |
| Dark Warm | 159,109,93 | 160,107,88 | Dark Warm | 2.17 | 160,108,90 | Dark Warm | 1.48 |
| Dark Cool | 142,102,98 | 143,104,99 | Dark Cool | 1.99 | 142,103,99 | Dark Cool | 1.86 |
| Dark Neutral | 156,110,95 | 157,111,94 | Dark Neutral | 1.23 | 157,111,94 | Dark Neutral | 1.23 |
| Deep Cool | 103,82,83 | 106,84,84 | Deep Cool | 1.53 | 106,85,85 | Deep Cool | 1.46 |
| Deep Warm | 117,83,75 | 121,88,79 | Deep Warm | 1.49 | 122,90,83 | Deep Warm | 0.48 |
| Deep Neutral | 112,82,75 | 115,84,76 | Deep Neutral | 2.79 | 115,84,77 | Deep Neutral | 2.64 |
