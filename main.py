import ctypes
import html
from pathlib import Path
import sys

from PySide6.QtCore import Qt, QTimer, QRect, QSettings, QLockFile
from PySide6.QtGui import QColor, QFont, QPainter, QTextCursor
from PySide6.QtWidgets import (QApplication, QWidget, QVBoxLayout, QHBoxLayout, QLabel,
    QPushButton, QComboBox, QProgressBar, QTextBrowser, QSlider, QGridLayout, QFileDialog,
    QMessageBox, QCheckBox)

import sound
from session import Session, stamp, srt

TITLE = "CinéFR  ·  法中电影字幕"
DEVICES = ("AUTO","CUDA","GPU","CPU")


def display_time(fr, zh):
    # Short interjections should disappear quickly, even with no following line.
    return min(3800, max(1250, round(800 + max(len(zh)*92, len(fr)*32))))


def acquire_window():
    lock = QLockFile(str(Path(__file__).with_name(".cinefr.lock")))
    lock.setStaleLockTime(0)
    if lock.tryLock(0):
        return lock
    if sys.platform == "win32":
        from ctypes import wintypes
        api = ctypes.WinDLL("user32")
        api.FindWindowW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
        api.FindWindowW.restype = wintypes.HWND
        hwnd = api.FindWindowW(None, TITLE)
        if hwnd:
            api.ShowWindow(wintypes.HWND(hwnd), 9)
            api.SetForegroundWindow(wintypes.HWND(hwnd))
    return None

THEME = """
QWidget {color:#e6eef6; font: 14px 'Microsoft YaHei UI';}
#window {background:#10171f}
QLabel#brand {font: bold 24px 'Segoe UI'; color:#94eed8}
QLabel#title {font: bold 17px 'Microsoft YaHei UI'}
QLabel#muted {color:#a5b8c9; font-size:13px}
QComboBox,QPushButton {background:#202e3c;border:1px solid #314353;
 padding:7px 12px;border-radius:7px;min-height:22px}
QComboBox::drop-down {border:0;width:25px}
QComboBox {padding-right:25px}
QComboBox QAbstractItemView {background:#223243;selection-background-color:#38645c}
QPushButton:hover,QComboBox:hover {background:#2e4051}
QPushButton#action {background:#87e7ce;color:#0b2a23;font-weight:bold;border:0;padding:9px 22px}
QPushButton#action:hover {background:#a5f3e0}
QPushButton:disabled,QComboBox:disabled {color:#80909e}
QProgressBar {background:#2b3b48;border:none;border-radius:3px}
QProgressBar::chunk {background:#87e7ce;border-radius:3px}
QTextBrowser {background:#151f2a;border:1px solid #293949;border-radius:10px;padding:10px;color:#dbe9f5}
QSlider::groove:horizontal {height:4px;background:#384959;border-radius:2px}
QSlider::sub-page:horizontal {background:#73d6bc}
QSlider::handle:horizontal {background:#94eed8;width:14px;margin:-5px 0;border-radius:7px}
QMessageBox {background:#17212c}
"""


