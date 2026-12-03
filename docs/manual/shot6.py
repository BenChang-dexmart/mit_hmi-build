"""Manual screenshots of the parameter copy window (mock only): the difference table and one group list.
Run from mit_hmi: /usr/bin/python3 docs/manual/shot6.py docs/manual/img"""
import sys

out = sys.argv[1]
src = open("docs/manual/shot.py").read()  # reuse its mock app, pump() and grab(); stop before its own shots
g = {"__name__": "shots"}
exec(compile(src[: src.index('app.geometry("1200x720+40+40")')], "shot_head", "exec"), g)
app, pump, grab = g["app"], g["pump"], g["grab"]

from dexmart import MockDrive
from dexmart_hmi import app as app_mod
from dexmart_hmi.copy_params import CopyDialog

# the tuned source; 02-03 is above the range of the parameter file, so every target refuses it
TUNED = {(1, 4): 3500, (2, 1): 800, (2, 3): 20000, (3, 5): 200, (4, 1): 150, (5, 23): 300}


def drives(nodes):
    made = [MockDrive(n, firmware_version="OMS2MD1V101b 2026070210T11") if n == 8 else MockDrive(n) for n in nodes]
    made[0].eep.update(TUNED)
    return made


app_mod._mock_drives = drives
app.settings["nodes"] = "6-8"
app.geometry("1200x720+40+40")
app.connect()
pump(4)
d = CopyDialog(app)
d.geometry("+80+60")
pump(1)
d.set_targets({7, 8})
d.compare()
while d.busy:
    pump(0.2)
d.table.select("02-03")
grab(d, "copy")
menu = d.menus[3]
menu.open(keyboard=True)
pump(0.5)
menu.tree.event_generate("<KeyPress-space>", when="now")
grab(menu.popup, "copy-menu", 0.3)
menu.close()
d.destroy()
app._quit()
print("ok")
