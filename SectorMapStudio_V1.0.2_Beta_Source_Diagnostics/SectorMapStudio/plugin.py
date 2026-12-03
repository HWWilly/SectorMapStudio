from pathlib import Path
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QAction, QMessageBox
from qgis.PyQt import sip

class SectorMapStudioPlugin:
    def __init__(self, iface):
        self.iface = iface
        self.action = None
        self.window = None

    def initGui(self):
        self.action = QAction(QIcon(str(Path(__file__).parent / 'icon.svg')), 'Sector Map Studio', self.iface.mainWindow())
        self.action.triggered.connect(self.open_studio)
        self.iface.addPluginToMenu('Sector Map Studio', self.action)
        self.iface.addToolBarIcon(self.action)

    def open_studio(self):
        if self.window is not None and not sip.isdeleted(self.window):
            self.window.showNormal()
            self.window.raise_()
            self.window.activateWindow()
            return
        try:
            from .main import Window
            self.window = Window()
            self.window.show()
            self.window.startup()
        except Exception as exc:
            self.iface.messageBar().pushCritical('Sector Map Studio', str(exc))
            raise

    def unload(self):
        if self.window is not None and not sip.isdeleted(self.window):
            if self.window.items:
                try:
                    self.window.save()
                except Exception as exc:
                    self.iface.messageBar().pushWarning('Sector Map Studio', str(exc))
            self.window.navigation.detach()
            self.window.canvas.stopRendering()
            self.window.close()
            self.window.deleteLater()
        self.window = None
        from . import diagnostics
        diagnostics.stop()
        if self.action is not None:
            self.iface.removePluginMenu('Sector Map Studio', self.action)
            self.iface.removeToolBarIcon(self.action)
            self.action.deleteLater()
            self.action = None