class Overlay(QWidget):
    def __init__(self):
        super().__init__(None, Qt.Tool | Qt.WindowStaysOnTopHint | Qt.FramelessWindowHint |
                         Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.timer = QTimer(self, singleShot=True)
        self.timer.timeout.connect(self.clear)
        self.lines = []
        self.back_width = 0

    def clear(self):
        self.timer.stop()
        self.lines = []
        self.hide()

    def display(self, screen, size, bottom, mode, fr, zh, duration=None):
        lines = []
        rect = screen.geometry()
        max_width = int(rect.width() * .86)
        y = 10
        fmt = Qt.AlignHCenter | Qt.AlignTop | Qt.TextWordWrap
        items = [(fr if mode != 1 else "", 1 if mode == 2 else .82, "#ffffff"),
                 (zh if mode != 2 else "", 1, "#ffedaf")]
        width = 0
        from PySide6.QtGui import QFontMetrics
        for text, factor, color in items:
            if not text:
                continue
            font = QFont("Microsoft YaHei UI")
            font.setPixelSize(round(size * factor))
            font.setWeight(QFont.DemiBold)
            box = QFontMetrics(font).boundingRect(QRect(0, 0, max_width-48, 2000), fmt, text)
            width = max(width, box.width())
            lines.append((font, text, color, y, box.height()+3, fmt))
            y += box.height()+5
        if not lines:
            self.clear()
            return
        self.timer.stop()
        self.lines = lines
        height = y + 7
        self.back_width = min(max_width, width + 48)
        self.setGeometry(rect.x()+(rect.width()-max_width)//2,
                         rect.y()+max(0,rect.height()-height-round(rect.height()*bottom/100)),
                         max_width, height)
        if not self.isVisible():
            self.show()
            self.raise_()
        self.repaint()
        self.timer.start(duration or display_time(fr,zh))

    def paintEvent(self, event):
        p = QPainter(self)
        p.setCompositionMode(QPainter.CompositionMode_Source)
        p.fillRect(self.rect(), Qt.transparent)
        p.setCompositionMode(QPainter.CompositionMode_SourceOver)
        if not self.lines:
            p.end()
            return
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(4, 9, 16, 192))
        p.drawRoundedRect((self.width()-self.back_width)//2,0,self.back_width,self.height(),12,12)
        for font, text, color, y, height, fmt in self.lines:
            p.setFont(font)
            p.setPen(QColor(color))
            p.drawText(QRect(24,y,self.width()-48,height), fmt, text)
        p.end()


def label(text, role="muted"):
    w = QLabel(text)
    w.setObjectName(role)
    return w


class SelectBox(QComboBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QColor("#94eed8" if self.isEnabled() else "#80909e"))
        x, y = self.width()-16, self.height()//2
        painter.drawLine(x-4, y-2, x, y+2)
        painter.drawLine(x, y+2, x+4, y-2)
        painter.end()


def combo(choices):
    box = SelectBox()
    box.addItems(choices)
    box.setMinimumContentsLength(5)
    box.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
    return box


class Control(QWidget):
    def __init__(self):
        super().__init__()
        self.setObjectName("window")
        self.setWindowTitle(TITLE)
        self.resize(740, 660)
        self.setMinimumWidth(580)
        self.setStyleSheet(THEME)
        self.settings = QSettings(str(Path(__file__).with_name("settings.ini")), QSettings.IniFormat)
        self.overlay = Overlay()
        self.session = Session()
        self.rows = []
        self.dirty = False
        self.active_end = None
        self.by_end = {}
        self.originals = {}
        self.running = self.demo = self.closing = False
        self.last = ("On se retrouve à Paris ?", "我们在巴黎见，好吗？")
        root = QVBoxLayout(self)
        root.setContentsMargins(24,18,24,20)
        root.setSpacing(13)
        header = QHBoxLayout()
        header.addWidget(label("CinéFR", "brand"))
        header.addSpacing(7)
        header.addWidget(label("法语  →  简体中文", "title"))
        header.addStretch()
        self.enhanced = QCheckBox("上下文纠错")
        self.enhanced.setChecked(self.settings.value("enhanced", True, type=bool))
        self.enhanced.setToolTip("回看最近 6 句对白，用第二次识别和本机 Qwen4-35B 复核（不可用时退回 Qwen3）。关闭后仍使用 Whisper Turbo。")
        self.enhanced.toggled.connect(lambda flag: self.settings.setValue("enhanced",flag))
        header.addWidget(self.enhanced)
        root.addLayout(header)

        form = QGridLayout()
        form.setHorizontalSpacing(10)
        form.setVerticalSpacing(10)
        form.setColumnStretch(1, 1)
        form.setColumnStretch(3, 1)
        self.output = combo([])
        self.refresh = QPushButton("刷新")
        self.refresh.clicked.connect(self.scan)
        form.addWidget(label("播放设备"),0,0)
        form.addWidget(self.output,0,1,1,3)
        form.addWidget(self.refresh,0,4)
        self.backend = combo(["自动 · 优先 NVIDIA","NVIDIA · CUDA","Intel 核显","处理器 · CPU"])
        self.backend.setToolTip("自动模式优先使用 NVIDIA。状态栏显示实际运行设备。")
        self.speed = combo(["均衡 · 1.5 秒预览", "快速 · 1.1 秒预览", "长句 · 1.8 秒预览"])
        self.speed.setToolTip("持续讲话时提前显示草稿，停顿后更新整句。历史和导出仅保留定稿。")
        self.mode = combo(["法中双语", "仅中文", "仅法语"])
        self.screen_box = combo([])
        self.screens()
        QApplication.instance().screenAdded.connect(self.screens)
        QApplication.instance().screenRemoved.connect(self.screens)
        for col, row, title, field in [(0,1,"推理设备",self.backend),(2,1,"分句模式",self.speed),
                                      (0,2,"字幕语言",self.mode),(2,2,"显示屏",self.screen_box)]:
            form.addWidget(label(title),row,col)
            form.addWidget(field,row,col+1,1,2 if col==2 else 1)
        self.size_bar = self.slider(form,0,"字号",18,58,34,"px")
        self.bottom = self.slider(form,2,"距底部",2,70,10,"%")
        self.preview = QPushButton("预览")
        self.preview.clicked.connect(self.preview_line)
        form.addWidget(self.preview,3,4)
        root.addLayout(form)

        controls = QHBoxLayout()
        self.action = QPushButton("开始听译")
        self.action.setMinimumWidth(120)
        self.action.setObjectName("action")
        self.action.clicked.connect(lambda: self.toggle(False))
        self.test = QPushButton("测试样本")
        self.test.clicked.connect(lambda: self.toggle(True))
        self.meter = QProgressBar()
        self.meter.setTextVisible(False)
        self.meter.setFixedHeight(6)
        self.meter.setValue(0)
        controls.addWidget(self.action)
        controls.addWidget(self.test)
        controls.addSpacing(14)
        controls.addWidget(label("音量"))
        controls.addWidget(self.meter,1)
        root.addLayout(controls)
        self.state = label("请选择电影正在使用的播放设备。首次加载模型可能需要一些时间。")
        self.state.setWordWrap(True)
        root.addWidget(self.state)
        history = QHBoxLayout()
        history.addWidget(label("本次字幕", "title"))
        history.addStretch()
        self.cost = label("")
        history.addWidget(self.cost)
        self.save = QPushButton("导出 SRT")
        self.save.clicked.connect(self.export)
        self.save.setEnabled(False)
        history.addWidget(self.save)
        root.addLayout(history)
        self.log = QTextBrowser()
        self.log.setPlaceholderText("开始听译后，法语原文和中文翻译会出现在这里。\n新一轮听译会清空记录，保留字幕请先导出。")
        root.addWidget(self.log,1)
        self.scan()
        for field, key in [(self.mode,"mode"), (self.speed,"speed"), (self.backend,"engine_v2")]:
            field.setCurrentIndex(int(self.settings.value(key,1 if key=="speed" else 0)))
            field.currentIndexChanged.connect(lambda value, k=key:self.settings.setValue(k,value))
        self.mode.currentIndexChanged.connect(self.preview_line)
        self.screen_box.currentIndexChanged.connect(self.preview_line)
        self.session.status.connect(self.state.setText)
        self.session.level.connect(self.meter.setValue)
        self.session.started.connect(self.started)
        self.session.ready.connect(self.ready)
        self.session.preview.connect(self.draft)
        self.session.partial.connect(self.partial)
        self.session.line.connect(self.add_line)
        self.session.revised.connect(self.revise)
        self.session.error.connect(self.failed)
        self.session.finished.connect(self.finished)
        self.prepare_timer = QTimer(self,singleShot=True)
        self.prepare_timer.timeout.connect(self.prepare)

    def warm_on_open(self):
        self.backend.currentIndexChanged.connect(lambda: self.prepare_timer.start(350))
        self.enhanced.toggled.connect(lambda: self.prepare_timer.start(350))
        self.prepare_timer.start(80)

    def prepare(self):
        if not self.running:
            self.state.setText("正在后台预热模型，可直接开始听译。尚未采集声音。")
            self.session.prepare(DEVICES[self.backend.currentIndex()],self.enhanced.isChecked())

    def ready(self, name):
        model = self.session.model
        if (not self.running and model and
                (model.device != DEVICES[self.backend.currentIndex()] or
                 model.enhanced != self.enhanced.isChecked())):
            self.prepare_timer.start(200)
            return
        if name.startswith("预热失败"):
            self.state.setText(name)
        elif not self.running:
            self.state.setText("已就绪 · " + name)
        elif not self.demo and not self.session.cancel.is_set():
            self.started(name)

    def slider(self, form, col, name, lo, hi, default, unit):
        bar = QSlider(Qt.Horizontal)
        bar.setRange(lo,hi)
        bar.setValue(int(self.settings.value(name,default)))
        caption = label("")
        def changed(v):
            caption.setText(f"{name} {v}{unit}")
            self.settings.setValue(name,v)
        changed(bar.value())
        bar.valueChanged.connect(changed)
        bar.sliderMoved.connect(self.preview_line)
        bar.sliderReleased.connect(self.preview_line)
        form.addWidget(caption,3,col)
        form.addWidget(bar,3,col+1)
        return bar

    def screens(self, *args):
        self.screen_box.blockSignals(True)
        self.screen_box.clear()
        for i, s in enumerate(QApplication.screens()):
            self.screen_box.addItem(f"屏幕 {i+1} · {s.size().width()} × {s.size().height()}")
        self.screen_box.blockSignals(False)

    def scan(self):
        self.output.clear()
        try:
            for index, name in sound.devices():
                self.output.addItem(name, index)
        except Exception as e:
            self.state.setText(f"音频设备异常 · {e}")
        self.action.setEnabled(self.output.count() > 0)
        if not self.output.count():
            self.state.setText("没有找到系统回环设备，请连接耳机或扬声器后刷新。仍可测试样本。")

    def show_line(self, fr, zh, duration=None):
        screens = QApplication.screens()
        if screens:
            screen = screens[max(0,min(len(screens)-1,self.screen_box.currentIndex()))]
            self.overlay.display(screen, self.size_bar.value(), self.bottom.value(),
                                 self.mode.currentIndex(), fr, zh, duration)

    def preview_line(self, *args):
        self.show_line(*self.last, duration=3200)

    def toggle(self, demo):
        if self.running:
            self.session.stop()
            self.action.setEnabled(False)
            self.state.setText("正在停止…")
            self.overlay.clear()
            return
        if not self.confirm_history():
            return
        self.dirty = False
        self.running, self.demo, self.problem = True, demo, False
        self.rows.clear()
        self.by_end.clear()
        self.originals.clear()
        self.active_end = None
        self.log.clear()
        self.overlay.clear()
        self.cost.clear()
        self.save.setEnabled(False)
        self.action.setText("停止")
        self.action.setEnabled(True)
        self.state.setText("正在初始化本机推理引擎…")
        for w in [self.output,self.refresh,self.backend,self.speed,self.test,self.enhanced]:
            w.setEnabled(False)
        self.session.start(DEVICES[self.backend.currentIndex()],self.output.currentData(),
                           [3.,2.1,4.8][self.speed.currentIndex()],demo,self.enhanced.isChecked())

    def started(self, name):
        self.state.setText(f"正在听译  ·  {name}")

    def draft(self, end, fr, zh):
        if self.session.cancel.is_set() or self.session.obsolete(end) or not self.running:
            return
        mode = self.mode.currentIndex()
        if (mode==1 and not zh) or (mode==2 and zh):
            return
        self.active_end = end
        self.show_line(fr,zh,duration=1950)

    def partial(self, end, fr):
        if self.session.cancel.is_set() or self.session.obsolete(end):
            return
        self.active_end = end
        if self.mode.currentIndex()!=1:
            self.show_line(fr,"")

    def entry(self, start, end, fr, zh):
        marker = ""
        if end in self.originals:
            source = html.escape(self.originals[end])
            marker = f'<span title="{source}" style="color:#87e7ce">已校正</span>&nbsp;&nbsp;'
        return (f'<span style="color:#89acbe">{stamp(start)[:8]}</span>&nbsp;&nbsp;&nbsp;{marker}'
                f'<span style="font-size:15px">{html.escape(fr)}</span><br>'
                f'<span style="color:#ffedaf;font-size:16px">{html.escape(zh)}</span><br>')

    def add_line(self, start, end, fr, zh, elapsed):
        self.by_end[end] = len(self.rows)
        self.rows.append((start, end, fr, zh))
        if self.running and not self.demo:
            self.dirty = True
        self.last = (fr,zh)
        if not self.running or self.demo or (not self.session.cancel.is_set()
                and self.mode.currentIndex() != 2 and not self.session.obsolete(end)):
            self.active_end = end
            self.show_line(fr,zh)
        self.cost.setText(f"首译 {elapsed:.2f} 秒")
        self.log.append(self.entry(start,end,fr,zh))
        self.log.moveCursor(QTextCursor.End)
        self.save.setEnabled(True)

    def revise(self, end, fr, zh, elapsed):
        i = self.by_end.get(end)
        if i is None:
            return
        start,_,old,_ = self.rows[i]
        self.originals.setdefault(end,old)
        self.rows[i] = (start,end,fr,zh)
        if self.running and not self.demo:
            self.dirty = True
        cursor = QTextCursor(self.log.document().findBlockByNumber(i))
        cursor.movePosition(QTextCursor.EndOfBlock, QTextCursor.KeepAnchor)
        cursor.insertHtml(self.entry(start,end,fr,zh))
        if i != len(self.rows)-1:
            return
        self.last = fr,zh
        self.cost.setText(f"校正 {elapsed:.2f} 秒")
        if (end==self.active_end and self.overlay.isVisible() and
                (self.demo or not self.session.obsolete(end)) and not self.session.cancel.is_set()):
            remaining = self.overlay.timer.remainingTime()
            if remaining>250:
                self.show_line(fr,zh,duration=remaining)

    def failed(self, msg):
        self.problem = True
        self.state.setText("听译失败，详情见下方。可检查设备、模型，或切换到 CPU 重试。")
        self.log.append('<span style="color:#ffa098">'+html.escape(msg)+'</span>')

    def finished(self):
        self.running = False
        self.action.setText("开始听译")
        self.action.setEnabled(self.output.count()>0)
        for w in [self.output,self.refresh,self.backend,self.speed,self.test,self.enhanced]:
            w.setEnabled(True)
        self.meter.setValue(0)
        if not self.problem:
            name = self.session.model.description() if self.session.model else ""
            self.state.setText(("样本测试完成" if self.demo and self.rows else "已停止") + "  ·  " + name)
        if self.closing:
            self.close()

    def export(self):
        path, _ = QFileDialog.getSaveFileName(self,"保存双语字幕","CineFR.srt","SubRip (*.srt)")
        if path:
            try:
                Path(path).write_text(srt(self.rows),encoding="utf-8-sig")
                self.state.setText(f"已导出 {len(self.rows)} 条字幕")
                self.dirty = False
                return True
            except OSError as e:
                QMessageBox.warning(self,"导出失败",str(e))
        return False

    def confirm_history(self):
        if not self.dirty:
            return True
        box = QMessageBox(self)
        box.setWindowTitle("保存本次字幕")
        box.setText(f"本次有 {len(self.rows)} 条字幕，尚未保存最新版本。")
        box.setInformativeText("继续后本次记录会清空。要先导出 SRT 吗？")
        save = box.addButton("导出 SRT",QMessageBox.AcceptRole)
        discard = box.addButton("不保存",QMessageBox.DestructiveRole)
        box.addButton("取消",QMessageBox.RejectRole)
        box.setDefaultButton(save)
        box.exec()
        return box.clickedButton() == discard or (box.clickedButton() == save and self.export())

    def closeEvent(self, event):
        if self.running:
            self.closing = True
            self.session.stop()
            self.state.setText("正在释放推理资源…")
            event.ignore()
        elif not self.confirm_history():
            self.closing = False
            event.ignore()
        else:
            self.overlay.close()
            event.accept()


if __name__ == "__main__":
    app = QApplication(sys.argv)
    lock = acquire_window()
    if lock is None:
        sys.exit(0)
    window = Control()
    window.show()
    window.warm_on_open()
    result = app.exec()
    window.session.close()
    lock.unlock()
    sys.exit(result)
