"""1.5.0 manual screenshots (mock only): CiA 402 modes, Multi-Drive, Multi-Drive Lite, Mini-Master.
Run from mit_hmi: /usr/bin/python3 docs/manual/shot4.py docs/manual/img"""
import sys

out = sys.argv[1]
src = open("docs/manual/shot.py").read()  # reuse its mock app, pump() and grab(); stop before its own shots
g = {"__name__": "shots"}
exec(compile(src[: src.index('app.geometry("1200x720+40+40")')], "shot_head", "exec"), g)
app, pump, grab = g["app"], g["pump"], g["grab"]

app.geometry("1200x720+40+40")
app.connect()
pump(4)
app.open_cia402()
app.cia402.geometry("+60+60")
page = app.cia402.page
for key in ("pp", "pv", "pt", "csp"):
    page.pick_mode(key)
    pump(1)
    grab(app.cia402, "cia402" if key == "pp" else f"cia402-{key}")
page.pick_mode("pp")
app.cia402._close()
for name, win in (("md", app.md_window), ("mdlite", app.md_lite_window)):
    win.show()
    win.geometry("+60+60")
    pump(1.5)
    grab(win, name)
    win.withdraw()
app.minimaster.show()
app.minimaster.geometry("+60+60")
pump(3)  # the parameter page keeps reading: the list fills with SDO frames
grab(app.minimaster, "minimaster")
app.minimaster.withdraw()
app._quit()
print("ok")
