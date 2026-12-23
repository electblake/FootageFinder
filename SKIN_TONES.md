# Skin Tones measurement check

CPU run with the bundled portrait sheet, YOLO Human Parsing and the installed five-point landmark detector. Each row uses six 176-pixel-high crops with widths of 115, 118, 130 and 139 pixels by row. The chart colors agree with the original RGB table. The original column below is a separate check on the full-resolution chart using the central forehead and both cheeks.

The old ellipses were positioned from the mask bounds. Lower hairlines and longer masks shifted the patches onto brows and the lower face. The new measurements use eye and mouth positions on a padded face crop. The parser mask is unpadded and mapped back to oriented source pixels before sampling. Regions overlapping another face or detected obstructions are excluded. The stored region map identifies the pixels retained after brightness trimming. The measurement is their channel-wise median in RGB, converted to CIELAB for ΔE76 ranking.

The nearest swatch agreed with 14 of 24 portrait labels before and 20 of 24 after. Fair Neutral, Light Warm, Light-Medium Warm and Light-Medium Olive still landed on neighboring colors. No per-portrait corrections were applied. Distance measures color similarity, not confidence. Lighting, makeup and camera processing affect the estimate.

| Portrait | Original RGB | Previous RGB | Previous nearest | ΔE76 | Current RGB | Current nearest | ΔE76 |
|---|---|---|---|---:|---|---|---:|
| Fair Cool | 218,183,182 | 216,180,179 | Fair Cool | 1.25 | 218,182,181 | Fair Cool | 1.11 |
| Fair Neutral | 216,183,178 | 215,180,175 | Fair Neutral | 1.11 | 217,182,178 | Fair Cool | 0.52 |
| Fair Warm | 220,182,168 | 219,179,166 | Fair Warm | 1.36 | 220,183,169 | Fair Warm | 0.98 |
| Light Cool | 215,172,166 | 215,171,166 | Light Cool | 1.16 | 216,172,168 | Light Cool | 1.80 |
| Light Neutral | 213,173,162 | 213,173,163 | Light Neutral | 1.39 | 214,174,164 | Light Neutral | 1.61 |
| Light Warm | 212,173,159 | 212,173,160 | Light Neutral | 1.08 | 214,174,162 | Light Neutral | 1.11 |
| Medium-Light Warm | 214,165,145 | 214,164,143 | Medium-Light Warm | 0.53 | 216,165,146 | Medium-Light Warm | 1.68 |
| Medium-Light Neutral | 212,170,155 | 211,168,151 | Medium-Light Neutral | 0.67 | 213,170,155 | Medium-Light Neutral | 0.67 |
| Medium-Light Olive | 208,170,151 | 207,168,148 | Medium-Light Olive | 0.78 | 209,171,152 | Medium-Light Olive | 0.67 |
| Light-Medium Warm | 210,162,142 | 209,161,141 | Light-Medium Warm | 0.37 | 212,165,146 | Light-Medium Neutral | 1.11 |
| Light-Medium Neutral | 209,164,145 | 206,160,140 | Light-Medium Neutral | 1.06 | 211,165,147 | Light-Medium Neutral | 1.30 |
| Light-Medium Olive | 205,167,146 | 202,163,143 | Medium Olive | 0.74 | 206,169,150 | Medium-Light Olive | 0.81 |
| Medium Warm | 213,163,140 | 201,147,121 | Tan Golden | 1.68 | 211,161,138 | Medium Warm | 0.53 |
| Medium Neutral | 205,162,145 | 193,146,124 | Tan Olive | 2.28 | 205,161,144 | Medium Neutral | 0.55 |
| Medium Olive | 200,161,142 | 178,138,109 | Tan Olive | 4.90 | 198,157,136 | Medium Olive | 1.75 |
| Tan Warm | 199,143,121 | 180,122,93 | Tan Golden | 8.75 | 199,141,119 | Tan Warm | 0.90 |
| Tan Golden | 195,143,118 | 175,120,87 | Dark Warm | 10.04 | 196,142,118 | Tan Golden | 0.68 |
| Tan Olive | 187,145,123 | 169,126,97 | Tan Olive | 8.49 | 188,145,124 | Tan Olive | 0.65 |
| Dark Warm | 159,109,93 | 148,93,68 | Dark Warm | 9.00 | 160,107,88 | Dark Warm | 2.17 |
| Dark Cool | 142,102,98 | 122,79,67 | Deep Warm | 7.34 | 143,104,99 | Dark Cool | 1.99 |
| Dark Neutral | 156,110,95 | 143,92,68 | Dark Warm | 8.93 | 157,111,94 | Dark Neutral | 1.23 |
| Deep Cool | 103,82,83 | 87,62,58 | Deep Cool | 11.09 | 106,84,84 | Deep Cool | 1.53 |
| Deep Warm | 117,83,75 | 105,66,51 | Deep Warm | 11.75 | 121,88,79 | Deep Warm | 1.49 |
| Deep Neutral | 112,82,75 | 98,64,52 | Deep Warm | 11.49 | 115,84,76 | Deep Neutral | 2.79 |
