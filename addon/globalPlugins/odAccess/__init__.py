"""NVDA entry point for OD Access."""

import addonHandler
import globalPluginHandler
import globalVars
import gui
import wx
from scriptHandler import script

from .dialogs import DomainsDialog
from .state import Store


addonHandler.initTranslation()


class GlobalPlugin(globalPluginHandler.GlobalPlugin):
    def __init__(self):
        super().__init__()
        self._closed = False
        self._dialog = None
        self._item = None
        self._tray = gui.mainFrame.sysTrayIcon
        if not globalVars.appArgs.secure:
            self._item = self._tray.toolsMenu.Append(wx.ID_ANY, _("OD Access for OVHcloud…"))
            self._tray.Bind(wx.EVT_MENU, self._open_from_menu, self._item)

    def _open_from_menu(self, event):
        wx.CallAfter(self._open)

    @script(
        description=_("Open the OD Access domain search"),
        category="OD Access",
        gesture="kb:NVDA+alt+d",
    )
    def script_openDomains(self, gesture):
        if not globalVars.appArgs.secure:
            wx.CallAfter(self._open)

    def _open(self):
        if self._closed:
            return
        if self._dialog:
            active = wx.GetActiveWindow()
            if active and active.GetParent() is self._dialog:
                active.Raise()
                return
            self._dialog.Raise()
            return
        gui.mainFrame.prePopup()
        try:
            self._dialog = DomainsDialog(gui.mainFrame, Store(globalVars.appArgs.configPath), self._forget_dialog)
            self._dialog.Show()
            self._dialog.Raise()
            self._dialog.name.SetFocus()
        finally:
            gui.mainFrame.postPopup()

    def _forget_dialog(self):
        self._dialog = None

    def terminate(self):
        self._closed = True
        if self._dialog:
            self._dialog.force_close()
            self._dialog = None
        if self._item:
            self._tray.Unbind(wx.EVT_MENU, id=self._item.GetId(), handler=self._open_from_menu)
            self._tray.toolsMenu.Remove(self._item)
            self._item.Destroy()
            self._item = None
        super().terminate()
