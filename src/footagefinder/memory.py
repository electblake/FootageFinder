"""Windows physical RAM and dedicated memory on the high-performance GPU."""

from ctypes import (
    HRESULT, POINTER, WINFUNCTYPE, OleDLL, Structure, byref, c_size_t,
    c_uint, c_void_p, c_wchar,
)
from uuid import UUID

import win32api
import win32pdh as pdh
from PySide6.QtCore import QSize, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPalette, QPixmapCache
from PySide6.QtWidgets import QGridLayout, QPushButton, QWidget

from .grid import thumbnail


class AdapterDesc(Structure):
    """DXGI_ADAPTER_DESC from dxgi.h."""

    _fields_ = [
        ("name", c_wchar * 128),
        ("vendor", c_uint), ("device", c_uint), ("subsystem", c_uint), ("revision", c_uint),
        ("dedicated_video", c_size_t), ("dedicated_system", c_size_t), ("shared", c_size_t),
        ("low", c_uint), ("high", c_uint),
    ]


def graphics_adapter():
    factory = c_void_p()
    adapter = c_void_p()
    desc = AdapterDesc()
    factory_id = UUID("c1b6694f-ff09-44a9-b03c-77900a0a1d17").bytes_le
    adapter_id = UUID("2411e7e1-12ac-4ccf-bd14-9798e8534dc0").bytes_le
    OleDLL("dxgi").CreateDXGIFactory1(factory_id, byref(factory))
    # IDXGIFactory6, adapter 0 in DXGI_GPU_PREFERENCE_HIGH_PERFORMANCE order.
    enumerate_adapter = WINFUNCTYPE(HRESULT, c_uint, c_uint, c_void_p, POINTER(c_void_p))(
        29, "EnumAdapterByGpuPreference"
    )
    get_desc = WINFUNCTYPE(HRESULT, POINTER(AdapterDesc))(8, "GetDesc")
    release = WINFUNCTYPE(c_uint)(2, "Release")
    enumerate_adapter(factory, 0, 2, adapter_id, byref(adapter))
    get_desc(adapter, byref(desc))
    release(adapter)
    release(factory)
    return desc


class MemoryUsage:
    def __init__(self):
        self.adapter = graphics_adapter()
        instance = f"luid_0x{self.adapter.high:08X}_0x{self.adapter.low:08X}_phys_0"
        self.query = pdh.OpenQuery()
        self.counter = pdh.AddEnglishCounter(
            self.query, rf"\GPU Adapter Memory({instance})\Dedicated Usage"
        )

    def sample(self):
        ram = win32api.GlobalMemoryStatusEx()
        pdh.CollectQueryData(self.query)
        _, used = pdh.GetFormattedCounterValue(self.counter, pdh.PDH_FMT_LARGE)
        return (
            (ram["TotalPhys"] - ram["AvailPhys"], ram["TotalPhys"]),
            (used, self.adapter.dedicated_video),
        )

    def close(self):
        pdh.CloseQuery(self.query)

class UsageBar(QWidget):
    def __init__(self, name, color):
        super().__init__()
        self.name = name
        self.color = QColor(color)
        self.setAccessibleName(name)
        self.setMinimumSize(self.sizeHint())

    def sizeHint(self):
        metrics = self.fontMetrics()
        return QSize(metrics.horizontalAdvance("VRAM  999.99 / 999.99 GB (100%)") + 20, metrics.height() + 10)

    def set_usage(self, used, total):
        self.fraction = used / total
        self.text = f"{self.name}  {used / 2**30:.2f} / {total / 2**30:.2f} GB ({self.fraction:.0%})"
        self.setAccessibleDescription(self.text)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        track = QPainterPath()
        track.addRoundedRect(self.rect().toRectF().adjusted(0.5, 0.5, -0.5, -0.5), 5, 5)
        painter.fillPath(track, self.palette().base())
        painter.setPen(self.palette().color(QPalette.Text))
        painter.drawText(self.rect(), Qt.AlignCenter, self.text)
        painter.save()
        painter.setClipRect(0, 0, round(self.width() * self.fraction), self.height())
        painter.fillPath(track, self.color)
        painter.setPen(Qt.white)
        painter.drawText(self.rect(), Qt.AlignCenter, self.text)
        painter.restore()
        painter.setPen(self.palette().color(QPalette.Mid))
        painter.drawPath(track)
        painter.end()


class MemoryPanel(QWidget):
    clear_requested = Signal(str)

    def __init__(self):
        super().__init__()
        self.timer = QTimer(self, interval=1000)
        self.timer.timeout.connect(self.refresh)
        layout = QGridLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setColumnStretch(0, 1)
        self.ram = UsageBar("RAM", "#006e70")
        self.vram = UsageBar("VRAM", "#6845a4")
        self.ram.setToolTip("Physical memory used across Windows")
        self.buttons = {}
        for i, bar in enumerate((self.ram, self.vram)):
            button = QPushButton(f"Clear {bar.name}")
            button.clicked.connect(lambda checked, resource=bar.name: self.clear(resource))
            self.buttons[bar.name] = button
            layout.addWidget(bar, i, 0)
            layout.addWidget(button, i, 1)
        self.buttons["RAM"].setToolTip("Release cached thumbnails, decoded frames and unused catalog pages")
        self.buttons["VRAM"].setToolTip("Unload idle CUDA detectors. Active inference continues.")

    def showEvent(self, event):
        super().showEvent(event)
        if not self.timer.isActive():
            self.usage = MemoryUsage()
            self.vram.setToolTip(f"Dedicated video memory used across Windows on {self.usage.adapter.name}")
            self.refresh()
            self.timer.start()

    def hideEvent(self, event):
        # Minimizing and then hiding to the tray sends two hide events.
        if self.timer.isActive():
            self.timer.stop()
            self.usage.close()
        super().hideEvent(event)

    def refresh(self):
        ram, vram = self.usage.sample()
        self.ram.set_usage(*ram)
        self.vram.set_usage(*vram)

    def clear(self, resource):
        self.buttons[resource].setEnabled(False)
        if resource == "RAM":
            thumbnail.cache_clear()
            QPixmapCache.clear()
        self.clear_requested.emit(resource)

    @Slot(str)
    def cleared(self, resource):
        self.buttons[resource].setEnabled(True)
        if self.timer.isActive():
            self.refresh()
