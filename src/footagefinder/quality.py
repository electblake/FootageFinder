"""Video encoding estimates and filter bands, ordered as shown in the sidebar."""

from dataclasses import dataclass

PRESETS = ("High Quality", "Standard Quality", "Low Quality", "Very Low Quality")
RESOLUTIONS = {
    "8K UHD": (7680, 4320),
    "4K UHD": (3840, 2160),
    "QHD · 1440p": (2560, 1440),
    "Full HD · 1080p": (1920, 1080),
    "HD · 720p": (1280, 720),
    "SD · 480p / 576p": (720, 480),
    "Below SD": (0, 0),
}
BITRATES = {
    "Very High · 50+ Mbps": 50_000_000,
    "High · 20–50 Mbps": 20_000_000,
    "Medium · 8–20 Mbps": 8_000_000,
    "Low · 2–8 Mbps": 2_000_000,
    "Very Low · Under 2 Mbps": 0,
}
SECTIONS = {
    "Quality Presets": PRESETS,
    "Resolution": tuple(RESOLUTIONS),
    "Video Bitrate": tuple(BITRATES),
}


def quality_label(key):
    # Keep the stored filter keys independent of their display text.
    return key.split(" · ")[-1].removesuffix(" Quality")


def resolution(width, height):
    long, short = sorted((width, height), reverse=True)
    # Recognize cinema crops down to 75% of the usual frame height.
    return next(
        name
        for name, (w, h) in RESOLUTIONS.items()
        if short >= h or (long >= w and short >= 0.75 * h)
    )


def preset(width, height, fps, bitrate, codec):
    density = bitrate / (width * height * fps)
    # Heuristic compression efficiency relative to H.264.
    if codec in {"hevc", "vp9"}:
        density *= 1.5
    elif codec == "av1":
        density *= 1.8
    if density >= 0.12:
        return PRESETS[0]
    if density >= 0.04:
        return PRESETS[1]
    if density >= 0.01:
        return PRESETS[2]
    return PRESETS[3]


def video_keys(item):
    size = item["width"], item["height"]
    bitrate = item["bitrate"]
    return (
        preset(*size, item["fps"], bitrate, item["codec"]),
        resolution(*size),
        next(name for name, minimum in BITRATES.items() if bitrate >= minimum),
    )


@dataclass(frozen=True)
class QualityFilter:
    included: tuple[frozenset[str], ...] = ()
    excluded: frozenset[str] = frozenset()
    minimum: int = 0
    maximum: int = 0
    outside: bool = False

    def matches(self, item):
        keys = item["quality"]
        if not self.excluded.isdisjoint(keys):
            return False
        if any(section.isdisjoint(keys) for section in self.included):
            return False
        if self.minimum or self.maximum:
            rate = item["bitrate"]
            inside = (
                rate is not None
                and rate >= self.minimum
                and (not self.maximum or rate <= self.maximum)
            )
            return inside != self.outside
        return True
